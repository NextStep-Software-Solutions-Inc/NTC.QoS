#!/usr/bin/env python3
"""Unit tests for scripts/transform_geojson_ra12000.py and cross-file SQL constant parity."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import Polygon, mapping

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import transform_geojson_ra12000 as mod  # noqa: E402


def _make_box(x_offset: float) -> Polygon:
    return Polygon([
        (x_offset, 0.0),
        (x_offset + 1.0, 0.0),
        (x_offset + 1.0, 1.0),
        (x_offset, 1.0),
        (x_offset, 0.0),
    ])


def _make_synthetic_geoms() -> dict[str, Polygon]:
    return {
        code: _make_box(float(idx * 2))
        for idx, code in enumerate(mod.ALL_WATCHED_PROVINCES)
    }


def _make_psa_2020_province_props() -> dict[str, dict]:
    """Synthetic province properties using the exact PSA 2020 HUC-excluded baselines."""
    return {
        # NIR provinces (sum w/o Bacolod: total=4,159,557, hhpop=4,142,000, hhcnt=990,000)
        "PH06045": {"AREA_SQKM": 7802.5, "TOTAL_POPN": "2,623,172", "HHOLD_POPN": "2612000", "HHOLD_CNT": 620000},
        "PH07046": {"AREA_SQKM": 5385.5, "TOTAL_POPN": 1432990, "HHOLD_POPN": 1427000, "HHOLD_CNT": "345,000"},
        "PH07061": {"AREA_SQKM": 337.5, "TOTAL_POP": "103,395", "HHOLD_POPN": 103000, "HHOLD_CNT": 25000},
        # Region VII remaining provinces (sum w/o HUCs: total=4,719,714, hhpop=4,700,000, hhcnt=1,120,000)
        "PH07012": {"AREA_SQKM": 4820.9, "TOTAL_POPN": 1394329, "HHOLD_POPN": 1390000, "HHOLD_CNT": 330000},
        "PH07022": {"AREA_SQKM": 4943.7, "TOTAL_POPN": "3,325,385", "HHOLD_POPN": "3,310,000", "HHOLD_CNT": "790,000"},
        # Region VI remaining provinces (sum w/o Iloilo City: total=4,273,142, hhpop=4,260,000, hhcnt=1,010,000)
        "PH06004": {"AREA_SQKM": 1821.4, "TOTAL_POPN": 615475, "HHOLD_POPN": 613000, "HHOLD_CNT": 145000},
        "PH06006": {"AREA_SQKM": 2729.2, "TOTAL_POPN": 612974, "HHOLD_POPN": 611000, "HHOLD_CNT": 144000},
        "PH06019": {"AREA_SQKM": 2594.6, "TOTAL_POPN": 804952, "HHOLD_POPN": 802000, "HHOLD_CNT": 191000},
        "PH06030": {"AREA_SQKM": 5000.8, "TOTAL_POPN": "2,051,899", "HHOLD_POPN": 2046000, "HHOLD_CNT": 485000},
        "PH06079": {"AREA_SQKM": 604.6, "TOTAL_POPN": 187842, "HHOLD_POPN": 188000, "HHOLD_CNT": 45000},
    }


def _write_region_geojson(path: Path, features: list[dict]) -> None:
    lines = [
        '{\n',
        '"type": "FeatureCollection",\n',
        '"name": "Regionbdry",\n',
        '"features": [\n',
    ]
    for i, feat in enumerate(features):
        suffix = ",\n" if i < len(features) - 1 else "\n"
        lines.append(json.dumps(feat, ensure_ascii=False) + suffix)
    lines.extend([']\n', '}\n'])
    path.write_text("".join(lines), encoding="utf-8")


def _read_geojson_features(path: Path) -> dict[str, dict]:
    features = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line_s = line.strip()
        if line_s.startswith('{"type": "Feature"'):
            feat = json.loads(line_s.rstrip(","))
            features[feat["properties"]["ADM1_PCODE"]] = feat
    return features


class TestParseAndExtractPopulation(unittest.TestCase):
    def test_parse_pop_int_valid_variants(self):
        self.assertEqual(mod.parse_pop_int(2623172), 2623172)
        self.assertEqual(mod.parse_pop_int(" 2,623,172 "), 2623172)
        self.assertEqual(mod.parse_pop_int("457626"), 457626)
        self.assertEqual(mod.parse_pop_int(100.0), 100)

    def test_parse_pop_int_none_variants(self):
        self.assertIsNone(mod.parse_pop_int(None))
        self.assertIsNone(mod.parse_pop_int(""))
        self.assertIsNone(mod.parse_pop_int("   "))
        self.assertIsNone(mod.parse_pop_int(True))
        self.assertIsNone(mod.parse_pop_int(False))

    def test_parse_pop_int_invalid_raises(self):
        with self.assertRaises(ValueError):
            mod.parse_pop_int(12.5)
        with self.assertRaises(ValueError):
            mod.parse_pop_int(["123"])
        with self.assertRaises(ValueError):
            mod.parse_pop_int("not-a-number")

    def test_extract_province_population_precedence_and_fallback(self):
        both = {"TOTAL_POPN": "1,000", "TOTAL_POP": "999", "HHOLD_POPN": 950, "HHOLD_CNT": "200"}
        self.assertEqual(mod.extract_province_population(both), (1000, 950, 200))

        fallback_missing = {"TOTAL_POP": "1,234", "HHOLD_POPN": "1,200", "HHOLD_CNT": 300}
        self.assertEqual(mod.extract_province_population(fallback_missing), (1234, 1200, 300))

        fallback_none = {"TOTAL_POPN": None, "TOTAL_POP": 456, "HHOLD_POPN": None, "HHOLD_CNT": None}
        self.assertEqual(mod.extract_province_population(fallback_none), (456, None, None))

        fallback_blank = {"TOTAL_POPN": "   ", "TOTAL_POP": "789", "HHOLD_POPN": "", "HHOLD_CNT": " "}
        self.assertEqual(mod.extract_province_population(fallback_blank), (789, None, None))

        empty = {"ADM2_PCODE": "PH06045"}
        self.assertEqual(mod.extract_province_population(empty), (None, None, None))


class TestAggregateRegionPopulation(unittest.TestCase):
    def test_aggregates_mixed_int_and_string_values(self):
        props = {
            "PH06045": {"TOTAL_POPN": "2,623,172", "HHOLD_POPN": 2612000, "HHOLD_CNT": "620,000"},
            "PH07046": {"TOTAL_POPN": 1432990, "HHOLD_POPN": "1,427,000", "HHOLD_CNT": 345000},
            "PH07061": {"TOTAL_POP": "103,395", "HHOLD_POPN": 103000, "HHOLD_CNT": 25000},
        }
        result = mod.aggregate_region_population(props, ("PH06045", "PH07046", "PH07061"))
        self.assertEqual(result, {"total_pop": 4159557, "hhold_pop": 4142000, "hhold_cnt": 990000})

    def test_returns_none_when_all_metrics_missing(self):
        props = {
            "PH07012": {"AREA_SQKM": 4820.9},
            "PH07022": {"AREA_SQKM": 4943.7},
        }
        self.assertIsNone(mod.aggregate_region_population(props, ("PH07012", "PH07022")))

    def test_supports_subset_of_metrics(self):
        props = {
            "PH07012": {"TOTAL_POPN": 100},
            "PH07022": {"TOTAL_POP": "250"},
        }
        self.assertEqual(mod.aggregate_region_population(props, ("PH07012", "PH07022")), {"total_pop": 350})

    def test_raises_on_partial_metric_with_missing_and_present_codes(self):
        props = {
            "PH06045": {"TOTAL_POPN": 100, "HHOLD_POPN": 90, "HHOLD_CNT": 20},
            "PH07046": {"TOTAL_POPN": 200, "HHOLD_CNT": 40},
            "PH07061": {"TOTAL_POPN": 50, "HHOLD_POPN": 45, "HHOLD_CNT": 10},
        }
        with self.assertRaises(ValueError) as ctx:
            mod.aggregate_region_population(props, ("PH06045", "PH07046", "PH07061"))
        msg = str(ctx.exception)
        self.assertIn("hhold_pop", msg)
        self.assertIn("PH07046", msg)
        self.assertIn("PH06045", msg)
        self.assertIn("PH07061", msg)


class TestApplyHucPopulationAdjustments(unittest.TestCase):
    def setUp(self):
        self.props = _make_psa_2020_province_props()
        self.nir_pop = mod.aggregate_region_population(self.props, mod.NIR_PROVINCE_CODES)
        self.r7_pop = mod.aggregate_region_population(self.props, mod.R7_REMAINING_CODES)
        self.r6_pop = mod.aggregate_region_population(self.props, mod.R6_REMAINING_CODES)
        adj = mod.HUC_POPULATION_ADJUSTMENTS
        self.legacy_r6 = (
            self.r6_pop["total_pop"] + 2623172 + adj["PH06"]["total_pop"] + adj["PH18"]["total_pop"],
            self.r6_pop["hhold_pop"] + 2612000 + adj["PH06"]["hhold_pop"] + adj["PH18"]["hhold_pop"],
            self.r6_pop["hhold_cnt"] + 620000 + adj["PH06"]["hhold_cnt"] + adj["PH18"]["hhold_cnt"],
        )
        self.legacy_r7 = (
            self.r7_pop["total_pop"] + 1432990 + 103395 + adj["PH07"]["total_pop"],
            self.r7_pop["hhold_pop"] + 1427000 + 103000 + adj["PH07"]["hhold_pop"],
            self.r7_pop["hhold_cnt"] + 345000 + 25000 + adj["PH07"]["hhold_cnt"],
        )

    def test_applies_adjustments_and_conserves_totals(self):
        old_region_pops = {"PH06": self.legacy_r6, "PH07": self.legacy_r7}
        applied_r6_nir, applied_r7 = mod.apply_huc_population_adjustments(
            old_region_pops, self.props, self.r6_pop, self.r7_pop, self.nir_pop
        )
        self.assertEqual(applied_r6_nir, ["TotalPop", "HouseholdPop", "HouseholdCount"])
        self.assertEqual(applied_r7, ["TotalPop", "HouseholdPop", "HouseholdCount"])
        for idx, (_, metric_key) in enumerate(mod.POPULATION_METRICS):
            self.assertEqual(
                self.r6_pop[metric_key] + self.r7_pop[metric_key] + self.nir_pop[metric_key],
                self.legacy_r6[idx] + self.legacy_r7[idx],
            )

    def test_skips_when_already_huc_inclusive(self):
        expected_nir = dict(self.nir_pop)
        expected_r6 = dict(self.r6_pop)
        expected_r7 = dict(self.r7_pop)
        old_region_pops = {
            "PH06": (
                self.r6_pop["total_pop"] + 2623172,
                self.r6_pop["hhold_pop"] + 2612000,
                self.r6_pop["hhold_cnt"] + 620000,
            ),
            "PH07": (
                self.r7_pop["total_pop"] + 1432990 + 103395,
                self.r7_pop["hhold_pop"] + 1427000 + 103000,
                self.r7_pop["hhold_cnt"] + 345000 + 25000,
            ),
        }
        applied_r6_nir, applied_r7 = mod.apply_huc_population_adjustments(
            old_region_pops, self.props, self.r6_pop, self.r7_pop, self.nir_pop
        )
        self.assertEqual(applied_r6_nir, [])
        self.assertEqual(applied_r7, [])
        self.assertEqual(self.nir_pop, expected_nir)
        self.assertEqual(self.r6_pop, expected_r6)
        self.assertEqual(self.r7_pop, expected_r7)

    def test_skips_when_delta_does_not_match(self):
        expected_nir = dict(self.nir_pop)
        old_region_pops = {
            "PH06": (self.legacy_r6[0] + 1, self.legacy_r6[1] + 1, self.legacy_r6[2] + 1),
            "PH07": (self.legacy_r7[0] - 1, self.legacy_r7[1] - 1, self.legacy_r7[2] - 1),
        }
        applied_r6_nir, applied_r7 = mod.apply_huc_population_adjustments(
            old_region_pops, self.props, self.r6_pop, self.r7_pop, self.nir_pop
        )
        self.assertEqual(applied_r6_nir, [])
        self.assertEqual(applied_r7, [])
        self.assertEqual(self.nir_pop, expected_nir)

    def test_noop_when_old_region_key_missing(self):
        expected_r7 = dict(self.r7_pop)
        applied_r6_nir, applied_r7 = mod.apply_huc_population_adjustments(
            {"PH07": self.legacy_r7}, self.props, self.r6_pop, self.r7_pop, self.nir_pop
        )
        self.assertEqual((applied_r6_nir, applied_r7), ([], []))
        self.assertEqual(self.r7_pop, expected_r7)

    def test_applies_selectively_per_metric(self):
        # Only TotalPop matches the exact HUC delta for PH06/NIR; PH07 matches only HouseholdCount
        old_region_pops = {
            "PH06": (self.legacy_r6[0], self.legacy_r6[1] + 5, self.legacy_r6[2] + 5),
            "PH07": (self.legacy_r7[0] + 5, self.legacy_r7[1] + 5, self.legacy_r7[2]),
        }
        orig_nir = dict(self.nir_pop)
        orig_r6 = dict(self.r6_pop)
        orig_r7 = dict(self.r7_pop)
        applied_r6_nir, applied_r7 = mod.apply_huc_population_adjustments(
            old_region_pops, self.props, self.r6_pop, self.r7_pop, self.nir_pop
        )
        self.assertEqual(applied_r6_nir, ["TotalPop"])
        self.assertEqual(applied_r7, ["HouseholdCount"])
        self.assertEqual(
            self.nir_pop["total_pop"],
            orig_nir["total_pop"] + mod.HUC_POPULATION_ADJUSTMENTS["PH18"]["total_pop"],
        )
        self.assertEqual(self.nir_pop["hhold_pop"], orig_nir["hhold_pop"])
        self.assertEqual(
            self.r6_pop["total_pop"],
            orig_r6["total_pop"] + mod.HUC_POPULATION_ADJUSTMENTS["PH06"]["total_pop"],
        )
        self.assertEqual(
            self.r7_pop["hhold_cnt"],
            orig_r7["hhold_cnt"] + mod.HUC_POPULATION_ADJUSTMENTS["PH07"]["hhold_cnt"],
        )


class TestProcessAdmin1Integration(unittest.TestCase):
    def test_raises_value_error_listing_missing_province_codes(self):
        geoms = _make_synthetic_geoms()
        props = _make_psa_2020_province_props()
        for code in mod.NIR_PROVINCE_CODES:
            props[code] = {"AREA_SQKM": props[code]["AREA_SQKM"]}

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src = tmp / "Regionbdry.geojson"
            dst = tmp / "out.geojson"
            _write_region_geojson(src, [
                {
                    "type": "Feature",
                    "properties": {
                        "ADM1_PCODE": "PH06",
                        "ADM1_EN": "Region VI",
                        "TOTAL_POPN": "7954723",
                        "HHOLD_POPN": "7924902",
                        "HHOLD_CNT": "1877249",
                    },
                    "geometry": mapping(_make_box(0.0)),
                },
                {
                    "type": "Feature",
                    "properties": {
                        "ADM1_PCODE": "PH07",
                        "ADM1_EN": "Region VII",
                        "TOTAL_POPN": "8081988",
                        "HHOLD_POPN": "8044349",
                        "HHOLD_CNT": "1961314",
                    },
                    "geometry": mapping(_make_box(2.0)),
                },
            ])

            with self.assertRaises(ValueError) as ctx:
                mod.process_admin1(src, dst, geoms, props)

        msg = str(ctx.exception)
        self.assertIn("nir=False", msg)
        for code in ("PH06045", "PH07046", "PH07061"):
            self.assertIn(code, msg)

    def test_end_to_end_reconciles_hucs_and_preserves_string_schema(self):
        geoms = _make_synthetic_geoms()
        props = _make_psa_2020_province_props()
        adj = mod.HUC_POPULATION_ADJUSTMENTS

        old_r6_total = 4273142 + 2623172 + adj["PH06"]["total_pop"] + adj["PH18"]["total_pop"]
        old_r6_hhpop = 4260000 + 2612000 + adj["PH06"]["hhold_pop"] + adj["PH18"]["hhold_pop"]
        old_r6_hhcnt = 1010000 + 620000 + adj["PH06"]["hhold_cnt"] + adj["PH18"]["hhold_cnt"]
        old_r7_total = 4719714 + 1432990 + 103395 + adj["PH07"]["total_pop"]
        old_r7_hhpop = 4700000 + 1427000 + 103000 + adj["PH07"]["hhold_pop"]
        old_r7_hhcnt = 1120000 + 345000 + 25000 + adj["PH07"]["hhold_cnt"]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src = tmp / "Regionbdry.geojson"
            dst = tmp / "out.geojson"
            _write_region_geojson(src, [
                {
                    "type": "Feature",
                    "properties": {
                        "ADM1_PCODE": "PH06",
                        "ADM1_EN": "Region VI",
                        "TOTAL_POPN": str(old_r6_total),
                        "HHOLD_POPN": str(old_r6_hhpop),
                        "HHOLD_CNT": str(old_r6_hhcnt),
                    },
                    "geometry": mapping(_make_box(0.0)),
                },
                {
                    "type": "Feature",
                    "properties": {
                        "ADM1_PCODE": "PH07",
                        "ADM1_EN": "Region VII",
                        "TOTAL_POPN": str(old_r7_total),
                        "HHOLD_POPN": str(old_r7_hhpop),
                        "HHOLD_CNT": str(old_r7_hhcnt),
                    },
                    "geometry": mapping(_make_box(2.0)),
                },
            ])

            mod.process_admin1(src, dst, geoms, props)
            result = _read_geojson_features(dst)

        self.assertEqual(set(result.keys()), {"PH06", "PH07", "PH18"})
        for code in ("PH06", "PH07", "PH18"):
            rprops = result[code]["properties"]
            self.assertIsInstance(rprops["TOTAL_POPN"], str)
            self.assertIsInstance(rprops["HHOLD_POPN"], str)
            self.assertIsInstance(rprops["HHOLD_CNT"], str)

        self.assertEqual(int(result["PH06"]["properties"]["TOTAL_POPN"]), 4273142 + adj["PH06"]["total_pop"])
        self.assertEqual(int(result["PH07"]["properties"]["TOTAL_POPN"]), 4719714 + adj["PH07"]["total_pop"])
        self.assertEqual(int(result["PH18"]["properties"]["TOTAL_POPN"]), 4159557 + adj["PH18"]["total_pop"])
        new_sum = sum(int(result[c]["properties"]["TOTAL_POPN"]) for c in ("PH06", "PH07", "PH18"))
        self.assertEqual(new_sum, old_r6_total + old_r7_total)


class TestSqlConstantParity(unittest.TestCase):
    def test_sql_and_python_census_constants_match(self):
        sql_path = SCRIPTS_DIR / "migrate_db_ra12000_nir.sql"
        sql_text = sql_path.read_text(encoding="utf-8")
        pattern = re.compile(r"^\s*(c_(?:baseline|huc)_\w+)\s+CONSTANT\s+INTEGER\s*:=\s*(\d+)\s*;", re.MULTILINE)
        sql_constants = {name: int(value) for name, value in pattern.findall(sql_text)}

        baselines = mod.CENSUS_CONFIG["huc_excluded_province_baselines"]
        adjustments = mod.CENSUS_CONFIG["huc_population_adjustments"]

        expected = {
            "c_baseline_neg_occ_pop": baselines["PH06045"],
            "c_baseline_iloilo_pop": baselines["PH06030"],
            "c_baseline_cebu_pop": baselines["PH07022"],
            "c_huc_nir_total_pop": adjustments["PH18"]["total_pop"],
            "c_huc_nir_hhold_pop": adjustments["PH18"]["hhold_pop"],
            "c_huc_nir_hhold_cnt": adjustments["PH18"]["hhold_cnt"],
            "c_huc_r6_total_pop": adjustments["PH06"]["total_pop"],
            "c_huc_r6_hhold_pop": adjustments["PH06"]["hhold_pop"],
            "c_huc_r6_hhold_cnt": adjustments["PH06"]["hhold_cnt"],
            "c_huc_r7_total_pop": adjustments["PH07"]["total_pop"],
            "c_huc_r7_hhold_pop": adjustments["PH07"]["hhold_pop"],
            "c_huc_r7_hhold_cnt": adjustments["PH07"]["hhold_cnt"],
        }
        self.assertEqual(sql_constants, expected)

    def test_sql_migration_wraps_mutations_in_explicit_transaction(self):
        sql_path = SCRIPTS_DIR / "migrate_db_ra12000_nir.sql"
        sql_text = sql_path.read_text(encoding="utf-8")

        begin_matches = list(re.finditer(r"^BEGIN;\s*$", sql_text, re.MULTILINE))
        commit_matches = list(re.finditer(r"^COMMIT;\s*$", sql_text, re.MULTILINE))

        self.assertEqual(len(begin_matches), 1, "Expected exactly one top-level BEGIN; statement")
        self.assertEqual(len(commit_matches), 1, "Expected exactly one top-level COMMIT; statement")

        begin_pos = begin_matches[0].start()
        commit_pos = commit_matches[0].start()
        self.assertLess(begin_pos, commit_pos, "BEGIN; must precede COMMIT;")

        mutations = list(re.finditer(r"\b(?:INSERT\s+INTO|UPDATE)\b", sql_text))
        self.assertGreater(len(mutations), 0, "Expected at least one INSERT/UPDATE statement")
        for match in mutations:
            self.assertGreater(
                match.start(),
                begin_pos,
                f"Mutation '{match.group(0)}' at offset {match.start()} appears before BEGIN;",
            )
            self.assertLess(
                match.start(),
                commit_pos,
                f"Mutation '{match.group(0)}' at offset {match.start()} appears after COMMIT;",
            )


if __name__ == "__main__":
    unittest.main()
