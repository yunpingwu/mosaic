---
name: spreadsheet
description: 用已整理好的数据从零设计可编辑的 XLSX 工作簿，适合多表、列格式、筛选和公式。
tools:
  - workbook_create
---

# 表格与工作簿

## 适用

- 把知识库/附件里的数据整理成表格；
- 指标汇总、方案对比、预算、清单、实验数据；
- 从已知字段和行数据制作 Excel 工作簿。

已有文件需要批量清洗、聚合或计算时，可直接使用可用的 Python 工具完成计算和导出。沿用用户模板时先检查模板。

## 流程

1. **确认口径**：行列、单位、时间范围、每个 sheet 的用途；数据来源要可追溯。
2. **定义列**：每列给 `header` + `type`（text / integer / number / currency / percent / date），可选 `format`（Excel 数字格式）与 `width`。
3. **整理数据**：`rows` 必须与列数一致；单表 ≤500 行，大表按 sheet 拆分；首行是表头，不要合并单元格。
4. **汇总**：汇总行放 `footer_rows`；可用 `=SUM(C2:C31)` 这类公式（Excel/LibreOffice 打开时计算），也可以直接写值。
5. **生成**：用 `workbook_create`；需要 PDF 再用 `artifact_export`。
6. **检查**：预览是网格；公式在预览里显示公式文本，数值在 Excel/LibreOffice 打开后计算。

## 示例结构

```json
{
  "title": "月度指标",
  "theme": "business-blue",
  "sheets": [
    {
      "name": "指标",
      "columns": [
        {"header": "指标", "type": "text", "width": 18},
        {"header": "本月", "type": "number"},
        {"header": "环比", "type": "percent"}
      ],
      "rows": [["召回率", 0.92, 0.03], ["延迟", 1.2, -0.1]],
      "footer_rows": [["合计", "=SUM(B2:B3)", ""]]
    }
  ]
}
```

## 原则

- 金额/百分比/日期用对应 type，不要把单位塞进字符串。
- 一列一个含义；说明写进 sheet 名、表头或 footer，不要混进数据列。
- 数据必须能追溯到知识库/附件/网页来源；不确定的标注而不是编造。

## 不要

- 不要用 Markdown 表格直接 `artifact_export` 冒充 Excel 交付物；用 `workbook_create`。
- 不要生成大段合并单元格或复杂透视表；当前只保证表头、数据、公式、汇总与筛选。
