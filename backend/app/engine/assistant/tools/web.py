"""联网工具：``web_search`` 走百炼 WebSearch MCP，``web_fetch`` 直接抓取已知 URL 正文。

抓取是确定性服务，模型只传 URL；正文进外部资料边界。抓取前校验 http/https 与
公网地址，拒绝本机/内网字面量（DNS 解析后的地址也检查），避免 SSRF。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from urllib.parse import urlparse

import httpx
import httpx2
import trafilatura
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.engine.assistant.tools.receipts import receipt_tool
from app.engine.config import llm_config, web_search_config
from app.engine.core import logger
from app.engine.core.safety import wrap_untrusted
from app.engine.trace import mark_tool

# 单页抓取上限：正文超过 2MB 直接停止，避免大文件把进程/上下文拖垮
_FETCH_MAX_BYTES = 2_000_000
# 送给模型的正文上限（字符）；完整网页交给后续工具时再裁
_FETCH_MAX_CHARS = 20_000
_FETCH_TIMEOUT = 20.0
_USER_AGENT = "mosaic/0.1 (personal assistant)"
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost")


async def _search_web(query: str, count: int | None = None) -> list[dict] | None:
    """调用百炼 WebSearch MCP，空列表表示未命中，None 表示明确失败，链路故障抛 RuntimeError。"""
    if not llm_config.api_key:
        logger.warning("未配置 ALIBABA_API_KEY，联网搜索不可用")
        raise RuntimeError("联网搜索未启用：未配置 ALIBABA_API_KEY")
    count = count or web_search_config.search_count
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {llm_config.api_key}"})
    try:
        async with streamable_http_client(web_search_config.mcp_url, http_client=http_client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                result = await session.call_tool(web_search_config.tool_name, {"query": query, "count": count})
                if result.isError:
                    return None
                data = getattr(result, "structuredContent", None)
                if data is None:
                    data = json.loads("".join(getattr(b, "text", "") for b in result.content))
                if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
                    raise RuntimeError("MCP 搜索响应缺少有效的 pages")
                return [
                    {
                        "title": p.get("title", ""),
                        "url": p.get("url", ""),
                        "content": p.get("snippet", ""),
                    }
                    for p in data.get("pages", [])
                    if p.get("snippet")
                ]
    except Exception as exc:
        logger.warning(f"联网搜索失败(query={query!r}): {exc}")
        raise RuntimeError(f"联网搜索失败: {type(exc).__name__}: {exc}") from exc
    finally:
        await http_client.aclose()


async def _resolve_host(host: str) -> set[str]:
    """解析主机名到 IP 集合；无解析结果时由调用方报不可抓取。"""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return {str(info[4][0]) for info in infos}


def _blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """本机/内网/保留地址一律拒绝，避免把抓取工具变成 SSRF 跳板。"""
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def _validate_url(url: str) -> str:
    """校验协议与目标地址；返回原 URL，非法时抛 ValueError。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("仅支持带主机名的 http/https URL")
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValueError("拒绝访问本机/内网地址")
    try:
        literal = ipaddress.ip_address(host)
        addresses = {str(literal)}
    except ValueError:
        addresses = await _resolve_host(host)
    if not addresses:
        raise ValueError(f"无法解析主机: {host}")
    if any(_blocked_ip(ipaddress.ip_address(address)) for address in addresses):
        raise ValueError("拒绝访问本机/内网地址")
    return url


async def _fetch_html(url: str) -> str:
    """抓取网页 HTML（跟随重定向、限制体积），重定向后的地址也要重新校验。"""
    await _validate_url(url)
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=_FETCH_TIMEOUT,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            await _validate_url(str(response.url))
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > _FETCH_MAX_BYTES:
                    raise RuntimeError("网页正文超过 2MB，已停止抓取")
                chunks.append(chunk)
            encoding = response.encoding or "utf-8"
            return b"".join(chunks).decode(encoding, errors="replace")


@receipt_tool
async def web_search(query: str) -> tuple[str, dict]:
    """联网搜索补充外部资料（知识库未覆盖时才用）；query 宜简短有效。"""
    results = await _search_web(query)
    if results is None:
        return "MCP 搜索服务返回执行错误，未取得搜索结果。请检查查询条件或改用其他来源。", {}
    if not results:
        return "（未搜索到相关结果）", {"type": "web_search", "empty": True, "count": 0}

    lines: list[str] = []
    for i, item in enumerate(results, start=1):
        # 标题/链接是单行元数据：折叠其中的换行，防脏数据把条目形状撑破（摘要正文保真，进边界）
        title = " ".join((item.get("title") or "").split())
        url = " ".join((item.get("url") or "").split())
        content = item.get("content") or ""
        lines.append(f"{i}. [{title}]({url})\n   {content}")

    logger.info(f"web_search({query!r}) → {len(results)} 条")
    # 网页摘要不可控，整块进外部资料边界（见 app/engine/core/safety.py）
    return wrap_untrusted("\n\n".join(lines), "网页"), {"type": "web_search", "count": len(results)}


@receipt_tool
async def web_fetch(url: str) -> tuple[str, dict]:
    """抓取一个已知 URL 的正文（Markdown），用于用户给了链接或搜索命中后细读。

    只支持 http/https 公网页面；不要用它做站内搜索，也不要抓需要登录的页面。
    正文超长会截断；没有正文时返回提示，不编造内容。
    """
    try:
        await _validate_url(url)
    except ValueError as exc:
        return f"（URL 不可抓取：{exc}）", {}
    try:
        html = await _fetch_html(url)
    except Exception as exc:
        logger.warning(f"web_fetch({url!r}) 抓取失败: {exc}")
        raise RuntimeError(f"网页抓取失败: {type(exc).__name__}: {exc}") from exc

    try:
        text = await asyncio.to_thread(
            trafilatura.extract,
            html,
            url=url,
            include_comments=False,
            include_tables=True,
            include_links=False,
            include_images=False,
            output_format="markdown",
            favor_recall=True,
        )
    except Exception as exc:
        logger.warning(f"web_fetch({url!r}) 正文提取失败: {exc}")
        raise RuntimeError(f"网页正文提取失败: {type(exc).__name__}: {exc}") from exc
    if not text or not text.strip():
        return "（未能从该网页提取正文；可能需要登录、是动态页面或只有附件）", {}

    text = text.strip()
    truncated = len(text) > _FETCH_MAX_CHARS
    if truncated:
        text = text[:_FETCH_MAX_CHARS] + "\n\n…（正文过长，已截断）"
    mark_tool(url=url, chars=len(text))
    logger.info(f"web_fetch({url!r}) → {len(text)} 字符")
    return wrap_untrusted(f"来源：{url}\n\n{text}", "网页"), {"type": "web_fetch", "chars": len(text), "truncated": truncated}
