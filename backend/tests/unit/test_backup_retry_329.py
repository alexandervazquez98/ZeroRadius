"""Retry the backup after a change when the device refuses the connection (#329)."""

from __future__ import annotations

import asyncio

import pytest

from app.services import config_change

DROPPED = "Net::SSH::Disconnect"


class Clock:
    """A ``sleep`` that only ends when the test moves the time forward."""

    def __init__(self) -> None:
        self.now = 0.0
        self._sleepers: list[tuple[float, asyncio.Future]] = []

    async def sleep(self, seconds: float) -> None:
        wake = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, wake))
        await wake

    async def advance(self, seconds: float) -> None:
        end = self.now + seconds
        while True:
            await asyncio.sleep(0.02)  # let tasks and their threads run
            due = [s for s in self._sleepers if not s[1].done() and s[0] <= end]
            if not due:
                break
            self.now, wake = min(due, key=lambda s: s[0])
            wake.set_result(None)
        self.now = end


def make(allowed=None):
    clock, asked = Clock(), []

    async def yes(nas_id):
        return True

    sched = config_change.ChangeBackupScheduler(
        request=lambda nas_id: asked.append(clock.now), delay=60, allowed=allowed or yes, sleep=clock.sleep
    )
    return clock, asked, sched


async def change_that_fails(clock, sched, err_type=DROPPED):
    """A change at t=0, requested at t=60, whose backup fails right then."""
    sched.notify(7)
    await clock.advance(60)
    sched.failed(7, err_type)


async def test_s1_retries_2_5_and_15_minutes_after_the_first_failure_then_stops():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)

    for after, total in ((119, 1), (1, 2), (179, 2), (1, 3), (599, 3), (1, 4), (7200, 4)):
        await clock.advance(after)
        assert len(asked) == total, clock.now

    assert asked == [60, 180, 360, 960]


async def test_s1_the_failures_of_the_retries_add_no_more():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)

    for after in (120, 180, 600):
        await clock.advance(after)
        sched.failed(7, DROPPED)
    await clock.advance(7200)

    assert asked == [60, 180, 360, 960]


async def test_s2_a_success_cancels_the_pending_retries():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)

    await clock.advance(30)
    sched.succeeded(7)
    await clock.advance(7200)

    assert asked == [60]


async def test_s2_a_success_keeps_the_request_of_a_change_not_yet_asked_for():
    clock, asked, sched = make()

    sched.notify(7)
    sched.succeeded(7)
    await clock.advance(60)

    assert asked == [60]


async def test_s2_changes_during_the_wait_ask_once_and_keep_one_sequence():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)

    await clock.advance(10)
    for _ in range(5):
        sched.notify(7)
    await clock.advance(60)
    assert asked == [60, 130]
    sched.failed(7, DROPPED)
    await clock.advance(7200)

    assert asked == [60, 130, 180, 360, 960]


async def test_s2_a_change_after_the_last_retry_gets_its_own_retries():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)
    await clock.advance(900)

    sched.failed(7, DROPPED)  # the last retry
    await change_that_fails(clock, sched)
    await clock.advance(900)

    assert len(asked) == 8


async def test_s3_a_failure_nobody_asked_for_after_a_change_is_not_retried():
    clock, asked, sched = make()

    sched.failed(7, DROPPED)  # scheduled or manual
    await clock.advance(7200)
    sched.notify(7)
    await clock.advance(60)
    sched.succeeded(7)
    sched.failed(7, DROPPED)  # the next scheduled run
    await clock.advance(7200)

    assert len(asked) == 1


@pytest.mark.parametrize("err_type", [
    "Net::SSH::Disconnect", "Net::SSH::ConnectionTimeout", "Errno::ECONNREFUSED", "Errno::ECONNRESET",
    "Errno::EHOSTUNREACH", "Errno::ETIMEDOUT", "Timeout::Error", "Net::OpenTimeout", "Net::ReadTimeout",
])
async def test_s4_connection_failures_are_retried(err_type):
    clock, asked, sched = make()
    await change_that_fails(clock, sched, err_type)

    await clock.advance(120)

    assert len(asked) == 2


@pytest.mark.parametrize("err_type", [
    "Net::SSH::AuthenticationFailed", "Oxidized::PromptUndetect", "RuntimeError", "", None,
])
async def test_s4_other_and_unknown_failures_are_not_retried(err_type):
    clock, asked, sched = make()
    await change_that_fails(clock, sched, err_type)

    await clock.advance(7200)

    assert len(asked) == 1


async def test_s4_an_authentication_failure_ends_the_retries():
    clock, asked, sched = make()
    await change_that_fails(clock, sched)

    await clock.advance(120)
    sched.failed(7, "Net::SSH::AuthenticationFailed")
    await clock.advance(7200)

    assert asked == [60, 180]


async def test_s6_nothing_is_asked_once_the_retry_is_no_longer_allowed():
    answers = iter([True, False])

    async def allowed(nas_id):
        return next(answers, True)

    clock, asked, sched = make(allowed)
    await change_that_fails(clock, sched)
    await clock.advance(7200)

    assert asked == [60, 180]
