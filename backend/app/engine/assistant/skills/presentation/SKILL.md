---
name: presentation
description: 用脚本制作、修改、套用模板和导出演示文稿。
---

先确定受众和每页要传达的结论。通过 run_python 使用 python-pptx，按主题设计可编辑文字、形状、表格和原生图表。新稿使用 16:9、统一配色和中文字体 Noto Sans CJK SC。保留数据单位、来源和关键注释。

若有模板或旧稿，用 attachment_ids 或 inputs 选择原件。从 /input/原文件名 加载 Presentation，定位目标页及元素，仅修改指定内容，保留无关页面、备注与母版。改图表优先 replace_data，勿把整页做成图片。

保存独立副本并重新打开，核对页数、标题、图表序列和元素边界。必要时用 soffice 渲染到 /tmp，再检查页数和文字。仅在确实检查过时声称版式通过。用户需要 PDF 时可用 subprocess.run 调用 soffice --headless --convert-to pdf --outdir /output 源文件，检查退出码和实际名称。
