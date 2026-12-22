import pytest

from ansible_collections.zr.moxa.plugins.module_utils.moxa_ansi import (
    PROMPT_RE, clean_output, normalize_ansi)
from ansible_collections.zr.moxa.plugins.modules import moxa_command, moxa_config

# What the EDS-G516E V6.7 sends after login: the prompt follows ANSI cursor moves.
LOGIN_SCREEN = "\x1b[2J\x1b[1;1HMOXA EDS-G516E\x1b[3;1HMOXA_SWITCH-X#\x1b[3;15H\x1b[?25h"


def test_cursor_moves_become_newlines_and_other_escapes_vanish():
    out = normalize_ansi(LOGIN_SCREEN)
    assert out.split("\n")[-2:] == ["MOXA_SWITCH-X#", ""] or "MOXA_SWITCH-X#" in out.split("\n")
    assert "\x1b" not in out
    assert "MOXA EDS-G516E\n" in out


def test_cursor_move_with_f_final_byte_and_bare_move():
    assert normalize_ansi("a\x1b[5;2fb\x1b[Hc") == "a\nb\nc"


def test_colors_and_charset_escapes_are_stripped():
    assert normalize_ansi("\x1b[1;32mgreen\x1b[0m\x1b(B ok") == "green ok"


def test_prompt_is_the_last_line_after_normalization():
    last = normalize_ansi(LOGIN_SCREEN).strip().split("\n")[-1]
    assert PROMPT_RE.fullmatch(last)


def test_prompt_regex_matches_exec_and_config_mode():
    assert PROMPT_RE.search("MOXA_SWITCH-X#")
    assert PROMPT_RE.search("MOXA_SWITCH-X(config)# ")
    assert not PROMPT_RE.search("show version")


def test_clean_output_drops_prompts_cr_and_blank_runs():
    raw = "show version\r\n\x1b[4;1H\r\nModel: EDS\r\n\x1b[6;1H\x1b[7;1HFW V6.7\r\nMOXA_S#"
    assert clean_output(raw) == "show version\n\nModel: EDS\n\nFW V6.7"


def test_driver_class_uses_normalizer_and_moxa_nos_base():
    pytest.importorskip("netmiko")
    from ansible_collections.zr.moxa.plugins.module_utils.moxa_netmiko import make_driver_class
    from netmiko.moxa.moxa_nos import MoxaNosSSH
    cls = make_driver_class()
    assert issubclass(cls, MoxaNosSSH)
    assert cls.strip_ansi_escape_codes(object.__new__(cls), LOGIN_SCREEN) == normalize_ansi(LOGIN_SCREEN)


def test_moxa_command_only_accepts_show_commands():
    assert moxa_command.validate_commands(["show version", "Show clock"]) is None
    assert moxa_command.validate_commands(["show version", "configure"]) == "configure"


def test_moxa_config_plan_adds_configure_end_and_optional_save():
    assert moxa_config.plan_commands(["name X"], False) == ["configure", "name X", "end"]
    assert moxa_config.plan_commands(["name X", ""], True) == ["configure", "name X", "end", "save config"]


def test_moxa_config_apply_stops_on_error_but_always_ends_and_never_saves():
    sent = []

    def run_cli(conn, cmd, timeout):
        sent.append(cmd)
        return "Parse error" if cmd == "bad" else "ok"

    out, err = moxa_config.apply_lines(None, ["good", "bad", "after"], True, 5, run_cli,
                                       lambda t: "error" in t.lower())
    assert sent == ["configure", "good", "bad", "end"]
    assert err


def test_moxa_config_apply_saves_when_asked():
    sent = []
    out, err = moxa_config.apply_lines(None, ["a"], True, 5, lambda c, cmd, t: sent.append(cmd) or "", lambda t: False)
    assert sent == ["configure", "a", "end", "save config"] and err is None


def test_moxa_config_reads_after_the_save_in_the_same_session_and_counts_the_lines():
    sent = []
    state = {}
    out, err = moxa_config.apply_lines(None, ["a", "", "b"], True, 5, lambda c, cmd, t: sent.append(cmd) or "<%s>" % cmd,
                                       lambda t: False, show_after=["show running-config"], state=state)
    assert sent == ["configure", "a", "b", "end", "save config", "show running-config"] and err is None
    assert state == {"applied": 2, "after": ["<show running-config>"], "unanswered": False}


def test_moxa_config_reports_the_applied_lines_when_the_session_breaks_later():
    def run_cli(conn, cmd, timeout):
        if cmd == "save config":
            raise RuntimeError("lost")
        return ""

    state = {}
    with pytest.raises(RuntimeError):
        moxa_config.apply_lines(None, ["a", "b"], True, 5, run_cli, lambda t: False, state=state)
    assert state["applied"] == 2


def test_moxa_config_rejected_line_is_not_counted_and_nothing_is_read():
    state = {}
    _, err = moxa_config.apply_lines(None, ["a", "bad"], True, 5, lambda c, cmd, t: cmd, lambda t: t == "bad",
                                     show_after=["show running-config"], state=state)
    assert err and state == {"applied": 1, "after": [], "unanswered": False}


def test_moxa_config_reports_a_rejected_save():
    state = {}
    _, err = moxa_config.apply_lines(None, ["a"], True, 5, lambda c, cmd, t: cmd, lambda t: t == "save config",
                                     state=state)
    assert err == "switch rejected save config" and state["applied"] == 1


def test_moxa_config_flags_a_line_that_was_sent_but_never_answered():
    def run_cli(conn, cmd, timeout):
        if cmd == "a":
            raise RuntimeError("timeout")
        return ""

    state = {}
    with pytest.raises(RuntimeError):
        moxa_config.apply_lines(None, ["a"], True, 5, run_cli, lambda t: False, state=state)
    assert state["applied"] == 0 and state["unanswered"] is True
