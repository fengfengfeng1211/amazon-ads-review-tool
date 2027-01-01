# -*- coding: utf-8 -*-
"""本地服务安全校验。

- 仅绑定 127.0.0.1（由 create_http_server 强制）。
- 校验 Host（防 DNS rebinding）与 Origin（禁止跨站，禁止通配 CORS）。
- 随机会话凭据由首页 HTML 注入，API 请求需带 ``X-AOAS-Token`` 头。
- 健康检查 GET /api/v1/health 与静态页面不要求会话凭据，但仍校验 Host/Origin。
"""

from __future__ import annotations

import hmac
import html
import json
import re
from typing import Optional


def allowed_hosts(port: int) -> set:
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


def allowed_origins(port: int) -> set:
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}


def host_allowed(host: Optional[str], port: Optional[int]) -> bool:
    if not host or not port:
        return False
    return host.strip().lower() in allowed_hosts(int(port))


def origin_allowed(origin: Optional[str], port: Optional[int]) -> bool:
    if not origin:
        return True  # 非浏览器请求（CLI/测试）没有 Origin 头
    if not port:
        return False
    value = origin.strip().lower()
    return value in allowed_origins(int(port))


def token_valid(provided: Optional[str], expected: str) -> bool:
    if not provided or not expected:
        return False
    try:
        return hmac.compare_digest(str(provided), str(expected))
    except TypeError:
        return False


def inject_session_token(html_text: str, token: str) -> str:
    """在 HTML <head> 开头注入会话凭据（meta 与 window 全局变量）。"""
    esc = html.escape(token, quote=True)
    js = json.dumps(token, ensure_ascii=False).replace("</", "<\\/")
    snippet = (
        f'<meta name="aoas-session-token" content="{esc}">\n'
        f'<script id="aoas-session-bootstrap">window.AOAS_SESSION_TOKEN = {js};</script>\n'
    )
    match = re.search(r"<head[^>]*>", html_text, re.IGNORECASE)
    if match:
        return html_text[: match.end()] + "\n" + snippet + html_text[match.end():]
    return snippet + html_text


__all__ = [
    "allowed_hosts",
    "allowed_origins",
    "host_allowed",
    "origin_allowed",
    "token_valid",
    "inject_session_token",
]
