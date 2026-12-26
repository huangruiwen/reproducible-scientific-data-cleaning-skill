# output_contract 映射与状态语义

## 1. 契约字段提取

`case.json` 的契约可能出现在 `output_contract`、`required_outputs`、`outputs`、`output_fields` 或任意含 `contract` 的键中；形状可能是 dict、list、`{"fields":[...]}`、`{"properties":{...}}`。提取时保持字段名**一字不差**，按字段名与描述文本做语义映射。

## 2. 映射优先级（只填真实值或真实产物）

1. 结果中已存在的同名字段；
2. 契约描述中直接点名且确实存在于 `/app/output` 的文件名；
3. 工单指定输出文件/列清单（`workorder_spec.json`）；
4. 按语义关键词映射：`cleaned_table / 清洗表`、`quality_report / 质量报告`、`rules / 规则`、`change_log / 变更`、`outliers / 异常`、`duplicates / 重复`、`conflicts / 冲突`、`issues / 问题`、`sources / 来源`、`uncertainty / 不确定性`、`status / 状态`、`case_id`、`summary / 指标`、`evidence_manifest / 证据`、`reconciliation / 对账`；
5. 无法确定 → 写 `null`，列入 `output_contract.unresolved` 与 `uncertainty`，并强制降为 `partial`。

**禁止**把 PPI 文件名（如 `cleaned.csv`、`quality.md`）硬塞给并未请求的契约字段；若契约字段有专门语义而缺少真实产物，必须诚实留空并说明。

## 3. 状态语义

| status | 条件 |
|---|---|
| `success` | 五类处理齐备、规则均有依据、报告对账一致、契约全覆盖、核验通过、无阻断问题 |
| `success_with_warnings` | 可用，但有非阻断不确定（如单位未换算且已说明、无主键仅完全行去重） |
| `partial` | 有可交付结果但部分要求未完成、契约有未决字段或存在 error 级遗留问题 |
| `failed` | 数据不可读、配置非法或关键目标未达成 |
| `unable` | 输入/依赖缺失导致无法启动 |

`result.json` 顶层必须包含：`case_id`、`status`、`status_reason`、`summary`、`artifacts`、`sources`、`uncertainty`、`change_records`、`failures`、`output_contract`、`verification`，以及 `output_contract` 全部原始字段。
