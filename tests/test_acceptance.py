"""Acceptance table for Compliance Agent v2. Copy to tests/ (see docs/prompts-and-handoffs/REVIEW_2026-12-16i.md).

Each table row is one real-life wording and the result a careful person would expect. Add a row for every
new bug. Do not delete or weaken a row to make the suite pass.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
import unittest

from compliance_agent.domain import Attribute
from compliance_agent.scoring.rules import evaluate_raw_rule, parse_covers_span
from compliance_agent.validate.client import validate_client
from compliance_agent.validate.numbers import cell_value
from compliance_agent.validate.quotes import DocText
from compliance_agent.validate.specs import validate_specs


def attribute(unit: str, check: str, *, name="Value", keywords="label", exclude="") -> Attribute:
    data = {f.name: "" for f in dataclasses.fields(Attribute)}
    data.update(id=1, category_id=1, attr_id="XX-A01", name=name, unit=unit, check_type=check, sort_order=1,
                default_priority="Important", added_in=1, retired_in=None, keywords=keywords, exclude=exclude)
    return Attribute(**data)


def client_rows(unit, check, rows):
    """rows: (value, priority, wording)."""
    payload = [{"id": "XX-A01", "value": v, "value2": "", "priority": p, "client_wording": w,
                "confidence": "High", "note": ""} for v, p, w in rows]
    doc = DocText([" \n".join(w for _, _, w in rows)])
    return validate_client({"reference_model": "", "no_requirements": False, "rows": payload},
                           [attribute(unit, check)], doc, [])


def datasheet_row(value, quote, unit, check, **attr_kw):
    quote = quote if attr_kw.get("keywords") else "label " + quote
    reply = {"product_model": "M", "brand": "B", "rows": [{"id": "XX-A01", "value": value, "source": "page 1",
             "page": "1", "quote": quote, "confidence": "High", "options": ""}]}
    return validate_specs("M", reply, [attribute(unit, check, **attr_kw)], doc=DocText(["M B " + quote])).rows[0]


# (typed text, check, unit, expected number, or None = must be refused)
NUMBERS = [
    ("5000", "MIN", "lm", 5000), ("5,000 lumens", "MIN", "lm", 5000), (">= 5,000 lm", "MIN", "lm", 5000),
    ("at least 5000", "MIN", "lm", 5000), ("minimum 5000", "MIN", "lm", 5000),
    ("not less than 5000", "MIN", "lm", 5000), ("5000 lm or above", "MIN", "lm", 5000),
    ("5000 or more", "MIN", "lm", 5000), ("5000+", "MIN", "lm", 5000), ("5 000", "MIN", "lm", 5000),
    ("not more than 2.5", "MAX", "kg", 2.5), ("maximum 2.5 kg", "MAX", "kg", 2.5),
    ("less than 2.5kg", "MAX", "kg", 2.5), (".5 kg", "MAX", "kg", 0.5), ("2.5 kg (5.5 lbs)", "MAX", "kg", 2.5),
    ("3-year", "MIN", "years", 3), ("three years", "MIN", "years", 3), ("36 months", "MIN", "years", 3),
    ("65″", "MIN", "inch", 65), ("65-inch", "MIN", "inch", 65),
    ("1.8 Gbps", "MIN", "Mbps", 1800), ("1800 Mbps", "MIN", "Mbps", 1800), ("512 GB", "MIN", "TB", 0.512),
    # must be refused
    ("1.2.3", "MAX", "kg", None), ("3000/5000", "MIN", "lm", None), ("5000 to 6000", "MIN", "lm", None),
    ("0,500", "MIN", "kg", None), ("30 kg", "MAX", "W", None), ("500 Mb", "MIN", "MB", None),
    ("8 Gb", "MIN", "GB", None), ("maximum 2.5 kg", "MIN", "kg", None), ("at least 5 kg", "MAX", "kg", None),
    ("9" * 400, "MIN", "lm", None),
    # additional Part 2 cases (wordings + refusals)
    ("at most 50 W", "MAX", "W", 50), ("100+ Mbps", "MIN", "Mbps", 100),
    ("2.4G-2.483GHz", "MIN", "GHz", None), ("not less than 100 lm", "MAX", "lm", None),
    ("500 MB/s", "MIN", "Mbps", None), ("30 min", "MIN", "years", None),
]

# (typed text, unit, expected (low, high), or None = must be refused)
RANGES = [
    ("100 to 240", "V", (100, 240)), ("AC 100-240V", "V", (100, 240)), ("100–240 V~", "V", (100, 240)),
    ("36 - 57 V=", "V", (36, 57)), ("50/60 Hz", "Hz", (50, 60)), ("100 / 240", "V", (100, 240)),
    ("DC 12V", "V", (12, 12)), ("from 100 to 240", "V", (100, 240)), ("10 - 90 % non-condensing", "%", (10, 90)),
    ("-20 ~ 60", "°C", (-20, 60)), ("0°C~40°C", "°C", (0, 40)),
    ("-10 °C to +45 °C", "°C", (-10, 45)), ("‑10 to 50", "°C", (-10, 50)),
    ("100 to 240 W", "V", None), ("1/2/3", "V", None),
    ("2.4G to 2.483GHz", "GHz", (2.4, 2.483)), ("100 to 200 to 300", "V", None),
    ("5 ft to 10 ft", "cm", (152.4, 304.8)), ("5 V to 10 V", "cm", None),
]

# product text that must give MEETS for a requirement of "Android"
TEXT_MEETS = [
    "Android", "Android 13", "Supports Android", "Android and Windows", "Windows, Android", "Android: Yes",
    "Android (included)", "Android 13 (EDLA certified)", "Built-in Android", "Android supported",
    "Android/Windows", "OS: Android 13, RAM: 8 GB", "Android; optional Windows",
    "Integrated Android", "Android 14 Enterprise", "macOS / Android / Windows",
]
# product text that must NOT give MEETS (REVIEW is right)
TEXT_NOT_MEETS = [
    "Android ×", "Android No", "Android (No)", "Android | No", "Android: none", "Android N/A", "Android TBC",
    "Android pending", "Android planned", "Android coming soon", "Android on request", "Android not tested",
    "Android only with dongle", "Android requires licence", "Android via add-on", "Android (paid option)",
    "Android available as an option", "Android available separately", "Android removed", "Android deprecated",
    "Android is no longer supported", "Android to be confirmed", "Android emulator", "except Android",
    "Unlike Android", "instead of Android", "without iOS/Android", "Not supported: Android",
    "Not supported: iOS, Android", "Not included: cable, Android", "no support for iOS or Android",
    "Compatible with Windows; Android to follow",
    "Android beta", "Android partial", "Excluded: Linux, Android", "Android by subscription",
]
# (product, requirement, expected)
TEXT_PAIRS = [
    ("FCC, CE; RoHS", "CE, FCC, RoHS", "MEETS"), ("FCC, CE; RoHS", "CE, FCC, RoHS or equivalent", "MEETS"),
    ("CE, RoHS", "CE, FCC, RoHS or equivalent", "REVIEW"), ("FCC pending", "FCC", "REVIEW"),
    ("RJ45 × 1", "RJ45", "MEETS"), ("2 × HDMI", "HDMI", "MEETS"), ("Windows 11 Pro", "Windows 11", "MEETS"),
    ("HDMI 2.1", "HDMI", "MEETS"), ("Wi-Fi 6 beta", "Wi-Fi 6", "REVIEW"),
    ("Windows 11, Ubuntu", "Windows 11 or similar", "MEETS"),
    ("HDMI, DisplayPort", "HDMI, DisplayPort or better", "MEETS"),
    ("UL, CE, FCC", "CE, UL, FCC or approved equal", "MEETS"),
    ("WPA3 Enterprise", "WPA3 Enterprise or equivalent", "MEETS"),
    ("Linux only", "Windows 11 or similar", "REVIEW"),
    ("HDMI only", "HDMI, DisplayPort or better", "REVIEW"),
]

# (AI value, datasheet wording, unit, check, may it be accepted without review?)
DATASHEET = [
    ("1000", "10/100/1000 Mbps", "Mbps", "MIN", True), ("10", "10/100/1000 Mbps", "Mbps", "MIN", False),
    ("100", "10/100/1000 Mbps", "Mbps", "MIN", False), ("2500", "100/1000/2500 Mbps", "Mbps", "MIN", True),
    ("1000", "100/1000/2500 Mbps", "Mbps", "MIN", False), ("10000", "1000/2500/5000/10000 Mbps", "Mbps", "MIN", True),
    ("10", "1/10 Gbps", "Gbps", "MIN", True), ("1", "1/10 Gbps", "Gbps", "MIN", False),
    ("-10 to 50", "-10~50°C", "°C", "COVERS", True), ("10 to 50", "-10~50°C", "°C", "COVERS", False),
    ("-10 to 50", "‑10~50°C", "°C", "COVERS", True),
    ("-10 to 50", "­10~50°C", "°C", "COVERS", True),
    ("100 to 240", "AC 100-240V~, 50/60Hz", "V", "COVERS", True),
    ("50 to 60", "AC 100-240V~, 50/60Hz", "Hz", "COVERS", True),
    ("60", "60 W (max), 45 W typical", "W", "MAX", True), ("45", "60 W (max), 45 W typical", "W", "MAX", False),
    ("512", "Clients: 512 max / 100 recommended", "clients", "MIN", True),
    ("100", "Clients: 512 max / 100 recommended", "clients", "MIN", False),
    ("120", "Maximum: 120 W; Typical: 85 W", "W", "MAX", True),
    ("85", "Maximum: 120 W; Typical: 85 W", "W", "MAX", False),
    ("25", "Average 25 dB typical", "dB", "MAX", False),
    ("4", "HDMI x 3", "count", "MIN", False), ("3", "HDMI x 3", "count", "MIN", True),
    ("-5 to 40", "-5~40°C", "°C", "COVERS", True), ("5 to 40", "-5~40°C", "°C", "COVERS", False),
]

# (quote, keywords, exclude, value, check, unit, may it be accepted without review?)
SHARED_LINES = [
    ("IPv4/IPv6 Yes", "ipv4", "ipv6", "Yes", "YESNO", "", True),
    ("Certifications: CE/UL/SIRIM", "ce", "ul; sirim", "Yes", "YESNO", "", True),
    ("Runtime: full load 6 minutes; half load 15 minutes", "full load", "half load", "6", "MIN", "minutes", True),
    ("Runtime: full load 6 minutes; half load 15 minutes", "full load", "half load", "15", "MIN", "minutes", False),
    ("Outlets: 8 x IEC C13, 1 x IEC C19", "c13", "c19", "8", "MIN", "count", True),
    ("Outlets: 8 x IEC C13, 1 x IEC C19", "c13", "c19", "1", "MIN", "count", False),
    ("IPv6 Yes", "ipv4", "ipv6", "Yes", "YESNO", "", False),
    ("Inputs: HDMI 2.1 and DisplayPort 1.4", "hdmi", "displayport", "Yes", "YESNO", "", True),
    ("Power: Active 120 W\nStandby 0.5 W", "active", "standby", "120", "MAX", "W", True),
    ("Power: Active 120 W\nStandby 0.5 W", "active", "standby", "0.5", "MAX", "W", False),
    ("Warranty: parts 3 years, battery 1 year", "parts", "battery", "3", "MIN", "years", True),
    ("Warranty: parts 3 years, battery 1 year", "parts", "battery", "1", "MIN", "years", False),
    ("UL/CE Approval: CE Yes, UL Pending", "ce", "ul", "Yes", "YESNO", "", True),
    ("Ports: USB-C x 2, USB-A x 2", "usb c", "usb a", "2", "MIN", "count", True),
    ("Ports: USB-A 2 only", "usb c", "usb a", "Yes", "YESNO", "", False),
]

UNITS = {
    "length": {"mm": .001, "cm": .01, "m": 1, "inch": .0254, "ft": .3048},
    "mass": {"g": .001, "kg": 1, "lbs": .45359237}, "size": {"MB": 1e6, "GB": 1e9, "TB": 1e12},
    "power": {"W": 1, "kW": 1e3}, "rate": {"Mbps": 1e6, "Gbps": 1e9}, "frequency": {"Hz": 1, "MHz": 1e6, "GHz": 1e9},
    "voltage": {"V": 1, "kV": 1e3}, "time": {"ms": .001, "minutes": 60, "hours": 3600},
}


class AcceptanceTable(unittest.TestCase):
    def check_number(self, got, want, label):
        self.assertIsInstance(got, (int, float), label)
        self.assertTrue(math.isclose(got, want, rel_tol=1e-4), f"{label}: got {got}, want {want}")

    def test_numbers_typed_and_client(self):
        for text, check, unit, want in NUMBERS:
            for path in ("typed", "client"):
                with self.subTest(path=path, text=text[:20], check=check, unit=unit):
                    if path == "typed":
                        got, problem = cell_value(text, check, unit, "Value")
                    else:
                        row = client_rows(unit, check, [(text, "Important", "label " + text)]).rows[0]
                        got, problem = row.value, "; ".join(row.flags)
                    if want is None:
                        self.assertTrue(problem, f"accepted as {str(got)[:30]}")
                    else:
                        self.assertFalse(problem, problem)
                        self.check_number(got, want, text)

    def test_ranges(self):
        for text, unit, want in RANGES:
            with self.subTest(text=text, unit=unit):
                got, problem = cell_value(text, "COVERS", unit, "Value")
                if want is None:
                    self.assertTrue(problem, f"accepted as {got}")
                else:
                    self.assertFalse(problem, problem)
                    self.assertEqual(parse_covers_span(got), want)

    def test_every_unit_pair_is_converted_or_refused(self):
        flat = [(d, u, f) for d, m in UNITS.items() for u, f in m.items()]
        for (d1, u1, f1), (d2, u2, f2) in itertools.product(flat, flat):
            with self.subTest(given=u1, expected=u2):
                got, problem = cell_value(f"30 {u1}", "MIN", u2, "Value")
                if d1 != d2:
                    self.assertTrue(problem, f"accepted as {got}")
                elif not problem:
                    self.check_number(got, 30 * f1 / f2, f"30 {u1} as {u2}")

    def test_text_rule(self):
        cases = [(t, "Android", "MEETS") for t in TEXT_MEETS] + [(t, "Android", "REVIEW") for t in TEXT_NOT_MEETS]
        for product, requirement, want in cases + TEXT_PAIRS:
            with self.subTest(product=product, requirement=requirement):
                self.assertEqual(evaluate_raw_rule("CONTAINS", product, requirement, "", "client"), want)

    def test_datasheet_values(self):
        for value, quote, unit, check, may_auto in DATASHEET:
            with self.subTest(value=value, quote=quote):
                row = datasheet_row(value, quote, unit, check)
                self.assertEqual(row.review == "auto", may_auto, (row.review, row.reasons))

    def test_shared_lines(self):
        for quote, kw, exc, value, check, unit, may_auto in SHARED_LINES:
            with self.subTest(value=value, quote=quote):
                row = datasheet_row(value, quote, unit, check, keywords=kw, exclude=exc)
                self.assertEqual(row.review == "auto", may_auto, (row.review, row.reasons))

    def test_second_requirement_for_one_attribute_is_not_lost(self):
        low = ("200", "Important", "The label access point supports 200 clients")
        high = ("512", "Mandatory", "The label access point shall support at least 512 clients")
        for rows in ([low, high], [high, low]):
            with self.subTest(first=rows[0][0]):
                res = client_rows("count", "MIN", rows)
                self.assertEqual(len(res.rows), 1)
                row = res.rows[0]
                self.assertEqual((float(row.value), row.priority), (512.0, "Mandatory"))
                self.assertTrue(row.flags)
                self.assertIn("200 clients", row.client_wording)
                self.assertIn("512 clients", row.client_wording)

        # Same numeric value: keep stricter priority and both wordings, no conflict flag.
        same_a = ("200", "Important", "The label supports 200 clients")
        same_b = ("200", "Mandatory", "The label shall support 200 concurrent users")
        res_same = client_rows("count", "MIN", [same_a, same_b])
        self.assertEqual(len(res_same.rows), 1)
        self.assertEqual((float(res_same.rows[0].value), res_same.rows[0].priority), (200.0, "Mandatory"))
        self.assertEqual(res_same.rows[0].flags, [])
        self.assertIn("200 clients", res_same.rows[0].client_wording)
        self.assertIn("200 concurrent users", res_same.rows[0].client_wording)

        # MAX: keep lowest value and strictest priority in either order, with CHECK flag.
        max_lo = ("1.8", "Important", "The label weight shall not exceed 1.8 kg")
        max_hi = ("2.5", "Optional", "The label target weight up to 2.5 kg")
        for rows in ([max_hi, max_lo], [max_lo, max_hi]):
            res_max = client_rows("kg", "MAX", rows)
            self.assertEqual(len(res_max.rows), 1)
            self.assertEqual((float(res_max.rows[0].value), res_max.rows[0].priority), (1.8, "Important"))
            self.assertTrue(res_max.rows[0].flags)
            self.assertIn("1.8 kg", res_max.rows[0].client_wording)
            self.assertIn("2.5 kg", res_max.rows[0].client_wording)

        # COVERS: keep widest range across both rows, strictest priority, with CHECK flag.
        cov_narrow = ("0 to 40", "Important", "The label operates from 0 to 40 C")
        cov_wide = ("-10 to 50", "Mandatory", "The label must cover -10 to 50 C")
        for rows in ([cov_narrow, cov_wide], [cov_wide, cov_narrow]):
            res_cov = client_rows("°C", "COVERS", rows)
            self.assertEqual(len(res_cov.rows), 1)
            self.assertEqual((float(res_cov.rows[0].value), float(res_cov.rows[0].value2)), (-10.0, 50.0))
            self.assertEqual(res_cov.rows[0].priority, "Mandatory")
            self.assertTrue(res_cov.rows[0].flags)

        # CONTAINS: keep first value, strictest priority, both wordings, with CHECK flag.
        res_txt = client_rows(
            "",
            "CONTAINS",
            [
                ("Windows 11", "Optional", "The label runs Windows 11"),
                ("Android 13", "Mandatory", "The label shall run Android 13"),
            ],
        )
        self.assertEqual((res_txt.rows[0].value, res_txt.rows[0].priority), ("Windows 11", "Mandatory"))
        self.assertTrue(res_txt.rows[0].flags)
        self.assertIn("Windows 11", res_txt.rows[0].client_wording)
        self.assertIn("Android 13", res_txt.rows[0].client_wording)

        # YESNO same value: keep stricter priority and both wordings, no flag.
        res_yn = client_rows(
            "",
            "YESNO",
            [
                ("Yes", "Optional", "The label has Wi-Fi option"),
                ("Yes", "Mandatory", "The label must include Wi-Fi"),
            ],
        )
        self.assertEqual((res_yn.rows[0].value, res_yn.rows[0].priority), ("Yes", "Mandatory"))
        self.assertEqual(res_yn.rows[0].flags, [])


if __name__ == "__main__":
    unittest.main()
