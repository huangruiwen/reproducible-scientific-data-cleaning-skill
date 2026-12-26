#!/usr/bin/env python3
"""One-command orchestrator: inventory -> rules -> clean -> contract -> independent verify."""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common as C
import parse_rules as PR
import clean as CL
import verify as VF


def write_skeleton(input_dir, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rp = out / "result.json"
    if rp.is_file():
        return
    case = C.load_json(Path(input_dir) / "case.json", {}) if Path(input_dir).is_dir() else {}
    case_id = None
    if isinstance(case, dict):
        for k in ("case_id", "caseId", "id", "name"):
            if case.get(k):
                case_id = str(case[k]); break
    C.dump_json(rp, {"case_id": case_id, "status": "partial",
                     "status_reason": "skeleton written before cleaning; pending actual run",
                     "artifacts": {}, "sources": [], "uncertainty": [], "change_records": {},
                     "failures": [], "output_contract": {}})


LEDGER_FILES = ("change_log.csv", "issues.csv", "outliers.csv", "duplicates.csv", "conflicts.csv")


def _append_ledgers(primary_out, second_out):
    for fn in LEDGER_FILES:
        p1 = primary_out / fn
        p2 = second_out / fn
        if not p2.is_file():
            continue
        with p2.open("r", encoding="utf-8", newline="") as f:
            rd = csv.reader(f)
            hdr2 = next(rd, [])
            body2 = list(rd)
        if not body2:
            continue
        if p1.is_file():
            with p1.open("r", encoding="utf-8", newline="") as f:
                rd = csv.reader(f)
                hdr1 = next(rd, [])
                body1 = list(rd)
            if hdr1 != hdr2:
                # align by header name
                idx = {h: i for i, h in enumerate(hdr2)}
                body2 = [[r[idx.get(h, 0)] if h in idx else "" for h in hdr1] for r in body2]
                body = body1 + body2
            else:
                body = body1 + body2
        else:
            hdr1, body = hdr2, body2
        with p1.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(hdr1)
            w.writerows(body)
    m1 = C.load_json(primary_out / "report_metrics.json", {})
    m2 = C.load_json(second_out / "report_metrics.json", {})
    s1 = m1.get("summary") or {}
    s2 = m2.get("summary") or {}
    accum = ("missing_cells", "parse_errors", "outliers_flagged", "duplicates_dropped",
             "conflicts", "text_repairs", "cell_changes", "change_log_rows",
             "unit_conversions", "date_conversions", "encoding_uncertain", "unit_uncertain")
    for k in accum:
        if isinstance(s2.get(k), int) and isinstance(s1.get(k), int):
            s1[k] = s1[k] + s2[k]
    # keep primary table row counts; other tables are listed in artifacts.cleaned_table
    m1["summary"] = s1
    C.dump_json(primary_out / "report_metrics.json", m1)
    res = C.load_json(primary_out / "result.json", {})
    res["summary"] = s1
    res["change_records"] = {"count": s1.get("change_log_rows", 0), "detail_file": "change_log.csv"}
    C.dump_json(primary_out / "result.json", res)


def _read_table_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def cross_table_align(cleaned_paths, out_dir, rules):
    """Align shared normalized keys; report conflicts without auto-adjudicating."""
    tables = {}
    for p in cleaned_paths:
        rows = _read_table_csv(p)
        tables[Path(p).stem] = rows
    names = list(tables)
    if len(names) < 2:
        return None
    pol = C.load_policy()
    col_sets = [set(tables[n][0].keys()) if tables[n] else set() for n in names]
    common = set.intersection(*col_sets) if col_sets else set()
    derived_suffix = ("__raw", "__repair_flag", "__missing_type", "__num", "__iso",
                      "__parse_flag", "__unit_flag", "__date_flag")
    base_cols = [c for c in sorted(common)
                 if not c.endswith(derived_suffix) and not c.startswith("flag_")
                 and c not in ("row_id", "source_row_id")]
    key_cands = [c for c in base_cols if re.search(r"id|编号|sample|样品|subject|patient|specimen", c, re.I)]
    keys = key_cands[:1] or (base_cols[:1] if base_cols else [])
    if not keys:
        return {"enabled": True, "keys": [], "note": "无共享列，无法对齐"}
    key = keys[0]
    compare = [c for c in sorted(common) if c != key and c not in ("row_id", "source_row_id")
               and not c.endswith(("__raw", "__repair_flag", "__missing_type", "__parse_flag", "__unit_flag", "__date_flag"))]
    groups = defaultdict(dict)
    for tname, rows in tables.items():
        for r in rows:
            k = C.normalize_key(r.get(key, ""), ["strip", "nfkc", "casefold"], [" ", "-", "_"], pol)
            groups[k].setdefault(tname, []).append(r)
    report_rows, conflicts = [], []
    master_cols = ["canonical_key"] + ["row_id_" + n for n in names] + [key] + compare
    master_rows = []
    matches = mismatches = missing = 0
    for k in sorted(groups):
        present = groups[k]
        row = {"canonical_key": k}
        for n in names:
            row["row_id_" + n] = ",".join(r.get("row_id", "") for r in present.get(n, []))
        base = next((r for n in names for r in present.get(n, [])), {})
        row[key] = base.get(key, "")
        for c in compare:
            vals = {}
            for n in names:
                for r in present.get(n, []):
                    v = r.get(c, "")
                    if v != "":
                        vals[n] = v
            row[c] = vals.get(names[0], "")
            if len(vals) < len(names):
                status = "partial_missing"
                missing += 1
            elif len(set(vals.values())) == 1:
                status = "match"
                matches += 1
            else:
                status = "mismatch"
                mismatches += 1
            report_rows.append({"canonical_key": k, "field": c, "status": status,
                                "values_json": json.dumps(vals, ensure_ascii=False),
                                "needs_review": "yes" if status == "mismatch" else "no"})
            if status == "mismatch":
                conflicts.append({"canonical_key": k, "field": c,
                                  "values_json": json.dumps(vals, ensure_ascii=False),
                                  "needs_review": "yes"})
        master_rows.append([row.get(c, "") for c in master_cols])
    C.write_csv(out_dir / "cross_table_report.csv",
                ["canonical_key", "field", "status", "values_json", "needs_review"],
                [[r[c] for c in ("canonical_key", "field", "status", "values_json", "needs_review")] for r in report_rows])
    C.write_csv(out_dir / "cross_table_conflicts.csv",
                ["canonical_key", "field", "values_json", "needs_review"],
                [[c[k] for k in ("canonical_key", "field", "values_json", "needs_review")] for c in conflicts])
    C.write_csv(out_dir / "merged_master.csv", master_cols, master_rows)
    summary = {"enabled": True, "keys": [key], "tables": names, "n_keys": len(groups),
               "n_compare": len(report_rows), "match": matches, "mismatch": mismatches,
               "partial_missing": missing, "conflicts": len(conflicts),
               "report": "cross_table_report.csv", "conflicts_file": "cross_table_conflicts.csv",
               "merged_master": "merged_master.csv"}
    C.dump_json(out_dir / "cross_table_report.json", summary)
    return summary


def auto_multi(rules, input_dir, work_dir, out_dir):
    work, out = Path(work_dir), Path(out_dir)
    tables = rules.get("tables") or []
    primary = tables[0]
    primary_rules = dict(rules)
    primary_rules["input"] = {"path": primary["path"], "encoding": "auto", "delimiter": "auto",
                              "sheet": None, "table": None, "query": None}
    rp = work / "rules.json"
    C.dump_json(rp, primary_rules)
    CL.run(str(rp), input_dir, out)
    cleaned_paths = [out / ("cleaned_%s.csv" % Path(primary["path"]).stem)]
    for t in tables[1:]:
        stem = Path(t["path"]).stem
        sub_out = out / "_per_table" / stem
        r2 = dict(rules)
        r2["input"] = {"path": t["path"], "encoding": "auto", "delimiter": "auto",
                       "sheet": None, "table": None, "query": None}
        r2["workorder_outputs"] = []
        rp2 = work / ("rules_%s.json" % stem)
        C.dump_json(rp2, r2)
        CL.run(str(rp2), input_dir, sub_out)
        src = sub_out / ("cleaned_%s.csv" % stem)
        if src.is_file():
            import shutil
            shutil.copyfile(src, out / src.name)
            cleaned_paths.append(out / src.name)
        _append_ledgers(out, sub_out)
    ct = cross_table_align(cleaned_paths, out, rules)
    metrics = C.load_json(out / "report_metrics.json", {})
    rep = out / "quality_report.md"
    if rep.is_file() and metrics:
        import re as _re
        txt = rep.read_text(encoding="utf-8")
        txt = _re.sub(r"(?m)^<<<REPORT_METRICS_JSON>>>\s*\{.*?\}\s*<<<END_REPORT_METRICS_JSON>>>",
                      lambda _m: "<<<REPORT_METRICS_JSON>>>\n" +
                      json.dumps(metrics, ensure_ascii=False, sort_keys=True) +
                      "\n<<<END_REPORT_METRICS_JSON>>>", txt, flags=_re.S)
        rep.write_text(txt, encoding="utf-8")
    res = C.load_json(out / "result.json", {})
    arts = res.setdefault("artifacts", {})
    arts["cleaned_table"] = [p.name for p in cleaned_paths]
    arts["cross_table"] = ct
    if ct:
        res["summary"]["cross_table_conflicts"] = ct.get("mismatch", 0)
        res["summary"]["cross_table_keys"] = ct.get("n_keys", 0)
    C.dump_json(out / "result.json", res)
    case_path = Path(input_dir) / "case.json"
    if not case_path.is_file():
        for cand in (Path("/input/case.json"), Path(out).parent / "case.json"):
            if cand.is_file():
                case_path = cand
                break
    return VF.verify(str(rp), input_dir, out, str(case_path) if case_path.is_file() else None)


def auto(input_dir, work_dir, out_dir):
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    write_skeleton(input_dir, out_dir)
    rules = PR.derive_rules(input_dir)
    C.dump_json(work / "inventory.json", rules["derived_context"]["input_inventory"])
    if len(rules.get("tables") or []) > 1:
        return auto_multi(rules, input_dir, work_dir, out_dir)
    rules_path = work / "rules.json"
    C.dump_json(rules_path, rules)
    CL.run(str(rules_path), input_dir, out_dir)
    case_path = Path(input_dir) / "case.json"
    if not case_path.is_file():
        # case.json may be at /input/case.json when --input points to a subdirectory
        for cand in (Path("/input/case.json"), Path(out_dir).parent / "case.json"):
            if cand.is_file():
                case_path = cand
                break
    return VF.verify(str(rules_path), input_dir, out_dir, str(case_path) if case_path.is_file() else None)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("auto")
    p.add_argument("--input", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("rules")
    p.add_argument("--input", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("clean")
    p.add_argument("--rules", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("verify")
    p.add_argument("--rules", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--case", default=None)
    args = ap.parse_args()
    if args.cmd == "auto":
        rc = auto(args.input, args.work, args.out)
    elif args.cmd == "rules":
        rules = PR.derive_rules(args.input)
        C.dump_json(args.out, rules)
        print(json.dumps({"rules": args.out, "case_id": rules["case_id"]}, ensure_ascii=False))
        rc = 0
    elif args.cmd == "clean":
        rc = CL.run(args.rules, args.input, args.out)
    else:
        rc = VF.verify(args.rules, args.input, args.out, args.case)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
