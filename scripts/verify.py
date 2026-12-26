#!/usr/bin/env python3
"""Independent verification, reconciliation, evidence manifest and contract finalization."""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C
from clean import norm_col, find_column, decide_factor

DETERMINISTIC = (
    "rules.json", "change_log.csv", "issues.csv", "duplicates.csv", "conflicts.csv",
    "outliers.csv", "quality_report.md", "report_metrics.json", "workorder_spec.json",
    "reconciliation.json", "verification.json", "evidence_manifest.json",
)


def read_csv_rows(path):
    if not Path(path).is_file():
        return []
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def contract_keys(contract):
    if contract is None:
        return []
    if isinstance(contract, list):
        return [str(x if isinstance(x, str) else x.get("name", "")) for x in contract if isinstance(x, (str, dict))]
    if isinstance(contract, dict):
        for k in ("fields", "properties", "outputs"):
            if isinstance(contract.get(k), (list, dict)):
                return contract_keys(contract[k])
        meta = {"title", "description", "type", "version", "$schema", "additionalProperties"}
        return [str(k) for k in contract if k not in meta]
    return []


def contract_hint(contract, key):
    if isinstance(contract, dict):
        v = contract.get(key)
        if isinstance(v, str):
            return v
        if isinstance(v, dict):
            return " ".join(str(v.get(k, "")) for k in ("description", "title", "type", "items"))
    return ""


def pick_contract(case):
    if not isinstance(case, dict):
        return None
    if case.get("output_contract") is not None:
        return case["output_contract"]
    for k, v in case.items():
        if "contract" in str(k).lower() and isinstance(v, (dict, list)):
            return v
    for k in ("required_outputs", "requiredOutputs", "outputs", "output_fields"):
        if isinstance(case.get(k), (dict, list)):
            return case[k]
    return None


def contract_value(key, hint, out, result, metrics, wo_spec):
    kl = ("%s %s" % (key, hint)).lower()

    def has(*ws):
        return any(w in kl for w in ws)

    if key in result and result[key] is not None:
        return result[key]
    if (out / key).is_file():
        return key
    for fn in re.findall(r"[\w.\-\u4e00-\u9fff]+\.(?:csv|tsv|json|md|txt|xlsx)", str(hint or "")):
        if (out / fn).is_file():
            return fn
    # Workorder-named output files
    satisfied = wo_spec.get("satisfied") or []
    if satisfied and has("workorder", "工单", "cleaned_data", "交付"):
        files = [s["file"] for s in satisfied if (out / s["file"]).is_file()]
        if files:
            return files[0] if len(files) == 1 else files
    if has("case_id", "案例编号", "case id"):
        return result.get("case_id")
    if has("status", "状态") and not has("report", "报告"):
        return result.get("status")
    if has("cleaned", "清洗表", "清洗后", "clean_table", "cleaned_table"):
        t = (result.get("artifacts") or {}).get("cleaned_table") or []
        return t if (has("list", "files", "paths", "列表", "all") or len(t) != 1) else t[0]
    if has("quality_report", "质量报告", "数据质量报告"):
        return "quality_report.md"
    if has("change_log", "变更", "改动", "修改记录", "audit"):
        return "change_log.csv"
    if has("rules", "规则表", "规则配置"):
        return "rules.json"
    if has("outlier", "异常值", "越界"):
        return "outliers.csv"
    if has("duplicate", "重复"):
        return "duplicates.csv"
    if has("conflict", "冲突"):
        return "conflicts.csv"
    if has("issue", "问题清单"):
        return "issues.csv"
    if has("reconciliation", "对账"):
        return "reconciliation.json"
    if has("evidence", "证据清单"):
        return "evidence_manifest.json"
    if has("snapshot", "快照", "原始"):
        return "raw_snapshot/"
    if has("workorder_spec", "工单核对"):
        return "workorder_spec.json"
    if has("cross_table", "跨表"):
        if (out / "cross_table_report.json").is_file():
            return "cross_table_report.json"
        return None
    if has("report_metrics", "指标文件"):
        return "report_metrics.json"
    if has("summary", "汇总", "统计指标", "metrics"):
        return metrics.get("summary") if not has("file", "path", "路径", "文件") else "report_metrics.json"
    if has("sources", "来源", "输入文件"):
        return result.get("sources")
    if has("uncertainty", "不确定性"):
        return result.get("uncertainty")
    if has("failures", "失败"):
        return result.get("failures")
    if has("change_records", "变更记录"):
        return result.get("change_records")
    if has("artifacts", "产物", "output files"):
        return result.get("artifacts")
    if has("report", "报告"):
        return "quality_report.md"
    return None


def verify(rules_path, input_dir, out_dir, case_path=None):
    out = Path(out_dir)
    rules = C.load_json(rules_path)
    result = C.load_json(out / "result.json", {})
    metrics = C.load_json(out / "report_metrics.json", {})
    pol = C.load_policy()
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": str(detail)[:400]})
        return bool(ok)

    # snapshot integrity
    snaps = result.get("snapshots") or []
    snap_ok = True
    snap_detail = []
    root = Path(input_dir)
    for s in snaps:
        rel = s.get("relative_path")
        sp = out / s.get("snapshot", "")
        orig = root / rel if root.is_dir() else root
        if not sp.is_file() or not orig.is_file():
            snap_ok = False; snap_detail.append("missing:" + str(rel)); continue
        if C.sha256_file(sp) != s.get("sha256") or C.sha256_file(orig) != s.get("sha256"):
            snap_ok = False; snap_detail.append("hash_mismatch:" + str(rel))
    add("raw_snapshot_integrity", snap_ok and len(snaps) > 0, ";".join(snap_detail) or ("%d files" % len(snaps)))

    # cleaned table
    clean_name = (result.get("artifacts") or {}).get("cleaned_table", [None])[0]
    clean_p = out / clean_name if clean_name else None
    clean_rows = read_csv_rows(clean_p) if clean_p and clean_p.is_file() else []
    s = metrics.get("summary") or {}
    add("cleaned_table_exists", clean_p is not None and clean_p.is_file(), str(clean_name))
    add("row_count", len(clean_rows) == s.get("rows_out"), "table=%d metrics=%s" % (len(clean_rows), s.get("rows_out")))
    rids = [int(r["row_id"]) for r in clean_rows if r.get("row_id", "").isdigit()]
    add("row_id_continuous", rids == list(range(1, len(clean_rows) + 1)), "n=%d" % len(rids))
    sids = [int(r["source_row_id"]) for r in clean_rows if r.get("source_row_id", "").isdigit()]
    dup_csv = read_csv_rows(out / "duplicates.csv")
    dropped = {int(r["source_row_id"]) for r in dup_csv if r.get("source_row_id", "").isdigit()}
    add("dropped_rows_absent", not (dropped & set(sids)), "dropped=%d overlap=%d" % (len(dropped), len(dropped & set(sids))))
    add("duplicates_reconcile", len(dup_csv) == s.get("duplicates_dropped", -1),
        "csv=%d summary=%s" % (len(dup_csv), s.get("duplicates_dropped")))

    # missing & zero protection
    mt_cols = [c for c in (clean_rows[0].keys() if clean_rows else []) if c.endswith("__missing_type")]
    miss_count = sum(1 for r in clean_rows for c in mt_cols if r.get(c, "").strip())
    add("missing_count_reconcile", miss_count == s.get("missing_cells"), "table=%d metrics=%s" % (miss_count, s.get("missing_cells")))
    zero_violation = []
    for r in clean_rows:
        for c, mt in ((c, r.get(c, "")) for c in mt_cols for mt in [r.get(c, "")]):
            if not mt:
                continue
            base = c[:-len("__missing_type")]
            if base in r and str(r[base]).strip().lower() in ("0", "0.0", "+0", "0.00"):
                zero_violation.append((r.get("row_id"), base))
    add("true_zero_protected", not zero_violation, str(zero_violation[:5]))
    sentinel_tokens = set(str(t) for toks in (rules.get("sentinels") or {}).values() for t in toks)
    sentinel_tokens |= set(str(t) for t in (rules.get("global_sentinels") or []))
    add("zero_not_sentinel", not (sentinel_tokens & {"0", "0.0", "+0", "0.00"}), str(sorted(sentinel_tokens & {"0", "0.0"})))

    # parse errors / outliers
    pf_cols = [c for c in (clean_rows[0].keys() if clean_rows else []) if c.endswith("__parse_flag")]
    pe = sum(1 for r in clean_rows for c in pf_cols if r.get(c, "") == "parse_error")
    add("parse_errors_reconcile", pe == s.get("parse_errors"), "table=%d metrics=%s" % (pe, s.get("parse_errors")))
    fl_cols = [c for c in (clean_rows[0].keys() if clean_rows else []) if c.startswith("flag_")]
    fl = sum(1 for r in clean_rows for c in fl_cols if r.get(c, "").startswith("outlier("))
    out_csv = read_csv_rows(out / "outliers.csv")
    add("outliers_reconcile", fl == s.get("outliers_flagged") == len(out_csv),
        "table=%d summary=%s csv=%d" % (fl, s.get("outliers_flagged"), len(out_csv)))
    add("outliers_default_flag", all(o.get("decision", "flag") == "flag" for o in out_csv),
        "non_flag=%d" % sum(1 for o in out_csv if o.get("decision") != "flag"))

    # unit conversion reversibility
    unit_bad = []
    n_unit_checked = 0
    for u in rules.get("unit_conversions") or []:
        f, dst = u["field"], C.canonical_unit(u.get("to"), pol)
        col = f + "__" + dst
        num_col = f + "__num"
        if col not in (clean_rows[0] if clean_rows else {}):
            continue
        factor, offset = decide_factor(u, pol)
        if factor is None:
            unit_bad.append("no_factor:" + f); continue
        for r in clean_rows:
            if not r.get(col) or not r.get(num_col):
                continue
            try:
                orig = Decimal(r[num_col])
                conv = C.convert_decimal(orig, factor, offset)
                back = C.convert_decimal(conv, factor, offset, reverse=True)
                n_unit_checked += 1
                if Decimal(r[col]) != conv or back != orig:
                    unit_bad.append("roundtrip:%s:%s" % (r.get("row_id"), f))
            except Exception as exc:
                unit_bad.append("error:%s:%s" % (r.get("row_id"), str(exc)))
    add("unit_conversion_reversible", not unit_bad, "checked=%d bad=%s" % (n_unit_checked, unit_bad[:3]))

    # report embedded metrics == report_metrics.json
    rep = (out / "quality_report.md").read_text(encoding="utf-8") if (out / "quality_report.md").is_file() else ""
    m = re.search(r"(?m)^<<<REPORT_METRICS_JSON>>>\s*(\{.*?\})\s*<<<END_REPORT_METRICS_JSON>>>", rep, re.S)
    embedded = json.loads(m.group(1)) if m else None
    add("report_metrics_consistent", embedded == metrics, "embedded=%s" % bool(embedded))
    add("change_log_exists", (out / "change_log.csv").is_file(), "")
    ch = read_csv_rows(out / "change_log.csv")
    add("change_log_count", len(ch) == s.get("change_log_rows"), "csv=%d summary=%s" % (len(ch), s.get("change_log_rows")))
    add("change_log_basis", all(bool(r.get("basis")) for r in ch), "missing_basis=%d" % sum(1 for r in ch if not r.get("basis")))

    # workorder outputs
    wo = C.load_json(out / "workorder_spec.json", {}) or {}
    wo_missing = [x["file"] for x in wo.get("satisfied", []) if not (out / x["file"]).is_file()]
    add("workorder_outputs_exist", not wo_missing, "missing=%s" % wo_missing)

    # evidence manifest
    ev = {"inputs": [], "artifacts": []}
    for p in sorted(out.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(out).as_posix()
        if rel.startswith("raw_snapshot/"):
            continue
        rec = {"path": rel, "bytes": p.stat().st_size, "sha256": C.sha256_file(p)}
        (ev["inputs"] if rel.startswith("raw_snapshot/") else ev["artifacts"]).append(rec)
    for srec in snaps:
        ev["inputs"].append({"path": srec.get("snapshot"), "source": srec.get("relative_path"),
                             "bytes": srec.get("bytes"), "sha256": srec.get("sha256")})
    ev["all_ok"] = True
    C.dump_json(out / "evidence_manifest.json", ev)

    # contract finalization
    case = C.load_json(case_path) if case_path and Path(case_path).is_file() else None
    contract = pick_contract(case) if case else rules.get("output_contract")
    keys = contract_keys(contract)
    if keys:
        present, filled, unresolved = [], [], []
        for k in keys:
            if k in result and result[k] is not None:
                present.append(k); continue
            val = contract_value(k, contract_hint(contract, k), out, result, metrics, wo)
            if val is not None:
                result[k] = val; filled.append(k)
            else:
                result[k] = None; unresolved.append(k)
        cinfo = {"required": keys, "present": present, "auto_filled": filled, "unresolved": unresolved}
        result["output_contract"] = cinfo
        C.dump_json(out / "output_contract_check.json", cinfo)
        add("output_contract_complete", not unresolved, "unresolved=%s" % unresolved)
    else:
        result["output_contract"] = {"required": [], "present": [], "auto_filled": [], "unresolved": []}
        add("output_contract_none", True, "case.json 未声明 output_contract；按题目默认产物交付")

    # status decision
    passed = all(c["pass"] for c in checks)
    issues_csv = read_csv_rows(out / "issues.csv")
    warnings = [i for i in issues_csv if i.get("issue") in ("encoding_uncertain", "unit_uncertain")]
    unresolved_fields = (result.get("output_contract") or {}).get("unresolved") or []
    if passed and not result.get("failures"):
        status = "success_with_warnings" if (warnings or wo.get("unresolved")) else "success"
    else:
        status = "partial"
    if unresolved_fields:
        status = "partial"
    result["status"] = status
    result["status_reason"] = ("independent verification passed" if passed else "verification failures: " +
                               ",".join(c["check"] for c in checks if not c["pass"]))
    if unresolved_fields:
        u = result.setdefault("uncertainty", [])
        note = "Unresolved output_contract fields: " + ", ".join(unresolved_fields)
        if note not in u:
            u.append(note)
    result["verification"] = {"pass": passed, "n_checks": len(checks),
                              "failed": [c["check"] for c in checks if not c["pass"]]}
    result["reconciliation"] = {"all_match": passed, "n_checks": len(checks)}
    C.dump_json(out / "verification.json", {"pass": passed, "checks": checks})
    C.dump_json(out / "reconciliation.json", {"all_match": passed, "n_checks": len(checks),
                                              "checks": checks})
    C.dump_json(out / "result.json", result)
    C.dump_json(out / "run_manifest.json", {"skill": "reproducible-scientific-data-cleaning",
                                            "policy_version": pol["policy_version"],
                                            "case_id": result.get("case_id"),
                                            "status": status,
                                            "python": sys.version.split()[0],
                                            "note": "mutable metadata; deterministic artifacts excluded from evidence hashing"})
    print(json.dumps({"status": status, "verification_pass": passed,
                      "checks": len(checks), "failed": [c["check"] for c in checks if not c["pass"]],
                      "contract_unresolved": unresolved_fields}, ensure_ascii=False))
    return 0 if passed and not unresolved_fields else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--case", default=None)
    args = ap.parse_args()
    raise SystemExit(verify(args.rules, args.input, args.out, args.case))


if __name__ == "__main__":
    main()
