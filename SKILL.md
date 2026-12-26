---
name: reproducible-scientific-data-cleaning
description: >-
  面向「科研数据清洗与处理」的可复核清洗协议：对已发表汇总表转录中的存储/编码故障，
  依据数据字典、逐指标单位/QC 规则与清洗工单，执行文件级与单元格级编码修复、
  缺失分型（不填补、不推断总体）、真 0 保护、全精度数值解析、可逆单位别名与量纲换算、
  日期 ISO 化、近似主键去重与冲突留痕、异常只标记、跨表主键对齐、工单指定交付文件/列、
  报告重算对账与 output_contract 逐字段回填。输出清洗表、原始快照、规则表、逐格变更账目、
  问题清单、质量报告、证据清单、独立核验结果与 result.json。触发：科研数据清洗、数据预处理、
  缺失值、异常值、重复记录、去重、单位换算、编码修复、乱码、mojibake、缺失哨兵、数据质量报告、
  data cleaning、data wrangling。不触发：统计建模与假设检验、图表美化、数据库运维、实验设计、论文写作。
---

# 可复核科研数据清洗（Reproducible Scientific Data Cleaning）

## 0. 场景与硬约束

本 Skill 针对的正式案例是**已发表汇总表的转录**，带有显式注入的存储/编码故障，并配套**数据字典、逐指标单位/QC 规则与明确 cleaning workorder**。它不是原始实验数据。

**五条不可越过的红线**：

1. **不推断总体统计量，不填补缺失或无效源值**，除非工单逐字给出填补规则与依据。插值、均值填补、LOD 替代、盖帽、 winsorize 一律禁止。
2. **真值 `0` 永远不是缺失**；`<LOD`/`ND`/`-999` 也永远不等于 `0`。缺失只做语义分型并标记。
3. **任何改动必须可逆、留痕**：原输入只读并保存原字节快照；文本修复原值存 `<字段>__raw`；数值/日期/单位新增派生列而不覆盖源值；每格改动写 `change_log.csv` 并指向规则依据。
4. **异常默认只标记保留**。剔除或改值需工单显式授权，且逐条写明理由。
5. **报告数字与结果表同源一致**：质量报告由清洗表计算生成，并由独立核验器重读原表与规则重放、逐项重算对账；数字不符不得标 `success`。

**规则优先级**：`task.md` / 工单逐条要求 ＞ 数据字典与逐指标单位/QC 规则 ＞ `case.json` 的 `output_contract` ＞ 本 Skill 的保守兜底。正式任务的字面要求永远优先于本文件与合成示例。

## 1. 快速开始（900 秒 / 64 模型请求预算内首选路径）

`SKILL_DIR` 为本技能目录（平台通常 `/skills/weekly-skill`），全部路径用绝对路径；工作区 `/app/work`，最终交付 `/app/output`。

```bash
python "$SKILL_DIR/scripts/run.py" auto \
  --input /input --work /app/work --out /app/output
```

`auto` 一步完成：输入盘点与原始快照 → 从 `case.json` 机器可读规则（sentinels/units/qc/dedupe/renames/cell_corrections）与字典/工单推导 `rules.json`（含逐条 `basis` 定位，显式 case 规则优先）→ 单表或多表清洗与跨表主键对齐 → 质量报告 → `output_contract` 逐字段回填 → 独立核验 → `result.json`。**先落盘诚实骨架，再增量完善**；任何未决字段写 `null` 并列入 `unresolved`，绝不臆造。

若 `auto` 推导的字段规则不足或工单有特殊指令，用显式规则重跑：

```bash
python "$SKILL_DIR/scripts/parse_rules.py" --input /input --out /app/work/rules.json --print
# 人工核对 / 修改 /app/work/rules.json（逐条补 basis）
python "$SKILL_DIR/scripts/clean.py" --rules /app/work/rules.json --input /input --out /app/output
python "$SKILL_DIR/scripts/verify.py" --rules /app/work/rules.json --input /input --out /app/output
```

若运行环境缺少可选依赖，流水线自动降级：`run.py` 不依赖 pandas；XLSX 读取需要 `openpyxl`，SQLite 用标准库 `sqlite3`，缺失时记为 `failures` 并继续其余表，状态降为 `partial`。

## 2. 五类处理口径（核心十条，脚本不可用亦可执行）

1. **先盘点再动手**：列出 `/input` 全部文件及哈希，实名读取 `case.json`、`task.md`、字典、工单与全部数据表；提取 `case_id`、`output_contract`、真实主键、逐字段类型/单位/QC 范围/缺失哨兵。不要按文件名猜内容。
2. **文件级编码探测**：BOM 优先（UTF-8-SIG / UTF-16 LE·BE / UTF-32），随后在 `utf-8 → gb18030 → big5 → cp1252 → latin-1` 中按严格解码成功率、可打印率、CJK 与常见重音字符评分选优；分隔符在 `, / \t / ; / |` 中按各行列数一致性选优；实际采用值写入 `run.json`。
3. **单元格级乱码修复**：仅在有 mojibake 证据时尝试 `cp1252/latin-1 → utf-8`（优先）/`→ gb18030`（需 CJK 证据），最多 2 轮；清理零宽字符 `U+200B/200C/200D/FEFF/2060`、NBSP/全角空格和首尾空白。合法拉丁文本（`Müller`、`café`）不得误修；含 `�` 且无法判定时保持原样并标 `encoding_uncertain`。
4. **缺失分型**：精确 token 优先于模糊匹配；“低于检出限”（`<LOD`/`<LOQ`/`BDL`/`低于检出限`）、“未检测”（`ND`/`未检出`）、“录入缺失”（空串/`-999`/`NA`/`N/A`/`null`/全角 `ＮＡ`）、“不适用”分别记入 `<字段>__missing_type`。不做填补，不参与下游统计；真 `0` 原样保留。
5. **数值解析**：先排除缺失哨兵，再做全角数字映射、千分位/逗号小数点、科学计数法、`%` 处理；用 `Decimal` 全精度规范化写入 `<字段>__num`（去尾零、不用科学计数法）。解析失败写 `<字段>__parse_flag` 与 `issues.csv`，**不替换为 0 或均值**。
6. **单位与换算**：先用别名表归一写法（`mg l-1`/`mg·L⁻¹`→`mg/L`，`ug/mL`/`µg/mL`→`μg/mL`，`℃`→`°C`，`uM`→`μM`），再**只执行字典/工单规定**的换算；按观测单位匹配多条规则，`Decimal` 精确计算并做反向 `roundtrip_ok` 校验；结果写 `<字段>__<目标单位>`，源值与源单位保留。单位未知不猜，记 `unit_uncertain`。跨量纲拒绝。
7. **日期**：字典 `date_formats` 优先；成功写 `<字段>__iso`（ISO 8601）；多格式解释不同时标 `date_ambiguous` 并保留原值，不猜。
8. **重复与冲突**：按真实主键规范化（`strip / NFKC / casefold / 去空格与标点 / 单位写法归一`）成组；`scope=primary_key` 时**仅删除组内整行完全等价**的记录，主键相同但内容不同者保留并写 `duplicates.csv`/`conflicts.csv` 标 `needs_review=yes`；`scope=full_row` 只删完全重复行。保留规则 `first/last` 必须显式且记录在案。
9. **异常与 QC**：字典/规则物理上下限优先，Tukey 1.5×IQR 与修正 MAD（阈值 3.5）作辅助诊断；默认 `decision=flag`，写 `flag_<字段>` 与 `outliers.csv`（判据/决策/理由/依据）。无工单授权时 `drop`/`winsorize` 自动降级为 `flag`。
10. **单一事实来源与可复跑**：确定性产物不含时间戳（易变元数据只进 `run_manifest.json`）；`quality_report.md` 内嵌机器可读指标块，与 `report_metrics.json` 同源；`verify.py` 从原始快照与 `rules.json` 重放授权动作、重读清洗表重算行数/缺失/解析失败/异常/换算可逆性，写 `verification.json`；`evidence_manifest.json` 记录全部输入与产物 sha256。

## 3. 输出物（全部写入 `/app/output`）

| 文件 | 内容 |
|---|---|
| `cleaned_<表>.csv` | 清洗表：`row_id`、`source_row_id`、原列（文本已修复）+ `__raw`/`__missing_type`/`__num`/`__iso`/`__parse_flag`/`__repair_flag`/`__<目标单位>`/`flag_<字段>` 派生列 |
| `raw_snapshot/<原名>` | 输入原字节快照（只读复制） |
| `rules.json` | 实际执行的字段级规则与逐条 `basis` 定位 |
| `change_log.csv` | 逐格改动账目：row_id/field/before/after/action/rule_id/basis/reversible |
| `issues.csv` | 逐格问题清单：不明哨兵/解析失败/编码不定/单位未知/日期歧义/主键冲突/QC 越界 |
| `duplicates.csv` / `conflicts.csv` | 重复处置（含保留行与依据）、组内字段冲突 |
| `quality_report.md` / `report_metrics.json` | 字段级质量报告（内嵌 `<<<REPORT_METRICS_JSON>>>`）与同源指标 |
| `reconciliation.json` / `verification.json` | 重算对账与独立核验结果 |
| `workorder_spec.json` | 工单指定交付文件/列的解析与满足情况（含 requested→实际列映射） |
| `cross_table_report.json/.csv`、`cross_table_conflicts.csv`、`merged_master.csv` | 多表时：共享规范化主键对齐、字段一致性、冲突不自动裁决与合并主表 |
| `result.json` | `case_id`、`status`、`summary`、`artifacts`、`sources`、`uncertainty`、`change_records`、`failures`、`output_contract` 核对摘要，**以及 `output_contract` 全部字段逐字放顶层** |
| `evidence_manifest.json` / `run_manifest.json` / `run_log.txt` | 证据哈希、运行元数据与日志 |
| 工单指定别名文件 | 如 `cleaned_data.csv` 等，按工单文件名与列清单生成列视图（不覆盖核心产物） |

## 4. `result.json` 契约与状态

`status` 取值：`success`（五类处理齐备、报告对账一致、契约全覆盖、核验通过）、`success_with_warnings`（可用但存在非阻断不确定）、`partial`（有可交付结果但部分要求未完成或契约有缺）、`failed`（数据不可读或关键目标未达成）、`unable`（输入/依赖缺失）。

`output_contract` 兼容 dict / list / `{"fields":[...]}` / JSON Schema `properties`。脚本按字段名与描述语义映射已产出的真实值或文件路径；仍无法确定的填 `null`、列入 `output_contract.unresolved` 并强制降为 `partial`；`sources` 给出每个输入 sha256，`uncertainty` 与 `change_records` 明确列出未决项和改动依据。

## 5. 异常处理矩阵

| 症状 | 处置 |
|---|---|
| 数据文件缺失 / 目录为空 | `status=unable` 或 `partial`，写明具体缺项 |
| 编码乱码 / 分隔符不明 | 候选评分探测；无法唯一判定记 `encoding_uncertain`，不静默覆盖 |
| 空表 / 全列缺失 | `partial` 或 `failed`，说明不可用字段 |
| 全角/千分位/逗号小数/科学计数法 | 规范化到 `__num`，原值保留；失败记 `parse_errors` |
| 单位不明 / 多单位冲突 | 不换算，写 `unit_uncertain` 与 `issues.csv` |
| 主键冲突 / 无主键 | 冲突保留并标 `needs_review`；无主键仅去完全重复行并注明 |
| 异常值无授权改值 | 降级为 `flag`，记录原因 |
| 坏文件 / 坏 SQL / 权限不足 | 记 `failures`，继续其余表，最终 `partial` |
| 工单指定列不存在 | 写 `workorder_spec.json.unresolved`，回退整表，不臆造列 |
| 对账不一致 / 核验失败 | `verification.json` 记 mismatches，禁止标 `success` |

连续两次同一策略失败即停止重试，回读原始日志与数据定位原因。

## 6. 最小调用示例（合成，非正式案例答案）

```bash
python "$SKILL_DIR/scripts/run.py" auto --input "$SKILL_DIR/assets/demo" \
  --work /tmp/clean-demo-work --out /tmp/clean-demo-out
```

`assets/demo/` 为人工合成脏数据与字典/工单，含乱码、`-999`、`<LOD`、真 0、近似重复、越界值与单位混写；示意输出须标明为示例，不得冒充正式案例结果。

## 7. 配套资源

- `references/protocol.md`：规则优先级、字段级决策树与五类处理判定流程
- `references/encoding_and_format.md`：编码双层修复、数值解析与日期 ISO 化细则
- `references/units_and_qc.md`：单位别名/量纲倍率、可逆换算与异常判据
- `references/duplicates_and_evidence.md`：主键规范化、冲突留痕、对账与证据链
- `references/contract_and_status.md`：`output_contract` 映射与状态语义
- `assets/policy.json`：保守默认策略、编码候选、单位别名与量纲倍率表、缺失码分型
- `assets/dictionary_template.md`：数据字典模板（含字段单位/QC/缺失码/换算目标）
- `scripts/`：`common.py`、`parse_rules.py`、`clean.py`、`verify.py`、`run.py`、`selftest.py`（7 项合成端到端与负例自测）、`baseline_compare.py`（合成朴素基线对照）
- `benchmark_synthetic.json`：合成对照结果（明确非官方分数）

> 若评估环境只注入 `SKILL.md` 文本而无脚本目录：直接按第 0、2、4 节规则人工执行，在 `/app/output` 产出清洗表、规则、变更账目、质量报告与 `result.json`，坚持「不填补、不推断总体、有改动必留痕、报告数字与表一致」。
