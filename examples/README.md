# 最小合成示例

`case.json` 中的数值完全为说明接口而编写，**不是正式测试案例、科研观测或预制答案**。

```sh
python3 run.py --case examples/case.json --out /tmp/source-value-chart-example
```

预期示意输出包括：三根与合成表格逐行对应的柱、可编辑 `figure.svg`、PDF/PNG 导出件、三个主图元及误差线的 `data_map` 映射、六项标注检查和契约完整的 `result.json`。误差线明确为 SD，样本量为每行显式的 `n=3`。

缺失数据或改变科学含义时，不应复用这些示例数值。
