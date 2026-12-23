---
name: word-edit
description: 局部修改本任务已生成的 Word，替换文字或追加章节。
tools:
  - artifact_edit
---

用 artifact_edit 原地修改。追加章节用 append，替换用 replace，删除文字用 delete。
追加章节或对话已给出原词时直接调用 artifact_edit，不要先查文件。仅原文未知、计算依赖原文或匹配失败时用 artifact_read。多处修改一次提交，全部替换才设 replace_all。匹配失败先读原文，禁止重建覆盖。
