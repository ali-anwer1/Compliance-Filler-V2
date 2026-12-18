"""Offline regression test locking Pending review counts on representative hardware and software datasheet replies.

Ensures validation, Not-stated hint filtering, quote checking, unit conversion, and JSON unwrapping
do not silently regress review counts across future edits.
"""

from __future__ import annotations

import unittest

from compliance_agent.domain import Attribute
from compliance_agent.validate.quotes import DocText
from compliance_agent.validate.specs import validate_specs

EXPECTED_HARDWARE_PENDING = 2
EXPECTED_SOFTWARE_PENDING = 2


def _attr(
    idx: int,
    attr_id: str,
    name: str,
    unit: str,
    check_type: str,
    keywords: str,
    exclude: str = "",
) -> Attribute:
    return Attribute(
        id=idx,
        category_id=1,
        attr_id=attr_id,
        section="General",
        name=name,
        unit=unit,
        check_type=check_type,
        default_priority="Important",
        look_for="",
        keywords=keywords,
        exclude=exclude,
        mapping="",
        sort_order=idx * 10,
        added_in=1,
        retired_in=None,
        flag="",
        suggested_fix="",
        fix_state="",
        evidence="",
    )


class TestReviewCountRegression(unittest.TestCase):
    def test_saved_hardware_datasheet_reply_review_count(self) -> None:
        library = [
            _attr(1, "HW-01", "Ethernet port speed", "Mbps", "MIN", "ethernet; mbps"),
            _attr(2, "HW-02", "Power consumption", "W", "MAX", "power; consumption"),
            _attr(3, "HW-03", "Operating temperature", "°C", "COVERS", "operating; temperature"),
            _attr(4, "HW-04", "Full load runtime", "minutes", "MIN", "full load", exclude="half load"),
            _attr(5, "HW-05", "Weight", "kg", "MAX", "weight; kg"),
            _attr(6, "HW-06", "Warranty", "years", "MIN", "warranty"),
            _attr(7, "HW-07", "Associated client capacity", "clients", "MIN", "clients"),
            _attr(8, "HW-08", "NFC reader", "", "YESNO", "nfc"),
        ]
        doc = DocText([
            "Hardware Switch Model H-900\n\n"
            "Ethernet: 10/100/1000 Mbps auto-sensing\n\n"
            "Power consumption: 60 W (max), 45 W typical\n\n"
            "Operating temperature: -10~50°C\n\n"
            "Runtime: full load 6 minutes; half load 15 minutes\n\n"
            "Weight: 2.5 kg (5.5 lbs)\n\n"
            "Warranty: 3-year hardware\n\n"
            "Associated client capacity: 512 max / 100 recommended\n\n"
            "Expansion: optional module bay"
        ])
        saved_reply = {
            "model": "H-900",
            "brand": "SynthHW",
            "configuration": "",
            "rows": [
                # Auto: highest slash speed 1000 picked (CC-04).
                {"id": "HW-01", "value": "1000", "page": 1, "quote": "Ethernet: 10/100/1000 Mbps auto-sensing", "options": ""},
                # Auto: explicit max figure 60 picked beside typical (DD-07).
                {"id": "HW-02", "value": "60", "page": 1, "quote": "Power consumption: 60 W (max), 45 W typical", "options": ""},
                # Auto: signed negative range matches -10~50°C (DD-04, DD-06).
                {"id": "HW-03", "value": "-10 to 50", "page": 1, "quote": "Operating temperature: -10~50°C", "options": ""},
                # Auto: shared line with exclude passes on matching clean part (CC-07).
                {"id": "HW-04", "value": "6", "page": 1, "quote": "Runtime: full load 6 minutes; half load 15 minutes", "options": ""},
                # Auto: JSON {"max": 2.5} unwrapped cleanly (EE-01).
                {"id": "HW-05", "value": {"max": 2.5}, "page": 1, "quote": "Weight: 2.5 kg (5.5 lbs)", "options": ""},
                # Pending #1: 30 min does not match expected unit 'years' (BB-04/CC-08).
                {"id": "HW-06", "value": "30 min", "page": 1, "quote": "Warranty: 3-year hardware", "options": ""},
                # Pending #2: recommended 100 taken instead of max 512 (AA-02/DD-07).
                {"id": "HW-07", "value": "100", "page": 1, "quote": "Associated client capacity: 512 max / 100 recommended", "options": ""},
                # Auto: genuine Not stated with no false hint.
                {"id": "HW-08", "value": "Not stated"},
            ],
        }
        res = validate_specs("H-900", saved_reply, library, doc=doc)
        pending_ids = [r.attr_id for r in res.pending]
        self.assertEqual(len(res.pending), EXPECTED_HARDWARE_PENDING, msg=pending_ids)
        self.assertEqual(pending_ids, ["HW-06", "HW-07"])

    def test_saved_software_datasheet_reply_review_count(self) -> None:
        library = [
            _attr(1, "SW-01", "Supported operating systems", "", "CONTAINS", "operating system; windows; linux"),
            _attr(2, "SW-02", "Malware clean up", "", "YESNO", "clean infected; malware"),
            _attr(3, "SW-03", "Windows ransomware rollback", "", "YESNO", "rollback; ransomware"),
            _attr(4, "SW-04", "Scheduled compliance report", "", "YESNO", "scheduled report; report*; compliance"),
            _attr(5, "SW-05", "Threat detection", "", "YESNO", "threat detection; detect*; threat"),
            _attr(6, "SW-06", "Agent RAM overhead", "MB", "MAX", "memory; mb"),
        ]
        doc = DocText([
            "Endpoint Guard v4\n\n"
            "Operating system: Windows 11, Linux Ubuntu\n\n"
            "Cleans infected files automatically upon alert.\n\n"
            "Instant Rollback recovers encrypted files.\n\n"
            "Includes a PDF report viewer and detects network faults.\n\n"
            "Detects unexpected application crashes in test mode.\n\n"
            "Memory footprint: 120 MB or 0,500 GB peak"
        ])
        saved_reply = {
            "model": "Endpoint Guard v4",
            "brand": "SynthSW",
            "configuration": "",
            "rows": [
                # Auto: exact CONTAINS quote present.
                {"id": "SW-01", "value": "Windows 11, Linux Ubuntu", "page": 1, "quote": "Operating system: Windows 11, Linux Ubuntu", "options": ""},
                # Auto: AA-03 inflected multi-word keyword ("clean infected" matches "Cleans infected").
                {"id": "SW-02", "value": "Yes", "page": 1, "quote": "Cleans infected files automatically", "options": ""},
                # Pending #1: unique exact feature "Rollback" in doc raises Not-stated hint (CC-02/Z-04).
                {"id": "SW-03", "value": "Not stated"},
                # Auto: broad single word "report" in doc must NOT raise hint (CC-02).
                {"id": "SW-04", "value": "Not stated"},
                # Auto: broad single word "detects" in doc must NOT raise hint (CC-02).
                {"id": "SW-05", "value": "Not stated"},
                # Pending #2: leading-zero decimal comma "0,500" refused with 0.5 suggested (BB-03).
                {"id": "SW-06", "value": "0,500", "page": 1, "quote": "Memory footprint: 120 MB or 0,500 GB peak", "options": ""},
            ],
        }
        res = validate_specs("Endpoint Guard v4", saved_reply, library, doc=doc)
        pending_ids = [r.attr_id for r in res.pending]
        self.assertEqual(len(res.pending), EXPECTED_SOFTWARE_PENDING, msg=pending_ids)
        self.assertEqual(pending_ids, ["SW-03", "SW-06"])


if __name__ == "__main__":
    unittest.main()
