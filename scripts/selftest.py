#!/usr/bin/env python3
"""End-to-end synthetic tests and negative cases (no official case data)."""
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
import parse_rules as PR
import clean as CL
import verify as VF
import run as RN

DEMO = HERE.parent / "assets" / "demo"


def read_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_demo():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rc = RN.auto(str(DEMO), str(root / "work"), str(root / "out"))
        assert rc == 0, "demo auto failed"
        out = root / "out"
        res = C.load_json(out / "result.json")
        assert res["case_id"] == "synthetic-cleaning-demo"
        assert res["verification"]["pass"] is True
        assert not res["output_contract"]["unresolved"]
        rows = read_csv(out / "cleaned_dirty.csv")
        by_id = {r["row_id"]: r for r in rows}
        assert by_id["4"]["conc_mgL"] == "0" and by_id["4"]["conc_mgL__num"] == "0", "true zero lost"
        assert by_id["4"]["conc_mgL__missing_type"] == ""
        assert by_id["3"]["conc_mgL__missing_type"] == "录入缺失"
        assert by_id["5"]["conc_mgL__missing_type"] == "低于检出限"
        assert by_id["9"]["conc_mgL__missing_type"] == "未检测"
        assert by_id["1"]["operator"] == "Müller" and by_id["1"]["operator__raw"] == "MÃ¼ller"
        assert by_id["6"]["conc_mgL__num"] == "1200"
        assert by_id["6"]["flag_conc_mgL"].startswith("outlier(")
        assert by_id["7"]["flag_conc_mgL"].startswith("outlier(")
        assert by_id["2"]["sample_id"] == "s-01" and by_id["2"]["sample_id__raw"] == "s-01 "
        assert len(read_csv(out / "conflicts.csv")) == 1
        view = read_csv(out / "cleaned_data.csv")
        assert list(view[0].keys()) == ["sample_id", "conc_ugmL", "measure_date_iso", "note"]
        assert view[0]["conc_ugmL"] == "12.5"
    print("PASS test_demo")


def test_zero_not_sentinel():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rules = PR.derive_rules(str(DEMO))
        rules["sentinels"]["conc_mgL"].append("0")
        rp = root / "rules.json"
        C.dump_json(rp, rules)
        try:
            CL.run(str(rp), str(DEMO), str(root / "out"))
        except ValueError as exc:
            assert "0" in str(exc)
        else:
            raise AssertionError("zero sentinel was accepted")
    print("PASS test_zero_not_sentinel")


def test_report_tamper_detected():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rc = RN.auto(str(DEMO), str(root / "work"), str(root / "out"))
        assert rc == 0
        out = root / "out"
        rep = out / "quality_report.md"
        rep.write_text(rep.read_text(encoding="utf-8").replace('"rows_out": 9', '"rows_out": 8'), encoding="utf-8")
        rc2 = VF.verify(str(root / "work" / "rules.json"), str(DEMO), str(out), str(DEMO / "case.json"))
        assert rc2 != 0
        ver = C.load_json(out / "verification.json")
        res = C.load_json(out / "result.json")
        assert not ver["pass"] and "report_metrics_consistent" in res["verification"]["failed"]
    print("PASS test_report_tamper_detected")


def test_utf16_and_unit_field():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inp = root / "in"; inp.mkdir()
        csv_text = "sample_id,conc,unit,note\nA-1,10,mg/L,first\nA-2,20,μg/mL,second\nA-3,-999,mg/L,missing\n"
        (inp / "data.csv").write_bytes(csv_text.encode("utf-16"))
        rules = PR.derive_rules(str(inp))
        rules["numeric_fields"] = [{"field": "conc", "basis": "synthetic"}]
        rules["sentinels"] = {"conc": ["-999"]}
        rules["missing_types"] = {"-999": "录入缺失"}
        rules["unit_conversions"] = [
            {"field": "conc", "from": "mg/L", "to": "mg/L", "factor": "1", "unit_field": "unit", "basis": "synthetic"},
            {"field": "conc", "from": "μg/mL", "to": "mg/L", "factor": "1", "unit_field": "unit", "basis": "synthetic"},
        ]
        rules["duplicates"] = {"primary_key": ["sample_id"], "scope": "primary_key", "keep": "first"}
        rp = root / "rules.json"; C.dump_json(rp, rules)
        CL.run(str(rp), str(inp), str(root / "out"))
        rows = read_csv(root / "out" / "cleaned_data.csv")
        by_id = {r["sample_id"]: r for r in rows}
        assert by_id["A-1"]["conc__mg/L"] == "10"
        assert by_id["A-2"]["conc__mg/L"] == "20"
        assert by_id["A-3"]["conc__missing_type"] == "录入缺失"
        meta = C.load_json(root / "out" / "report_metrics.json")
        assert meta["input"]["encoding"].startswith("utf-16")
    print("PASS test_utf16_and_unit_field")


def test_unresolved_contract_downgrades():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inp = root / "in"; inp.mkdir()
        (inp / "case.json").write_text(json.dumps({
            "case_id": "synthetic-contract",
            "output_contract": {"case_id": "string", "cleaned_table": "string", "unknown_official_field": "string"}
        }), encoding="utf-8")
        shutil.copyfile(DEMO / "dirty.csv", inp / "dirty.csv")
        rc = RN.auto(str(inp), str(root / "work"), str(root / "out"))
        assert rc != 0
        res = C.load_json(root / "out" / "result.json")
        assert res["status"] == "partial"
        assert res["unknown_official_field"] is None
        assert "unknown_official_field" in res["output_contract"]["unresolved"]
    print("PASS test_unresolved_contract_downgrades")


def test_case_json_explicit_rules():
    with tempfile.TemporaryDirectory() as td:
        inp = Path(td) / "in"; inp.mkdir()
        (inp / "case.json").write_text(json.dumps({
            "case_id": "synthetic-case-rules",
            "sentinels": {"conc": ["-888", "ND"]},
            "missing_types": {"-888": "录入缺失", "ND": "未检测"},
            "units": {"conc": {"from": "mg/L", "to": "μg/mL", "factor": "1"}},
            "qc": [{"field": "conc", "min": 0, "max": 50}],
            "dedupe": {"keys": ["sample_id"], "scope": "primary_key", "keep": "first"},
            "output_contract": {"case_id": "string", "cleaned_table": "string"}
        }), encoding="utf-8")
        (inp / "data.csv").write_text("sample_id,conc\nS-1,-888\nS-2,ND\nS-3,60\n", encoding="utf-8")
        rc = RN.auto(str(inp), str(Path(td) / "work"), str(Path(td) / "out"))
        assert rc == 0
        rows = read_csv(Path(td) / "out" / "cleaned_data.csv")
        by_id = {r["sample_id"]: r for r in rows}
        assert by_id["S-1"]["conc__missing_type"] == "录入缺失"
        assert by_id["S-2"]["conc__missing_type"] == "未检测"
        assert by_id["S-3"]["flag_conc"].startswith("outlier(")
    print("PASS test_case_json_explicit_rules")


def test_multi_table_cross_align():
    with tempfile.TemporaryDirectory() as td:
        inp = Path(td) / "in"; inp.mkdir()
        (inp / "case.json").write_text(json.dumps({
            "case_id": "synthetic-multi",
            "output_contract": {"case_id": "string", "cleaned_table": "string", "cross_table": "string"}
        }), encoding="utf-8")
        (inp / "table_a.csv").write_text("sample_id,conc\nS-1,10\nS-2,20\n", encoding="utf-8")
        (inp / "table_b.csv").write_text("sample_id,conc\nS-1,10\nS-2,25\n", encoding="utf-8")
        rc = RN.auto(str(inp), str(Path(td) / "work"), str(Path(td) / "out"))
        assert rc == 0
        out = Path(td) / "out"
        ct = C.load_json(out / "cross_table_report.json")
        assert ct["n_keys"] == 2 and ct["mismatch"] == 1 and ct["match"] == 1
        assert (out / "merged_master.csv").is_file() and (out / "cross_table_conflicts.csv").is_file()
        res = C.load_json(out / "result.json")
        assert len(res["artifacts"]["cleaned_table"]) == 2
    print("PASS test_multi_table_cross_align")


if __name__ == "__main__":
    test_demo()
    test_zero_not_sentinel()
    test_report_tamper_detected()
    test_utf16_and_unit_field()
    test_unresolved_contract_downgrades()
    test_case_json_explicit_rules()
    test_multi_table_cross_align()
    print("ALL SELFTESTS PASSED")
