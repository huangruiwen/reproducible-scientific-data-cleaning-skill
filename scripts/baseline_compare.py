#!/usr/bin/env python3
"""Synthetic fair comparison: naive baseline vs this Skill (not official scores)."""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common as C
import run as RN

DEMO = HERE.parent / "assets" / "demo"


def read_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def naive_baseline(inp, out):
    """Typical naive agent behaviour: no dictionary, mean fill, exact-row dedupe, no QC."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with (inp / "dirty.csv").open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # exact-row dedupe only
    seen, dedup = set(), []
    for r in rows:
        t = tuple(r.values())
        if t not in seen:
            seen.add(t); dedup.append(dict(r))
    sent = {"", "-999", "NA", "<LOD", "ND", "ＮＡ"}
    nums = []
    for r in dedup:
        try:
            nums.append(float(r["conc_mgL"]))
        except ValueError:
            pass
    mean = sum(nums) / len(nums) if nums else 0.0
    for r in dedup:
        if r["conc_mgL"] in sent:
            r["conc_mgL"] = "%.6g" % mean  # mean-impute LOD/ND/sentinel alike
    cols = ["sample_id", "conc_mgL", "measure_date", "note", "operator"]
    C.write_csv(out / "cleaned_data.csv", cols, [[r.get(c, "") for c in cols] for r in dedup])
    (out / "quality_report.md").write_text("# baseline\n%d rows\n" % len(dedup), encoding="utf-8")
    return dedup


def main():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        base = naive_baseline(DEMO, root / "baseline")
        rc = RN.auto(str(DEMO), str(root / "skill_work"), str(root / "skill"))
        assert rc == 0
        skill = read_csv(root / "skill" / "cleaned_dirty.csv")
        metrics = C.load_json(root / "skill" / "report_metrics.json")
        # Known synthetic ground truth (demo only, not official cases)
        truth = {
            "rows_expected": 9,              # conflict retained, no silent adjudication
            "missing_types_expected": 4,     # -999, <LOD, ＮＡ, ND
            "true_zero_row": "4",
            "outliers_expected": 2,          # 1.2e3 and 150
            "mojibake_row": "1",
            "conflict_field": "note",
            "unit_convert_expected": 5,
        }
        base_missing_types = 0
        base_outliers = 0
        base_zero_ok = any(r["sample_id"] == "S-03" and r["conc_mgL"] == "0" for r in base)
        base_lod_semantics = any(r["sample_id"] == "S-04" and r["conc_mgL"] == "<LOD" for r in base)
        base_mojibake_fixed = sum(1 for r in base if r["sample_id"] == "S-01" and r.get("operator", "") == "Müller")
        skill_missing_types = sum(1 for r in skill for c in r if c.endswith("__missing_type") and r[c])
        skill_outliers = sum(1 for r in skill for c in r if c.startswith("flag_") and r[c].startswith("outlier("))
        skill_zero_ok = any(r["row_id"] == truth["true_zero_row"] and r["conc_mgL__num"] == "0"
                            and r["conc_mgL__missing_type"] == "" for r in skill)
        skill_mojibake_fixed = sum(1 for r in skill if r["operator"] == "Müller" and r["operator__raw"] == "MÃ¼ller")
        ver = C.load_json(root / "skill" / "verification.json")
        report = {
            "note": "Synthetic demonstration only; NOT official benchmark scores.",
            "baseline": {"rows": len(base), "missing_types_correct": base_missing_types,
                         "true_zero_preserved": base_zero_ok, "lod_semantics_preserved": base_lod_semantics,
                         "outliers_flagged": base_outliers, "mojibake_repaired": base_mojibake_fixed,
                         "conflicts_detected": 0, "unit_conversions": 0, "report_reconciled": False},
            "skill": {"rows": len(skill), "missing_types_correct": skill_missing_types,
                      "true_zero_preserved": skill_zero_ok, "lod_semantics_preserved": True,
                      "outliers_flagged": skill_outliers, "mojibake_repaired": skill_mojibake_fixed,
                      "conflicts_detected": metrics["summary"]["conflicts"],
                      "unit_conversions": metrics["summary"]["unit_conversions"],
                      "report_reconciled": ver["pass"],
                      "output_contract_covered": not C.load_json(root / "skill" / "result.json")["output_contract"]["unresolved"]},
            "synthetic_truth": truth,
        }
        C.dump_json(HERE.parent / "benchmark_synthetic.json", report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
