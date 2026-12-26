#!/usr/bin/env python3
"""Inventory inputs and derive conservative, evidence-backed cleaning rules."""
from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C

DATA_EXT = (".csv", ".tsv", ".txt", ".data", ".dat", ".xlsx", ".xlsm", ".db", ".sqlite", ".sqlite3")
DOC_EXT = (".md", ".markdown", ".json", ".txt")
RULE_KEYS = ("renames", "text_repairs", "date_repairs", "sentinels", "missing_types",
             "numeric_fields", "unit_conversions", "cell_corrections", "qc", "duplicates",
             "cross_table", "workorder_outputs")

NUMERIC_TYPES = {"number", "numeric", "float", "double", "integer", "int", "real", "数值", "连续"}
ID_TYPES = {"id", "identifier", "key", "primary_key", "主键", "编号", "标识"}
DATE_TYPES = {"date", "datetime", "date-time", "日期", "时间"}


def inventory(root):
    root = Path(root)
    out = []
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        out.append({"path": str(p), "relative_path": p.relative_to(root).as_posix(),
                    "name": p.name, "ext": p.suffix.lower(), "bytes": len(raw),
                    "sha256": C.sha256_bytes(raw)})
    return out


def read_text_auto(path, limit=200000):
    p = Path(path)
    raw = p.read_bytes()
    enc = C.detect_encoding(raw)["encoding"] or "latin-1"
    return C.decode_bytes(raw, enc)[:limit]


def contract_fields(contract):
    if contract is None:
        return []
    if isinstance(contract, list):
        return [x if isinstance(x, str) else str(x.get("name", "")) for x in contract if isinstance(x, (str, dict))]
    if isinstance(contract, dict):
        for key in ("fields", "properties", "outputs"):
            if isinstance(contract.get(key), (list, dict)):
                return contract_fields(contract[key])
        meta = {"title", "description", "type", "version", "$schema", "additionalProperties"}
        return [str(k) for k in contract if k not in meta]
    return []


def pick_contract(case):
    if not isinstance(case, dict):
        return None
    if case.get("output_contract") is not None:
        return case.get("output_contract")
    for k, v in case.items():
        if "contract" in str(k).lower() and isinstance(v, (dict, list)):
            return v
    for k in ("required_outputs", "requiredOutputs", "outputs", "output_fields"):
        if isinstance(case.get(k), (dict, list)):
            return case[k]
    return None


def _tokens(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return []


def parse_md_table_dictionary(text, source):
    """Parse Markdown tables with a field-name column and semantic columns."""
    fields = {}
    lines = text.splitlines()
    header = None
    for idx, line in enumerate(lines, 1):
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")):
            header = None
            continue
        cells = [c.strip().strip("`") for c in s.strip("|").split("|")]
        low = [c.lower() for c in cells]
        if any(k in low for k in ("字段", "field", "column", "列名", "指标", "变量名")):
            header = cells
            continue
        if header is None or all(re.fullmatch(r"[-: ]+", c) for c in cells):
            continue
        row = dict(zip(header, cells))
        name = next((row.get(h) for h in header if h.lower() in ("字段", "field", "column", "列名", "指标", "变量名")), None)
        if not name or name.startswith("—") or name.startswith("-"):
            continue
        meta = {"basis": "%s:L%d" % (source, idx), "raw": row}
        for h, v in row.items():
            hl = h.lower()
            if not v or v in ("—", "-", "–", "N/A", "无"):
                continue
            if any(k in hl for k in ("类型", "type", "dtype")):
                meta["type"] = v.lower()
            elif "单位" in hl and "目标" not in hl:
                meta["unit"] = v
            elif any(k in hl for k in ("目标单位", "换算目标", "convert_to", "target_unit")):
                meta["target_unit"] = v
            elif any(k in hl for k in ("下限", "min", "qc_min", "最低")):
                try:
                    meta["qc_min"] = str(Decimal(v))
                except Exception:
                    pass
            elif any(k in hl for k in ("上限", "max", "qc_max", "最高")):
                try:
                    meta["qc_max"] = str(Decimal(v))
                except Exception:
                    pass
            elif any(k in hl for k in ("缺失码", "sentinel", "missing_code", "missing")):
                meta["missing_codes"] = [t.strip() for t in re.split(r"[,，;；、/|]", v) if t.strip()]
            elif any(k in hl for k in ("含义", "说明", "语义", "description", "meaning")):
                meta["meaning"] = v
            elif any(k in hl for k in ("格式", "format")):
                meta["date_format"] = v
            elif any(k in hl for k in ("主键", "key", "role")):
                meta["role"] = v.lower()
        fields[name] = meta
    return fields


def parse_json_dictionary(obj, source):
    fields = {}
    if isinstance(obj, dict):
        entries = obj.get("fields") or obj.get("dictionary") or obj.get("columns") or obj
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, dict):
                    name = item.get("name") or item.get("field") or item.get("column")
                    if isinstance(name, str):
                        fields[name] = {**item, "basis": "%s:%s" % (source, name)}
        elif isinstance(entries, dict):
            for name, meta in entries.items():
                if isinstance(meta, dict):
                    fields[name] = {**meta, "basis": "%s:%s" % (source, name)}
                elif isinstance(meta, str):
                    fields[name] = {"meaning": meta, "basis": "%s:%s" % (source, name)}
    return fields


def parse_workorder_outputs(text, source):
    """Extract explicitly requested output filenames and column lists."""
    out = []
    seen = set()
    ext_pat = r"(?:\.csv|\.tsv|\.json|\.md|\.txt|\.xlsx)"
    for idx, line in enumerate(text.splitlines(), 1):
        for m in re.finditer(r"(?:输出|交付|生成|保存为|写入|文件|output|deliver|write)[^\n]{0,40}?([A-Za-z0-9_\-\u4e00-\u9fff]+" + ext_pat + r")", line, re.I):
            fn = m.group(1)
            if fn in seen or fn in ("result.json", "rules.json", "case.json"):
                continue
            seen.add(fn)
            # Look for an explicit column list on the same line or next few lines
            cols = []
            cm = re.search(r"(?:列|字段|columns?)[:：]\s*([^\n。；;]+)", line, re.I)
            if not cm:
                tail = "\n".join(text.splitlines()[idx:idx + 3])
                cm = re.search(r"(?:列|字段|columns?)[:：]\s*([^\n。；;]+)", tail, re.I)
            if cm:
                raw = cm.group(1)
                raw = re.split(r"[。；;]|\)|）", raw)[0]
                cols = [c.strip().strip("`\"'") for c in re.split(r"[,，、|]", raw) if c.strip()]
                cols = [c for c in cols if len(c) <= 60 and not c.startswith("其中")]
            out.append({"file": fn, "columns": cols, "source": "%s:L%d" % (source, idx)})
    return out


def parse_workorder_rules(text, source):
    """Conservatively extract only explicit statements from workorder/task text."""
    hints = {"sentinels": [], "unit_conversions": [], "qc": [], "primary_key": [], "outlier_authorization": []}
    lines = text.splitlines()
    for idx, line in enumerate(lines, 1):
        basis = "%s:L%d" % (source, idx)
        # explicit sentinel statements
        if re.search(r"(?:缺失码|哨兵|sentinel|missing code)", line, re.I):
            for tok in re.findall(r"(?:-999\d*(?:\.0)?|<LOD\b|<LOQ\b|\bND\b|\bNA\b|N/A|ＮＡ|null|低于检出限|未检出)", line, re.I):
                hints["sentinels"].append({"token": tok, "basis": basis})
        # explicit primary key
        m = re.search(r"(?:主键|primary key|key)\s*(?:为|是|:|：|=)\s*[`\"']?([A-Za-z_][A-Za-z0-9_\-]*)", line, re.I)
        if m:
            hints["primary_key"].append({"key": m.group(1), "basis": basis})
        # explicit qc bounds
        m = re.search(r"([A-Za-z_][A-Za-z0-9_\-]*)\s*(?:物理|QC|有效)?\s*(?:范围|上限|下限|范围)\s*(?:为|是|:|：|=)?\s*([<>=≤≥]?\s*-?\d+(?:\.\d+)?)\s*(?:[-~–—到至]\s*([<>=≤≥]?\s*-?\d+(?:\.\d+)?))?", line)
        if m:
            hints["qc"].append({"field": m.group(1), "min": m.group(2), "max": m.group(3), "basis": basis})
        # explicit unit conversion factor
        m = re.search(r"([A-Za-z_][A-Za-z0-9_\-]*)\s*(?:由|从)\s*([A-Za-zμµ°/·\-\d]+)\s*(?:换算|转换|转)\s*(?:为|到|至)\s*([A-Za-zμµ°/·\-\d]+)[^。\n]{0,40}?(?:倍率|因子|factor|×)\s*[=:：]?\s*(\d+(?:\.\d+)?)", line, re.I)
        if m:
            hints["unit_conversions"].append({"field": m.group(1), "from": m.group(2),
                                              "to": m.group(3), "factor": m.group(4), "basis": basis})
        if re.search(r"(?:允许|授权).{0,20}(?:剔除|删除|盖帽|winsorize|填补|替代)", line, re.I):
            hints["outlier_authorization"].append({"text": line.strip()[:240], "basis": basis})
    return hints


def translate_case_rules(case):
    """Translate explicit machine-readable rules in case.json; never guess policies."""
    out = {"sentinels": {}, "missing_types": {}, "renames": [], "unit_conversions": [],
           "qc": [], "cell_corrections": [], "date_repairs": [], "numeric_fields": [],
           "duplicates": {}, "inputs": None, "workorder_outputs": []}
    if not isinstance(case, dict):
        return out

    def put_tokens(container, basis):
        if isinstance(container, dict):
            for f, toks in container.items():
                out["sentinels"].setdefault(str(f), [])
                for t in _tokens(toks):
                    if t not in out["sentinels"][str(f)]:
                        out["sentinels"][str(f)].append(t)
        else:
            out["_global_sentinels"] = _tokens(container)

    for key in ("sentinels", "missing_tokens", "missing_codes"):
        if case.get(key) is not None:
            put_tokens(case[key], "case.json:" + key)
    rules = case.get("rules") if isinstance(case.get("rules"), dict) else {}
    for key in ("sentinels", "missing_tokens", "missing_codes"):
        if rules.get(key) is not None:
            put_tokens(rules[key], "case.json:rules." + key)
    if isinstance(case.get("missing_types"), dict):
        out["missing_types"].update({str(k): str(v) for k, v in case["missing_types"].items()})
    if isinstance(rules.get("missing_types"), dict):
        out["missing_types"].update({str(k): str(v) for k, v in rules["missing_types"].items()})

    def _items(value):
        if isinstance(value, list):
            return value
        return _tokens(value)

    for key in ("renames", "column_renames"):
        for item in (_items(case.get(key)) + _items(rules.get(key))):
            if isinstance(item, dict) and item.get("from") and item.get("to"):
                out["renames"].append({"from": str(item["from"]), "to": str(item["to"]),
                                       "basis": "case.json:" + key})
    for key in ("cell_corrections", "corrections"):
        for item in (_items(case.get(key)) + _items(rules.get(key))):
            if isinstance(item, dict) and item.get("field") and item.get("row_id") is not None:
                out["cell_corrections"].append({"row_id": item["row_id"],
                                                "field": str(item["field"]),
                                                "from": str(item.get("from", "")),
                                                "to": str(item.get("to", "")),
                                                "basis": "case.json:" + key})

    # units: dict of field -> {from,to,factor,offset,unit_field} or list
    pol = C.load_policy()
    units = case.get("units") or case.get("unit_rules") or rules.get("units") or rules.get("unit_rules")
    if isinstance(units, list):
        units = {str(u.get("field")): u for u in units if isinstance(u, dict) and u.get("field")}
    if isinstance(units, dict):
        for field, spec in units.items():
            if not isinstance(spec, dict):
                continue
            factors = spec.get("factors")
            if isinstance(factors, dict):
                for src_u, f in factors.items():
                    if isinstance(f, dict):
                        fac, off = f.get("factor"), f.get("offset", "0")
                    else:
                        fac, off = f, "0"
                    if fac is not None and spec.get("to"):
                        out["unit_conversions"].append({"field": field, "from": C.canonical_unit(src_u, pol),
                                                        "to": C.canonical_unit(spec["to"], pol),
                                                        "factor": str(fac), "offset": str(off),
                                                        "unit_field": spec.get("unit_field"),
                                                        "basis": "case.json:units." + field})
            elif spec.get("factor") is not None and spec.get("to"):
                out["unit_conversions"].append({"field": field,
                                                "from": C.canonical_unit(spec.get("from") or "", pol),
                                                "to": C.canonical_unit(spec["to"], pol),
                                                "factor": str(spec["factor"]),
                                                "offset": str(spec.get("offset", "0")),
                                                "unit_field": spec.get("unit_field"),
                                                "basis": "case.json:units." + field})

    qcs = case.get("qc") or case.get("qc_rules") or rules.get("qc") or rules.get("qc_rules")
    if isinstance(qcs, dict):
        qcs = [{"field": k, **v} if isinstance(v, dict) else {"field": k, "min": v} for k, v in qcs.items()]
    for item in _items(qcs):
        if isinstance(item, dict) and item.get("field"):
            q = {"field": str(item["field"]), "basis": "case.json:qc", "decision": "flag"}
            for k in ("min", "max", "include_min", "include_max", "use_iqr", "use_mad"):
                if k in item:
                    q[k] = item[k]
            out["qc"].append(q)

    ded = case.get("dedupe") or rules.get("duplicates") or rules.get("dedupe")
    if isinstance(ded, dict):
        keys = _tokens(ded.get("keys") or ded.get("primary_key") or ded.get("key"))
        if keys:
            out["duplicates"] = {"primary_key": keys,
                                 "scope": str(ded.get("scope", "primary_key")),
                                 "keep": str(ded.get("keep", "first")),
                                 "basis": "case.json:dedupe"}
    for key in ("primary_key", "dedupe_keys"):
        if case.get(key) and not out["duplicates"]:
            out["duplicates"] = {"primary_key": _tokens(case[key]), "scope": "primary_key",
                                 "keep": "first", "basis": "case.json:" + key}

    if isinstance(case.get("inputs"), list) and case["inputs"]:
        out["inputs"] = case["inputs"]
    # Fields with explicit units or QC bounds are numeric by declaration.
    numeric_names = list(dict.fromkeys(
        [str(x.get("field")) for x in out["unit_conversions"] if x.get("field")] +
        [str(x.get("field")) for x in out["qc"] if x.get("field")] +
        [str(x) for x in _tokens(case.get("numeric_fields"))] +
        [str(x) for x in _tokens(rules.get("numeric_fields"))]
    ))
    seen_num = set()
    for f in numeric_names:
        if f not in seen_num:
            seen_num.add(f)
            out["numeric_fields"].append({"field": f, "basis": "case.json:units/qc/numeric_fields"})
    return out


def derive_rules(input_dir, explicit_case=None):
    input_dir = Path(input_dir)
    inv = inventory(input_dir)
    case_path = next((Path(x["path"]) for x in inv if x["name"] == "case.json"), None)
    case = C.load_json(case_path) if case_path else (explicit_case or {})
    case_id = None
    if isinstance(case, dict):
        for k in ("case_id", "caseId", "caseID", "id", "name"):
            if isinstance(case.get(k), (str, int)) and str(case[k]).strip():
                case_id = str(case[k]).strip()
                break
    docs = []
    data = []
    for x in inv:
        if x["ext"] in DATA_EXT and x["name"] not in ("case.json",):
            data.append(x)
        elif x["ext"] in DOC_EXT:
            docs.append(x)

    dict_docs = [x for x in docs if re.search(r"dict|字典|schema|字段", x["name"], re.I)]
    wo_docs = [x for x in docs if re.search(r"workorder|work_order|工单|清洗|task", x["name"], re.I)]
    if not dict_docs:
        dict_docs = docs
    if not wo_docs:
        wo_docs = [x for x in docs if x["name"].lower().startswith("task")]

    fields = {}
    for x in dict_docs:
        text = read_text_auto(x["path"])
        if x["ext"] == ".json":
            try:
                fields.update(parse_json_dictionary(json.loads(text), x["name"]))
            except Exception:
                fields.update(parse_md_table_dictionary(text, x["name"]))
        else:
            fields.update(parse_md_table_dictionary(text, x["name"]))
    # Case-embedded dictionary
    if isinstance(case, dict):
        for key in ("dictionary", "data_dictionary", "schema", "fields"):
            if isinstance(case.get(key), (dict, list)):
                fields.update(parse_json_dictionary({key: case[key]}, "case.json:" + key))

    wo_text = "\n".join(read_text_auto(x["path"]) for x in wo_docs)
    wo_outputs = []
    for x in wo_docs:
        wo_outputs.extend(parse_workorder_outputs(read_text_auto(x["path"]), x["name"]))
    wo_hints = parse_workorder_rules(wo_text, ",".join(x["name"] for x in wo_docs) or "task.md")

    pol = C.load_policy()
    sentinels = {}
    missing_types = {}
    field_rules = {}
    primary_keys = []
    unit_conversions = []
    qc_rules = []
    date_repairs = []

    for name, meta in fields.items():
        basis = meta.get("basis", "dictionary")
        typ = str(meta.get("type") or meta.get("dtype") or meta.get("role") or "").lower()
        codes = _tokens(meta.get("missing_codes") or meta.get("sentinels") or meta.get("missing_tokens"))
        for tok in codes:
            sentinels.setdefault(name, [])
            if tok not in sentinels[name]:
                sentinels[name].append(tok)
            lt = tok.strip().lower()
            if any(lt.startswith(p.lower()) for p in pol.get("lod_prefixes", [])):
                missing_types[tok] = "低于检出限"
            elif lt in ("nd", "未检出", "not detected"):
                missing_types[tok] = "未检测"
            elif lt in ("不适用", "n/a (not applicable)"):
                missing_types[tok] = "不适用"
            else:
                missing_types[tok] = "录入缺失"
        if typ in NUMERIC_TYPES or meta.get("numeric") is True:
            spec = {"field": name, "basis": basis}
            if meta.get("unit"):
                spec["unit"] = C.canonical_unit(meta["unit"], pol)
            field_rules[name] = spec
            lo, hi = meta.get("qc_min"), meta.get("qc_max")
            if lo is not None or hi is not None:
                q = {"field": name, "basis": basis, "decision": "flag"}
                if lo is not None:
                    q["min"] = str(lo)
                if hi is not None:
                    q["max"] = str(hi)
                qc_rules.append(q)
            ct = meta.get("convert_to")
            target = meta.get("target_unit") or (ct.get("unit") if isinstance(ct, dict) else None)
            if target and spec.get("unit"):
                src_u, dst_u = spec["unit"], C.canonical_unit(target, pol)
                dim = C.dimension_of(src_u, pol)
                if dim and C.dimension_of(dst_u, pol) == dim:
                    factor = Decimal(pol["dimension_factors"][dim][dst_u]) / Decimal(pol["dimension_factors"][dim][src_u])
                    unit_conversions.append({"field": name, "from": src_u, "to": dst_u,
                                             "factor": C.fmt_decimal(factor), "offset": "0",
                                             "basis": basis + " (dimension factor)"})
        elif typ in ID_TYPES or meta.get("role") in ("id", "primary_key", "主键"):
            primary_keys.append(name)
        elif typ in DATE_TYPES:
            date_repairs.append({"field": name, "formats": ([meta["date_format"]] if meta.get("date_format") else None),
                                 "output": "iso-date", "basis": basis})

    for h in wo_hints["sentinels"]:
        missing_types.setdefault(h["token"], "录入缺失")
    for h in wo_hints["primary_key"]:
        if h["key"] not in primary_keys:
            primary_keys.append(h["key"])
    for h in wo_hints["unit_conversions"]:
        if not any(u["field"] == h["field"] for u in unit_conversions):
            unit_conversions.append({"field": h["field"], "from": h["from"], "to": h["to"],
                                     "factor": h["factor"], "offset": "0", "basis": h["basis"]})

    # Global sentinels from explicit case declarations
    global_sentinels = []
    if isinstance(case, dict):
        for key in ("sentinels", "missing_tokens", "missing_codes"):
            global_sentinels.extend(_tokens(case.get(key)))
        if isinstance(case.get("rules"), dict):
            global_sentinels.extend(_tokens(case["rules"].get("sentinels")))
    for tok in global_sentinels:
        missing_types.setdefault(tok, "录入缺失")

    choices = []
    for x in data:
        if x["name"] == "case.json":
            continue
        try:
            hdrs, rows, meta = C.read_table(x["path"], policy=pol)
            choices.append({"name": x["name"], "path": x["path"], "rel": x["relative_path"],
                            "columns": hdrs, "n_rows": len(rows), "meta": meta})
        except Exception as exc:
            choices.append({"name": x["name"], "path": x["path"], "rel": x["relative_path"],
                            "error": str(exc)})

    primary = next((c for c in choices if "error" not in c), None)
    rules = {
        "case_id": case_id or "unknown",
        "policy_version": pol["policy_version"],
        "input": {"path": primary["path"] if primary else None,
                  "encoding": "auto", "delimiter": "auto", "sheet": None, "table": None, "query": None},
        "encoding_candidates": pol["encoding_candidates"],
        "renames": [],
        "text_repairs": {"fields": [], "trim": True, "collapse_whitespace": True, "unicode": "NFC",
                         "repair_mojibake": True, "replacements": {}, "basis": "policy.json conservative default"},
        "date_repairs": date_repairs,
        "sentinels": sentinels,
        "missing_types": missing_types,
        "global_sentinels": global_sentinels,
        "numeric_fields": list(field_rules.values()),
        "unit_conversions": unit_conversions,
        "cell_corrections": [],
        "qc": qc_rules,
        "duplicates": {"primary_key": primary_keys, "key_norm": ["strip", "nfkc", "casefold"],
                       "remove_chars": [" ", "-", "_"], "keep": "first", "scope": "primary_key",
                       "basis": "dictionary.md/workorder.md" if (dict_docs or wo_docs) else "policy.json conservative default"},
        "cross_table": {"enabled": False},
        "tables": [c for c in choices if "error" not in c],
        "workorder_outputs": wo_outputs,
        "output_contract": pick_contract(case),
        "contract_fields": contract_fields(pick_contract(case)),
        "derived_context": {
            "dictionary_docs": [x["name"] for x in dict_docs],
            "workorder_docs": [x["name"] for x in wo_docs],
            "workorder_hints": wo_hints,
            "table_choices": choices,
            "input_inventory": inv,
        },
    }
    # Explicit machine-readable case rules take precedence over derived ones.
    exp = translate_case_rules(case)
    for f, toks in exp["sentinels"].items():
        rules["sentinels"][f] = list(dict.fromkeys(list(toks) + list(rules["sentinels"].get(f, []))))
    if exp.get("_global_sentinels"):
        rules["global_sentinels"] = list(dict.fromkeys(exp["_global_sentinels"] + rules["global_sentinels"]))
    rules["missing_types"].update(exp["missing_types"])
    for key in ("renames", "cell_corrections", "unit_conversions", "qc", "date_repairs", "numeric_fields"):
        if exp[key]:
            rules[key] = exp[key] + rules[key]
    if exp["duplicates"]:
        rules["duplicates"].update(exp["duplicates"])
    return rules


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--print", action="store_true")
    args = ap.parse_args()
    rules = derive_rules(args.input)
    C.dump_json(args.out, rules)
    if args.print:
        print(json.dumps({k: rules[k] for k in ("case_id", "input", "numeric_fields",
                                                "unit_conversions", "qc", "duplicates",
                                                "workorder_outputs", "contract_fields")},
                         ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"rules": args.out, "case_id": rules["case_id"],
                          "tables": [c["name"] for c in rules["derived_context"]["table_choices"]],
                          "fields": len(rules["numeric_fields"]),
                          "contract_fields": len(rules["contract_fields"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
