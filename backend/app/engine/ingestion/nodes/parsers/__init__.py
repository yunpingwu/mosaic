"""知识库和附件共用的格式解析节点。"""

from app.engine.ingestion.nodes.parsers.docx import parse_docx
from app.engine.ingestion.nodes.parsers.html import parse_html
from app.engine.ingestion.nodes.parsers.md import parse_md
from app.engine.ingestion.nodes.parsers.pdf import parse_pdf
from app.engine.ingestion.nodes.parsers.pptx import parse_pptx
from app.engine.ingestion.nodes.parsers.txt import parse_txt
from app.engine.ingestion.nodes.parsers.unknown import parse_unknown
from app.engine.ingestion.nodes.parsers.xlsx import parse_xlsx

PARSERS = {
    "md": parse_md,
    "txt": parse_txt,
    "pdf": parse_pdf,
    "docx": parse_docx,
    "pptx": parse_pptx,
    "xlsx": parse_xlsx,
    "html": parse_html,
    "unknown": parse_unknown,
}
