#!/usr/bin/env python3
"""Core cleaning engine: conservative, reversible, evidence-backed."""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C

DATA_EXTS = (".csv", ".tsv", ".txt", ".data", ".dat", ".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3")
VALUE_UNIT_RE = re.compile(r"^([+-]?[\d.,eE＋－]+)\s*([A-Za-zμµ°·/\-]+)?$")


def norm_col(s):
    s = str(s or "").strip().lower()
    s = s.replace("µ", "μ")
    s = s.replace("μ", "u")
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", s)
    return s


def column_aliases(h):
    """Semantic aliases for derived columns such as conc_mgL__μg/mL -> conc_ugmL."""
    out = {norm_col(h)}
    if "__" in h:
        base, suffix = h.split("__", 1)
        out.add(norm_col(base + "_" + suffix))
        base_short = re.split(r"[_\-]", base)[0]
        if base_short:
            out.add(norm_col(base_short + "_" + suffix))
    return out


def find_column(headers, wanted):
    if wanted in headers:
        return wanted
    target = norm_col(wanted)
    for h in headers:
        if norm_col(h) == target:
            return h
    for h in headers:
        if target in column_aliases(h):
            return h
    return None


def split_value_unit(s):
    m = VALUE_UNIT_RE.match(str(s or "").strip())
    if not m:
        return str(s or "").strip(), None
    return m.group(1), (m.group(2) or None)


def decide_factor(rule, pol):
    if rule.get("factor") is not None:
        return Decimal(str(rule["factor"])), Decimal(str(rule.get("offset", "0")))
    src = C.canonical_unit(rule.get("from"), pol)
    dst = C.canonical_unit(rule.get("to"), pol)
    dim = C.dimension_of(src, pol)
    if dim and C.dimension_of(dst, pol) == dim:
        table = pol["dimension_factors"][dim]
        if src in table and dst in table:
            return Decimal(table[dst]) / Decimal(table[src]), Decimal("0")
    return None, None


def make_snapshot(input_dir, out_dir):
    snap = out_dir / "raw_snapshot"
    snap.mkdir(parents=True, exist_ok=True)
    records = []
    root = Path(input_dir)
    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
    else:
        return records
    for p in files:
        rel = p.relative_to(root).as_posix() if root.is_dir() else p.name
        dest = snap / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(p, dest)
            records.append({"relative_path": rel, "bytes": dest.stat().st_size,
                            "sha256": C.sha256_file(dest), "snapshot": "raw_snapshot/" + rel})
        except OSError as exc:
            records.append({"relative_path": rel, "error": str(exc)})
    return records


def run(rules_path, input_dir, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rules = C.load_json(rules_path)
    if not isinstance(rules, dict):
        raise ValueError("rules.json 不是合法对象")
    pol = C.load_policy()
    for f, toks in (rules.get("sentinels") or {}).items():
        bad = set(str(t).strip().lower() for t in toks) & {"0", "0.0", "+0", "0.00"}
        if bad:
            raise ValueError("真值 0 不得声明为缺失哨兵: %s (%s)" % (f, sorted(bad)))
    for tok in (rules.get("global_sentinels") or []):
        if str(tok).strip().lower() in ("0", "0.0", "+0", "0.00"):
            raise ValueError("真值 0 不得声明为全局缺失哨兵")
    snapshots = make_snapshot(input_dir, out_dir)

    spec = rules.get("input") or {}
    data_path = spec.get("path")
    if not data_path or not Path(data_path).is_file():
        candidates = []
        root = Path(input_dir)
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
        for p in files:
            if p.suffix.lower() in DATA_EXTS and p.name != "case.json":
                candidates.append(p)
        if not candidates:
            raise FileNotFoundError("未找到可用数据文件")
        data_path = str(candidates[0])
    headers, rows, meta = C.read_table(data_path, spec=spec, policy=pol)
    table_name = Path(data_path).stem
    issues = []
    changes = []
    failures = []
    uncertainty = []
    summary = {"rows_in": len(rows), "rows_out": 0, "missing_cells": 0, "parse_errors": 0,
               "outliers_flagged": 0, "duplicates_dropped": 0, "conflicts": 0,
               "text_repairs": 0, "cell_changes": 0, "change_log_rows": 0,
               "unit_conversions": 0, "date_conversions": 0, "encoding_uncertain": 0,
               "unit_uncertain": 0}

    # --- renames (explicit only)
    for rn in rules.get("renames") or []:
        src, dst = rn.get("from"), rn.get("to")
        if src in headers and dst and dst not in headers:
            i = headers.index(src)
            headers[i] = dst
            changes.append({"row_id": "*", "source_row_id": "*", "table": table_name, "field": src,
                            "action": "rename", "before": src, "after": dst,
                            "rule_id": "rename", "basis": rn.get("basis", "workorder"),
                            "reversible": "yes", "undo": "rename back"})

    # --- prepare derived columns
    derived = {}
    for f in (rules.get("numeric_fields") or []):
        derived[f["field"] + "__num"] = ""
        derived[f["field"] + "__parse_flag"] = ""
    for d in (rules.get("date_repairs") or []):
        derived[d["field"] + "__iso"] = ""
        derived[d["field"] + "__date_flag"] = ""
    for u in (rules.get("unit_conversions") or []):
        dst_unit = C.canonical_unit(u.get("to"), pol)
        derived[u["field"] + "__" + dst_unit] = ""
        derived[u["field"] + "__unit_flag"] = ""
    for q in (rules.get("qc") or []):
        derived["flag_" + q["field"]] = ""
    sent_by_field = defaultdict(list)
    for f, toks in (rules.get("sentinels") or {}).items():
        sent_by_field[f].extend([str(t) for t in toks])
    for tok in (rules.get("global_sentinels") or []):
        for f in headers:
            sent_by_field[f].append(str(tok))
    sent_by_field = {k: list(dict.fromkeys(v)) for k, v in sent_by_field.items()}
    for f, toks in sent_by_field.items():
        if toks and f in headers:
            derived[f + "__missing_type"] = ""
    if rules.get("text_repairs", {}).get("repair_mojibake", True) or rules.get("text_repairs"):
        for f in headers:
            derived[f + "__raw"] = ""
            derived[f + "__repair_flag"] = ""

    missing_types = rules.get("missing_types") or {}
    for tok, mt in pol.get("missing_type_defaults", {}).items():
        missing_types.setdefault(tok, mt)
    text_spec = rules.get("text_repairs") or {}
    text_fields = set(text_spec.get("fields") or headers)

    records = []
    for rid, raw_row in enumerate(rows, 1):
        rec = {"row_id": rid, "source_row_id": rid, "cells": {}, "derived": {k: "" for k in derived},
               "sentinel": {}, "num": {}, "parse_flag": {}, "unit_obs": {}, "unit_val": {}}
        row_dict = dict(zip(headers, raw_row))
        for f in headers:
            v = raw_row[headers.index(f)] if f in headers else ""
            rec["cells"][f] = v

        # explicit cell corrections (authorized only)
        for cc in rules.get("cell_corrections") or []:
            if int(cc.get("row_id", -1)) == rid and cc.get("field") in rec["cells"]:
                expect = str(cc.get("from", ""))
                actual = rec["cells"][cc["field"]]
                if actual == expect:
                    rec["cells"][cc["field"]] = str(cc.get("to", ""))
                    changes.append({"row_id": rid, "source_row_id": rid, "table": table_name,
                                    "field": cc["field"], "action": "cell_correction",
                                    "before": actual, "after": cc["to"],
                                    "rule_id": "cell_correction", "basis": cc.get("basis", "workorder"),
                                    "reversible": "yes", "undo": actual})
                else:
                    issues.append({"row_id": rid, "field": cc["field"], "issue": "cell_correction_conflict",
                                   "expected": expect, "observed": actual, "basis": cc.get("basis", "workorder")})

        # text normalization + mojibake repair
        for f in headers:
            if f not in text_fields:
                continue
            orig = rec["cells"][f]
            new, changed, action, ev = C.normalize_text(orig, pol, text_spec)
            if changed:
                rec["derived"][f + "__raw"] = orig
                rec["derived"][f + "__repair_flag"] = ev or action
                rec["cells"][f] = new
                changes.append({"row_id": rid, "source_row_id": rid, "table": table_name,
                                "field": f, "action": action, "before": orig, "after": new,
                                "rule_id": "text_repairs", "basis": text_spec.get("basis", "policy.json"),
                                "reversible": "yes", "undo": orig})
                summary["text_repairs"] += 1
                summary["cell_changes"] += 1
            if ev == "mojibake_uncertain" or "\ufffd" in new:
                issues.append({"row_id": rid, "field": f, "issue": "encoding_uncertain",
                               "value": orig, "basis": "policy.json"})
                summary["encoding_uncertain"] += 1

        # sentinel classification (exact token match, 0 never sentinel)
        for f in headers:
            toks = sent_by_field.get(f, [])
            if not toks:
                continue
            val = rec["cells"][f]
            if val in toks and val.strip().lower() not in ("0", "0.0", "+0"):
                mt = missing_types.get(val, missing_types.get(val.strip().lower(), "录入缺失"))
                rec["sentinel"][f] = mt
                rec["derived"][f + "__missing_type"] = mt
                summary["missing_cells"] += 1
                changes.append({"row_id": rid, "source_row_id": rid, "table": table_name,
                                "field": f, "action": "sentinel_mark", "before": val, "after": val,
                                "rule_id": "sentinels", "basis": "dictionary/workorder",
                                "reversible": "yes", "undo": "no value altered"})
                if mt != "录入缺失":
                    issues.append({"row_id": rid, "field": f, "issue": "missing_" + mt,
                                   "value": val, "action": "flagged_no_imputation", "basis": "dictionary/workorder"})

        # numeric parse
        for nf in rules.get("numeric_fields") or []:
            f = nf["field"]
            if f not in rec["cells"]:
                continue
            raw_v = rec["cells"][f]
            if f in rec["sentinel"]:
                continue
            v, unit_in_val = split_value_unit(raw_v)
            d, flag = C.parse_decimal(v, nf, pol)
            if d is None:
                rec["derived"][f + "__parse_flag"] = flag or "parse_error"
                summary["parse_errors"] += 1
                issues.append({"row_id": rid, "field": f, "issue": "parse_error",
                               "value": raw_v, "action": "retained_no_imputation", "basis": nf.get("basis", "policy.json")})
            else:
                rec["num"][f] = d
                rec["derived"][f + "__num"] = C.fmt_decimal(d)
                if unit_in_val:
                    rec["unit_obs"][f] = C.canonical_unit(unit_in_val, pol)

        # dates
        for dr in rules.get("date_repairs") or []:
            f = dr["field"]
            if f not in rec["cells"] or f in rec["sentinel"]:
                continue
            iso, flag = C.parse_date(rec["cells"][f], dr.get("formats"), pol)
            if iso:
                rec["derived"][f + "__iso"] = iso
                summary["date_conversions"] += 1
                changes.append({"row_id": rid, "source_row_id": rid, "table": table_name,
                                "field": f, "action": "date_iso", "before": rec["cells"][f],
                                "after": iso, "rule_id": "date_repairs",
                                "basis": dr.get("basis", "policy.json"),
                                "reversible": "yes", "undo": rec["cells"][f]})
            elif flag:
                rec["derived"][f + "__date_flag"] = flag
                issues.append({"row_id": rid, "field": f, "issue": flag,
                               "value": rec["cells"][f], "action": "retained", "basis": dr.get("basis", "policy.json")})

        # reversible unit conversions
        uf = rules.get("unit_conversions") or []
        for idx, u in enumerate(uf):
            f = u["field"]
            if f not in rec["num"]:
                continue
            factor, offset = decide_factor(u, pol)
            if factor is None:
                issues.append({"row_id": rid, "field": f, "issue": "unit_conversion_invalid",
                               "value": rec["cells"][f], "basis": u.get("basis", "")})
                summary["unit_uncertain"] += 1
                continue
            obs = rec["unit_obs"].get(f)
            if u.get("unit_field") and u["unit_field"] in rec["cells"]:
                obs = C.canonical_unit(rec["cells"][u["unit_field"]], pol)
            expected_from = C.canonical_unit(u.get("from"), pol)
            if obs and obs != expected_from:
                if obs not in [C.canonical_unit(x, pol) for x in (u.get("accepted_source_units") or [])]:
                    rec["derived"][f + "__unit_flag"] = "unit_mismatch:" + obs
                    issues.append({"row_id": rid, "field": f, "issue": "unit_uncertain",
                                   "value": rec["cells"][f], "observed_unit": obs,
                                   "expected_unit": expected_from, "basis": u.get("basis", "")})
                    summary["unit_uncertain"] += 1
                    continue
            dst_unit = C.canonical_unit(u.get("to"), pol)
            col = f + "__" + dst_unit
            try:
                new_d = C.convert_decimal(rec["num"][f], factor, offset)
                back = C.convert_decimal(new_d, factor, offset, reverse=True)
                ok = (back == rec["num"][f])
                rec["derived"][col] = C.fmt_decimal(new_d)
                rec["unit_val"][f] = new_d
                summary["unit_conversions"] += 1
                changes.append({"row_id": rid, "source_row_id": rid, "table": table_name, "field": f,
                                "action": "unit_convert", "before": C.fmt_decimal(rec["num"][f]),
                                "after": C.fmt_decimal(new_d),
                                "rule_id": "unit_conversion:%d" % idx,
                                "basis": u.get("basis", "dictionary/workorder"),
                                "reversible": "yes" if ok else "no",
                                "undo": "factor=%s offset=%s roundtrip_ok=%s" % (factor, offset, ok)})
                if u.get("update_unit_field") and u.get("unit_field") in rec["cells"]:
                    old_u = rec["cells"][u["unit_field"]]
                    rec["cells"][u["unit_field"]] = dst_unit
                    changes.append({"row_id": rid, "source_row_id": rid, "table": table_name,
                                    "field": u["unit_field"], "action": "unit_label_update",
                                    "before": old_u, "after": dst_unit,
                                    "rule_id": "unit_conversion:%d" % idx,
                                    "basis": u.get("basis", "dictionary/workorder"),
                                    "reversible": "yes", "undo": old_u})
            except (InvalidOperation, ZeroDivisionError) as exc:
                rec["derived"][f + "__unit_flag"] = "unit_conversion_error"
                issues.append({"row_id": rid, "field": f, "issue": "unit_conversion_error",
                               "value": rec["cells"][f], "error": str(exc), "basis": u.get("basis", "")})
        records.append(rec)

    # --- QC outliers (flag only unless explicit authorization)
    outlier_rows = []
    auth = bool(rules.get("outlier_authorization") or rules.get("cell_corrections"))
    for q in rules.get("qc") or []:
        f = q["field"]
        if f not in headers:
            continue
        vals = [r["num"].get(f) for r in records if f in r["num"]]
        bounds = C.iqr_bounds(vals, pol.get("iqr_k", 1.5)) if q.get("use_iqr", True) else None
        mad_set = C.mad_outlier(vals, pol.get("mad_threshold", 3.5)) if q.get("use_mad", False) else set()
        lo = Decimal(str(q["min"])) if q.get("min") is not None else None
        hi = Decimal(str(q["max"])) if q.get("max") is not None else None
        inc_lo = q.get("include_min", True)
        inc_hi = q.get("include_max", True)
        for r in records:
            if f not in r["num"]:
                continue
            v = r["num"][f]
            crit = []
            if (lo is not None and (v < lo if inc_lo else v <= lo)) or (hi is not None and (v > hi if inc_hi else v >= hi)):
                crit.append("bounds")
            if bounds and (v < bounds[0] or v > bounds[1]):
                crit.append("iqr")
            if v in mad_set:
                crit.append("mad")
            if crit:
                decision = q.get("decision", "flag")
                if decision in ("drop", "winsorize") and not auth:
                    decision = "flag"
                r["derived"]["flag_" + f] = "outlier(" + ";".join(crit) + ");decision=" + decision
                summary["outliers_flagged"] += 1
                outlier_rows.append({"row_id": r["row_id"], "source_row_id": r["source_row_id"],
                                     "field": f, "value": C.fmt_decimal(v),
                                     "criterion": ";".join(crit), "decision": decision,
                                     "rationale": q.get("rationale", "outside dictionary/QC bounds or distribution diagnostic"),
                                     "basis": q.get("basis", "dictionary/workorder")})

    # --- duplicates & conflicts
    dup_cfg = rules.get("duplicates") or {}
    keys = [k for k in (dup_cfg.get("primary_key") or []) if k in headers]
    scope = dup_cfg.get("scope", "primary_key") if keys else "full_row"
    keep = dup_cfg.get("keep", "first")
    key_norm_ops = dup_cfg.get("key_norm", ["strip", "nfkc", "casefold"])
    remove_chars = dup_cfg.get("remove_chars", [" ", "-", "_"])
    groups = defaultdict(list)

    def eq_value(rec, f):
        if f in rec["sentinel"]:
            return ("missing", rec["sentinel"][f])
        if f in rec["num"]:
            return ("num", C.fmt_decimal(rec["num"][f]))
        return ("text", rec["cells"].get(f, ""))

    for r in records:
        if scope == "full_row":
            gk = tuple(r["cells"].get(f, "") for f in headers)
        else:
            gk = tuple(C.normalize_key(r["cells"].get(k, ""), key_norm_ops, remove_chars, pol) for k in keys)
        groups[gk].append(r)

    dup_rows, conflict_rows = [], []
    dropped_ids = set()
    for gk, grp in groups.items():
        if len(grp) < 2:
            continue
        if scope == "full_row":
            keep_rec = grp[0] if keep == "first" else grp[-1]
            for r in grp:
                if r["row_id"] == keep_rec["row_id"]:
                    continue
                dropped_ids.add(r["row_id"])
                dup_rows.append({"row_id": r["row_id"], "source_row_id": r["source_row_id"],
                                 "duplicate_of": keep_rec["row_id"],
                                 "match_type": "full_row", "action": "dropped",
                                 "keep_rule": keep, "basis": dup_cfg.get("basis", "policy.json")})
            continue
        # primary key group: check whether non-key fields are all equivalent
        non_keys = [f for f in headers if f not in keys]
        diff_fields = set()
        canonical = None
        for r in grp:
            sig = tuple(eq_value(r, f) for f in non_keys)
            if canonical is None:
                canonical = sig
            elif sig != canonical:
                for f, a, b in zip(non_keys, canonical, sig):
                    if a != b:
                        diff_fields.add(f)
        if diff_fields:
            for f in sorted(diff_fields):
                conflict_rows.append({"key": " | ".join(gk), "field": f,
                                      "row_ids": ",".join(str(r["row_id"]) for r in grp),
                                      "distinct_values": json.dumps([eq_value(r, f) for r in grp], ensure_ascii=False),
                                      "needs_review": "yes", "basis": dup_cfg.get("basis", "policy.json")})
                summary["conflicts"] += 1
            issues.append({"row_id": grp[0]["row_id"], "field": ",".join(keys),
                           "issue": "primary_key_conflict",
                           "row_ids": ",".join(str(r["row_id"]) for r in grp),
                           "action": "all_retained_needs_review", "basis": dup_cfg.get("basis", "policy.json")})
            continue
        ordered = sorted(grp, key=lambda r: r["row_id"])
        keep_rec = ordered[0] if keep == "first" else ordered[-1]
        for r in ordered:
            if r["row_id"] == keep_rec["row_id"]:
                continue
            dropped_ids.add(r["row_id"])
            dup_rows.append({"row_id": r["row_id"], "source_row_id": r["source_row_id"],
                             "duplicate_of": keep_rec["row_id"],
                             "match_type": "normalized_primary_key_equivalent",
                             "action": "dropped", "keep_rule": keep,
                             "basis": dup_cfg.get("basis", "policy.json")})
            changes.append({"row_id": r["row_id"], "source_row_id": r["source_row_id"],
                            "table": table_name, "field": "*", "action": "duplicate_drop",
                            "before": "row present", "after": "dropped (duplicate_of=%d)" % keep_rec["row_id"],
                            "rule_id": "duplicates", "basis": dup_cfg.get("basis", "policy.json"),
                            "reversible": "yes", "undo": "restore raw row from raw_snapshot"})
            summary["cell_changes"] += 1

    final_records = [r for r in records if r["row_id"] not in dropped_ids]
    summary["rows_out"] = len(final_records)
    summary["duplicates_dropped"] = len(dropped_ids)

    # --- assemble cleaned table
    out_cols = ["row_id", "source_row_id"] + headers + list(derived)
    clean_rows = []
    for r in final_records:
        row = [r["row_id"], r["source_row_id"]]
        row += [r["cells"].get(f, "") for f in headers]
        row += [r["derived"].get(k, "") for k in derived]
        clean_rows.append(row)
    clean_name = "cleaned_%s.csv" % table_name
    C.write_csv(out_dir / clean_name, out_cols, clean_rows)

    C.write_csv(out_dir / "change_log.csv",
                ["row_id", "source_row_id", "table", "field", "action", "before", "after",
                 "rule_id", "basis", "reversible", "undo"],
                [[c.get(k, "") for k in ("row_id", "source_row_id", "table", "field", "action",
                                         "before", "after", "rule_id", "basis", "reversible", "undo")]
                 for c in changes])
    C.write_csv(out_dir / "issues.csv",
                ["row_id", "field", "issue", "value", "action", "basis", "expected", "observed",
                 "observed_unit", "expected_unit", "error", "row_ids"],
                [[i.get(k, "") for k in ("row_id", "field", "issue", "value", "action", "basis",
                                         "expected", "observed", "observed_unit", "expected_unit",
                                         "error", "row_ids")] for i in issues])
    C.write_csv(out_dir / "duplicates.csv",
                ["row_id", "source_row_id", "duplicate_of", "match_type", "action", "keep_rule", "basis"],
                [[d.get(k, "") for k in ("row_id", "source_row_id", "duplicate_of", "match_type",
                                         "action", "keep_rule", "basis")] for d in dup_rows])
    C.write_csv(out_dir / "conflicts.csv",
                ["key", "field", "row_ids", "distinct_values", "needs_review", "basis"],
                [[c.get(k, "") for k in ("key", "field", "row_ids", "distinct_values",
                                         "needs_review", "basis")] for c in conflict_rows])
    C.write_csv(out_dir / "outliers.csv",
                ["row_id", "source_row_id", "field", "value", "criterion", "decision", "rationale", "basis"],
                [[o.get(k, "") for k in ("row_id", "source_row_id", "field", "value", "criterion",
                                         "decision", "rationale", "basis")] for o in outlier_rows])
    summary["change_log_rows"] = len(changes)
    C.dump_json(out_dir / "rules.json", rules)

    # --- workorder specified output files / columns
    wo_spec = {"requested": rules.get("workorder_outputs") or [], "satisfied": [],
               "already_present": [], "unresolved": []}
    for item in wo_spec["requested"]:
        fn = item.get("file")
        if not fn:
            continue
        target = out_dir / fn
        if fn in (clean_name, "quality_report.md", "change_log.csv", "result.json"):
            wo_spec["already_present"].append({"file": fn, "reason": "core artifact"})
            continue
        cols = item.get("columns") or []
        if cols:
            resolved = []
            missing = []
            for c in cols:
                hit = find_column(out_cols, c)
                if hit:
                    resolved.append(hit)
                else:
                    missing.append(c)
            if missing:
                wo_spec["unresolved"].append({"file": fn, "reason": "columns_not_found",
                                              "missing": missing, "source": item.get("source")})
                wo_spec["satisfied"].append({"file": fn, "columns": out_cols,
                                             "fallback": "full_table", "source": item.get("source")})
                cols_use = out_cols
                header_use = out_cols
            else:
                wo_spec["satisfied"].append({"file": fn, "columns": cols,
                                             "column_map": dict(zip(cols, resolved)),
                                             "source": item.get("source")})
                cols_use = resolved
                header_use = cols
            if fn.endswith((".csv", ".tsv")):
                sep = "\t" if fn.endswith(".tsv") else ","
                with target.open("w", encoding="utf-8", newline="") as f:
                    w = csv.writer(f, delimiter=sep)
                    w.writerow(header_use)
                    for r in final_records:
                        rec_row = [r["row_id"], r["source_row_id"]] + [r["cells"].get(f, "") for f in headers] + [r["derived"].get(k, "") for k in derived]
                        mapping = dict(zip(out_cols, rec_row))
                        w.writerow([mapping.get(c, "") for c in cols_use])
        else:
            wo_spec["satisfied"].append({"file": fn, "columns": out_cols,
                                         "fallback": "full_table", "source": item.get("source")})
            shutil.copyfile(out_dir / clean_name, target)
    C.dump_json(out_dir / "workorder_spec.json", wo_spec)

    # --- field-level quality report (single source of truth)
    field_stats = []
    for f in headers:
        sent_cnt = sum(1 for r in final_records if f in r["sentinel"])
        parse_cnt = sum(1 for r in final_records if r["derived"].get(f + "__parse_flag") == "parse_error")
        num_vals = [r["num"][f] for r in final_records if f in r["num"]]
        out_cnt = sum(1 for o in outlier_rows if o["field"] == f)
        types = {}
        for r in final_records:
            mt = r["sentinel"].get(f)
            if mt:
                types[mt] = types.get(mt, 0) + 1
        field_stats.append({"field": f, "n_rows": len(final_records),
                            "n_missing": sent_cnt, "missing_pct": round(100.0 * sent_cnt / max(1, len(final_records)), 3),
                            "missing_types": types, "n_parse_errors": parse_cnt,
                            "n_outliers": out_cnt, "n_numeric": len(num_vals),
                            "min": C.fmt_decimal(min(num_vals)) if num_vals else None,
                            "max": C.fmt_decimal(max(num_vals)) if num_vals else None})
    metrics = {"case_id": rules.get("case_id"), "table": table_name,
               "input": {"path": data_path, "encoding": meta.get("encoding"),
                         "delimiter": meta.get("delimiter"), "sha256": meta.get("sha256"),
                         "bytes": meta.get("bytes"), "encoding_detection": meta.get("encoding_detection"),
                         "delimiter_detection": meta.get("delimiter_detection")},
               "summary": summary, "fields": field_stats,
               "outliers": outlier_rows, "duplicate_groups": dup_rows, "conflicts": conflict_rows,
               "unit_conversions": rules.get("unit_conversions") or [],
               "issues_count": len(issues), "workorder_spec": wo_spec}
    C.dump_json(out_dir / "report_metrics.json", metrics)

    lines = ["# 数据清洗质量报告（%s）" % table_name, "",
             "> 指标由清洗结果表计算生成，与 `report_metrics.json` 同源；`" + clean_name + "` 为清洗表。",
             "", "## 概览", "",
             "| 指标 | 值 |", "|---|---|",
             "| 输入行数 | %d |" % summary["rows_in"],
             "| 清洗后行数 | %d |" % summary["rows_out"],
             "| 缺失格数（分型标记，不填补） | %d |" % summary["missing_cells"],
             "| 数值解析失败 | %d |" % summary["parse_errors"],
             "| 异常标记 | %d |" % summary["outliers_flagged"],
             "| 去重删除行 | %d |" % summary["duplicates_dropped"],
             "| 主键冲突组字段数 | %d |" % summary["conflicts"],
             "| 文本修复格数 | %d |" % summary["text_repairs"],
             "| 单位换算格数 | %d |" % summary["unit_conversions"],
             "| 日期 ISO 化格数 | %d |" % summary["date_conversions"],
             "| 变更账目条数 | %d |" % summary["change_log_rows"],
             "| 问题清单条数 | %d |" % len(issues), "",
             "## 字段级问题清单", "",
             "| 字段 | 行数 | 缺失数 | 缺失率% | 缺失分型 | 解析失败 | 异常数 | 数值范围 |",
             "|---|---|---|---|---|---|---|---|"]
    for fs in field_stats:
        rng = "" if fs["min"] is None else "%s ~ %s" % (fs["min"], fs["max"])
        lines.append("| %s | %d | %d | %.3f | %s | %d | %d | %s |" % (
            fs["field"], fs["n_rows"], fs["n_missing"], fs["missing_pct"],
            json.dumps(fs["missing_types"], ensure_ascii=False) if fs["missing_types"] else "-",
            fs["n_parse_errors"], fs["n_outliers"], rng or "-"))
    lines += ["", "## 处理动作与依据", "",
              "- 编码探测：%s（%s）；分隔符：%s" % (meta.get("encoding"), meta.get("encoding_detection", {}).get("method"),
                                              meta.get("delimiter")),
              "- 缺失：仅分型标记，不填补、不推断总体；真值 0 保留。",
              "- 异常：物理/QC 上下限优先，默认只标记；逐条见 `outliers.csv`。",
              "- 重复：按 %s 规范化分组；仅完全等价才删除，冲突见 `conflicts.csv`。"
              % (", ".join(keys) if keys else "整行"),
              "- 逐格改动详见 `change_log.csv`；问题详见 `issues.csv`。", "",
              "## 机器可读指标", "", "<<<REPORT_METRICS_JSON>>>",
              json.dumps(metrics, ensure_ascii=False, sort_keys=True), "<<<END_REPORT_METRICS_JSON>>>", ""]
    (out_dir / "quality_report.md").write_text("\n".join(lines), encoding="utf-8")

    # --- result.json skeleton with output_contract fields
    sources = [{"name": x["relative_path"], "sha256": x["sha256"], "bytes": x["bytes"]}
               for x in rules["derived_context"].get("input_inventory", []) if "sha256" in x]
    result = {
        "case_id": rules.get("case_id"),
        "status": "partial",
        "status_reason": "cleaning completed; pending independent verification",
        "summary": summary,
        "artifacts": {"cleaned_table": [clean_name], "rules": "rules.json",
                      "change_log": "change_log.csv", "issues": "issues.csv",
                      "duplicates": "duplicates.csv", "conflicts": "conflicts.csv",
                      "outliers": "outliers.csv", "quality_report": "quality_report.md",
                      "report_metrics": "report_metrics.json",
                      "workorder_spec": "workorder_spec.json",
                      "raw_snapshot": "raw_snapshot/",
                      "workorder": [s["file"] for s in wo_spec["satisfied"]]},
        "sources": sources,
        "uncertainty": uncertainty,
        "change_records": {"count": len(changes), "detail_file": "change_log.csv"},
        "failures": failures,
        "input_read": meta,
        "snapshots": snapshots,
        "output_contract_fields": rules.get("contract_fields") or [],
        "output_contract": {"required": rules.get("contract_fields") or [],
                            "present": [], "auto_filled": [], "unresolved": []},
    }
    C.dump_json(out_dir / "result.json", result)
    print(json.dumps({"cleaned": clean_name, "rows_in": summary["rows_in"],
                      "rows_out": summary["rows_out"], "changes": len(changes),
                      "issues": len(issues)}, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    raise SystemExit(run(args.rules, args.input, args.out))


if __name__ == "__main__":
    main()
