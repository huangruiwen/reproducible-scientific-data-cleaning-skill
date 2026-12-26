# 单位别名、可逆换算与异常判据

## 1. 单位别名归一化（仅写法，不改量值）

| 观测写法 | 规范单位 |
|---|---|
| `mg l-1`, `mg L−1`, `mg·L⁻¹`, `mg/L`, `mg/Liter` | `mg/L` |
| `ug/mL`, `µg/mL`, `μg mL-1`, `μg·mL⁻¹` | `μg/mL` |
| `ug/L`, `µg/L`, `μg L-1` | `μg/L` |
| `ng/mL`, `ng mL-1` | `ng/mL` |
| `uM`, `µM`, `μmol/L` | `μM` |
| `mM`, `mmol/L` | `mM` |
| `℃`, `degC`, `C` (上下文为温度) | `°C` |
| `ppm (mass)`, `mg/kg` | `mg/kg` |

别名表在 `assets/policy.json` 中维护；归一化只用于比较与匹配，不直接改写观测值。

## 2. 可逆换算

公式：`new = old × factor + offset`（`Decimal` 精确计算，不做浮点舍入）。

- **只执行字典/工单显式声明**的换算（含 `from`、`to`、`factor`，可选 `offset`、`unit_field`、`accepted_source_units`）。
- 观测单位来自 `unit_field` 或规则 `from`；同一字段可有多条规则按观测单位匹配；同一观测单位命中不同公式 → 报 `unit_ambiguous`，不换算。
- 反向验证：`roundtrip_ok = (new - offset) / factor == old`（精确相等或达到规则给定容差），结果写 `<字段>__<规范目标单位>`；源值与源单位列始终保留。
- 跨量纲（如 mg/L → mM 未给摩尔质量）拒绝换算并写 `unit_uncertain`，不猜分子量。

## 3. 异常与 QC 判据

优先顺序：
1. `bounds`：字典/工单的物理或 QC 上下限（`min`/`max`、`include_min`/`include_max`），命中即 `outlier(bounds)`。
2. `iqr`：Tukey  fences，`[Q1 - 1.5·IQR, Q3 + 1.5·IQR]`（仅对数值列有效）。
3. `mad`：修正 z-score `0.6745·(x - median) / MAD`，阈值默认 `3.5`（MAD=0 时跳过）。

默认 `decision=flag`：`flag_<字段>` 写判据集合，`outliers.csv` 逐条记录 row_id、字段、原值、判据、决策、理由、依据。只有工单**显式授权**才允许 `drop` 或 `winsorize`，否则自动降级为 `flag` 并在 `issues.csv` 记授权缺失。不得用分布诊断替代物理上下限。
