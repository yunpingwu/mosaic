---
name: report-writing
description: 制作 Word、PDF 报告，组织论证、图表、引用和版式。
---

根据读者和交付目标组织结论、依据与限制。核对数值单位和出处，表格保留列名与脚注，引用写入可独立阅读的来源。仅要求 Markdown 时用文本工具。

用 run_python 和 python-docx 写入真正的标题、段落、表格、图片、页眉页脚。设定中文字体 Noto Sans CJK SC，避免表格超出正文宽度。统计图可用 matplotlib，显式指定中文字体。模板或已有 Word 直接在原件副本上修改。

PDF 可直接用 reportlab（中文需注册支持中文的字体），也可在 /tmp 生成同名 Word，再通过 subprocess.run(["soffice","--headless","--convert-to","pdf","--outdir","/output",源文件],check=True) 转换。中间文件留在 /tmp。
回读 DOCX 的正文、表格和图片，PDF 用 pypdf 检查页数和关键文字。核对标题、关键指标、来源和模板占位符。打印验证依据，不宣称未做过的视觉检查。
