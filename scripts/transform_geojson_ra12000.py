#!/usr/bin/env python3
"""
Republic Act No. 12000 - GeoJSON Boundary Transformation Pipeline
Updates Philippine administrative boundaries (levels 1-4) to reflect the
creation of the Negros Island Region (NIR).

Transfers:
- Negros Occidental (PH06045) from Region VI to NIR (PH18)
- Negros Oriental (PH07046) from Region VII to NIR (PH18)
- Siquijor (PH07061) from Region VII to NIR (PH18)

Resulting Regions:
- Region VII: Bohol, Cebu (2 provinces)
- Region VI: Aklan, Antique, Capiz, Guimaras, Iloilo (5 provinces)
- NIR (PH18): Negros Occidental, Negros Oriental, Siquijor (3 provinces)
"""

import os
import sys
import json
import time
import shutil
import argparse
import re
from pathlib import Path
from shapely.geometry import shape, mapping, MultiPolygon, Polygon
from shapely.ops import unary_union

# Target constants
R6_PCODE = "PH06"
R7_PCODE = "PH07"
NIR_PCODE = "PH18"
NIR_NAME = "Negros Island Region (NIR)"
NIR_ALT_NAME = "Negros Island Region"
RA12000_DATE = "2024-06-11"

NIR_PROVINCE_CODES = {
    "PH06045": "Negros Occidental",
    "PH07046": "Negros Oriental",
    "PH07061": "Siquijor"
}

R7_REMAINING_CODES = {
    "PH07012": "Bohol",
    "PH07022": "Cebu"
}

R6_REMAINING_CODES = {
    "PH06004": "Aklan",
    "PH06006": "Antique",
    "PH06019": "Capiz",
    "PH06030": "Iloilo",
    "PH06079": "Guimaras"
}

ALL_WATCHED_PROVINCES = {
    **NIR_PROVINCE_CODES,
    **R7_REMAINING_CODES,
    **R6_REMAINING_CODES
}

POPULATION_METRICS = (
    ("TotalPop", "total_pop"),
    ("HouseholdPop", "hhold_pop"),
    ("HouseholdCount", "hhold_cnt"),
)
POPULATION_FIELD_NAMES = ("TOTAL_POPN", "TOTAL_POP", "HHOLD_POPN", "HHOLD_CNT")

# Centralized census configuration and PSA 2020 CPH Highly Urbanized City (HUC) constants.
# Keep huc_excluded_province_baselines and huc_population_adjustments in sync with
# scripts/migrate_db_ra12000_nir.sql.
CENSUS_CONFIG = {
    "census_year": 2020,
    "expected_total_regions": 18,
    # Official PSA/HDX administrative boundary counts for NIR:
    # Negros Occidental: 32 (19 mun + 13 cities), Negros Oriental: 25 (19 mun + 6 cities), Siquijor: 6 mun = 63
    "expected_nir_municipality_count": 63,
    # Negros Occidental: 662, Negros Oriental: 557, Siquijor: 134 = 1,353
    "expected_nir_barangay_count": 1353,
    # PSA 2020 CPH provincial TotalPopulation baselines where HUCs are excluded from provincial rows.
    "huc_excluded_province_baselines": {
        "PH06045": 2623172,  # Negros Occidental (excludes Bacolod City)
        "PH06030": 2051899,  # Iloilo (excludes Iloilo City)
        "PH07022": 3325385,  # Cebu (excludes Cebu, Lapu-Lapu, Mandaue Cities)
    },
    # Official PSA 2020 CPH figures for HUCs excluded from Provincebdry.geojson but included in Regionbdry.geojson.
    "huc_population_adjustments": {
        "PH18": {"total_pop": 600783, "hhold_pop": 597615, "hhold_cnt": 142936},    # Bacolod City
        "PH06": {"total_pop": 457626, "hhold_pop": 455287, "hhold_cnt": 104313},    # Iloilo City
        "PH07": {"total_pop": 1825889, "hhold_pop": 1814349, "hhold_cnt": 471314},  # Cebu + Lapu-Lapu + Mandaue Cities
    },
}

# Backwards-compatible module-level aliases
EXPECTED_TOTAL_REGION_COUNT = CENSUS_CONFIG["expected_total_regions"]
EXPECTED_NIR_MUNICIPALITY_COUNT = CENSUS_CONFIG["expected_nir_municipality_count"]
EXPECTED_NIR_BARANGAY_COUNT = CENSUS_CONFIG["expected_nir_barangay_count"]
HUC_EXCLUDED_PROVINCE_BASELINES = CENSUS_CONFIG["huc_excluded_province_baselines"]
HUC_POPULATION_ADJUSTMENTS = CENSUS_CONFIG["huc_population_adjustments"]

ADMIN_FILENAMES = {
    1: "admin1.geojson",
    2: "admin2.geojson",
    3: "admin3.geojson",
    4: "admin4.geojson",
}

BLOB_FILENAMES = {
    1: "Regionbdry.geojson",
    2: "Provincebdry.geojson",
    3: "Municipalitybdry.geojson",
    4: "Barangaybdry.geojson",
}


def resolve_filenames(root_dir: Path, naming: str = "auto") -> dict[int, str]:
    """Resolve GeoJSON filenames for either admin* or Blob Storage *bdry naming."""
    if naming == "admin":
        return ADMIN_FILENAMES
    if naming == "blob":
        return BLOB_FILENAMES
    if naming == "auto":
        if (root_dir / "Regionbdry.geojson").exists() and not (root_dir / "admin1.geojson").exists():
            return BLOB_FILENAMES
        return ADMIN_FILENAMES
    raise ValueError(f"Unsupported naming mode: {naming}")


def parse_pop_int(value) -> int | None:
    """Parse a census population field (int, whole float, or comma-formatted str) to int."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError(f"Expected integer-compatible population value, got float: {value!r}")
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return None
        return int(cleaned)
    raise ValueError(f"Unsupported population value type {type(value).__name__}: {value!r}")


def extract_province_population(prop_dict: dict) -> tuple[int | None, int | None, int | None]:
    """Extract (total_pop, hhold_pop, hhold_cnt) matching StreamingGeoJsonParser.cs precedence."""
    total_pop = parse_pop_int(prop_dict.get("TOTAL_POPN"))
    if total_pop is None:
        total_pop = parse_pop_int(prop_dict.get("TOTAL_POP"))
    hhold_pop = parse_pop_int(prop_dict.get("HHOLD_POPN"))
    hhold_cnt = parse_pop_int(prop_dict.get("HHOLD_CNT"))
    return total_pop, hhold_pop, hhold_cnt


def aggregate_region_population(props: dict[str, dict], codes) -> dict[str, int] | None:
    """
    Aggregate population metrics across constituent province codes.
    Returns None if no population fields exist on any province in codes.
    Raises ValueError if any metric is partially present across provinces.
    """
    metric_names = tuple(metric_key for _, metric_key in POPULATION_METRICS)
    values_by_metric: dict[str, dict[str, int | None]] = {m: {} for m in metric_names}

    for code in codes:
        tp, hp, hc = extract_province_population(props[code])
        values_by_metric["total_pop"][code] = tp
        values_by_metric["hhold_pop"][code] = hp
        values_by_metric["hhold_cnt"][code] = hc

    if all(v is None for m in metric_names for v in values_by_metric[m].values()):
        return None

    totals: dict[str, int] = {}
    for m in metric_names:
        present = {c: v for c, v in values_by_metric[m].items() if v is not None}
        missing = [c for c, v in values_by_metric[m].items() if v is None]
        if present and missing:
            raise ValueError(
                f"Incomplete population metric '{m}': missing on province(s) {', '.join(missing)} "
                f"while present on {', '.join(present.keys())}."
            )
        if present:
            totals[m] = sum(present.values())

    return totals


def format_pop(val: int, as_str: bool):
    """Format population integer as string or int to match source GeoJSON convention."""
    return str(val) if as_str else int(val)


def apply_huc_population_adjustments(
    old_region_pops: dict[str, tuple[int | None, int | None, int | None]],
    props: dict[str, dict],
    r6_pop: dict[str, int],
    r7_pop: dict[str, int],
    nir_pop: dict[str, int],
    huc_adjustments: dict[str, dict[str, int]] | None = None,
) -> tuple[list[str], list[str]]:
    """
    Conditionally add PSA HUC offsets when legacy Regionbdry - Provincebdry sum matches
    the exact HUC delta (prevents dropping HUCs and prevents double-counting HUC-inclusive datasets).
    Mutates r6_pop, r7_pop, and nir_pop in-place when matched and returns applied metric labels.
    """
    if R6_PCODE not in old_region_pops or R7_PCODE not in old_region_pops:
        return [], []

    adjustments = HUC_POPULATION_ADJUSTMENTS if huc_adjustments is None else huc_adjustments
    neg_occ_pop = extract_province_population(props["PH06045"])
    neg_or_pop = extract_province_population(props["PH07046"])
    siquijor_pop = extract_province_population(props["PH07061"])

    huc_applied_r6_nir: list[str] = []
    huc_applied_r7: list[str] = []

    for idx, (label, metric_key) in enumerate(POPULATION_METRICS):
        old_r6 = old_region_pops[R6_PCODE][idx]
        if (
            old_r6 is not None
            and neg_occ_pop[idx] is not None
            and metric_key in r6_pop
            and metric_key in nir_pop
        ):
            legacy_r6_prov_sum = r6_pop[metric_key] + neg_occ_pop[idx]
            expected_r6_nir_huc = (
                adjustments[R6_PCODE][metric_key]
                + adjustments[NIR_PCODE][metric_key]
            )
            if old_r6 - legacy_r6_prov_sum == expected_r6_nir_huc:
                r6_pop[metric_key] += adjustments[R6_PCODE][metric_key]
                nir_pop[metric_key] += adjustments[NIR_PCODE][metric_key]
                huc_applied_r6_nir.append(label)

        old_r7 = old_region_pops[R7_PCODE][idx]
        if (
            old_r7 is not None
            and neg_or_pop[idx] is not None
            and siquijor_pop[idx] is not None
            and metric_key in r7_pop
        ):
            legacy_r7_prov_sum = r7_pop[metric_key] + neg_or_pop[idx] + siquijor_pop[idx]
            expected_r7_huc = adjustments[R7_PCODE][metric_key]
            if old_r7 - legacy_r7_prov_sum == expected_r7_huc:
                r7_pop[metric_key] += expected_r7_huc
                huc_applied_r7.append(label)

    return huc_applied_r6_nir, huc_applied_r7


def to_multipolygon(geom):
    """Ensure geometry is a MultiPolygon."""
    if isinstance(geom, Polygon):
        return MultiPolygon([geom])
    elif isinstance(geom, MultiPolygon):
        return geom
    else:
        polys = [p for p in getattr(geom, 'geoms', []) if isinstance(p, (Polygon, MultiPolygon))]
        flat_polys = []
        for p in polys:
            if isinstance(p, Polygon):
                flat_polys.append(p)
            elif isinstance(p, MultiPolygon):
                flat_polys.extend(p.geoms)
        return MultiPolygon(flat_polys)


def process_admin2(src_path: Path, dst_path: Path):
    """
    Process admin2.geojson (Provinces):
    1. Extracts geometries for Region VI, Region VII, and NIR constituent provinces.
    2. Updates ADM1_PCODE and ADM1_EN for Negros Occidental, Negros Oriental, Siquijor.
    3. Streams output to dst_path with zero geometry drift.
    """
    print(f"\n[1/4] Processing admin2: {src_path.name} -> {dst_path.name}...")
    t0 = time.time()
    
    extracted_geoms = {}
    extracted_props = {}
    updated_count = 0
    total_count = 0

    with open(src_path, "r", encoding="utf-8") as f_in, \
         open(dst_path, "w", encoding="utf-8") as f_out:
        
        for line in f_in:
            line_s = line.strip()
            # Non-feature lines (header/footer)
            if not line_s or line_s in ('{', '}', '],', ']}') or line_s.startswith('"'):
                f_out.write(line)
                continue
            
            total_count += 1
            has_trailing_comma = line.rstrip("\r\n").endswith(",")
            feat_raw = line.rstrip(",\r\n")
            
            # Check if this feature is one of our watched provinces
            matched_code = None
            for pcode in ALL_WATCHED_PROVINCES:
                if f'"ADM2_PCODE": "{pcode}"' in line or f'"ADM2_PCODE":"{pcode}"' in line:
                    matched_code = pcode
                    break
            
            if matched_code:
                feat = json.loads(feat_raw)
                extracted_geoms[matched_code] = shape(feat["geometry"])
                extracted_props[matched_code] = dict(feat["properties"])
                
                # If it's one of the 3 provinces transferring to NIR, update ADM1
                if matched_code in NIR_PROVINCE_CODES:
                    feat["properties"]["ADM1_PCODE"] = NIR_PCODE
                    feat["properties"]["ADM1_EN"] = NIR_NAME
                    feat["properties"]["validOn"] = RA12000_DATE
                    updated_count += 1
                    
                    # Write updated feature line
                    out_line = json.dumps(feat, ensure_ascii=False)
                    if has_trailing_comma:
                        out_line += ",\n"
                    else:
                        out_line += "\n"
                    f_out.write(out_line)
                    continue

            # Write line as-is
            f_out.write(line)

    print(f"  Processed {total_count} provinces ({updated_count} transferred to NIR) in {time.time() - t0:.2f}s")
    return extracted_geoms, extracted_props


def process_admin1(src_path: Path, dst_path: Path, geoms: dict, props: dict):
    """
    Process admin1.geojson / Regionbdry.geojson (Regions):
    1. Computes NIR boundary = unary_union(NIR provinces).
    2. Computes Region VII boundary = unary_union(Bohol, Cebu).
    3. Computes Region VI boundary = unary_union(Aklan, Antique, Capiz, Iloilo, Guimaras).
    4. Aggregates population metrics (TOTAL_POP/TOTAL_POPN, HHOLD_POPN, HHOLD_CNT) when present.
    5. Updates R6, R7 in-place, and appends NIR feature.
    """
    print(f"\n[2/4] Processing admin1: {src_path.name} -> {dst_path.name}...")
    t0 = time.time()

    # 1. Compute Unions
    print("  Calculating geometric unions using Shapely...")
    nir_union = to_multipolygon(unary_union([geoms[c] for c in NIR_PROVINCE_CODES]))
    r7_union = to_multipolygon(unary_union([geoms[c] for c in R7_REMAINING_CODES]))
    r6_union = to_multipolygon(unary_union([geoms[c] for c in R6_REMAINING_CODES]))

    nir_area_sqkm = sum(props[c]["AREA_SQKM"] for c in NIR_PROVINCE_CODES)
    r7_area_sqkm = sum(props[c]["AREA_SQKM"] for c in R7_REMAINING_CODES)
    r6_area_sqkm = sum(props[c]["AREA_SQKM"] for c in R6_REMAINING_CODES)

    # 2. Aggregate population metrics from constituent provinces (if present)
    nir_pop = aggregate_region_population(props, NIR_PROVINCE_CODES)
    r7_pop = aggregate_region_population(props, R7_REMAINING_CODES)
    r6_pop = aggregate_region_population(props, R6_REMAINING_CODES)

    print(f"  NIR: valid={nir_union.is_valid}, area={nir_area_sqkm:.2f} sq km, polygons={len(nir_union.geoms)}")
    print(f"  Region VII: valid={r7_union.is_valid}, area={r7_area_sqkm:.2f} sq km, polygons={len(r7_union.geoms)}")
    print(f"  Region VI: valid={r6_union.is_valid}, area={r6_area_sqkm:.2f} sq km, polygons={len(r6_union.geoms)}")

    feature_lines = []
    header_lines = []
    footer_lines = []

    has_admin1_pop = False
    total_pop_key = "TOTAL_POP"
    pop_as_str = True
    detected_pop_schema = False
    old_region_pops: dict[str, tuple[int | None, int | None, int | None]] = {}

    with open(src_path, "r", encoding="utf-8") as f_in:
        in_features = False
        in_footer = False

        for line in f_in:
            line_s = line.strip()

            # Header state
            if not in_features and not in_footer:
                header_lines.append(line)
                if line_s.endswith('"features": ['):
                    in_features = True
                continue

            # Features state
            if in_features:
                if line_s == "]" or line_s == "]}" or line_s.startswith("]"):
                    in_features = False
                    in_footer = True
                    footer_lines.append(line)
                    continue

                if line_s:
                    feat_raw = line.rstrip(",\r\n")
                    feat = json.loads(feat_raw)
                    feat_props = feat["properties"]
                    pcode = feat_props.get("ADM1_PCODE")

                    if pcode == NIR_PCODE:
                        raise ValueError(
                            f"Input admin1 file ({src_path.name}) already contains {NIR_PCODE} (NIR); refusing to duplicate."
                        )

                    # Detect population schema from existing admin1 features (prefer PH06/PH07)
                    feat_has_pop = any(k in feat_props for k in POPULATION_FIELD_NAMES)
                    if feat_has_pop:
                        has_admin1_pop = True
                        if not detected_pop_schema or pcode in (R6_PCODE, R7_PCODE):
                            if "TOTAL_POPN" in feat_props:
                                total_pop_key = "TOTAL_POPN"
                                pop_as_str = isinstance(feat_props["TOTAL_POPN"], str)
                            elif "TOTAL_POP" in feat_props:
                                total_pop_key = "TOTAL_POP"
                                pop_as_str = isinstance(feat_props["TOTAL_POP"], str)
                            elif "HHOLD_POPN" in feat_props:
                                pop_as_str = isinstance(feat_props["HHOLD_POPN"], str)
                            elif "HHOLD_CNT" in feat_props:
                                pop_as_str = isinstance(feat_props["HHOLD_CNT"], str)
                            detected_pop_schema = True

                    if pcode in (R6_PCODE, R7_PCODE) and feat_has_pop:
                        old_region_pops[pcode] = extract_province_population(feat_props)

                    if pcode == R7_PCODE:
                        feat["geometry"] = mapping(r7_union)
                        feat_props["AREA_SQKM"] = float(r7_area_sqkm)
                        feat_props["Shape_Leng"] = float(r7_union.length)
                        feat_props["Shape_Area"] = float(r7_union.area)
                        feat_props["validOn"] = RA12000_DATE
                    elif pcode == R6_PCODE:
                        feat["geometry"] = mapping(r6_union)
                        feat_props["AREA_SQKM"] = float(r6_area_sqkm)
                        feat_props["Shape_Leng"] = float(r6_union.length)
                        feat_props["Shape_Area"] = float(r6_union.area)
                        feat_props["validOn"] = RA12000_DATE

                    feature_lines.append(feat)
                continue

            # Footer state
            if in_footer:
                footer_lines.append(line)
                continue

    if has_admin1_pop and (nir_pop is None or r7_pop is None or r6_pop is None):
        missing_by_region = []
        for region_label, region_codes, region_pop in (
            ("nir", NIR_PROVINCE_CODES, nir_pop),
            ("r7", R7_REMAINING_CODES, r7_pop),
            ("r6", R6_REMAINING_CODES, r6_pop),
        ):
            if region_pop is None:
                missing_codes = [
                    code
                    for code in region_codes
                    if code not in props or all(v is None for v in extract_province_population(props[code]))
                ]
                missing_by_region.append(f"{region_label}=[{', '.join(missing_codes)}]")
        raise ValueError(
            f"Source {src_path.name} contains population fields, but constituent province features are missing "
            f"population data (nir={nir_pop is not None}, r7={r7_pop is not None}, r6={r6_pop is not None}; "
            f"missing province codes: {'; '.join(missing_by_region)}). "
            "Refusing to write stale or missing regional population totals."
        )

    def apply_pop_props(target_props: dict, agg_pop: dict[str, int]):
        if "total_pop" in agg_pop:
            target_props[total_pop_key] = format_pop(agg_pop["total_pop"], pop_as_str)
        if "hhold_pop" in agg_pop:
            target_props["HHOLD_POPN"] = format_pop(agg_pop["hhold_pop"], pop_as_str)
        if "hhold_cnt" in agg_pop:
            target_props["HHOLD_CNT"] = format_pop(agg_pop["hhold_cnt"], pop_as_str)

    # Build NIR Feature
    nir_props = {
        "ADM1_EN": NIR_NAME,
        "ADM1_PCODE": NIR_PCODE,
        "ADM0_EN": "Philippines (the)",
        "ADM0_PCODE": "PH",
        "date": RA12000_DATE,
        "validOn": RA12000_DATE,
        "validTo": None,
        "Shape_Leng": float(nir_union.length),
        "Shape_Area": float(nir_union.area),
        "ADM1ALT1EN": NIR_ALT_NAME,
        "AREA_SQKM": float(nir_area_sqkm)
    }

    if nir_pop is not None and r7_pop is not None and r6_pop is not None:
        huc_applied_r6_nir, huc_applied_r7 = apply_huc_population_adjustments(
            old_region_pops, props, r6_pop, r7_pop, nir_pop
        )
        if huc_applied_r6_nir or huc_applied_r7:
            print(
                f"  Applied PSA {CENSUS_CONFIG['census_year']} HUC adjustments: "
                f"Bacolod -> {NIR_PCODE} & Iloilo -> {R6_PCODE} ({', '.join(huc_applied_r6_nir) or 'none'}), "
                f"Cebu/Lapu-Lapu/Mandaue -> {R7_PCODE} ({', '.join(huc_applied_r7) or 'none'})"
            )

        apply_pop_props(nir_props, nir_pop)
        for feat in feature_lines:
            pcode = feat["properties"].get("ADM1_PCODE")
            if pcode == R7_PCODE:
                apply_pop_props(feat["properties"], r7_pop)
            elif pcode == R6_PCODE:
                apply_pop_props(feat["properties"], r6_pop)

        print(f"  Population schema: key={total_pop_key}, type={'str' if pop_as_str else 'int'}")
        print(f"  NIR pop:        {nir_pop}")
        print(f"  Region VII pop: {r7_pop}")
        print(f"  Region VI pop:  {r6_pop}")

        if R6_PCODE in old_region_pops and R7_PCODE in old_region_pops:
            for idx, (label, metric_key) in enumerate(POPULATION_METRICS):
                old_vals = (old_region_pops[R6_PCODE][idx], old_region_pops[R7_PCODE][idx])
                if all(v is not None for v in old_vals) and all(metric_key in d for d in (r6_pop, r7_pop, nir_pop)):
                    old_sum = sum(old_vals)
                    new_sum = r6_pop[metric_key] + r7_pop[metric_key] + nir_pop[metric_key]
                    diff = new_sum - old_sum
                    if diff == 0:
                        print(f"  ✓ {label} conservation exact: {new_sum:,} ({R6_PCODE}+{R7_PCODE}+{NIR_PCODE} == old {R6_PCODE}+{R7_PCODE})")
                    else:
                        print(
                            f"  ⚠️  {label} conservation diff: old={old_sum:,}, new={new_sum:,}, diff={diff:+,} "
                            "(check PSA rounding/reconciliation)"
                        )

    nir_feature = {
        "type": "Feature",
        "properties": nir_props,
        "geometry": mapping(nir_union)
    }

    # Append NIR feature
    feature_lines.append(nir_feature)

    # Write output
    with open(dst_path, "w", encoding="utf-8") as f_out:
        for hl in header_lines:
            f_out.write(hl)

        for i, feat in enumerate(feature_lines):
            line_str = json.dumps(feat, ensure_ascii=False)
            if i < len(feature_lines) - 1:
                f_out.write(line_str + ",\n")
            else:
                f_out.write(line_str + "\n")

        for fl in footer_lines:
            f_out.write(fl)

    print(f"  Processed {len(feature_lines)} regions (including NIR) in {time.time() - t0:.2f}s")


def process_admin_streaming(src_path: Path, dst_path: Path, admin_level: int):
    """
    Process admin3 or admin4:
    Streams lines directly; replaces ADM1_PCODE and ADM1_EN in properties for
    any feature belonging to Negros Occidental, Negros Oriental, or Siquijor.
    Zero geometry deserialization = 100% coordinate precision preserved.
    """
    print(f"\n[{admin_level}/4] Processing admin{admin_level}: {src_path.name} -> {dst_path.name}...")
    t0 = time.time()
    
    target_provinces = set(NIR_PROVINCE_CODES.keys())
    updated_count = 0
    total_count = 0

    with open(src_path, "r", encoding="utf-8") as f_in, \
         open(dst_path, "w", encoding="utf-8") as f_out:
        
        for line in f_in:
            line_s = line.strip()
            if not line_s or line_s in ('{', '}', '],', ']}') or line_s.startswith('"'):
                f_out.write(line)
                continue
                
            total_count += 1
            has_match = False
            for pcode in target_provinces:
                if f'"ADM2_PCODE": "{pcode}"' in line or f'"ADM2_PCODE":"{pcode}"' in line:
                    has_match = True
                    break
                    
            if has_match:
                # Patch ADM1 properties and ensure both fields updated exactly once
                new_line, pcode_subs = re.subn(r'"ADM1_PCODE"\s*:\s*"PH0[67]"', f'"ADM1_PCODE": "{NIR_PCODE}"', line)
                new_line, name_subs = re.subn(r'"ADM1_EN"\s*:\s*"[^"]+"', f'"ADM1_EN": "{NIR_NAME}"', new_line)
                if pcode_subs != 1 or name_subs != 1:
                    raise ValueError(
                        f"Unexpected ADM1 property substitution counts (pcode={pcode_subs}, name={name_subs}) "
                        f"on feature #{total_count} in {src_path.name}"
                    )
                f_out.write(new_line)
                updated_count += 1
            else:
                f_out.write(line)

    print(f"  Processed {total_count} admin{admin_level} features ({updated_count} patched to NIR) in {time.time() - t0:.2f}s")


def require(condition: bool, message: str) -> None:
    """Raise ValueError when validation fails (not stripped by Python -O)."""
    if not condition:
        raise ValueError(message)


def validate_staged_files(staging_dir: Path, filenames: dict[int, str] | None = None, strict: bool = True):
    """
    Automated verification of transformed files in staging using lightweight streaming.
    """
    if filenames is None:
        filenames = ADMIN_FILENAMES

    print(f"\n[Validation] Verifying staged GeoJSON integrity in {staging_dir}...")
    
    # 1. Admin 1 Validation
    a1_path = staging_dir / filenames[1]
    require(a1_path.exists(), f"{filenames[1]} missing!")
    regions = {}
    with open(a1_path, "r", encoding="utf-8") as f:
        for line in f:
            if '"ADM1_PCODE"' in line:
                feat = json.loads(line.rstrip(',\r\n'))
                pcode = feat["properties"]["ADM1_PCODE"]
                regions[pcode] = feat
    
    require(len(regions) == EXPECTED_TOTAL_REGION_COUNT, f"Expected {EXPECTED_TOTAL_REGION_COUNT} regions, found {len(regions)}")
    require(NIR_PCODE in regions, f"{NIR_PCODE} (NIR) missing from admin1!")
    require(R7_PCODE in regions, f"{R7_PCODE} missing from admin1!")
    require(R6_PCODE in regions, f"{R6_PCODE} missing from admin1!")
    
    # Verify NIR geometry
    nir_shape = shape(regions[NIR_PCODE]["geometry"])
    require(nir_shape.is_valid, "NIR geometry is invalid!")
    print(f"  ✓ Admin 1 ({filenames[1]}): {EXPECTED_TOTAL_REGION_COUNT} regions verified. NIR geometry is valid ({nir_shape.geom_type}).")

    # Verify Admin 1 population metrics if dataset carries population attributes
    has_pop_dataset = any(
        ("TOTAL_POP" in feat["properties"] or "TOTAL_POPN" in feat["properties"])
        for feat in regions.values()
    )
    if has_pop_dataset:
        for code in (R6_PCODE, R7_PCODE, NIR_PCODE):
            rprops = regions[code]["properties"]
            tp, hp, hc = extract_province_population(rprops)
            require(tp is not None and tp > 0, f"{code} missing or non-positive total population (TOTAL_POP/TOTAL_POPN)!")
            require(hp is not None and hp > 0, f"{code} missing or non-positive HHOLD_POPN!")
            require(hc is not None and hc > 0, f"{code} missing or non-positive HHOLD_CNT!")
        print(
            f"  ✓ Admin 1 population integrity verified for {R6_PCODE}, {R7_PCODE}, and {NIR_PCODE} "
            "(TOTAL_POP/TOTAL_POPN, HHOLD_POPN, HHOLD_CNT > 0)."
        )

    # 2. Admin 2 Validation
    a2_path = staging_dir / filenames[2]
    require(a2_path.exists(), f"{filenames[2]} missing!")
    nir_provs = []
    r7_provs = []
    r6_provs = []
    with open(a2_path, "r", encoding="utf-8") as f:
        for line in f:
            if '"ADM2_PCODE"' in line:
                for pcode in NIR_PROVINCE_CODES:
                    if f'"ADM2_PCODE": "{pcode}"' in line or f'"ADM2_PCODE":"{pcode}"' in line:
                        require(f'"ADM1_PCODE": "{NIR_PCODE}"' in line, f"{pcode} did not have ADM1_PCODE: {NIR_PCODE}")
                        nir_provs.append(pcode)
                for pcode in R7_REMAINING_CODES:
                    if f'"ADM2_PCODE": "{pcode}"' in line or f'"ADM2_PCODE":"{pcode}"' in line:
                        require(f'"ADM1_PCODE": "{R7_PCODE}"' in line, f"{pcode} did not have ADM1_PCODE: {R7_PCODE}")
                        r7_provs.append(pcode)
                for pcode in R6_REMAINING_CODES:
                    if f'"ADM2_PCODE": "{pcode}"' in line or f'"ADM2_PCODE":"{pcode}"' in line:
                        require(f'"ADM1_PCODE": "{R6_PCODE}"' in line, f"{pcode} did not have ADM1_PCODE: {R6_PCODE}")
                        r6_provs.append(pcode)
                        
    expected_nir_provs = len(NIR_PROVINCE_CODES)
    expected_r7_provs = len(R7_REMAINING_CODES)
    expected_r6_provs = len(R6_REMAINING_CODES)
    require(len(nir_provs) == expected_nir_provs, f"Expected {expected_nir_provs} NIR provinces, found {len(nir_provs)}")
    require(len(r7_provs) == expected_r7_provs, f"Expected {expected_r7_provs} Region VII provinces, found {len(r7_provs)}")
    require(len(r6_provs) == expected_r6_provs, f"Expected {expected_r6_provs} Region VI provinces, found {len(r6_provs)}")
    print(f"  ✓ Admin 2 ({filenames[2]}): Province distribution verified (NIR: {expected_nir_provs}, Region VII: {expected_r7_provs}, Region VI: {expected_r6_provs}).")

    # 3. Admin 3 Validation
    a3_path = staging_dir / filenames[3]
    require(a3_path.exists(), f"{filenames[3]} missing!")
    a3_nir_count = 0
    with open(a3_path, "r", encoding="utf-8") as f:
        for line in f:
            if f'"ADM1_PCODE": "{NIR_PCODE}"' in line:
                a3_nir_count += 1
    require(a3_nir_count > 0, f"No municipalities/cities found mapped to NIR (PH18) in {filenames[3]}!")
    if a3_nir_count != EXPECTED_NIR_MUNICIPALITY_COUNT:
        msg = f"NIR municipality count ({a3_nir_count}) does not match expected baseline ({EXPECTED_NIR_MUNICIPALITY_COUNT})."
        if strict:
            raise ValueError(f"{msg} Pass --skip-strict-counts if target boundary dataset uses different administrative classifications.")
        else:
            print(f"  ⚠️  Admin 3 Notice: {msg} (allowed via --skip-strict-counts).")
    else:
        print(f"  ✓ Admin 3 ({filenames[3]}): Exactly {EXPECTED_NIR_MUNICIPALITY_COUNT} municipalities/cities verified in NIR.")

    # 4. Admin 4 Validation
    a4_path = staging_dir / filenames[4]
    require(a4_path.exists(), f"{filenames[4]} missing!")
    a4_nir_count = 0
    with open(a4_path, "r", encoding="utf-8") as f:
        for line in f:
            if f'"ADM1_PCODE": "{NIR_PCODE}"' in line:
                a4_nir_count += 1
    require(a4_nir_count > 0, f"No barangays found mapped to NIR (PH18) in {filenames[4]}!")
    if a4_nir_count != EXPECTED_NIR_BARANGAY_COUNT:
        msg = f"NIR barangay count ({a4_nir_count}) does not match expected baseline ({EXPECTED_NIR_BARANGAY_COUNT})."
        if strict:
            raise ValueError(f"{msg} Pass --skip-strict-counts if target boundary dataset uses an alternate PSA census year.")
        else:
            print(f"  ⚠️  Admin 4 Notice: {msg} (allowed via --skip-strict-counts).")
    else:
        print(f"  ✓ Admin 4 ({filenames[4]}): Exactly {EXPECTED_NIR_BARANGAY_COUNT} barangays verified in NIR.")

    print("\n✅ All validation tests passed successfully!")


def main():
    repo_root = Path(__file__).resolve().parent.parent
    default_api_dir = repo_root / "NTC.QoS.API"

    parser = argparse.ArgumentParser(description="RA 12000 Administrative Boundaries Transformation Pipeline")
    parser.add_argument(
        "--api-dir",
        type=Path,
        default=default_api_dir,
        help="Path to directory containing source GeoJSON files (defaults to NTC.QoS.API)."
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        default=None,
        help="Path to staging output directory (defaults to <api-dir>/geojson_staging)."
    )
    parser.add_argument(
        "--naming",
        choices=["auto", "admin", "blob"],
        default="auto",
        help="Filename convention: 'admin' (admin1-4.geojson), 'blob' (*bdry.geojson), or 'auto' (default)."
    )
    parser.add_argument(
        "--skip-strict-counts",
        action="store_true",
        help="Downgrade exact admin3/admin4 count assertions to warnings to prevent pipeline failures on alternate boundary releases."
    )
    args = parser.parse_args()

    root_api = args.api_dir.resolve()
    staging_dir = (args.staging_dir or (root_api / "geojson_staging")).resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)
    filenames = resolve_filenames(root_api, args.naming)
    
    print("=" * 70)
    print("RA 12000 Administrative Boundaries Transformation Pipeline")
    print(f"Source Directory:  {root_api}")
    print(f"Staging Directory: {staging_dir}")
    print(f"Naming Convention: {args.naming} ({filenames[1]}, {filenames[2]}, ...)")
    print(f"Strict Counts:     {'Disabled (--skip-strict-counts)' if args.skip_strict_counts else 'Enabled (Default)'}")
    print("=" * 70)
    
    total_start = time.time()
    
    # Step 1: Process admin2 / Provincebdry
    src_admin2 = root_api / filenames[2]
    dst_admin2 = staging_dir / filenames[2]
    geoms, props = process_admin2(src_admin2, dst_admin2)
    
    # Step 2: Process admin1 / Regionbdry
    src_admin1 = root_api / filenames[1]
    dst_admin1 = staging_dir / filenames[1]
    process_admin1(src_admin1, dst_admin1, geoms, props)
    
    # Step 3: Process admin3 / Municipalitybdry
    src_admin3 = root_api / filenames[3]
    dst_admin3 = staging_dir / filenames[3]
    process_admin_streaming(src_admin3, dst_admin3, admin_level=3)
    
    # Step 4: Process admin4 / Barangaybdry
    src_admin4 = root_api / filenames[4]
    dst_admin4 = staging_dir / filenames[4]
    process_admin_streaming(src_admin4, dst_admin4, admin_level=4)
    
    # Step 5: Validate all staged files
    validate_staged_files(staging_dir, filenames=filenames, strict=not args.skip_strict_counts)
    
    print("\n" + "=" * 70)
    print(f"✅ Transformation & Validation completed in {time.time() - total_start:.2f}s")
    print(f"Staged files are ready at: {staging_dir}")
    print("=" * 70)


if __name__ == "__main__":
    main()
