#!/usr/bin/env python3
"""Shared primitives for reproducible scientific data cleaning (stdlib-first)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

POLICY_PATH = Path(__file__).resolve().parent.parent / "assets" / "policy.json"


def load_policy(path=None):
    p = Path(path) if path else POLICY_PATH
    return json.loads(p.read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def dump_json(path, obj, indent=2):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=indent, sort_keys=True) + "\n", encoding="utf-8")


def write_csv(path, headers, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_MINIMAL)
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else str(v) for v in r])


def read_csv_text(text, delimiter=","):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = [r for r in reader]
    if not rows:
        return [], []
    headers = [h.strip() for h in rows[0]]
    if headers:
        headers[0] = headers[0].lstrip("\ufeff")
    body = []
    for r in rows[1:]:
        if not any(c.strip() for c in r):
            continue
        body.append(r + [""] * max(0, len(headers) - len(r)))
    return headers, body


# ---------------------------------------------------------------- encoding

def _score_decoded(text, enc):
    if "\x00" in text:
        return -1e6
    n = max(1, len(text))
    bad = text.count("\ufffd")
    ctrl = sum(1 for ch in text if ord(ch) < 32 and ch not in "\r\n\t")
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f")
    accents = sum(1 for ch in text if "\u00c0" <= ch <= "\u024f" or ch in "µμg°℃±×–—“”’")
    printable = sum(1 for ch in text if ch.isprintable() or ch in "\r\n\t")
    score = 100.0 * printable / n - 200.0 * bad / n - 50.0 * ctrl / n
    score += min(10.0, 3.0 * cjk / n * 100) + min(5.0, 2.0 * accents / n * 100)
    if enc in ("cp1252", "latin-1") and cjk > 0:
        score -= 15.0
    return round(score, 3)


def detect_encoding(raw: bytes, candidates=None, policy=None):
    pol = policy or load_policy()
    cands = list(candidates or pol.get("encoding_candidates", ["utf-8-sig", "utf-8", "gb18030", "big5", "cp1252", "latin-1"]))
    bom_map = [
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe\x00\x00", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ]
    for bom, enc in bom_map:
        if raw.startswith(bom):
            try:
                return {"encoding": enc, "score": 100.0, "method": "bom", "candidates": {enc: 100.0}}
            except Exception:
                pass
    scores = {}
    for enc in cands:
        try:
            text = raw.decode(enc)
        except Exception:
            continue
        scores[enc] = _score_decoded(text, enc)
    if not scores:
        return {"encoding": None, "score": -1e6, "method": "failed", "candidates": {}}
    best = max(scores, key=lambda k: (scores[k], -cands.index(k) if k in cands else 0))
    uncertain = scores[best] < 80.0
    return {"encoding": best, "score": scores[best], "method": "scored",
            "uncertain": uncertain, "candidates": scores}


def detect_delimiter(text, candidates=None, policy=None):
    pol = policy or load_policy()
    cands = list(candidates or pol.get("delimiter_candidates", [",", "\t", ";", "|"]))
    sample = "\n".join(text.splitlines()[:30])
    scores = {}
    for sep in cands:
        try:
            rows = [r for r in csv.reader(io.StringIO(sample, newline=""), delimiter=sep) if r]
        except Exception:
            continue
        if len(rows) < 2:
            continue
        widths = [len(r) for r in rows]
        modal = max(set(widths), key=widths.count)
        consistency = widths.count(modal) / len(widths)
        scores[sep] = round(consistency * 100 + min(10, modal) - (0 if modal > 1 else 100), 2)
    if not scores:
        return {"delimiter": ",", "scores": {}, "uncertain": True}
    best = max(scores, key=lambda k: (scores[k], -cands.index(k) if k in cands else 0))
    return {"delimiter": best, "scores": scores, "uncertain": scores[best] < 70}


def decode_bytes(raw, enc):
    return raw.decode(enc, errors="replace")


def read_table(path, spec=None, policy=None):
    """Return (headers, rows, meta). Rows are lists of strings."""
    spec = spec or {}
    pol = policy or load_policy()
    p = Path(path)
    raw = p.read_bytes()
    ext = p.suffix.lower()
    sha = sha256_bytes(raw)
    meta = {"path": str(p), "name": p.name, "bytes": len(raw), "sha256": sha, "ext": ext}

    if ext in (".db", ".sqlite", ".sqlite3"):
        uri = "file:%s?mode=ro" % p.resolve().as_uri().replace("file://", "")
        con = sqlite3.connect(uri, uri=True)
        try:
            cur = con.cursor()
            query = spec.get("query")
            table = spec.get("table")
            if query:
                cur.execute(query)
                headers = [d[0] for d in cur.description]
                rows = [[("" if v is None else str(v)) for v in r] for r in cur.fetchall()]
            else:
                if not table:
                    cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                    t = cur.fetchone()
                    if not t:
                        raise ValueError("SQLite 中无表")
                    table = t[0]
                cur.execute('SELECT * FROM "%s"' % table.replace('"', '""'))
                headers = [d[0] for d in cur.description]
                rows = [[("" if v is None else str(v)) for v in r] for r in cur.fetchall()]
            meta.update({"kind": "sqlite", "table": table, "encoding": "n/a", "delimiter": "n/a"})
            return headers, rows, meta
        finally:
            con.close()

    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as exc:
            raise RuntimeError("读取 XLSX 需要 openpyxl，当前环境缺失") from exc
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            sheet = spec.get("sheet") or (wb.sheetnames[0] if wb.sheetnames else None)
            ws = wb[sheet] if sheet else wb.active
            data = [["" if c is None else str(c) for c in row] for row in ws.iter_rows(values_only=True)]
            if not data:
                return [], [], meta
            headers = [str(h).strip() for h in data[0]]
            rows = [r + [""] * max(0, len(headers) - len(r)) for r in data[1:] if any(str(c).strip() for c in r)]
            meta.update({"kind": "xlsx", "sheet": sheet, "encoding": "n/a", "delimiter": "n/a"})
            return headers, rows, meta
        finally:
            wb.close()

    enc_spec = spec.get("encoding") or "auto"
    if enc_spec == "auto":
        enc_info = detect_encoding(raw, policy=pol)
        enc = enc_info["encoding"]
        meta["encoding_detection"] = enc_info
        if enc is None:
            raise ValueError("无法识别文件编码")
    else:
        enc = enc_spec
        meta["encoding_detection"] = {"encoding": enc, "method": "explicit"}
    text = decode_bytes(raw, enc)
    sep_spec = spec.get("delimiter") or "auto"
    if sep_spec == "auto":
        sep_info = detect_delimiter(text, policy=pol)
        sep = sep_info["delimiter"]
        meta["delimiter_detection"] = sep_info
    else:
        sep = sep_spec
        meta["delimiter_detection"] = {"delimiter": sep, "method": "explicit"}
    headers, rows = read_csv_text(text, sep)
    if not headers:
        raise ValueError("表格为空或无法解析表头")
    meta.update({"kind": "csv", "encoding": enc, "delimiter": sep})
    return headers, rows, meta


# ---------------------------------------------------------------- text

ZW = set()
NBSP = set()


def _init_space_sets(pol):
    ZW.clear(); NBSP.clear()
    ZW.update(pol.get("zero_width_chars", ["\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"]))
    NBSP.update(pol.get("space_chars", ["\u00a0", "\u3000", "\u2007", "\u202f"]))


def repair_mojibake(s, policy=None):
    """Return (repaired_text, changed_flag, evidence). Conservative: only on mojibake evidence."""
    pol = policy or load_policy()
    _init_space_sets(pol)
    if not isinstance(s, str) or not s:
        return s, False, ""
    markers = pol.get("mojibake_markers", ["Ã", "Â", "â€", "ï¿½"])
    if not any(m in s for m in markers):
        return s, False, ""
    candidates = []
    for src_enc in ("cp1252", "latin-1"):
        try:
            b = s.encode(src_enc)
        except Exception:
            continue
        for dst_enc in ("utf-8", "gb18030"):
            try:
                dec = b.decode(dst_enc)
            except Exception:
                continue
            if dec == s:
                continue
            before_m = sum(s.count(m) for m in markers)
            after_m = sum(dec.count(m) for m in markers)
            cjk = sum(1 for ch in dec if "\u4e00" <= ch <= "\u9fff")
            accents = sum(1 for ch in dec if "\u00c0" <= ch <= "\u024f" or ch in "µμg°℃±×–—“”’")
            good = (after_m < before_m) and (accents > 0 or cjk >= 2 or after_m == 0)
            if dst_enc == "gb18030" and cjk < 2:
                good = False
            if good:
                candidates.append((100 * (before_m - after_m) + 2 * accents + 3 * cjk, dec, "%s->%s" % (src_enc, dst_enc)))
    if not candidates:
        return s, False, "mojibake_uncertain"
    candidates.sort(key=lambda x: -x[0])
    best = candidates[0][1]
    evidence = candidates[0][2]
    return best, True, evidence


def normalize_text(s, policy=None, spec=None):
    """Return (new_text, changed, action, evidence)."""
    pol = policy or load_policy()
    spec = spec or {}
    _init_space_sets(pol)
    if not isinstance(s, str):
        return s, False, "", ""
    orig = s
    evidence = ""
    if spec.get("repair_mojibake", True):
        s, moj, ev = repair_mojibake(s, pol)
        if moj:
            evidence = ev
    for ch in ZW:
        if ch in s:
            s = s.replace(ch, "")
            evidence = (evidence + ";zero_width") if evidence else "zero_width"
    for ch in NBSP:
        if ch in s:
            s = s.replace(ch, " ")
            evidence = (evidence + ";space_norm") if evidence else "space_norm"
    uni = spec.get("unicode")
    if uni in ("NFC", "NFKC"):
        s2 = unicodedata.normalize(uni, s)
        if s2 != s:
            s = s2
            evidence = (evidence + ";unicode_" + uni.lower()) if evidence else ("unicode_" + uni.lower())
    if spec.get("trim", True):
        s2 = s.strip()
        if s2 != s:
            s = s2
            evidence = (evidence + ";trim") if evidence else "trim"
    if spec.get("collapse_whitespace", False):
        s2 = re.sub(r"\s+", " ", s)
        if s2 != s:
            s = s2
            evidence = (evidence + ";collapse_ws") if evidence else "collapse_ws"
    changed = s != orig
    action = "encoding_repair" if ("->" in evidence) else "whitespace_normalize"
    return s, changed, action, evidence


def normalize_key(s, ops=None, remove_chars=None, policy=None):
    pol = policy or load_policy()
    _init_space_sets(pol)
    ops = ops or ["strip", "nfkc", "casefold"]
    s = str(s or "")
    for ch in ZW:
        s = s.replace(ch, "")
    for ch in NBSP:
        s = s.replace(ch, " ")
    if "nfkc" in ops:
        s = unicodedata.normalize("NFKC", s)
    if "strip" in ops:
        s = s.strip()
    if "casefold" in ops:
        s = s.casefold()
    for ch in (remove_chars or []):
        s = s.replace(str(ch), "")
    if "collapse_whitespace" in ops:
        s = re.sub(r"\s+", " ", s)
    return s


# ---------------------------------------------------------------- numbers

FULLWIDTH_DIGITS = {chr(0xFF10 + i): str(i) for i in range(10)}
FULLWIDTH_SIGNS = {"－": "-", "＋": "+", "．": ".", "，": ",", "％": "%", "Ｅ": "E", "ｅ": "e"}


def parse_decimal(s, spec=None, policy=None):
    """Return (Decimal|None, flag)."""
    spec = spec or {}
    if s is None:
        return None, "empty"
    raw = str(s)
    t = raw.strip()
    if not t:
        return None, "empty"
    for k, v in FULLWIDTH_DIGITS.items():
        t = t.replace(k, v)
    for k, v in FULLWIDTH_SIGNS.items():
        t = t.replace(k, v)
    for ch in (spec.get("remove_chars") or []):
        t = t.replace(str(ch), "")
    percent = False
    if "%" in t:
        percent = True
        t = t.replace("%", "").strip()
    dsep = spec.get("decimal_separator") or "."
    tsep = spec.get("thousands_separator")
    if tsep and tsep != dsep:
        t = t.replace(tsep, "")
    if dsep == ",":
        # comma decimal: last comma becomes dot, earlier commas are thousands
        parts = t.split(",")
        if len(parts) > 1:
            t = "".join(parts[:-1]) + "." + parts[-1]
    elif "," in t and "." not in t:
        # heuristic: comma decimal when a single comma with 1-2 trailing digits and no dot
        m = re.fullmatch(r"([+-]?\d{1,3}(?:,\d{3})+|\d+)(,\d{1,2})", t)
        if m and "," in m.group(2):
            t = t.replace(",", ".", 1) if t.count(",") == 1 else t.replace(",", "")
    try:
        d = Decimal(t)
    except (InvalidOperation, ValueError):
        return None, "parse_error"
    if not d.is_finite():
        return None, "parse_error"
    if percent:
        d = d / Decimal(100)
    return d, ""


def fmt_decimal(d):
    if d is None:
        return ""
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s if s not in ("-0", "") else "0"


# ---------------------------------------------------------------- units

def canonical_unit(s, policy=None):
    pol = policy or load_policy()
    aliases = pol.get("unit_aliases", {})
    key = re.sub(r"\s+", " ", str(s or "").strip().lower())
    if key in aliases:
        return aliases[key]
    return str(s or "").strip()


def dimension_of(unit, policy=None):
    pol = policy or load_policy()
    u = canonical_unit(unit, pol)
    return pol.get("dimension_of_unit", {}).get(u)


def convert_decimal(value, factor, offset="0", reverse=False):
    d = Decimal(str(value))
    f = Decimal(str(factor))
    o = Decimal(str(offset))
    if reverse:
        return (d - o) / f
    return d * f + o


# ---------------------------------------------------------------- dates

def parse_date(s, formats=None, policy=None):
    pol = policy or load_policy()
    fmts = list(formats or pol.get("date_formats", []))
    text = str(s or "").strip()
    if not text:
        return None, "empty"
    results = {}
    for fmt in fmts:
        try:
            dt = datetime.strptime(text, fmt)
            results[fmt] = dt
        except ValueError:
            continue
    if not results:
        return None, "parse_error"
    distinct = set(results.values())
    if len(distinct) > 1:
        return None, "date_ambiguous:" + "|".join(sorted(results.keys()))
    dt = next(iter(distinct))
    return dt.isoformat(), ""


# ---------------------------------------------------------------- stats

def _dec_list(values):
    out = []
    for v in values:
        if isinstance(v, Decimal):
            out.append(v)
        elif v is None or v == "":
            continue
        else:
            try:
                d = Decimal(str(v))
                if d.is_finite():
                    out.append(d)
            except Exception:
                continue
    return sorted(out)


def quantile_dec(vals, q):
    if not vals:
        return None
    pos = (len(vals) - 1) * Decimal(str(q))
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return vals[lo] * (1 - frac) + vals[hi] * frac


def iqr_bounds(vals, k=1.5):
    vals = _dec_list(vals)
    if len(vals) < 4:
        return None
    q1 = quantile_dec(vals, Decimal("0.25"))
    q3 = quantile_dec(vals, Decimal("0.75"))
    iqr = q3 - q1
    return q1 - Decimal(str(k)) * iqr, q3 + Decimal(str(k)) * iqr


def mad_outlier(vals, threshold=3.5):
    vals = _dec_list(vals)
    if len(vals) < 5:
        return set()
    med = quantile_dec(vals, Decimal("0.5"))
    dev = sorted(abs(v - med) for v in vals)
    mad = quantile_dec(dev, Decimal("0.5"))
    if mad == 0:
        return set()
    t = Decimal(str(threshold))
    out = set()
    for v in vals:
        z = Decimal("0.6745") * abs(v - med) / mad
        if z > t:
            out.add(v)
    return out
