---
name: presentation
description: 用于汇报/答辩/展示/分享：从资料提炼叙事线、生成 16:9 PPT 与讲稿。
tools:
  - deck_create
  - image_import
---

# 汇报与 PPT

## 适用

- 课程展示、组会汇报、开题/答辩 PPT；
- 工作汇报、方案宣讲、产品/项目分享；
- 用户有资料或报告，需要压缩成 10-20 页的叙事。

## 流程

1. **确认场景**：听众、时长、页数、必须覆盖的内容、是否需要讲稿。
2. **提炼主线**：一句话结论 + 3-5 个支撑点；每页只讲一个意思。
3. **选证据**：`knowledge_search` 取关键数据/图；外部背景可 `web_search`。
4. **列大纲**：封面 → 问题/背景 → 方法 → 结果 → 讨论/局限 → 结论 → Q&A。
5. **写内容**：每页给标题 + 3-5 条短句 + 讲稿要点；表格给出来源；讲稿写进 `speaker_notes`。需要配图时先用 `image_import` 把知识库检索结果里的图片（`/kb-images/...`）或附件图片（`attachment:{attachment_id}:{asset_id}`）导入任务 `assets/`，得到相对路径后再写进幻灯片。
6. **产出**：把大纲整理成结构化 deck，用 `deck_create` 生成 16:9 PPTX；用户有 PPT 模板时用 `template_inspect` / `template_fill`。Markdown 只用来写讲稿/备注，**不要**再用 `artifact_export` 把 Markdown 转 pptx。

`deck_create` 的结构：

```json
{
  "title": "汇报标题",
  "subtitle": "副标题（可选）",
  "theme": "business-blue",
  "slides": [
    {"layout": "cover", "title": "汇报标题", "subtitle": "日期 / 汇报人"},
    {"layout": "section", "title": "背景", "subtitle": "01"},
    {"layout": "bullets", "title": "一句话结论", "bullets": ["要点一", "要点二", "要点三"]},
    {"layout": "two_col", "title": "方案对比", "left_title": "方案 A", "left": ["优点", "缺点"], "right_title": "方案 B", "right": ["优点", "缺点"]},
    {"layout": "table", "title": "关键指标", "table": {"header": ["指标", "数值"], "rows": [["召回率", "92%"], ["延迟", "1.2s"]]}},
    {"layout": "quote", "title": "引用", "quote": "一句值得记住的话", "subtitle": "来源"},
    {"layout": "image", "title": "系统架构", "image": "assets/img_0123456789ab.png", "image_caption": "图 1 系统架构"},
    {"layout": "image_text", "title": "检索流程", "bullets": ["混合召回", "精排重排"], "image": "assets/img_0123456789ab.png", "image_caption": "流程图"},
    {"layout": "closing", "title": "谢谢", "subtitle": "欢迎提问"}
  ]
}
```

约束：页数 ≤30；bullets 最多 6 条、单条 ≤60 字；two_col 每栏最多 4 条、单条 ≤60 字；image_text 最多 4 条 bullets；table 2-6 列、≤10 行、单元格 ≤24 字；内容页标题 ≤30 字，章节页标题 ≤20 字；image 必须是 `image_import` 返回的相对路径，`image_caption` ≤60 字；theme 可选 `business-blue` / `minimal-gray` / `warm-sand`。字段超限会返回提示，按提示拆页或精简后重试。

## 原则

- 页面文字少、讲稿承担解释；不要把论文段落搬上幻灯片。
- 一页一个结论；标题写结论，不写「方法」这种空标题。
- 数据必须能追溯到知识库/网页来源；不确定的不要放。
- 每页先选版式：封面 → 章节 → 要点/两栏/表格/图片/图文 → 引用 → 结尾，不要整份只用 bullets。

## 不要

- 当前 `deck_create` 不承诺动画和复杂图表；图片只能来自 `image_import`，不要编造 `assets/...` 路径或外链。
- 不要在未读取资料时编造实验结果。
