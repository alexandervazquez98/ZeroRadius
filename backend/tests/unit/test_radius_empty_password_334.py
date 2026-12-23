"""The empty password check runs only on requests that are already rejected (#334).

Behavior against a real FreeRADIUS: radius-tests/test_radius_empty_password.py.
"""

import re
from pathlib import Path

RADIUS = Path(__file__).resolve().parents[3] / "radius"


def code(path):
    return re.sub(r"(?m)^\s*#.*$", "", (RADIUS / path).read_text())


def test_it_runs_once_inside_reject_before_the_record_is_queued():
    conf = code("default.conf")
    assert conf.count("mark_empty_password") == 1
    reject = conf[conf.index("Post-Auth-Type REJECT {"):]
    assert reject.split()[2:5] == ["{", "mark_empty_password", "postauth_buffer"]


def test_the_policy_is_installed_and_its_result_recorded():
    assert "COPY policy.d/empty_password /etc/raddb/policy.d/empty_password" in (RADIUS / "Dockerfile").read_text()
    insert = next(line for line in code("sql").splitlines() if "INSERT INTO radpostauth" in line)
    assert "'%{%{Tmp-String-7}:-radius}'" in insert
