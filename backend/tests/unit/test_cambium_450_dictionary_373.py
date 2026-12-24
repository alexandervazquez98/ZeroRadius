"""Cambium PMP 450 dictionary against the manufacturer's numbers (#373)."""

from __future__ import annotations

import pathlib
import re

from app.services.bandwidth_profiles import BANDWIDTH_ATTRIBUTE_MAP
from app.services.dictionary_loader import _find_duplicate_attributes

DICTIONARY = pathlib.Path(__file__).parents[2] / "dictionaries" / "Cambium_450i"

# "RADIUS Vendor Specific Attributes (VSAs)" of the PMP 450 Series
# Configuration Guide, vendor 161. Only the ones the dictionary defines.
GUIDE = {
    "LPULCIR": ("1", "integer"),
    "LPDLCIR": ("2", "integer"),
    "HPULCIR": ("3", "integer"),
    "HPDLCIR": ("4", "integer"),
    "HPENABLE": ("5", "integer"),
    "ULBR": ("6", "integer"),
    "ULBL": ("7", "integer"),
    "DLBR": ("8", "integer"),
    "DLBL": ("9", "integer"),
    "VLLEARNEN": ("14", "integer"),
    "VLIDSET": ("16", "integer"),
    "BCASTMIR": ("24", "integer"),
    "Gateway": ("25", "ipaddr"),
    "UserLevel": ("50", "integer"),
    "UserMode": ("51", "integer"),
}


def defined() -> dict[str, tuple[str, str]]:
    text = DICTIONARY.read_text(encoding="utf-8")
    return {name: (number, kind) for name, number, kind in re.findall(r"^ATTRIBUTE\s+(\S+)\s+(\d+)\s+(\w+)", text, re.M)}


def test_every_number_is_the_one_of_the_guide_under_both_names():
    expected = {
        prefix + name: value
        for prefix in ("Cambium-Canopy-", "Motorola-Cambium-Canopy-")
        for name, value in GUIDE.items()
    }
    assert defined() == expected


def test_no_name_is_defined_twice():
    assert _find_duplicate_attributes(DICTIONARY.read_text(encoding="utf-8")) == []


def test_the_dictionary_defines_the_attributes_of_the_bandwidth_profiles():
    numbers = {field: defined()[name][0] for field, name in BANDWIDTH_ATTRIBUTE_MAP.items()}
    assert numbers == {"uplink_low": "1", "downlink_low": "2", "uplink_high": "3", "downlink_high": "4"}
