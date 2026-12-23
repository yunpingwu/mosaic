---
name: report-writing
description: 用于报告/论文/方案/文档写作：搭结构、填模板、组织证据、生成可下载的 docx/pdf。
tools:
  - document_create
  - image_import
---

# 报告与论文写作

## 适用

- 课程报告、实验报告、开题/中期报告、论文初稿；
- 工作汇报、项目方案、说明文档等长文写作；
- 用户上传了文档模板，希望按模板填充并导出。

## 流程

1. **确认要求**：主题、字数/页数、章节要求、引用格式、截止时间；有模板就先 `template_inspect`。
2. **找证据**：`knowledge_list` / `knowledge_search` 取用户资料；外部事实用 `web_search`，需要细读用 `web_fetch`。
3. **搭结构**：按模板章节或通用结构（背景 → 相关工作 → 方法 → 实验/分析 → 结论）写提纲。
4. **写正文**：先写每节要点，再扩写；引用带来源。内容整理成 `document_create` 的结构化章节，而不是只写 Markdown。
5. **从零成稿**：用 `document_create` 生成 A4 DOCX。结构：`{title, subtitle?, author?, date?, toc?, sections:[{heading, level, blocks}]}`；blocks 支持 paragraph / bullets / numbered / table / quote / code / image / page_break。目录与页码是 Word 域，打开时自动更新。需要插图时先用 `image_import` 导入知识库检索结果里的图片（`/kb-images/...`）或附件图片（`attachment:{attachment_id}:{asset_id}`），再在 image 块里填返回的相对路径（可选 `caption`、`width_cm` 4-16）。
6. **模板与转换**：用户有模板时用 `template_inspect` + `template_fill`；需要 PDF 时先 `document_create` 出 docx，再 `artifact_export` 转 pdf（需服务器有 LibreOffice）。

## 写作原则

- 先结论后论证；每段一个中心意思。
- 事实、推断、建议分开写；没有证据的不要写得像结论。
- 表格/图只在能压缩信息时用；给出标题与来源。
- 不确定的引用不要编造；宁可留 TODO 并说明。

## 不要

- 不要手写 OOXML/XML 去改模板；用 `template_inspect` + `template_fill`。
- 不要用 `artifact_export` 把 Markdown 直接转 docx 冒充成稿；从零写报告用 `document_create`。
- 不要声称文件已生成但没有实际调用写盘/导出工具。
