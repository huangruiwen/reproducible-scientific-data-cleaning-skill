# 主键规范化、冲突留痕与证据链

## 1. 主键规范化与重复处置

规范化操作按顺序组合：`strip` → `NFKC` → `casefold` → 去零宽字符 → 去指定标点/空格 → 单位写法归一（如 `mg/L` 与 `mg l-1` 视为相同单位写法）。**规范化键仅用于分组，不写回原值列**。

- `scope=primary_key`：按规范化主键成组。
  - 组内所有非键字段值完全等价（或同为缺失哨兵/同为空）→ 删除其余记录，按 `keep=first|last` 指定保留行，被删行写 `duplicates.csv`（含 `duplicate_of`、`keep_rule`、`basis`）。
  - 组内非键字段存在不同取值 → **全部保留**，写 `conflicts.csv`（`row_ids`、`field`、`distinct_values`、`needs_review=yes`），不得静默选值。
- `scope=full_row`：仅删除整行完全相等的记录，不做近似匹配。
- 无显式主键：不按猜测列去重，仅去完全重复行并在 `uncertainty` 写明「无主键，仅完全行去重」。

## 2. 逐格变更账目（change_log.csv）

列：`row_id, source_row_id, table, field, action, before, after, rule_id, basis, reversible, undo`。
- `action` ∈ `encoding_repair | whitespace_normalize | sentinel_mark | numeric_parse | unit_convert | date_iso | cell_correction | duplicate_drop | outlier_flag | rename`
- `before` 为原始值，`after` 为清洗值，`undo` 为可回退信息（如 `<字段>__raw` 或换算逆因子）。
- 质量报告中的 `cell_changes` 必须等于 `change_log.csv` 行数（不含仅标记类动作时以 `reconciliation.json` 明确口径为准）。

## 3. 单一事实来源与独立核验

1. `clean.py` 从清洗表计算 `report_metrics.json`，并把它以 `<<<REPORT_METRICS_JSON>>>` 块嵌入 `quality_report.md`。
2. `verify.py` 独立执行：校验 `raw_snapshot` 与输入 sha256；按 `rules.json` 重放授权动作；重读 `cleaned_*.csv` 重算行数、缺失分型计数、解析失败数、异常标记数、单位换算可逆性、重复处置与报告指标；检查 `output_contract` 字段覆盖；写 `verification.json` 与 `reconciliation.json`。
3. 任一校验失败 → `verification.pass=false`，`result.json.status` 不得为 `success`。
4. 确定性产物不含时间戳；`evidence_manifest.json` 记录输入与确定性产物的 sha256/bytes，`run_manifest.json` 单独记录易变元数据与依赖版本。
