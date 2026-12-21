# -*- coding: utf-8 -*-
"""Pure text helpers for the Moxa EDS CLI (no Netmiko import).

The EDS-G516E (firmware V6.7) draws its login screen and prompt after ANSI
cursor moves (ESC[3;1H), so the prompt is not at the start of a line until the
cursor moves are turned into line breaks. This mirrors the verified behaviour of
scripts/oxidized/model/moxa.rb.
"""
from __future__ import absolute_import, division, print_function

__metaclass__ = type

import re

# ESC[<row>;<col>H and ESC[<row>;<col>f: cursor position -> new line.
_CURSOR_MOVE = re.compile(r"\x1b\[\d*(?:;\d*)?[Hf]")
# Every other CSI sequence (colors, erase, modes, scroll regions...).
_CSI = re.compile(r"\x1b\[[\d;?]*[A-Za-z]")
# Short escapes: charset selection (ESC(B), keypad modes, save/restore cursor...
_SHORT = re.compile(r"\x1b(?:[()][0-9A-Za-z]|[=>78EMDHc])")

# Prompt of the switch, also in config mode: MOXA_<host># or MOXA_<host>(config)#
PROMPT_RE = re.compile(r"[\w.\-]+(?:\([\w\-]+\))?#\s?$")
CONFIRM_RE = re.compile(r"\(y/n\)|\[y/N\]|\[Y/n\]", re.I)
ERROR_RE = re.compile(r"(Parse error|% ?Invalid|Error|Incomplete command|Unknown command)", re.I)


def normalize_ansi(text):
    """Turn cursor moves into newlines and drop every other escape sequence."""
    text = _CURSOR_MOVE.sub("\n", text)
    text = _CSI.sub("", text)
    text = _SHORT.sub("", text)
    return text.replace("\x1b", "")


def clean_output(text):
    """Normalized CLI output without prompts, carriage returns or blank runs."""
    lines = []
    for line in normalize_ansi(text).replace("\r", "").split("\n"):
        line = line.rstrip()
        if PROMPT_RE.fullmatch(line.strip()):
            continue
        if not line and (not lines or not lines[-1]):
            continue
        lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)
