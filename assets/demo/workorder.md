# 合成示例清洗工单（仅示意，不是任何正式案例的工单）

1. 主键为 `sample_id`，按大小写、空格归一化识别近似重复；组内非键字段不同须记录冲突，不得静默选值。
2. 不填补任何缺失或无效源值；区分录入缺失、低于检出限、未检测与真值 0。
3. 将 `conc_mgL` 由 mg/L 换算为 μg/mL（倍率 1），保留源值列，结果列写 `conc__μg/mL`。
4. `conc_mgL` 物理上限 100 mg/L，越界仅标记不改值。
5. 修复单元格乱码并保留原值。
6. 交付文件：`cleaned_data.csv`，列：`sample_id, conc_ugmL, measure_date_iso, note`。
7. 同时交付 `quality_report.md` 与 `change_log.csv`，报告数字须与结果表一致。
