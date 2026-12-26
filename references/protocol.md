# 字段级清洗协议与决策树

## 1. 规则来源与冲突裁决

按以下顺序记录每条规则的 `basis`（文件名 + 行号或 case.json 字段路径）：

1. `task.md` 与 cleaning workorder 的逐条要求（最高优先级，含明确输出文件/列、单元格修正授权、异常处置授权）
2. 数据字典（字段语义、类型、单位、QC 上下限、缺失码、换算目标、日期格式、主键）
3. `case.json` 的 `output_contract` 与机器可读 `inputs`/`dictionary`/`rules`/`units`/`sentinels`
4. `assets/policy.json` 的保守兜底（只标不猜、不填补、不推断总体）

当两条显式规则冲突（例如同一单位给出不同换算倍率、同一字段两个 QC 范围）：**拒绝自动裁决**，保留原值、在 `issues.csv` 与 `uncertainty` 写明冲突双方与来源定位，状态降为 `partial`。

## 2. 字段级决策树

```
字段 → 是否为标识/主键？
  ├─ 是：规范化只用于分组比较；原值保留；组内冲突写 conflicts.csv
  └─ 否 → 值是否命中显式缺失哨兵？
       ├─ 是：按语义写 __missing_type；不填补；不参与统计；0 永不进哨兵表
       └─ 否 → 文本是否有 mojibake/空白/零宽字符证据？
            ├─ 是：修复并写 __raw + change_log
            └─ 否 → 字段类型？
                 ├─ number：Decimal 解析 → __num；失败写 __parse_flag
                 │    └─ 观测单位与目标单位不同且字典/工单授权？→ 精确换算 + roundtrip
                 ├─ date：字典格式优先 → __iso；歧义不猜
                 └─ text：仅做有证据的规范化
数值列 → 是否超出物理上下限（bounds）？
  ├─ 是：flag_<field> = outlier(bounds)，写 outliers.csv，保留原值
  └─ 否：辅助 IQR 1.5× / 修正 MAD 3.5 诊断；同样默认仅 flag
```

## 3. 五类处理的最小完成标准

| 类别 | 完成标准 | 不得做的事 |
|---|---|---|
| 缺失值 | 四类分型（录入缺失 / 低于检出限 / 未检测 / 不适用）逐格标记，缺失数与报告一致 | 均值/中位数填补、插值、把 `<LOD` 当 0、把 `-999` 当数值 |
| 异常值 | 物理上下限优先，辅助诊断记录在案，决策=flag 且有理由与依据 | 无授权剔除、盖帽、winsorize、按分布擅自改值 |
| 重复记录 | 按真实主键规范化分组；完全等价才删；冲突留痕并指定保留行 | 只按整行相等去重（漏近似重复）、同键异值静默选一条 |
| 格式转换 | 文件编码与分隔符探测有记录；文本修复可逆；数值/日期/单位派生列全精度 | 静默丢精度、把日期转文本、覆盖源值、猜未知单位 |
| 质量报告 | 字段级问题清单 + 处理动作 + 影响范围；数字由结果表重算对账 | 手写自然语言数字、报告与结果表不一致 |

## 4. 多表与跨表对齐

当输入含多张数据表时，逐表执行同一套保守规则（各自输出 `cleaned_<表名>.csv` 并合并账目），再按规范化共享主键（如 `sample_id`）对齐：共有字段逐一比较 `match / mismatch / partial_missing`，冲突写入 `cross_table_conflicts.csv` 并标 `needs_review=yes`，**不自动裁决**；同时输出 `cross_table_report.json/.csv` 与 `merged_master.csv`。`case.json` 中显式声明的 `sentinels`/`units`/`qc`/`dedupe`/`renames`/`cell_corrections` 由 `parse_rules.py` 直译并附 `case.json:<path>` 定位，优先级高于字典推导。

## 5. 增量落盘与预算纪律

- 第一步即写 `result.json` 诚实骨架（`status=partial`），避免超时无产物。
- 每完成一类处理即追加对应产物与变更记录，最后统一 `verify.py` 后升级状态。
- 模型请求主要用于读工单/字典、核对规则与数字，不逐行手写数据；单个案例尽量 ≤8 次模型请求。
