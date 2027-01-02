"""聊天专用格式和按需图片识别。原件和识别结果均留在附件目录。"""

import asyncio
import base64
import csv
import hashlib
import io
import json
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from app.engine.config import attachment_config, embedding_config
from app.engine.ingestion.ir import DocumentBuilder, IngestionError, doc_id_for, write_ir

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
EXTRA_SUFFIXES = IMAGES | {".csv"}


def _image_url(path: Path) -> str:
    with Image.open(path) as image:
        if image.width * image.height > 24_000_000 or getattr(image, "n_frames", 1) != 1:
            raise ValueError("仅支持不超过 2400 万像素的单帧图片")
        buf = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


async def recognize(path: Path) -> str:
    model = attachment_config.ocr_model.strip()
    if not model or not embedding_config.api_key:
        raise IngestionError("图片识别未配置 OCR_MODEL 或 SILICONFLOW_API_KEY")
    key = hashlib.sha256(f"{model}/{path.name}".encode()).hexdigest()[:24]
    cache = path.with_name(f".{key}.ocr")
    if cache.is_file():
        return cache.read_text(encoding="utf-8")
    content = [
        {"type": "image_url", "image_url": {"url": await asyncio.to_thread(_image_url, path)}},
        {"type": "text", "text": "OCR:"},
    ]
    async with httpx.AsyncClient(timeout=90) as client:
        response = await client.post(
            "https://api.siliconflow.cn/v1/chat/completions",
            headers={"Authorization": f"Bearer {embedding_config.api_key}"},
            json={"model": model, "messages": [{"role": "user", "content": content}], "temperature": 0, "max_tokens": 4096},
        )
    response.raise_for_status()
    choice = response.json()["choices"][0]
    text = (choice["message"]["content"] or "").strip()
    if not text or choice.get("finish_reason") == "length":
        raise IngestionError("未识别到文字或识别结果过长，请分区截图")
    cache.write_text(text, encoding="utf-8")
    return text


def _csv(path: Path, builder: DocumentBuilder) -> None:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        lines = []
        for index, row in enumerate(csv.reader(handle), 1):
            line = f"{index} {json.dumps(row, ensure_ascii=False)}"
            if len(line) > 20_000:
                if lines:
                    builder.paragraph("\n".join(lines))
                    lines.clear()
                for pos in range(0, len(line), 20_000):
                    builder.paragraph(line[pos : pos + 20_000])
                continue
            lines.append(line)
            if len(lines) == 50 or sum(map(len, lines)) >= 8000:
                builder.paragraph("\n".join(lines))
                lines.clear()
        if lines:
            builder.paragraph("\n".join(lines))
    if not builder.blocks:
        raise IngestionError("CSV 为空")


async def parse_extra(path: Path, work_dir: Path):
    kind = path.suffix.lower()[1:]
    builder = DocumentBuilder(doc_id=doc_id_for(path), source_path=str(path), source_type=kind, parser=kind)
    if kind == "csv":
        await asyncio.to_thread(_csv, path, builder)
    else:
        text = await recognize(path)
        builder.image(path.name, page_idx=0)
        builder.paragraph(text, page_idx=0)
    document = builder.build()
    return document, write_ir(document, (work_dir if kind == "csv" else path.parent) / "ir.json")
