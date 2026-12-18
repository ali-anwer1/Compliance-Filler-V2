"""Tests for validate.numbers and specs prompt construction."""

from __future__ import annotations

import unittest

from compliance_agent.domain import Attribute
from compliance_agent.llm.prompts import build_specs_prompt
from compliance_agent.llm.schemas import specs_schema
from compliance_agent.validate.numbers import (
    cell_value,
    lowest_listed_option,
    normalise_number,
    number_in,
    parse_span,
    plain_number_text,
    span_text,
    value_supported,
)
from compliance_agent.validate.quotes import DocText
from compliance_agent.validate.specs import validate_specs


class TestNumbersAndPrompts(unittest.TestCase):
    def test_number_normalisation_and_spans(self) -> None:
        self.assertEqual(plain_number_text("5,000:1"), "5000")
        self.assertEqual(plain_number_text("≥ 50,000"), "50000")
        self.assertEqual(normalise_number("3840 × 2160", "lines (vertical)", "Resolution"), (2160, "3840 × 2160 → 2160 (vertical lines)"))
        self.assertEqual(normalise_number("3840 × 2160", "MP", "Camera"), (8.3, "3840 × 2160 = 8.3 MP"))
        self.assertEqual(normalise_number("4K", "lines (vertical)", "Resolution"), (2160, "4K → 2160 (vertical lines)"))
        self.assertEqual(normalise_number("450 cd/m²", "nits", "Brightness"), (450, ""))
        self.assertEqual(normalise_number("16.7 million", "", "Colors")[0], None)

        self.assertEqual(parse_span("100–240 VAC"), (100.0, 240.0))
        self.assertEqual(parse_span("-20 ~ 60"), (-20.0, 60.0))
        self.assertEqual(span_text(100.0, 240.0), "100 to 240")
        self.assertEqual(span_text(50.0, 50.0), "50")

        self.assertTrue(number_in(-20, "Operating temperature: -20 °C to 60 °C"))
        self.assertFalse(number_in(-20, "Operating temperature: 20 °C to 60 °C"))
        self.assertTrue(number_in(8, "Octa-core processor"))
        self.assertTrue(value_supported(40, "Speakers: 2 x 20 W"))
        self.assertTrue(value_supported(6.5, "Supports Wi-Fi 6E", "Wi-Fi 6=6; Wi-Fi 6E=6.5"))
        self.assertEqual(lowest_listed_option("Memory: 8 GB / 16 GB"), 8.0)

        self.assertEqual(cell_value("≥ 450 cd/m²", "MIN", "nits", "Brightness"), (450, ""))
        self.assertEqual(cell_value("100-240", "COVERS"), ("100 to 240", ""))
        self.assertEqual(cell_value("y", "YESNO"), ("Yes", ""))
        self.assertIsNotNone(cell_value("maybe", "YESNO")[1])

    def test_specs_prompt_and_schema_full_and_compact(self) -> None:
        attrs = [
            Attribute(1, 1, "SB-A01", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal size.", "", "", "", 10, 1, None, "", "", "", ""),
        ]
        full_prompt = build_specs_prompt("Smartboard", attrs, "Alpha 75", text_mode=True, compact=False)
        compact_prompt = build_specs_prompt("Smartboard", attrs, "Alpha 75", text_mode=True, compact=True)

        self.assertIn("Model name: Alpha 75", full_prompt)
        self.assertIn("QUOTE AND OPTION RULES", full_prompt)
        self.assertIn("SB-A01 | Screen size | inch | MIN | Diagonal size.", full_prompt)
        self.assertNotIn("SHORT ROWS", full_prompt)

        self.assertIn("SHORT ROWS", compact_prompt)
        self.assertIn("All values are strings except page.", compact_prompt)

        full_schema = specs_schema(["SB-A01"], compact=False)
        compact_schema = specs_schema(["SB-A01"], compact=True)
        self.assertEqual(full_schema["properties"]["rows"]["items"]["required"], ["id", "value", "source", "quote", "options"])
        self.assertEqual(compact_schema["properties"]["rows"]["items"]["required"], ["id", "value"])

    def test_t01_operating_modes_prompt_and_validation(self) -> None:
        attrs = [
            Attribute(1, 1, "PR-A01", "A Light", "Light source life", "hours", "MIN", "Important", "Hours in normal mode.", "life; light source", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "PR-A02", "A Display", "Screen size", "inch", "MIN", "Important", "Diagonal size.", "size; screen", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "PR-A03", "A Power", "Standby mode", "", "MANUAL", "Optional", "Standby behaviour.", "standby", "", "", 30, 1, None, "", "", "", ""),
        ]
        prompt = build_specs_prompt("Projector", attrs, "Model-X", text_mode=True, compact=False)
        self.assertIn("9d", prompt.replace("d) Operating modes", "9d"))
        self.assertIn("Operating modes on the same product", prompt)
        self.assertIn("Normal (or Standard) mode", prompt)

        doc = DocText(
            [
                "\n".join(
                    [
                        "Model-X Datasheet",
                        "Light source life: 20,000 h (Normal) / 30,000 h (Eco)",
                        "Light source life: 20,000 h",
                        "Screen size: 65 / 75 / 86 inch",
                        "Standby: eco sleep mode",
                    ]
                )
            ]
        )

        # Multi-mode with options filled and 'best of options' -> pending, not auto_config.
        res_multi_opts = validate_specs(
            "Model-X",
            {
                "model": "Model-X",
                "brand": "TestBrand",
                "configuration": "",
                "rows": [
                    {
                        "id": "PR-A01",
                        "value": "30000",
                        "source": "p.1; best of options",
                        "quote": "Light source life: 20,000 h (Normal) / 30,000 h (Eco)",
                        "options": "Normal: 20,000 h",
                    },
                    {
                        "id": "PR-A02",
                        "value": "86",
                        "source": "p.1; best of options",
                        "quote": "Screen size: 65 / 75 / 86 inch",
                        "options": "65/75 inch",
                    },
                    {
                        "id": "PR-A03",
                        "value": "Eco sleep mode",
                        "source": "p.1",
                        "quote": "Standby: eco sleep mode",
                        "options": "",
                    },
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res_multi_opts.rows}
        self.assertEqual(by_id["PR-A01"].review, "pending")
        self.assertTrue(any("operating mode" in msg for msg in by_id["PR-A01"].reasons))
        # Real hardware options stay auto_config, and single-mode quote stays auto.
        self.assertEqual(by_id["PR-A02"].review, "auto_config")
        self.assertEqual(by_id["PR-A03"].review, "auto")

        # Multi-mode quote even with empty options -> pending.
        res_multi_empty_opts = validate_specs(
            "Model-X",
            {
                "model": "Model-X",
                "brand": "TestBrand",
                "configuration": "",
                "rows": [
                    {
                        "id": "PR-A01",
                        "value": "20000",
                        "source": "p.1",
                        "quote": "Light source life: 20,000 h (Normal) / 30,000 h (Eco)",
                        "options": "",
                    },
                    {"id": "PR-A02", "value": "Not stated", "source": "", "quote": "", "options": ""},
                    {"id": "PR-A03", "value": "Not stated", "source": "", "quote": "", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        self.assertEqual(res_multi_empty_opts.rows[0].review, "pending")

        # Single mode in quote, but Eco mode listed in options -> pending.
        res_opt_only = validate_specs(
            "Model-X",
            {
                "model": "Model-X",
                "brand": "TestBrand",
                "configuration": "",
                "rows": [
                    {
                        "id": "PR-A01",
                        "value": "20000",
                        "source": "p.1",
                        "quote": "Light source life: 20,000 h",
                        "options": "Eco: 30,000 h",
                    },
                    {"id": "PR-A02", "value": "Not stated", "source": "", "quote": "", "options": ""},
                    {"id": "PR-A03", "value": "Not stated", "source": "", "quote": "", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        self.assertEqual(res_opt_only.rows[0].review, "pending")

    def test_u04_expanded_operating_modes_and_eco_friendly_ignored(self) -> None:
        from compliance_agent.validate.specs import operating_mode_reason

        for quote in (
            "Noise: 35 dB (High) / 28 dB (Low)",
            "High/Low: 35 dB / 28 dB",
            "Lamp life: 20,000 h (Standard) / 30,000 h (Economy)",
            "Standard/Economy: 20,000 / 30,000 h",
            "Full/Eco: 20,000 / 30,000 h",
            "Brightness: 5,000 lm (Full) / 3,500 lm (Eco)",
            "Boost/Silence: 38 dB / 26 dB",
            "Noise: 38 dB (Boost) / 26 dB (Silence)",
        ):
            self.assertTrue(operating_mode_reason("30000", quote, "p.1", ""), msg=quote)

        self.assertTrue(operating_mode_reason("20000", "Light source life: 20,000 h", "p.1", "High: 15,000 h"))

        for quote in (
            "eco-friendly normal packaging",
            "Full HD 1920 x 1080, normal aspect ratio",
            "Max boost clock: 4.5 GHz",
            "High brightness 5000 lm, low maintenance laser",
            "Standby: eco sleep mode",
        ):
            self.assertEqual(operating_mode_reason("1", quote, "p.1", ""), "", msg=quote)

    def test_w01_quote_units_exact_conversions_and_eu_thousands(self) -> None:
        from compliance_agent.validate.numbers import canonical_unit

        # _same_unit / canonical_unit must never match prefixes like Gbps/GB or dBm/dB.
        self.assertNotEqual(canonical_unit("Gbps"), canonical_unit("GB"))
        self.assertNotEqual(canonical_unit("dBm"), canonical_unit("dB"))
        self.assertEqual(normalise_number("1 Gbps", "GB", "Memory"), (None, ""))
        self.assertEqual(normalise_number("38 dBm", "dB", "Noise"), (None, ""))

        attrs = [
            Attribute(1, 1, "A01", "A Warranty", "Warranty", "years", "MIN", "Important", "", "", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "A02", "B Physical", "Weight", "kg", "MAX", "Important", "", "", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "A03", "B Physical", "Net weight", "kg", "MAX", "Optional", "", "", "", "", 30, 1, None, "", "", "", ""),
            Attribute(4, 1, "A04", "C Display", "Screen diagonal size", "inches", "MIN", "Important", "", "", "", "", 40, 1, None, "", "", "", ""),
            Attribute(5, 1, "A05", "D Light", "Light source life", "hours", "MIN", "Important", "", "", "", "", 50, 1, None, "", "", "", ""),
            Attribute(6, 1, "A06", "E Storage", "Storage", "GB", "MIN", "Optional", "", "", "", "", 60, 1, None, "", "", "", ""),
            Attribute(7, 1, "A07", "F Audio", "Signal gain", "dB", "MIN", "Optional", "", "", "", "", 70, 1, None, "", "", "", ""),
            Attribute(8, 1, "A08", "G Display", "Bezel width", "inch", "MAX", "Optional", "", "", "", "", 80, 1, None, "", "", "", ""),
        ]
        doc = DocText(
            [
                "\n".join(
                    [
                        "Warranty 24 months",
                        "Weight 6800 g",
                        "Net weight 14.5 lbs",
                        "Screen diagonal size 254 cm",
                        "Light source life 20.000 h",
                        "Speed 1 Gbps",
                        "Signal 38 dBm",
                        "Bezel 200 Hz",
                    ]
                )
            ]
        )
        res = validate_specs(
            "TestModel",
            {
                "model": "TestModel",
                "brand": "TestBrand",
                "configuration": "",
                "rows": [
                    {"id": "A01", "value": "24", "source": "p.1", "quote": "Warranty 24 months", "options": ""},
                    {"id": "A02", "value": "6800", "source": "p.1", "quote": "Weight 6800 g", "options": ""},
                    {"id": "A03", "value": "14.5", "source": "p.1", "quote": "Net weight 14.5 lbs", "options": ""},
                    {"id": "A04", "value": "254", "source": "p.1", "quote": "Screen diagonal size 254 cm", "options": ""},
                    {"id": "A05", "value": "20", "source": "p.1", "quote": "Light source life 20.000 h", "options": ""},
                    {"id": "A06", "value": "1", "source": "p.1", "quote": "Speed 1 Gbps", "options": ""},
                    {"id": "A07", "value": "38", "source": "p.1", "quote": "Signal 38 dBm", "options": ""},
                    {"id": "A08", "value": "200", "source": "p.1", "quote": "Bezel 200 Hz", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res.rows}

        # Exact known unit pairs convert automatically and record the conversion in source.
        self.assertEqual((by_id["A01"].value, by_id["A01"].review), (2, "auto"))
        self.assertIn("months to years", by_id["A01"].source)
        self.assertEqual((by_id["A02"].value, by_id["A02"].review), (6.8, "auto"))
        self.assertIn("g to kg", by_id["A02"].source)
        self.assertEqual((by_id["A03"].value, by_id["A03"].review), (6.577089, "auto"))
        self.assertIn("lbs to kg", by_id["A03"].source)
        self.assertEqual((by_id["A04"].value, by_id["A04"].review), (100, "auto"))
        self.assertIn("cm to inches", by_id["A04"].source)

        # Ambiguous European thousands and unknown unit mismatches go to Pending.
        self.assertEqual(by_id["A05"].review, "pending")
        self.assertTrue(any("20.000" in msg and "thousands" in msg for msg in by_id["A05"].reasons))
        self.assertEqual(by_id["A06"].review, "pending")
        self.assertTrue(any("Gbps" in msg and "GB" in msg for msg in by_id["A06"].reasons))
        self.assertEqual(by_id["A07"].review, "pending")
        self.assertTrue(any("dBm" in msg and "dB" in msg for msg in by_id["A07"].reasons))
        self.assertEqual(by_id["A08"].review, "pending")
        self.assertTrue(any("Hz" in msg and "inch" in msg for msg in by_id["A08"].reasons))

    def test_w02_resolution_horizontal_vertical_and_ambiguous(self) -> None:
        from compliance_agent.domain import TypedRequirementInput
        from compliance_agent.validate.client import check_typed_rows, validate_client

        horiz = Attribute(1, 1, "R01", "A Display", "Native horizontal resolution", "px", "MIN", "Important", "", "resolution; native", "", "", 10, 1, None, "", "", "", "")
        vert = Attribute(2, 1, "R02", "A Display", "Vertical resolution", "lines", "MIN", "Important", "", "resolution; vertical", "", "", 20, 1, None, "", "", "", "")
        ambig = Attribute(3, 1, "R03", "A Display", "Native resolution", "px", "MIN", "Important", "", "resolution", "", "", 30, 1, None, "", "", "", "")
        attrs = [horiz, vert, ambig]
        attr_map = {a.attr_id: a for a in attrs}

        # 1. Datasheet import (validate_specs)
        doc = DocText(
            [
                "Native resolution: 1920 x 1200, Full HD compatible",
                "Vertical resolution: 1920 x 1200",
            ]
        )
        res_specs = validate_specs(
            "ProjX",
            {
                "model": "ProjX",
                "brand": "Acme",
                "configuration": "",
                "rows": [
                    {"id": "R01", "value": "1920 x 1200", "source": "p.1", "quote": "Native resolution: 1920 x 1200", "options": ""},
                    {"id": "R02", "value": "Full HD", "source": "p.1", "quote": "Native resolution: 1920 x 1200, Full HD compatible", "options": ""},
                    {"id": "R03", "value": "1920 x 1200", "source": "p.1", "quote": "Native resolution: 1920 x 1200", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res_specs.rows}
        self.assertEqual(by_id["R01"].value, 1920)
        self.assertEqual(by_id["R02"].value, 1080)
        self.assertEqual(by_id["R03"].review, "pending")
        self.assertTrue(any("ambiguous resolution" in m for m in by_id["R03"].reasons))

        # Bare number extracted from W x H quote on ambiguous attribute also goes to Pending.
        res_bare = validate_specs(
            "ProjX",
            {
                "model": "ProjX",
                "brand": "Acme",
                "configuration": "",
                "rows": [
                    {"id": "R01", "value": "1920", "source": "p.1", "quote": "Native resolution: 1920 x 1200", "options": ""},
                    {"id": "R02", "value": "1200", "source": "p.1", "quote": "Vertical resolution: 1920 x 1200", "options": ""},
                    {"id": "R03", "value": "1200", "source": "p.1", "quote": "Native resolution: 1920 x 1200", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        bare_by_id = {r.attr_id: r for r in res_bare.rows}
        self.assertEqual(bare_by_id["R01"].review, "auto")
        self.assertEqual(bare_by_id["R02"].review, "auto")
        self.assertEqual(bare_by_id["R03"].review, "pending")
        self.assertTrue(any("ambiguous resolution" in m for m in bare_by_id["R03"].reasons))

        # 2. Client mapping (validate_client)
        res_client = validate_client(
            {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {"id": "R01", "value": "Full HD", "value2": "", "priority": "Important", "client_wording": "Native resolution: 1920 x 1200, Full HD compatible", "confidence": "High", "note": ""},
                    {"id": "R02", "value": "1920 x 1200", "value2": "", "priority": "Important", "client_wording": "Vertical resolution: 1920 x 1200", "confidence": "High", "note": ""},
                    {"id": "R03", "value": "Full HD", "value2": "", "priority": "Important", "client_wording": "Native resolution: 1920 x 1200, Full HD compatible", "confidence": "High", "note": ""},
                ],
            },
            attrs,
            doc,
            [],
        )
        c_by_id = {r.attr_id: r for r in res_client.rows}
        self.assertEqual(c_by_id["R01"].value, 1920)
        self.assertEqual(c_by_id["R02"].value, 1200)
        self.assertTrue(any("ambiguous resolution" in f for f in c_by_id["R03"].flags))

        # 3. Typed requirements (check_typed_rows)
        t_rows, t_probs = check_typed_rows(
            attr_map,
            [
                TypedRequirementInput(attr_id="R01", value="1920 x 1200", priority="Mandatory"),
                TypedRequirementInput(attr_id="R02", value="Full HD", priority="Important"),
            ],
        )
        self.assertEqual(t_probs, [])
        self.assertEqual([(r.attr_id, r.value) for r in t_rows], [("R01", 1920), ("R02", 1080)])
        _, ambig_probs = check_typed_rows(
            attr_map,
            [TypedRequirementInput(attr_id="R03", value="1920 x 1200", priority="Important")],
        )
        self.assertTrue(any("ambiguous resolution" in p for p in ambig_probs))

        # 4. Review fixes (cell_value)
        self.assertEqual(cell_value("1920 x 1200", "MIN", "px", "Native horizontal resolution"), (1920, ""))
        self.assertEqual(cell_value("Full HD", "MIN", "lines", "Vertical resolution"), (1080, ""))
        fix_val, fix_err = cell_value("1920 x 1200", "MIN", "px", "Native resolution")
        self.assertIsNone(fix_val)
        self.assertIn("ambiguous resolution", fix_err)

    def test_v03_qualified_contrast_ratio_parsed_with_note(self) -> None:
        self.assertEqual(normalise_number("5000000:1 (dynamic)", ":1", "Contrast ratio"), (5000000, "dynamic"))
        self.assertEqual(normalise_number("5,000,000:1 (dynamic)", "ratio", "Contrast"), (5000000, "dynamic"))
        self.assertEqual(normalise_number("10000:1 native", ":1", "Contrast"), (10000, "native"))
        self.assertEqual(normalise_number("3,000:1", ":1", "Contrast"), (3000, ""))

        attrs = [
            Attribute(1, 1, "PR-A01", "A Image", "Contrast ratio", ":1", "MIN", "Optional", "Static or dynamic contrast ratio.", "contrast", "", "", 10, 1, None, "", "", "", ""),
        ]
        doc = DocText(["Contrast ratio: 5,000,000:1 (dynamic)"])
        res = validate_specs(
            "Lumix",
            {
                "model": "Lumix",
                "brand": "Test",
                "configuration": "",
                "rows": [
                    {
                        "id": "PR-A01",
                        "value": "5000000:1 (dynamic)",
                        "source": "p.1",
                        "quote": "Contrast ratio: 5,000,000:1 (dynamic)",
                        "options": "",
                    }
                ],
            },
            attrs,
            doc=doc,
        )
        row = res.rows[0]
        self.assertEqual(row.value, 5000000)
        self.assertEqual(row.review, "auto")
        self.assertIn("dynamic", row.source)

    def test_v04_non_mode_technical_phrases_not_flagged(self) -> None:
        from compliance_agent.validate.specs import operating_mode_reason

        for quote in (
            "Contrast ratio: 5,000,000:1 (Full On/Full Off, Dynamic)",
            "Contrast: Full On / Off, dynamic contrast",
            "USB 2.0 High Speed / Full Speed",
            "Audio output: low/high impedance",
            "Impedance: low/high selectable",
            "Frequency response: 80 Hz low / 20 kHz high",
            "Operating limits: 0 °C low / 40 °C high",
            "Low/high frequency filter",
            "Low/high temperature alarm",
        ):
            self.assertEqual(operating_mode_reason("5000000", quote, "p.1", ""), "", msg=quote)

        # Real multi-mode quotes still get flagged.
        self.assertTrue(operating_mode_reason("30000", "20,000 h (Normal) / 30,000 h (Eco)", "p.1", ""))
        self.assertTrue(operating_mode_reason("28", "Noise: 35 dB (High) / 28 dB (Low)", "p.1", ""))

    def test_x04_human_typed_decimals_vs_doubtful_eu_thousands(self) -> None:
        from compliance_agent.validate.client import requirement_value

        # Human-entered 3-decimal numbers (Review Fix & typed requirements) are accepted as decimals.
        for raw, unit, expected in (
            ("6.577", "kg", 6.577),
            ("3.400", "kg", 3.4),
            ("1.195", "ratio", 1.195),
            ("6.577 kg", "kg", 6.577),
            ("1.195:1", "ratio", 1.195),
        ):
            self.assertEqual(cell_value(raw, "MAX", unit), (expected, ""), msg=f"cell_value({raw!r})")
            self.assertEqual(requirement_value(raw, "MIN", unit), (expected, ""), msg=f"requirement_value({raw!r})")

        # Doubtful European-thousands entries (e.g. 20.000 hours, 1.000.000) still explain why and how to write them.
        val, msg = requirement_value("20.000", "MIN", "hours")
        self.assertIsNone(val)
        self.assertIn("thousands", msg.lower())
        self.assertIn("20000", msg)
        self.assertIn("20,000", msg)

        val2, msg2 = cell_value("20.000 hours", "MIN", "hours")
        self.assertIsNone(val2)
        self.assertIn("20000", msg2)
        self.assertIn("20,000", msg2)

        val3, msg3 = requirement_value("1.000.000", "MIN", "ratio")
        self.assertIsNone(val3)
        self.assertIn("1000000", msg3)
        self.assertIn("1,000,000", msg3)

        # AI-extracted datasheet values keep the stricter check so ambiguous 3-decimal values go to Pending.
        attrs = [
            Attribute(1, 1, "W01", "A Physical", "Weight", "kg", "MAX", "Important", "", "", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "L01", "B Light", "Light source life", "hours", "MIN", "Important", "", "", "", "", 20, 1, None, "", "", "", ""),
        ]
        doc = DocText(["Weight: 6.577 kg\nLight source life: 20.000 h"])
        res = validate_specs(
            "TestModel",
            {
                "model": "TestModel",
                "brand": "Brand",
                "configuration": "",
                "rows": [
                    {"id": "W01", "value": "6.577", "source": "p.1", "quote": "Weight: 6.577 kg", "options": ""},
                    {"id": "L01", "value": "20.000", "source": "p.1", "quote": "Light source life: 20.000 h", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res.rows}
        self.assertEqual(by_id["W01"].review, "pending")
        self.assertTrue(any("thousands" in r for r in by_id["W01"].reasons))
        self.assertEqual(by_id["L01"].review, "pending")
        self.assertTrue(any("thousands" in r for r in by_id["L01"].reasons))

    def test_x06_ratio_ranges_for_covers_and_range(self) -> None:
        from compliance_agent.validate.client import check_typed_rows, validate_client

        # 1. parse_span and cell_value accept ':1' on either or both ends without reading '1' as an extra number.
        self.assertEqual(parse_span("1.13:1 to 1.47:1"), (1.13, 1.47))
        self.assertEqual(parse_span("1.20 - 1.95:1"), (1.2, 1.95))
        self.assertEqual(parse_span("1.09-1.77:1"), (1.09, 1.77))
        self.assertEqual(parse_span("1.13:1 - 1.47"), (1.13, 1.47))
        self.assertEqual(cell_value("1.13:1 to 1.47:1", "COVERS", "ratio"), ("1.13 to 1.47", ""))

        # 2. validate_specs on COVERS attribute reads "1.13:1 to 1.47:1" as 1.13 to 1.47 -> Auto.
        tr_covers = Attribute(1, 1, "TR-C", "A Optics", "Throw ratio", "ratio", "COVERS", "Important", "", "throw ratio", "", "", 10, 1, None, "", "", "", "")
        tr_range = Attribute(2, 1, "TR-R", "A Optics", "Throw ratio range", "ratio", "RANGE", "Important", "", "throw ratio", "", "", 20, 1, None, "", "", "", "")
        doc = DocText(["Throw ratio: 1.13:1 to 1.47:1\nThrow ratio range: 1.20 - 1.95:1"])
        spec_res = validate_specs(
            "ProjRatio",
            {
                "model": "ProjRatio",
                "brand": "Optic",
                "configuration": "",
                "rows": [
                    {"id": "TR-C", "value": "1.13:1 to 1.47:1", "source": "p.1", "quote": "Throw ratio: 1.13:1 to 1.47:1", "options": ""},
                ],
            },
            [tr_covers],
            doc=doc,
        )
        self.assertEqual(spec_res.rows[0].value_text, "1.13 to 1.47")
        self.assertEqual((spec_res.rows[0].num, spec_res.rows[0].num2), (1.13, 1.47))
        self.assertEqual(spec_res.rows[0].review, "auto")

        # 3. validate_client handles both value="1.13:1", value2="1.47:1" and single-cell "1.20 - 1.95:1".
        c_res = validate_client(
            {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": "TR-C",
                        "value": "1.13:1",
                        "value2": "1.47:1",
                        "priority": "Important",
                        "client_wording": "Throw ratio: 1.13:1 to 1.47:1",
                        "confidence": "High",
                        "note": "",
                    },
                    {
                        "id": "TR-R",
                        "value": "1.20 - 1.95:1",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Throw ratio range: 1.20 - 1.95:1",
                        "confidence": "High",
                        "note": "",
                    },
                ],
            },
            [tr_covers, tr_range],
            doc,
            [],
        )
        self.assertEqual((c_res.rows[0].value, c_res.rows[0].value2, c_res.rows[0].flags), (1.13, 1.47, []))
        self.assertEqual((c_res.rows[1].value, c_res.rows[1].value2, c_res.rows[1].flags), (1.2, 1.95, []))

        # 4. check_typed_rows accepts ':1' in RANGE/COVERS two-cell or single-string input.
        typed_ok, problems = check_typed_rows(
            {"TR-C": tr_covers, "TR-R": tr_range},
            [
                {"attr_id": "TR-C", "value": "1.09-1.77:1", "value2": "", "priority": "Important"},
                {"attr_id": "TR-R", "value": "1.13:1", "value2": "1.47:1", "priority": "Important"},
            ],
        )
        self.assertEqual(problems, [])
        self.assertEqual((typed_ok[0].value, typed_ok[0].value2), (1.09, 1.77))
        self.assertEqual((typed_ok[1].value, typed_ok[1].value2), (1.13, 1.47))

    def test_z02_related_product_and_ordering_table_quotes_flagged_while_package_contents_pass(self) -> None:
        attrs = [
            Attribute(1, 1, "AP-A01", "A Capacity", "Controller AP capacity", "count", "MIN", "Important", "Managed AP count", "controller; ap", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "AP-B01", "B Box", "Power adapter included", "count", "MIN", "Optional", "Included power adapters", "power adapter", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "AP-C01", "C Radio", "Max data rate", "Mbps", "MIN", "Important", "Throughput", "mbps", "", "", 30, 1, None, "", "", "", ""),
        ]
        prompt = build_specs_prompt("Access Point", attrs, "FS AP-W6D2400C", text_mode=True)
        self.assertIn("ordering", prompt.lower())
        self.assertIn("different product", prompt.lower())

        doc = DocText([
            "\n".join([
                "Ordering Information:",
                "FS AP-W6D2400C Dual-Band Wi-Fi 6 Access Point 2400 Mbps",
                "Wireless LAN Controller with 224 AP License",
                "Package Contents: Power Adapter 1, Mounting Bracket 1",
            ])
        ])
        # Test both plain page source and explicit Ordering Information source for separate product.
        res1 = validate_specs(
            "FS AP-W6D2400C",
            {
                "model": "FS AP-W6D2400C",
                "brand": "FS",
                "configuration": "",
                "rows": [
                    {"id": "AP-A01", "value": "224", "source": "p.5", "quote": "Wireless LAN Controller with 224 AP License", "options": ""},
                    {"id": "AP-B01", "value": "1", "source": "Package Contents, p.3", "quote": "Power Adapter 1", "options": ""},
                    {"id": "AP-C01", "value": "2400", "source": "Ordering Information, p.5", "quote": "FS AP-W6D2400C Dual-Band Wi-Fi 6 Access Point 2400 Mbps", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id1 = {r.attr_id: r for r in res1.rows}
        self.assertEqual(by_id1["AP-A01"].review, "pending")
        self.assertTrue(any("different product" in r.lower() or "ordering" in r.lower() for r in by_id1["AP-A01"].reasons))
        self.assertEqual(by_id1["AP-B01"].review, "auto")
        self.assertEqual(by_id1["AP-C01"].review, "auto")

        # Also flag when Ordering Information is in source and quote lacks this model's identifier.
        res2 = validate_specs(
            "FS AP-W6D2400C",
            {
                "model": "FS AP-W6D2400C",
                "brand": "FS",
                "configuration": "",
                "rows": [
                    {"id": "AP-A01", "value": "224", "source": "Ordering Information, p.5", "quote": "Controller capacity 224 APs", "options": ""},
                ],
            },
            [attrs[0]],
            doc=DocText(["Ordering Information: Controller capacity 224 APs"]),
        )
        self.assertEqual(res2.rows[0].review, "pending")

    def test_z03_yesno_bare_term_and_problem_prose_flagged_while_feature_lines_pass(self) -> None:
        attrs = [
            Attribute(1, 1, "SE-A01", "A SIEM", "SIEM integration", "", "YESNO", "Important", "", "siem", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "SE-A02", "A Threat", "Phishing protection", "", "YESNO", "Important", "", "phishing", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "SE-A03", "B WiFi", "Band Steering", "", "YESNO", "Important", "", "band steering", "", "", 30, 1, None, "", "", "", ""),
            Attribute(4, 1, "SE-A04", "B Recovery", "Rollback", "", "YESNO", "Important", "", "rollback", "", "", 40, 1, None, "", "", "", ""),
            Attribute(5, 1, "SE-A05", "B VLAN", "Dynamic VLAN", "", "YESNO", "Important", "", "vlan", "", "", 50, 1, None, "", "", "", ""),
            Attribute(6, 1, "SE-A06", "B QoS", "WMM support", "", "YESNO", "Important", "", "wmm", "", "", 60, 1, None, "", "", "", ""),
        ]
        doc = DocText([
            "\n".join([
                "SIEM",
                "Phishing attacks and fake websites targeting staff are on the rise.",
                "Band Steering Yes",
                "Rollback",
                "Dynamic VLAN",
                "WMM (Wi-Fi Multimedia)",
            ])
        ])
        res = validate_specs(
            "SecAgent",
            {
                "model": "SecAgent",
                "brand": "Brand",
                "configuration": "",
                "rows": [
                    {"id": "SE-A01", "value": "Yes", "source": "Diagram, p.2", "quote": "SIEM", "options": ""},
                    {"id": "SE-A02", "value": "Yes", "source": "p.1", "quote": "Phishing attacks and fake websites targeting staff are on the rise", "options": ""},
                    {"id": "SE-A03", "value": "Yes", "source": "p.3", "quote": "Band Steering Yes", "options": ""},
                    {"id": "SE-A04", "value": "Yes", "source": "Feature list, p.2", "quote": "Rollback", "options": ""},
                    {"id": "SE-A05", "value": "Yes", "source": "p.3", "quote": "Dynamic VLAN", "options": ""},
                    {"id": "SE-A06", "value": "Yes", "source": "p.3", "quote": "WMM (Wi-Fi Multimedia)", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res.rows}
        self.assertEqual(by_id["SE-A01"].review, "pending")
        self.assertTrue(any("quote" in msg.lower() and "product" in msg.lower() for msg in by_id["SE-A01"].reasons))
        self.assertEqual(by_id["SE-A02"].review, "pending")
        self.assertTrue(any("quote" in msg.lower() and "product" in msg.lower() for msg in by_id["SE-A02"].reasons))

        for aid in ("SE-A03", "SE-A04", "SE-A05", "SE-A06"):
            self.assertEqual(by_id[aid].review, "auto", msg=(aid, by_id[aid].reasons))

        # Product claim + threat context ("Blocks phishing attacks that are on the rise") stays Auto.
        doc2 = DocText(["SecAgent blocks phishing attacks that are on the rise."])
        res_claim = validate_specs(
            "SecAgent",
            {
                "model": "SecAgent",
                "brand": "Brand",
                "configuration": "",
                "rows": [
                    {"id": "SE-A02", "value": "Yes", "source": "p.1", "quote": "SecAgent blocks phishing attacks that are on the rise", "options": ""},
                ],
            },
            [attrs[1]],
            doc=doc2,
        )
        self.assertEqual(res_claim.rows[0].review, "auto")

    def test_z04_not_stated_hint_ignores_generic_words_but_keeps_specific_hits(self) -> None:
        from compliance_agent.validate.specs import not_stated_hint

        attrs = [
            Attribute(1, 1, "SE-A01", "A Dev", "Device control", "", "YESNO", "Important", "", "endpoint; protection; device; support", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "SE-A02", "A Roll", "Windows ransomware rollback", "", "YESNO", "Important", "", "endpoint; protection; rollback; ransomware", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "SE-A03", "B C1", "Central console", "", "YESNO", "Optional", "", "cloud; management", "", "", 30, 1, None, "", "", "", ""),
            Attribute(4, 1, "SE-A04", "B C2", "Alert rules", "", "YESNO", "Optional", "", "cloud; security", "", "", 40, 1, None, "", "", "", ""),
            Attribute(5, 1, "SE-A05", "B C3", "Policy sync", "", "YESNO", "Optional", "", "cloud; sync", "", "", 50, 1, None, "", "", "", ""),
            Attribute(6, 1, "SE-A06", "B C4", "Audit trail", "", "YESNO", "Optional", "", "cloud; audit", "", "", 60, 1, None, "", "", "", ""),
        ]
        doc = DocText(["Endpoint protection device support cloud platform with Rollback capability."])

        # Direct not_stated_hint ignores generic-only words.
        self.assertEqual(not_stated_hint(attrs[0], doc), "")
        self.assertIn("rollback", not_stated_hint(attrs[1], doc).lower())

        res = validate_specs(
            "SecAgent",
            {
                "model": "SecAgent",
                "brand": "Brand",
                "configuration": "",
                "rows": [
                    {"id": a.attr_id, "value": "Not stated", "source": "", "quote": "", "options": ""}
                    for a in attrs
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res.rows}
        # Generic-only and widely-shared 'cloud' (4 rows) do not trigger false-positive hints.
        self.assertEqual(by_id["SE-A01"].review, "auto")
        self.assertEqual(by_id["SE-A01"].reasons, [])
        self.assertEqual(by_id["SE-A03"].review, "auto")
        # Specific 'rollback' still fires the helpful Pending hint.
        self.assertEqual(by_id["SE-A02"].review, "pending")
        self.assertTrue(any("rollback" in msg.lower() for msg in by_id["SE-A02"].reasons))

    def test_z05_keyword_close_forms_without_unrelated_substrings(self) -> None:
        from compliance_agent.validate.keywords import found_terms

        # Close technical forms match.
        for kw, text in (
            ("SSID", "Up to 16 ESSIDs per radio"),
            ("SSID", "Supports ESSID isolation"),
            ("SSID", "Multiple BSSIDs supported"),
            ("SSID", "Single BSSID mode"),
            ("SSID", "Supports 8 SSIDs"),
            ("SNMP", "Supports SNMPv1/v2c/v3"),
            ("SNMP", "SNMPV1 management"),
            ("lightweight", "Light-weight endpoint agent"),
            ("light-weight", "Lightweight endpoint agent"),
        ):
            self.assertTrue(found_terms(kw, text), msg=f"expected {kw!r} to match {text!r}")

        # Unrelated words containing the keyword substring do NOT match.
        for kw, text in (
            ("id", "SSID, ESSID, video, valid"),
            ("ip", "chipset, zip archive, equipment"),
            ("ram", "diagram, program, frame"),
            ("snmp", "snmpviewer tool"),
        ):
            self.assertEqual(found_terms(kw, text), [], msg=f"did not expect {kw!r} to match {text!r}")

    def test_y01_typed_eu_thousands_refuses_all_three_digit_groups_for_large_int_units(self) -> None:
        from compliance_agent.validate.client import requirement_value

        # All 1-3 digit + . + 3 digit values on large-integer units (lumens/lm, hours, nits) must be refused
        # when typed by a person (typed requirement and review Fix), not only '.000'.
        for raw, unit, plain_int, grouped_int, dec in (
            ("5.200", "lumens", "5200", "5,200", "5.2"),
            ("5.200", "lm", "5200", "5,200", "5.2"),
            ("12.500", "lumens", "12500", "12,500", "12.5"),
            ("1.500", "hours", "1500", "1,500", "1.5"),
            ("20.000", "hours", "20000", "20,000", "20"),
            ("3.500", "nits", "3500", "3,500", "3.5"),
        ):
            for fn_name, fn in (("requirement_value", requirement_value), ("cell_value", cell_value)):
                val, msg = fn(raw, "MIN", unit)
                self.assertIsNone(val, msg=f"{fn_name}({raw!r}, {unit!r}) should fail")
                self.assertIn("thousands", msg.lower(), msg=f"{fn_name}: {msg}")
                self.assertIn(plain_int, msg, msg=f"{fn_name}: {msg}")
                self.assertIn(grouped_int, msg, msg=f"{fn_name}: {msg}")
                self.assertIn(dec, msg, msg=f"{fn_name}: {msg}")

        # Legitimate 3-decimal weights, throw ratios, GHz/kHz frequencies, and genuine decimal '5.2' lumens still pass.
        for raw, unit, expected in (
            ("6.577", "kg", 6.577),
            ("3.400", "kg", 3.4),
            ("1.195", "ratio", 1.195),
            ("2.412", "GHz", 2.412),
            ("44.100", "kHz", 44.1),
            ("5.2", "lumens", 5.2),
            ("5.2", "lm", 5.2),
        ):
            self.assertEqual(requirement_value(raw, "MIN", unit), (expected, ""), msg=f"req {raw} {unit}")
            self.assertEqual(cell_value(raw, "MAX", unit), (expected, ""), msg=f"cell {raw} {unit}")

    def test_bb03_leading_zero_decimal_comma_refused_with_suggestion(self) -> None:
        from compliance_agent.domain import TypedRequirementInput
        from compliance_agent.scoring.rules import excel_value
        from compliance_agent.validate.client import check_typed_rows, requirement_value, validate_client
        from compliance_agent.validate.keywords import tokens

        # 1. Typed requirements, Review > Fix, and single-cell ranges refuse "0,500" / "0,125" / "-0,500".
        for raw, suggested in (("0,500", "0.5"), ("0,125", "0.125"), ("-0,500", "-0.5"), ("0,500 kg", "0.5")):
            val, msg = requirement_value(raw, "MAX", "kg")
            self.assertIsNone(val, msg=raw)
            self.assertIn(suggested, msg, msg=f"requirement_value({raw!r}): {msg}")

            cval, cmsg = cell_value(raw, "MAX", "kg")
            self.assertIsNone(cval, msg=raw)
            self.assertIn(suggested, cmsg, msg=f"cell_value({raw!r}): {cmsg}")

        r_val, r_msg = cell_value("0,500 to 1,500", "COVERS", "kg")
        self.assertIsNone(r_val)
        self.assertIn("0.5", r_msg)

        weight_attr = Attribute(1, 1, "W01", "A Physical", "Weight", "kg", "MAX", "Important", "", "weight", "", "", 10, 1, None, "", "", "", "")
        range_attr = Attribute(2, 1, "W02", "A Physical", "Weight range", "kg", "RANGE", "Important", "", "weight", "", "", 20, 1, None, "", "", "", "")
        _ok, probs = check_typed_rows(
            {"W01": weight_attr, "W02": range_attr},
            [
                TypedRequirementInput(attr_id="W01", value="0,500", priority="Important"),
                TypedRequirementInput(attr_id="W02", value="0,500 to 1,500", priority="Important"),
            ],
        )
        self.assertEqual(len(probs), 2)
        self.assertTrue(all("0.5" in p for p in probs))

        # 2. AI spec values and AI client values flag "0,500" instead of turning it into 500.
        doc = DocText(["Weight: 0,500 kg\nMax weight: 0,500 kg"])
        spec_res = validate_specs(
            "TestModel",
            {
                "model": "TestModel",
                "brand": "Brand",
                "configuration": "",
                "rows": [{"id": "W01", "value": "0,500", "source": "p.1", "quote": "Weight: 0,500 kg", "options": ""}],
            },
            [weight_attr],
            doc=doc,
        )
        self.assertEqual(spec_res.rows[0].review, "pending")
        self.assertNotEqual(spec_res.rows[0].value, 500)
        self.assertTrue(any("0.5" in r for r in spec_res.rows[0].reasons))

        cli_res = validate_client(
            {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": "W01",
                        "value": "0,500",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Max weight: 0,500 kg",
                        "confidence": "High",
                        "note": "",
                    }
                ],
            },
            [weight_attr],
            doc,
            [],
        )
        self.assertNotEqual(cli_res.rows[0].value, 500)
        self.assertTrue(any("0.5" in f for f in cli_res.rows[0].flags))

        # 3. tokens() and excel_value() do not read "0,500" as 500.
        self.assertNotIn("0500", tokens("Weight: 0,500 kg"))
        self.assertIn("0.500", tokens("Weight: 0,500 kg"))
        self.assertNotEqual(excel_value("0,500"), 500.0)

        # 4. Normal thousands commas ("5,000", "1,920") still work everywhere.
        for good, expected in (("5,000", 5000), ("1,920", 1920)):
            self.assertEqual(requirement_value(good, "MIN", "hours"), (expected, ""))
            self.assertEqual(cell_value(good, "MIN", "hours"), (expected, ""))
        self.assertEqual(cell_value("1,920 to 5,000", "COVERS", "hours"), ("1920 to 5000", ""))

    def test_bb04_units_not_dropped_case_sensitive_and_range_endpoints(self) -> None:
        from compliance_agent.domain import Attribute, TypedRequirementInput
        from compliance_agent.validate.client import check_typed_rows, requirement_value
        from compliance_agent.validate.numbers import cell_value

        # "30 min" for hours converts to 0.5; for years it is refused (not treated as "minimum").
        self.assertEqual(cell_value("30 min", "MIN", "hours"), (0.5, ""))
        self.assertEqual(requirement_value("30 min", "MIN", "hours"), (0.5, ""))
        val, err = cell_value("30 min", "MIN", "years")
        self.assertIsNone(val)
        self.assertTrue(err)
        rval, rerr = requirement_value("30 min", "MIN", "years")
        self.assertIsNone(rval)
        self.assertTrue(rerr)

        # "30 hours min" still drops "min" because another unit ("hours") is present.
        self.assertEqual(cell_value("30 hours min", "MIN", "hours"), (30, ""))
        self.assertEqual(requirement_value("30 hours min", "MIN", "hours"), (30, ""))

        # Case sensitivity: MB/s vs Mb/s, MW vs mW.
        self.assertIsNone(cell_value("100 MB/s", "MIN", "Mbps")[0])
        self.assertEqual(cell_value("100 Mb/s", "MIN", "Mbps"), (100, ""))
        self.assertIsNone(cell_value("5 MW", "MIN", "mW")[0])
        self.assertEqual(cell_value("5 mW", "MIN", "mW"), (5, ""))

        # COVERS / RANGE check units on both ends and convert or refuse.
        self.assertEqual(cell_value("14 °F to 122 °F", "COVERS", "°C"), ("-10 to 50", ""))
        self.assertEqual(cell_value("5 m to 10 m", "COVERS", "cm"), ("500 to 1000", ""))
        self.assertEqual(cell_value("5 ft to 10 ft", "COVERS", "cm"), ("152.4 to 304.8", ""))
        self.assertIsNone(cell_value("5 V to 10 V", "COVERS", "cm")[0])
        self.assertIsNone(cell_value("14 °F to 50 V", "COVERS", "°C")[0])

        # Typed RANGE / COVERS rows convert compatible range units and refuse incompatible ones.
        attrs = {
            "A1": Attribute(1, 1, "A1", "A Cat", "Operating Temp", "°C", "COVERS", "Important", "", "", "", "", 10, 1, None, "", "", "", ""),
            "A2": Attribute(2, 1, "A2", "A Cat", "Clearance Range", "cm", "RANGE", "Important", "", "", "", "", 20, 1, None, "", "", "", ""),
        }
        ok_rows, ok_errs = check_typed_rows(
            attrs,
            [
                TypedRequirementInput(attr_id="A1", value="14 °F to 122 °F", priority="Important"),
                TypedRequirementInput(attr_id="A2", value="5 m to 10 m", priority="Important"),
            ],
        )
        self.assertEqual(ok_errs, [])
        self.assertEqual(ok_rows[0].value, -10)
        self.assertEqual(ok_rows[0].value2, 50)
        self.assertEqual(ok_rows[1].value, 500)
        self.assertEqual(ok_rows[1].value2, 1000)

        bad_rows, bad_errs = check_typed_rows(
            attrs,
            [TypedRequirementInput(attr_id="A2", value="5 V to 10 V", priority="Important")],
        )
        self.assertEqual(bad_rows, [])
        self.assertTrue(bad_errs)

    def test_bb05_precision_and_no_float_noise_in_exports(self) -> None:
        from openpyxl import Workbook

        from compliance_agent.export.xlsx_style import format_num, set_cell_value
        from compliance_agent.scoring.reasons import _fmt_val
        from compliance_agent.scoring.rules import value_to_text
        from compliance_agent.validate.numbers import cell_value, convert_unit, fmt_num, span_text

        # Unit conversion keeps real significant digits ("45 g" -> 0.045 kg, "4 g" -> 0.004 kg).
        self.assertEqual(convert_unit(45, "g", "kg")[0], 0.045)
        self.assertEqual(convert_unit(4, "g", "kg")[0], 0.004)
        self.assertEqual(cell_value("45 g", "MAX", "kg"), (0.045, ""))
        self.assertEqual(cell_value("4 g", "MAX", "kg"), (0.004, ""))

        # fmt_num / span_text preserve multi-digit decimals and large numbers without scientific notation.
        self.assertEqual(span_text(2412.125, 2483.625), "2412.125 to 2483.625")
        self.assertEqual(fmt_num(1234567.5), "1234567.5")
        self.assertEqual(format_num(1234567.5), "1234567.5")
        self.assertEqual(_fmt_val(2412.125, "MHz"), "2412.125 MHz")

        # Float noise (0.1 + 0.2 = 0.30000000000000004) is cleaned in formatting and Excel cells.
        noisy = 0.1 + 0.2
        self.assertEqual(fmt_num(noisy), "0.3")
        self.assertEqual(format_num(noisy), "0.3")
        self.assertEqual(value_to_text(noisy), "0.3")
        wb = Workbook()
        ws = wb.active
        cell = set_cell_value(ws, 1, 1, noisy)
        self.assertEqual(cell.value, 0.3)

    def test_aa01_contrast_ratio_and_typed_range_eu_thousands(self) -> None:
        from compliance_agent.domain import Attribute, TypedRequirementInput
        from compliance_agent.validate.client import check_typed_rows, requirement_value
        from compliance_agent.validate.numbers import cell_value

        # Contrast ratios like "5.000" or "5.000:1" must be refused with the thousands suggestion.
        for fn_name, fn in (("requirement_value", requirement_value), ("cell_value", cell_value)):
            for raw, unit in (("5.000", "ratio"), ("5.000:1", "ratio"), ("5.000:1", ":1"), ("5.000", "")):
                val, msg = fn(raw, "MIN", unit, "Contrast ratio")
                self.assertIsNone(val, msg=f"{fn_name}({raw!r}, {unit!r})")
                self.assertIn("5000", msg, msg=f"{fn_name}: {msg}")
                self.assertIn("5,000", msg, msg=f"{fn_name}: {msg}")

        # Single-cell typed ranges get the same EU-thousands check on both endpoints.
        self.assertIsNone(cell_value("5.000 to 20.000", "COVERS", "lumens")[0])
        attrs = {
            "L1": Attribute(1, 1, "L1", "A Display", "Brightness range", "lumens", "RANGE", "Important", "", "", "", "", 10, 1, None, "", "", "", ""),
            "L2": Attribute(2, 1, "L2", "A Display", "Temp/Lux covers", "lumens", "COVERS", "Important", "", "", "", "", 20, 1, None, "", "", "", ""),
        }
        for aid in ("L1", "L2"):
            rows, errs = check_typed_rows(
                attrs,
                [TypedRequirementInput(attr_id=aid, value="5.000 to 20.000", priority="Important")],
            )
            self.assertEqual(rows, [], msg=aid)
            self.assertTrue(errs and "5000" in errs[0], msg=f"{aid}: {errs}")

        # Throw ratios and GHz still accept three-decimal values.
        self.assertEqual(requirement_value("1.195", "MIN", "ratio", "Throw ratio"), (1.195, ""))
        self.assertEqual(cell_value("1.195", "MAX", "ratio", "Throw ratio"), (1.195, ""))
        self.assertEqual(requirement_value("2.412", "MIN", "GHz", "Radio frequency"), (2.412, ""))
        self.assertEqual(cell_value("2.412", "MIN", "GHz", "Radio frequency"), (2.412, ""))

    def test_aa02_recommended_vs_maximum_prompt_and_specs_pending(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        prompt = build_library_prompt("Enterprise Wi-Fi")
        self.assertIn("recommended", prompt.lower())
        self.assertIn("maximum", prompt.lower())

        cap_attr = Attribute(
            1, 1, "WF-C01", "C Capacity", "Associated client capacity", "clients", "MIN", "Important",
            "", "client*; capacity", "", "", 10, 1, None, "", "", "", "",
        )
        rec_attr = Attribute(
            2, 1, "WF-C02", "C Capacity", "Recommended client capacity", "clients", "MIN", "Important",
            "", "client*; recommended", "", "", 20, 1, None, "", "", "", "",
        )
        doc = DocText(
            [
                "Max / Recommended clients: 512/100\n"
                "Recommended clients: 100; Typical throughput: 800 clients"
            ]
        )
        res = validate_specs(
            "AP-X",
            {
                "model": "AP-X",
                "brand": "Vendor",
                "configuration": "",
                "rows": [
                    {
                        "id": "WF-C01",
                        "value": "100",
                        "source": "p.1",
                        "quote": "512/100",
                        "options": "Maximum: 512",
                    },
                    {
                        "id": "WF-C02",
                        "value": "100",
                        "source": "p.1",
                        "quote": "Recommended clients: 100",
                        "options": "",
                    },
                ],
            },
            [cap_attr, rec_attr],
            doc=doc,
        )
        by_id = {r.attr_id: r for r in res.rows}
        self.assertEqual(by_id["WF-C01"].review, "pending")
        self.assertEqual(by_id["WF-C02"].review, "auto")

        # Quote or source saying "recommended" or "typical" sends a non-recommended attribute to Pending.
        for label in ("Recommended clients: 100", "Typical clients: 100"):
            d2 = DocText([f"Associated client capacity {label}"])
            r2 = validate_specs(
                "AP-Y",
                {
                    "model": "AP-Y",
                    "brand": "Vendor",
                    "configuration": "",
                    "rows": [{"id": "WF-C01", "value": "100", "source": "p.1", "quote": label, "options": ""}],
                },
                [cap_attr],
                doc=d2,
            )
            self.assertEqual(r2.rows[0].review, "pending", msg=label)

    def test_aa03_library_keywords_prompt_and_multiword_endings(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt
        from compliance_agent.validate.client import validate_client
        from compliance_agent.validate.keywords import found_terms

        prompt = build_library_prompt("Endpoint Security")
        self.assertIn("isolat*", prompt.lower())
        self.assertIn("clean*", prompt.lower())

        # Multi-word keywords match simple English endings in both directions.
        self.assertTrue(found_terms("clean infected", "Cleans infected devices automatically"))
        self.assertTrue(found_terms("email notifications", "Sends an email notification on alert"))
        self.assertTrue(found_terms("isolate endpoint", "Automatically isolates endpoints on detection"))

        # Validate_client uses the same matching so it does not flag wrong-attribute.
        attr_clean = Attribute(
            1, 1, "ES-01", "A Remediation", "Clean infected files", "", "YESNO", "Important",
            "", "clean infected", "", "", 10, 1, None, "", "", "", "",
        )
        attr_email = Attribute(
            2, 1, "ES-02", "B Alerts", "Email notification", "", "YESNO", "Important",
            "", "email notifications", "", "", 20, 1, None, "", "", "", "",
        )
        doc = DocText(["Cleans infected files upon threat detection\nEmail notification on critical security event"])
        cli = validate_client(
            {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {
                        "id": "ES-01",
                        "value": "Yes",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Cleans infected files upon threat detection",
                        "confidence": "High",
                        "note": "",
                    },
                    {
                        "id": "ES-02",
                        "value": "Yes",
                        "value2": "",
                        "priority": "Important",
                        "client_wording": "Email notification on critical security event",
                        "confidence": "High",
                        "note": "",
                    },
                ],
            },
            [attr_clean, attr_email],
            doc,
            [],
        )
        self.assertEqual(cli.rows[0].flags, [])
        self.assertEqual(cli.rows[1].flags, [])

        # Z-01 / Z-05 single-word precision remains intact.
        self.assertEqual(found_terms("port", "Technical support included"), [])
        self.assertEqual(found_terms("snmp", "snmpviewer tool"), [])

    def test_aa04_hint_hits_ignores_single_char_keywords(self) -> None:
        from compliance_agent.validate.specs import not_stated_hint

        temp_attr = Attribute(
            1, 1, "T01", "A Environment", "Operating temperature", "°C", "COVERS", "Important",
            "", "°C; °F", "", "", 10, 1, None, "", "", "", "",
        )
        doc = DocText(["Connectivity: USB Type-C port, Class C rated\nWeight: 2.5 kg"])
        self.assertEqual(not_stated_hint(temp_attr, doc), "")

    def test_cc02_broad_single_keywords_and_block_hints(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt
        from compliance_agent.validate.specs import not_stated_hint

        prompt_text = build_library_prompt("endpoint security").lower()
        for broad in ("report", "license", "operating system", "threat", "detect", "automated", "application", "network"):
            self.assertIn(broad, prompt_text, msg=f"expected {broad!r} mentioned as too broad alone in library prompt")

        a_report = Attribute(
            1, 1, "SE-B01", "D Reporting", "Scheduled compliance report", "", "YESNO", "Optional",
            "", "scheduled report; report*; compliance", "", "", 10, 1, None, "", "", "", "",
        )
        a_threat = Attribute(
            2, 1, "SE-B02", "B Detection", "Threat detection", "", "YESNO", "Important",
            "", "threat detection; detect*; threat", "", "", 20, 1, None, "", "", "", "",
        )
        a_oneword = Attribute(
            3, 1, "SE-B03", "B Recovery", "Rollback", "", "YESNO", "Important",
            "", "rollback; restore", "", "", 30, 1, None, "", "", "", "",
        )
        # Single broad words ('report', 'detect', 'license', 'network', 'application') must not trigger hints alone.
        broad_doc = DocText([
            "License activation requires an internet connection.\n"
            "Network bandwidth metrics and PDF report export are included.\n"
            "Detects hardware faults on startup in any application."
        ])
        self.assertEqual(not_stated_hint(a_report, broad_doc), "")
        self.assertEqual(not_stated_hint(a_threat, broad_doc), "")

        # Words split across separate PDF blocks must not pair up into a hint.
        split_blocks_doc = DocText([
            "Threat landscape summary for 2026.\n\nUnrelated paragraph\n\nHardware sensor detection diagnostics."
        ])
        self.assertEqual(not_stated_hint(a_threat, split_blocks_doc), "")

        # Two different attribute/keyword words in one block or a multi-word phrase DO trigger.
        same_block_doc = DocText(["Automatically generates a scheduled compliance report each week."])
        self.assertNotEqual(not_stated_hint(a_report, same_block_doc), "")
        phrase_doc = DocText(["Includes behavioural threat detection against zero-day attacks."])
        self.assertNotEqual(not_stated_hint(a_threat, phrase_doc), "")

        # One-word attribute name ('Rollback') still matches alone.
        self.assertNotEqual(not_stated_hint(a_oneword, DocText(["Instant Rollback"])), "")

        # Shared single word across multiple Library attributes suppresses standalone hints via validate_specs.
        a_s1 = Attribute(10, 1, "S-01", "Sec", "Quarantine mode", "", "YESNO", "Optional", "", "quarantine", "", "", 10, 1, None, "", "", "", "")
        a_s2 = Attribute(11, 1, "S-02", "Sec", "Quarantine log", "", "YESNO", "Optional", "", "quarantine; audit", "", "", 20, 1, None, "", "", "", "")
        res = validate_specs(
            "Agent",
            {
                "model": "Agent", "brand": "B", "configuration": "",
                "rows": [
                    {"id": "S-01", "value": "Not stated", "source": "", "quote": "", "options": ""},
                    {"id": "S-02", "value": "Not stated", "source": "", "quote": "", "options": ""},
                ],
            },
            [a_s1, a_s2],
            doc=DocText(["Files go into Quarantine on alert."]),
        )
        self.assertEqual(res.rows[0].reasons, [])
        self.assertEqual(res.rows[1].reasons, [])

    def test_cc04_prompts_cover_slash_speeds_and_no_min_max_names(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt, build_specs_prompt

        specs_prompt = build_specs_prompt("network switch", [], "Switch-X", text_mode=True).lower()
        self.assertIn("10/100/1000 mbps", specs_prompt)
        lib_prompt = build_library_prompt("network switch").lower()
        self.assertIn("minimum", lib_prompt)
        self.assertIn("maximum", lib_prompt)
        self.assertIn("capability name", lib_prompt)

    def test_dd05_library_prompt_describes_product_not_client_situation(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        lib_prompt = build_library_prompt("server rack").lower()
        self.assertIn("1800 w", lib_prompt)
        self.assertIn("2500 w", lib_prompt)

    def test_ee01_unwraps_simple_json_values_and_flags_complex_json(self) -> None:
        from compliance_agent.llm.prompts import COMPACT_RULES
        from compliance_agent.validate.client import validate_client

        # Rule C5 in compact prompt instructs plain text, never JSON.
        compact_text = "\n".join(COMPACT_RULES).lower()
        self.assertIn("never", compact_text)
        self.assertIn("json", compact_text)
        self.assertIn("plain text", compact_text)

        attrs = [
            Attribute(1, 1, "A01", "A", "Battery life", "hours", "MIN", "Important", "", "battery; hours", "", "", 10, 1, None, "", "", "", ""),
            Attribute(2, 1, "A02", "A", "Input voltage", "V", "COVERS", "Important", "", "voltage; ac", "", "", 20, 1, None, "", "", "", ""),
            Attribute(3, 1, "A03", "A", "Brightness", "lm", "MIN", "Important", "", "brightness; lumens", "", "", 30, 1, None, "", "", "", ""),
            Attribute(4, 1, "A04", "A", "Weight", "kg", "MAX", "Important", "", "weight; kg", "", "", 40, 1, None, "", "", "", ""),
            Attribute(5, 1, "A05", "A", "Contrast", "ratio", "MIN", "Optional", "", "contrast", "", "", 50, 1, None, "", "", "", ""),
        ]
        doc = DocText([
            "Battery 6 hours. AC 100 to 240 V. Brightness 5000 lumens. "
            "Weight 2 to 4 kg max. Contrast unknown."
        ])
        spec_res = validate_specs(
            "ProjX",
            {
                "model": "ProjX", "brand": "B", "configuration": "",
                "rows": [
                    {"id": "A01", "value": {"min": 6}, "source": "Page 1", "quote": "Battery 6 hours", "options": ""},
                    {"id": "A02", "value": '{"min": 100, "max": 240}', "source": "Page 1", "quote": "AC 100 to 240 V", "options": ""},
                    {"id": "A03", "value": '{"value": 5000}', "source": "Page 1", "quote": "Brightness 5000 lumens", "options": ""},
                    {"id": "A04", "value": '{"min": 2, "typ": 3, "max": 4}', "source": "Page 1", "quote": "Weight 2 to 4 kg max", "options": ""},
                    {"id": "A05", "value": {"note": "tbd"}, "source": "Page 1", "quote": "Contrast unknown", "options": ""},
                ],
            },
            attrs,
            doc=doc,
        )
        by_id = {r.attr_id: r for r in spec_res.rows}
        self.assertEqual((by_id["A01"].value, by_id["A01"].review), (6, "auto"))
        self.assertEqual((by_id["A02"].value, by_id["A02"].review), ("100 to 240", "auto"))
        self.assertEqual((by_id["A03"].value, by_id["A03"].review), (5000, "auto"))
        # Ambiguous/non-numeric JSON goes to Pending with original JSON text preserved.
        self.assertEqual(by_id["A04"].review, "pending")
        self.assertIn('"typ"', str(by_id["A04"].value))
        self.assertEqual(by_id["A05"].review, "pending")
        self.assertIn("tbd", str(by_id["A05"].value))

        # Client validation also unwraps simple JSON and flags complex JSON.
        cli_res = validate_client(
            {
                "reference_model": "",
                "no_requirements": False,
                "rows": [
                    {"id": "A01", "value": '{"min": 6}', "value2": "", "priority": "Mandatory", "client_wording": "Battery 6 hours", "confidence": "High", "note": ""},
                    {"id": "A02", "value": {"low": 100, "high": 240}, "value2": "", "priority": "Important", "client_wording": "AC 100 to 240 V", "confidence": "High", "note": ""},
                    {"id": "A04", "value": '{"a": 1, "b": 2}', "value2": "", "priority": "Important", "client_wording": "Weight 2 kg", "confidence": "High", "note": ""},
                ],
            },
            attrs,
            doc,
            [],
        )
        c_by_id = {r.attr_id: r for r in cli_res.rows}
        self.assertEqual((c_by_id["A01"].value, c_by_id["A01"].flags), (6, []))
        self.assertEqual((c_by_id["A02"].value, c_by_id["A02"].value2, c_by_id["A02"].flags), (100, 240, []))
        self.assertTrue(c_by_id["A04"].flags)


if __name__ == "__main__":
    unittest.main()
