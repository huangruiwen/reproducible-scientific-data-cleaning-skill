# SUBMISSION：可复核科研数据清洗 Skill（reproducible-scientific-data-cleaning）

## 好任务

科研汇总表在转录与存储过程中会混入大量「看起来像数据」的故障：`-999` 与 `NA` 代表录入缺失，`<LOD` 是低于检出限，`ND` 是未检测，而 `0` 是真值；同一个样品号有大小写与空格差异；一处写 `mg/L`、一处写 `μg/mL`；`MÃ¼ller` 是双重编码而非真实姓名；异常值可能来自物理越界也可能是真实高值；手写质量报告的最后一页数字常常与清洗后的表对不上。

基础 Agent 的典型做法——不读字典就写通用脚本、按列均值一填了事、把未检测与 0 混为一谈、只删整行完全相同的记录、静默换算丢精度、失败时覆盖原文件——会把**存储故障变成虚假的科研结论**。本课题的官方 revision2 进一步明确：案例是**已发表汇总表的转录**，带显式注入的存储/编码故障与数据字典、逐指标单位/QC 规则、清洗工单；**不得推断总体统计量，不得填补缺失或无效源值**。因此真正值得做的不是「更聪明的填补」，而是**忠实还原源值、按证据可逆修复、逐字段留痕、报告与结果表严格对账、结果能被他人按记录复跑**。

## 好作品

作品是一个可被 Agent 加载执行的 Skill（`SKILL.md` 合法 YAML frontmatter + 可执行协议）与配套纯文本资源，全部 UTF-8、无二进制、无凭证。

**怎么用**：平台将 Skill 安装在 `/skills/weekly-skill` 后，Agent 在正式案例上只需一条命令：

```bash
python /skills/weekly-skill/scripts/run.py auto --input /input --work /app/work --out /app/output
```

`auto` 一步完成：输入盘点与原字节快照 → 从 `case.json` 机器可读规则（sentinels/units/qc/dedupe/renames/cell_corrections）与数据字典、清洗工单推导带 `basis` 定位的 `rules.json`（显式 case 规则优先）→ 单表或多表清洗与跨表主键对齐 → 工单指定交付文件/列视图 → 质量报告与同源指标 → `output_contract` 逐字段回填 → **独立核验器**从原始快照与规则重放、重读清洗表逐项重算对账 → `result.json`。若工单有特殊规则，可编辑 `/app/work/rules.json` 后分别调用 `clean.py` 与 `verify.py`。

**关键设计**：

- **规则优先级与保守红线**：工单 ＞ 字典 ＞ `output_contract` ＞ 保守兜底；不填补、不插值、不盖帽、不推断总体；真值 `0` 拒绝进入哨兵表（引擎级校验）；异常默认只 `flag`，`drop`/`winsorize` 需工单显式授权否则自动降级。
- **编码双层修复**：文件级 BOM + 候选评分探测（`utf-8-sig/utf-8/gb18030/big5/cp1252/latin-1` 与 UTF-16/32）；单元格级仅在有 mojibake 证据时尝试 `cp1252/latin-1 → utf-8/gb18030`（最多 2 轮），清理零宽/NBSP/全角空格；合法拉丁文本不误修，含 `�` 无法判定则标 `encoding_uncertain`；原值存 `<字段>__raw`。
- **缺失分型与全精度解析**：四类语义分型（录入缺失 / 低于检出限 / 未检测 / 不适用）逐格标记；`Decimal` 全精度解析全角数字、千分位、逗号小数、科学计数法，失败写 `<字段>__parse_flag` 而不替换；日期 ISO 化、歧义不猜。
- **可逆单位换算**：别名归一 + 逐指标 `from/to/factor/offset` + `unit_field` 观测单位匹配 + 反向 `roundtrip_ok`；结果写 `<字段>__<目标单位>`，源值与源单位列保留；跨量纲拒绝，未知单位标 `unit_uncertain`。
- **近似主键去重与冲突留痕**：规范化键（strip/NFKC/casefold/去标点）分组；仅组内非键字段完全等价才删，冲突全部保留并写 `conflicts.csv` 标 `needs_review=yes`。
- **多表跨表对齐**：多表逐表清洗并合并账目，按共享规范化主键对齐，输出 `cross_table_report.json/.csv`、`cross_table_conflicts.csv`、`merged_master.csv`，冲突不自动裁决。
- **单一事实来源与真对账**：`quality_report.md` 内嵌 `<<<REPORT_METRICS_JSON>>>` 与 `report_metrics.json` 同源；`verify.py` 独立校验快照哈希、行数、缺失/解析/异常/重复计数、0 保护、单位可逆、报告一致、工单输出存在与契约覆盖，共 19 项检查；确定性产物不含时间戳，`evidence_manifest.json` 记录 sha256。
- **诚实状态与契约**：`output_contract` 字段一字不差放 `result.json` 顶层，按字段名与描述语义映射真实值或真实产物；无法确定写 `null` 并强制降为 `partial`，不臆造内容、不用 PPI 文件名冒充未知语义字段。

**输入输出与适用条件**：输入为 `/input` 中的 `case.json`、`task.md`、字典、工单与 CSV/TSV/XLSX/SQLite 表；输出落在 `/app/output`。仅依赖 Python 3 标准库（XLSX 需环境已有 `openpyxl`；SQLite 用标准库只读 URI）。适用：结构化科研表格清洗与质量报告。**不适用**：原始实验再分析、统计建模与假设检验、总体参数推断、图表美化、数据库运维、实验设计、论文写作。

**异常处理**：覆盖空表、全列缺失、编码乱码与分隔符不明、单位不明、主键冲突、无主键仅完全行去重、异常决策未授权、坏文件/坏 SQL/权限不足、工单指定列不存在、对账不一致；失败诚实记入 `issues.csv`/`failures`/`uncertainty`，原输入只读并保留原字节快照。

## 好效果

**本地可核验证据（合成数据，非官方平台分数）**：

- `python scripts/selftest.py` —— **7 项端到端与负例自测全部通过**：合成脏数据（乱码、`-999`、`<LOD`、`ND`、真 0、近似重复冲突、越界、全角 NA、科学计数法、单位换算、工单列视图、契约全覆盖）、真 0 哨兵拒绝、质量报告篡改检出、UTF-16 与 `unit_field` 多单位规则、未知契约字段降 `partial`、`case.json` 显式规则直译、多表跨表对齐。
- `python scripts/baseline_compare.py` —— 同一合成 9 行脏数据上「朴素基线（均值填补 + 整行去重 + 无字典/无 QC）」与本 Skill 的公平对照，详见 `benchmark_synthetic.json`：

| 指标 | 朴素基线 | 本 Skill |
|---|---|---|
| 缺失语义分型正确数（期望 4） | 0 | 4 |
| `<LOD` 语义保留 | 否（被均值覆盖） | 是 |
| 真值 0 保留 | 是 | 是 |
| 异常标记数（期望 2） | 0 | 2 |
| 乱码修复数（期望 1 格） | 0 | 1 |
| 主键组内冲突检出 | 0 | 1 |
| 可逆单位换算数（期望 5 格） | 0 | 5 |
| 报告与清洗表对账一致 | 否 | 是（19/19 核验通过） |
| `output_contract` 全覆盖 | 否 | 是 |

- 最小调用示例：`assets/demo/` 为人工合成脏数据、字典、工单与示例 `case.json`，明确标注为示例，不是任何正式案例答案。

**相对基础 Agent 的增益机制**：强制先读字典/工单并把 `basis` 写进每条规则；禁止填补与总体推断；编码/单位/日期/主键/异常五类故障各有可逆派生列与逐格账目；质量报告由脚本生成并独立重算对账；契约字段自动映射并诚实标记未决项。这些针对基础 Agent 已知失败逐类设防，且每一步都有可复核产物。正式平台对照成绩以组织方 Harbor 评测为准，本说明不编造官方分数。

**仓库与版本**：公开仓库见 `GITHUB_URL.txt`；策略版本 `policy.json` v1.0.0，主入口 `SKILL.md`，依赖与全部文件随仓库公开。
