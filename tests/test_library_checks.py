"""Tests for Library checks, mechanical fixes, reference matching, and keyword filtering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openpyxl

from compliance_agent.domain import LibraryCheckRow
from compliance_agent.validate.keywords import BadOutput, parse_ai_json, tokens
from compliance_agent.validate.library_checks import (
    NONE,
    filter_suggested_keywords,
    fix_text,
    keyword_targets,
    parse_fix,
    reference_labels,
    run_checks,
    split_fix_line,
    unmatched_reference,
)
from compliance_agent.validate.quotes import DocText


def _row(
    attr_id: str,
    name: str,
    check_type: str = "MIN",
    priority: str = "Important",
    unit: str = "inch",
    keywords: str = "screen; inch*",
    mapping: str = "",
    evidence: str = "Screen size: 75 inch",
    origin: str = "client",
) -> LibraryCheckRow:
    return LibraryCheckRow(
        attr_id=attr_id,
        section="Display",
        letter="A",
        name=name,
        unit=unit,
        check_type=check_type,
        default_priority=priority,
        look_for=f"{name} as stated",
        keywords=keywords,
        exclude="",
        mapping=mapping,
        evidence=evidence,
        origin=origin,
    )


class TestLibraryChecks(unittest.TestCase):
    def test_parse_ai_json_tolerates_prose_and_rejects_missing_object(self) -> None:
        self.assertEqual(parse_ai_json('```json\n{"rows": []}\n```'), {"rows": []})
        with self.assertRaises(BadOutput):
            parse_ai_json("no braces here")

    def test_split_and_parse_fix_all_separators_and_validation(self) -> None:
        self.assertEqual(split_fix_line("Keywords: a; 16:9"), ("Keywords", "a; 16:9"))
        self.assertEqual(split_fix_line("Check → MAX"), ("Check", "MAX"))
        self.assertEqual(split_fix_line("Check -> MIN"), ("Check", "MIN"))
        self.assertEqual(split_fix_line("Priority => Optional"), ("Priority", "Optional"))
        self.assertEqual(split_fix_line("Unit = (none)"), ("Unit", NONE))

        edits, bad = parse_fix("Check -> max\nPriority: optional\nUnit = (none)")
        self.assertEqual(bad, [])
        self.assertEqual(
            edits,
            [("check_type", "MAX"), ("default_priority", "Optional"), ("unit", "")],
        )

        edits_bad, bad_msgs = parse_fix("Colour -> red\nPriority: Mandatory\nNoSeparator")
        self.assertEqual(edits_bad, [])
        self.assertEqual(len(bad_msgs), 3)

    def test_checks_and_mechanical_suggestions(self) -> None:
        spec = "Screen size: 75 inch\nA2 Contrast ratio 3000:1\nResolution: 3840 x 2160\nAnti-glare 7H glass"
        sheet = "Screen size: 75 inch\nWeight: 45 kg\nBrightness: 400 cd/m2\nBluetooth 5.2\nOperating system: Android 14"
        rows = [
            _row("SB-A01", "Screen size", "MIN", "Important", "inch", "screen; size", "", "Screen size: 75 inch", "client"),
            _row("SB-A02", "Weight", "MIN", "Optional", "kg", "weight", "", "Weight: 45 kg", "datasheet"),
            _row("SB-A03", "Brightness", "MAX", "Important", "cd/m2", "brightness", "", "Brightness: 400 cd/m2", "datasheet"),
            _row("SB-A04", "Panel resolution", "MIN", "Important", "", "resolution", "", "Resolution: 3840 x 2160", "client"),
            _row("SB-A05", "Operating system", "CONTAINS", "Important", "version", "android", "", "Operating system: Android 14", "datasheet"),
            _row("SB-A06", "Bluetooth version", "MIN", "Mandatory", "version", "bluetooth", "", "Bluetooth 5.2", "datasheet"),
            _row("SB-A07", "Touch points", "MIN", "Important", "count", "touch", "", "Touch points: 99", "datasheet"),
            _row("SB-A08", "Contrast ratio", "MIN", "Important", "ratio", "contrast; x", "", "3000:1", "client"),
            _row("SB-A09", "Screen size", "MIN", "Important", "inch", "", "", "", "typical"),
        ]
        gaps = run_checks(rows, [spec], DocText(spec), DocText(sheet), [tokens(sheet)])

        by_id = {r.attr_id: r for r in rows}
        self.assertEqual(by_id["SB-A01"].flags, [])
        self.assertEqual(fix_text(by_id["SB-A02"].fix), "Check → MAX")
        self.assertEqual(fix_text(by_id["SB-A03"].fix), "Check → MIN")
        self.assertEqual(fix_text(by_id["SB-A04"].fix), "Unit → lines (vertical)")
        self.assertEqual(fix_text(by_id["SB-A05"].fix), "Unit → (none)")
        self.assertIn(("default_priority", "Important"), by_id["SB-A06"].fix)
        self.assertTrue(any("no mapping" in f for f in by_id["SB-A06"].flags))
        self.assertTrue(any("not found" in f for f in by_id["SB-A07"].flags))
        self.assertEqual(by_id["SB-A07"].fix, [])
        # Value-only table evidence ("3000:1") gets line context ("A2 Contrast ratio 3000:1")
        self.assertEqual(fix_text(by_id["SB-A08"].fix), "Keywords → contrast")
        self.assertTrue(any("same attribute name as SB-A01" in f for f in by_id["SB-A09"].flags))
        self.assertTrue(any("Anti-glare 7H glass" in line for _pg, line in gaps))
        self.assertFalse(any("Contrast ratio" in line for _pg, line in gaps))

    def test_reference_labels_and_keyword_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ref_dir = Path(tmp) / "ref"
            ref_dir.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["Screen size", "75"])
            ws.append(["Acoustic echo cancellation", "Required"])
            ws.append(["=SUM(A1:A2)", "X"])
            wb.save(ref_dir / "old_sheet.xlsx")
            wb.close()

            labels = reference_labels(ref_dir)
            r1 = _row("SB-A01", "Screen size", keywords="screen; size", origin="datasheet", evidence="Display 75 inch screen")
            r2 = _row("SB-B01", "Speaker power", keywords="audio", origin="client", evidence="Speaker 20W")
            sheet_txt = "Display 75 inch screen\nSpeakers: 2 x 20 W"
            run_checks([r1, r2], [], None, DocText(sheet_txt), [tokens(sheet_txt)])

            unmatched = unmatched_reference(labels, [r1, r2])
            self.assertEqual(unmatched, [("old_sheet.xlsx", "Acoustic echo cancellation")])

            targets = keyword_targets([r1, r2])
            self.assertEqual([t[0].attr_id for t in targets], ["SB-B01"])
            kept, rejected = filter_suggested_keywords(
                [r1, r2],
                targets,
                [{"id": "SB-B01", "keywords": ["Speakers", "soundbar", "audio", "a"]}],
                [(Path("Alpha.pdf"), sheet_txt)],
            )
            self.assertEqual((kept, rejected), (1, 3))
            self.assertEqual(fix_text(r2.fix), "Keywords → audio; Speakers")

    def test_t06_multi_unit_library_check_and_prompt_rule(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        prompt = build_library_prompt("Projector")
        self.assertIn("NEVER combine two different measurements or units", prompt)
        self.assertIn("Mains frequency", prompt)

        rows = [
            _row("PR-A01", "Power supply", "COVERS", "Important", "V / Hz", "voltage", "", "AC 100-240 V, 50/60 Hz", "client"),
            _row("PR-A02", "Input voltage and frequency", "COVERS", "Important", "V", "voltage", "", "AC 100-240 V, 50/60 Hz", "client"),
            _row("PR-A03", "Operating environment", "COVERS", "Optional", "°C, %RH", "temp", "", "0 to 40 C, 20 to 80 %", "datasheet"),
            _row("PR-A04", "General spec", "MAX", "Optional", "W, dB", "power", "", "100 W, 30 dB", "datasheet"),
            # Valid single attributes that must NOT be flagged:
            _row("PR-A05", "Input voltage", "COVERS", "Important", "V", "voltage; ac", "", "AC 100-240 V, 50/60 Hz", "client"),
            _row("PR-A06", "Brightness", "MIN", "Important", "cd/m²", "brightness", "", "Brightness: 400 cd/m2", "datasheet"),
            _row("PR-A07", "Luminous efficacy", "MIN", "Optional", "lm/W", "efficacy", "", "120 lm/W", "datasheet"),
        ]
        doc = "AC 100-240 V, 50/60 Hz\n0 to 40 C, 20 to 80 %\n100 W, 30 dB\nBrightness: 400 cd/m2\n120 lm/W"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        for bad_id in ("PR-A01", "PR-A02", "PR-A03", "PR-A04"):
            self.assertTrue(
                any("split into two separate attributes" in f for f in by_id[bad_id].flags),
                msg=f"{bad_id} flags={by_id[bad_id].flags}",
            )
        for ok_id in ("PR-A05", "PR-A06", "PR-A07"):
            self.assertFalse(
                any("split into two separate attributes" in f for f in by_id[ok_id].flags),
                msg=f"{ok_id} unexpectedly flagged: {by_id[ok_id].flags}",
            )

    def test_t06_u01_covers_split_flag_and_prompt_rule(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        prompt = build_library_prompt("Projector")
        self.assertIn("ALWAYS ONE COVERS row holding both ends", prompt)
        self.assertIn('NEVER split a COVERS range into "lower limit" / "upper limit"', prompt)

        rows = [
            _row("PR-A01", "Input voltage lower limit", "COVERS", "Important", "V", "voltage", "", "AC 100-240 V", "client"),
            _row("PR-A02", "Throw ratio minimum", "MAX", "Optional", "ratio", "throw", "", "Throw ratio 1.2 - 1.8", "datasheet"),
            _row("PR-A03", "Input voltage", "COVERS", "Important", "V", "voltage", "", "AC 100-240 V", "client"),
        ]
        doc = "AC 100-240 V\nThrow ratio 1.2 - 1.8"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        self.assertTrue(any("must be ONE row holding both ends" in f for f in by_id["PR-A01"].flags))
        self.assertFalse(any("must be ONE row holding both ends" in f for f in by_id["PR-A02"].flags))
        self.assertFalse(any("must be ONE row holding both ends" in f for f in by_id["PR-A03"].flags))

    def test_u02_horizontal_resolution_skips_vertical_lines_suggestion(self) -> None:
        rows = [
            _row("PR-A01", "Native resolution horizontal", "MIN", "Important", "pixels", "resolution", "", "Native resolution: 1920 x 1080", "client"),
            _row("PR-A02", "Panel resolution width", "MIN", "Important", "pixels", "resolution", "", "3840 x 2160", "datasheet"),
            _row("PR-A03", "Panel resolution", "MIN", "Important", "", "resolution", "", "Resolution: 3840 x 2160", "client"),
        ]
        doc = "Native resolution: 1920 x 1080\n3840 x 2160"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        for hid in ("PR-A01", "PR-A02"):
            self.assertFalse(any("vertical lines" in f for f in by_id[hid].flags))
            self.assertNotIn(("unit", "lines (vertical)"), by_id[hid].fix)
        self.assertEqual(fix_text(by_id["PR-A03"].fix), "Unit → lines (vertical)")

    def test_u06_split_combined_row_preserves_qualifiers(self) -> None:
        from compliance_agent.validate.library_checks import split_combined_row

        out_vf = split_combined_row(
            _row("PR-A01", "Output voltage and frequency", "COVERS", "Important", "V / Hz", "output", "", "230 V, 50 Hz", "datasheet")
        )
        assert out_vf is not None
        self.assertEqual([(r.name, r.unit) for r in out_vf], [("Output voltage", "V"), ("Output frequency", "Hz")])

        non_op = split_combined_row(
            _row("PR-A02", "Non-operating temperature and humidity", "COVERS", "Optional", "°C / %", "non-operating", "", "-20 to 60 C, 10 to 90 %", "datasheet")
        )
        assert non_op is not None
        self.assertEqual(
            [(r.name, r.unit) for r in non_op],
            [("Non-operating temperature", "°C"), ("Non-operating humidity", "%")],
        )
        # 'operating' must not appear in Non-operating's exclude because 'Non-operating' tokenizes to 'non' + 'operating'.
        self.assertNotIn("operating", non_op[0].exclude.casefold())
        self.assertNotIn("operating", non_op[1].exclude.casefold())

        stor = split_combined_row(
            _row("PR-A03", "Storage temperature and humidity", "COVERS", "Optional", "°C / %", "storage", "", "-20 to 60 C", "datasheet")
        )
        assert stor is not None
        self.assertEqual([(r.name, r.unit) for r in stor], [("Storage temperature", "°C"), ("Storage humidity", "%")])

        pwr = split_combined_row(
            _row("PR-A04", "Power supply", "COVERS", "Important", "V / Hz", "power", "", "100-240 V, 50/60 Hz", "client")
        )
        assert pwr is not None
        self.assertEqual([(r.name, r.unit) for r in pwr], [("Input voltage", "V"), ("Mains frequency", "Hz")])

    def test_v02_reversed_range_bound_direction_flagged_and_prompt_updated(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        prompt = build_library_prompt("Projector")
        self.assertNotIn("or throw ratio min/max) use two MIN/MAX rows", prompt)
        self.assertIn("minimum) MUST use MAX", prompt)
        self.assertIn("maximum) MUST use MIN", prompt)

        rows = [
            _row("PR-B01", "Throw ratio minimum", "MIN", "Optional", "ratio", "throw ratio min", "", "Throw ratio: 1.4", "client"),
            _row("PR-B02", "Throw ratio maximum", "MAX", "Optional", "ratio", "throw ratio max", "", "Throw ratio: 1.6", "client"),
            _row("PR-B03", "Zoom minimum", "MAX", "Optional", "ratio", "zoom min", "", "Zoom: 1.2", "client"),
            _row("PR-B04", "Zoom maximum", "MIN", "Optional", "ratio", "zoom max", "", "Zoom: 1.8", "client"),
        ]
        doc = "Throw ratio: 1.4\nThrow ratio: 1.6\nZoom: 1.2\nZoom: 1.8"
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        self.assertEqual(fix_text(by_id["PR-B01"].fix), "Check → MAX")
        self.assertEqual(fix_text(by_id["PR-B02"].fix), "Check → MIN")
        self.assertIsNone(by_id["PR-B03"].fix or None)
        self.assertIsNone(by_id["PR-B04"].fix or None)

    def test_v05_covers_value_from_to_duplicate_guard_and_split_qualifiers(self) -> None:
        from compliance_agent.validate.library_checks import (
            covers_bound_base,
            merge_split_covers_rows,
            split_combined_row,
        )

        self.assertEqual(covers_bound_base("Operating temperature minimum value"), ("Operating temperature", "low"))
        self.assertEqual(covers_bound_base("Operating temperature maximum value"), ("Operating temperature", "high"))
        self.assertEqual(covers_bound_base("Input voltage (from)"), ("Input voltage", "low"))
        self.assertEqual(covers_bound_base("Input voltage (to)"), ("Input voltage", "high"))

        # Merging a split pair when plain "Input voltage" COVERS already exists must not create a duplicate.
        rows = [
            _row("PR-A01", "Input voltage", "COVERS", "Important", "V", "voltage", "", "100-240 V", "client"),
            _row("PR-A02", "Input voltage minimum value", "COVERS", "Important", "V", "voltage", "", "100-240 V", "datasheet"),
            _row("PR-A03", "Input voltage maximum value", "COVERS", "Important", "V", "voltage", "", "100-240 V", "datasheet"),
            _row("PR-A04", "Operating temperature (from)", "COVERS", "Optional", "°C", "temp", "", "0 to 40 C", "datasheet"),
            _row("PR-A05", "Operating temperature (to)", "COVERS", "Optional", "°C", "temp", "", "0 to 40 C", "datasheet"),
        ]
        merged, notes = merge_split_covers_rows(rows)
        self.assertEqual([(r.name, r.check_type) for r in merged], [("Input voltage", "COVERS"), ("Operating temperature", "COVERS")])
        self.assertEqual(len(notes), 2)

        # Arbitrary leading qualifier ("UPS bypass") is preserved when splitting a combined row.
        ups = split_combined_row(
            _row("PR-A06", "UPS bypass voltage and frequency", "COVERS", "Important", "V / Hz", "bypass", "", "230 V / 50 Hz", "client")
        )
        assert ups is not None
        self.assertEqual([(r.name, r.unit) for r in ups], [("UPS bypass voltage", "V"), ("UPS bypass frequency", "Hz")])

    def test_x07_res_unit_skips_length_units_and_3d_dimensions(self) -> None:
        rows = [
            _row("PR-H01", "Height", "MAX", "Optional", "mm", "height; 120", "", "Dimensions: 405 x 120 x 340 mm", "datasheet"),
            _row("PR-D01", "Depth", "MAX", "Optional", "mm", "depth; 340", "", "Dimensions: 405 x 120 x 340 mm", "datasheet"),
            _row("PR-S01", "Cabinet size", "MAX", "Optional", "cm", "cabinet; 1200", "", "Size: 1200 x 800 cm", "datasheet"),
            _row("PR-W01", "Screen width", "MIN", "Optional", "inch", "width; 1200", "", "Area: 1200 x 800", "datasheet"),
            _row("PR-L01", "Throw distance", "MIN", "Optional", "m", "distance; 1200", "", "Range: 1200 x 800", "datasheet"),
            _row("PR-X01", "Chassis dimensions", "MAX", "Optional", "", "dimensions; 405", "", "405 x 120 x 340", "datasheet"),
            _row("PR-R01", "Native resolution", "MIN", "Important", "px", "resolution; 2160", "", "Native resolution: 3840 x 2160", "client"),
        ]
        doc = "\n".join(r.evidence for r in rows)
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        for aid in ("PR-H01", "PR-D01", "PR-S01", "PR-W01", "PR-L01", "PR-X01"):
            kinds = [k for k, _ in by_id[aid].issues]
            self.assertNotIn("res_unit", kinds, msg=aid)
            self.assertNotIn("lines (vertical)", fix_text(by_id[aid].fix) or "", msg=aid)

        # Positive control: pixel resolution attribute with W x H evidence still gets lines (vertical).
        self.assertIn("res_unit", [k for k, _ in by_id["PR-R01"].issues])
        self.assertIn("Unit → lines (vertical)", fix_text(by_id["PR-R01"].fix) or "")

    def test_z01_kw_broad_keeps_name_words_and_drops_generic_words(self) -> None:
        from compliance_agent.llm.prompts import build_library_prompt

        prompt = build_library_prompt("Endpoint Security")
        for g in ("endpoint", "protection", "support", "device", "management", "security", "technical"):
            self.assertIn(g, prompt.lower(), msg=g)

        rows = [
            _row(
                "ES-A01",
                "Virus protection",
                "YESNO",
                "Important",
                "",
                "virus*; protection; real-time; detection",
                "",
                "Real-time virus protection detection engine",
                "client",
            ),
            _row(
                "ES-A02",
                "Malware protection",
                "YESNO",
                "Important",
                "",
                "malware; protection; anti-malware; real-time",
                "",
                "Real-time anti-malware malware protection",
                "client",
            ),
            _row(
                "ES-A03",
                "Windows ransomware rollback",
                "YESNO",
                "Important",
                "",
                "ransomware; rollback; restore; recovery",
                "",
                "Windows ransomware rollback restore and recovery",
                "client",
            ),
            _row(
                "ES-A04",
                "SSID count per AP",
                "MIN",
                "Important",
                "count",
                "SSID; WLAN; BSSID; access point",
                "",
                "Supports 16 SSID per AP on WLAN BSSID",
                "client",
            ),
            _row(
                "ES-A05",
                "Endpoint security",
                "YESNO",
                "Important",
                "",
                "endpoint; security",
                "",
                "Endpoint security management support platform",
                "client",
            ),
            # Additional rows whose evidence shares those terms so kw_broad (>=3 other rows) triggers.
            _row("ES-B01", "Cloud scan", "YESNO", "Optional", "", "cloud scan", "", "Cloud scan blocks virus and malware and ransomware on endpoint protection device with SSID", "datasheet"),
            _row("ES-B02", "Heuristic block", "YESNO", "Optional", "", "heuristic", "", "Heuristic blocks virus and malware and ransomware endpoint protection management SSID", "datasheet"),
            _row("ES-B03", "Behavior monitor", "YESNO", "Optional", "", "behavior", "", "Behavior monitor stops virus malware ransomware security protection endpoint SSID", "datasheet"),
        ]
        doc = "\n".join(r.evidence for r in rows)
        run_checks(rows, [doc], DocText(doc), DocText(doc), [tokens(doc)])
        by_id = {r.attr_id: r for r in rows}

        def kw_fix(aid: str) -> str:
            for field, val in by_id[aid].fix:
                if field == "keywords":
                    return val
            return ""

        fix_virus = kw_fix("ES-A01")
        self.assertEqual(fix_virus.lower(), "virus*; real-time; detection")

        fix_malware = kw_fix("ES-A02")
        self.assertEqual(fix_malware.lower(), "malware; anti-malware; real-time")

        # Broad name words remain protected rather than stripped; generic-only row keeps no destructive fix.
        self.assertEqual(kw_fix("ES-A03"), "")
        self.assertTrue(any(k == "kw_broad" for k, _ in by_id["ES-A03"].issues))
        self.assertEqual(kw_fix("ES-A04"), "")
        self.assertTrue(any(k == "kw_broad" for k, _ in by_id["ES-A04"].issues))
        self.assertEqual(kw_fix("ES-A05"), "")

    def test_aa02_flags_min_max_row_mixing_maximum_and_recommended(self) -> None:
        mixed = _row(
            "WF-C01",
            "Associated client capacity",
            "MIN",
            "Important",
            "clients",
            "client*; concurrent",
            "",
            "Concurrent clients: 512 max / 100 recommended",
            "client",
        )
        mixed.look_for = "Maximum or recommended concurrent client capacity"

        ok = _row(
            "WF-C02",
            "Maximum client capacity",
            "MIN",
            "Important",
            "clients",
            "client*; max*",
            "",
            "Maximum clients: 512",
            "client",
        )
        ok.look_for = "Maximum number of associated clients per AP"

        doc = "\n".join(r.evidence for r in (mixed, ok))
        run_checks([mixed, ok], [doc], DocText(doc), DocText(doc), [tokens(doc)])

        self.assertTrue(any(k == "max_vs_rec" for k, _ in mixed.issues), msg=mixed.issues)
        self.assertFalse(any(k == "max_vs_rec" for k, _ in ok.issues), msg=ok.issues)

    def test_cc05_max_vs_rec_allows_exclusions_and_explicit_names(self) -> None:
        excl1 = _row("WF-D01", "Client capacity", "MIN", "Important", "clients", "client*; max*", "", "Max 512 clients", "client")
        excl1.look_for = "Take the maximum; do not substitute the recommended figure."

        excl2 = _row("WF-D02", "Active power", "MAX", "Important", "W", "power; watt*", "", "Maximum 60 W", "datasheet")
        excl2.look_for = "Take the maximum power, instead of typical idle consumption."

        named_max = _row("WF-D03", "Maximum concurrent clients", "MIN", "Important", "clients", "client*; max*", "", "512 max", "client")
        named_max.look_for = "Maximum (or recommended if maximum unavailable)"

        named_rec = _row("WF-D04", "Recommended bandwidth", "MIN", "Optional", "Mbps", "bandwidth", "", "Recommended 100 Mbps", "client")
        named_rec.look_for = "Recommended figure or maximum supported"

        still_mixed = _row("WF-D05", "Concurrent sessions", "MIN", "Important", "sessions", "session*", "", "Sessions 512", "client")
        still_mixed.look_for = "Use maximum or recommended concurrent sessions"

        doc = "\n".join(r.evidence for r in (excl1, excl2, named_max, named_rec, still_mixed))
        run_checks([excl1, excl2, named_max, named_rec, still_mixed], [doc], DocText(doc), DocText(doc), [tokens(doc)])

        for row in (excl1, excl2, named_max, named_rec):
            self.assertFalse(any(k == "max_vs_rec" for k, _ in row.issues), msg=(row.attr_id, row.issues))
        self.assertTrue(any(k == "max_vs_rec" for k, _ in still_mixed.issues), msg=still_mixed.issues)

    def test_dd05_flags_duplicate_property_differing_only_in_brackets(self) -> None:
        r1 = _row("PW-01", "Power supply capacity", "MIN", "Important", "W", "power; watt*", "", "1800 W", "client")
        r2 = _row(
            "PW-02",
            "Power supply capacity (larger rack)",
            "MIN",
            "Important",
            "W",
            "power; watt*",
            "",
            "2500 W for the larger rack",
            "client",
        )
        r3_diff_check = _row(
            "PW-03",
            "Power supply capacity (maximum)",
            "MAX",
            "Optional",
            "W",
            "power; watt*",
            "",
            "Max 2500 W",
            "client",
        )
        r4_diff_unit = _row(
            "PW-04",
            "Power supply capacity (current)",
            "MIN",
            "Optional",
            "A",
            "power; amp*",
            "",
            "16 A",
            "client",
        )
        doc = "\n".join(r.evidence for r in (r1, r2, r3_diff_check, r4_diff_unit))
        run_checks([r1, r2, r3_diff_check, r4_diff_unit], [doc], DocText(doc), DocText(doc), [tokens(doc)])

        self.assertTrue(any(k == "dup_bracket" for k, _ in r2.issues), msg=r2.issues)
        self.assertFalse(any(k == "dup_bracket" for k, _ in r1.issues), msg=r1.issues)
        self.assertFalse(any(k == "dup_bracket" for k, _ in r3_diff_check.issues), msg=r3_diff_check.issues)
        self.assertFalse(any(k == "dup_bracket" for k, _ in r4_diff_unit.issues), msg=r4_diff_unit.issues)


if __name__ == "__main__":
    unittest.main()
