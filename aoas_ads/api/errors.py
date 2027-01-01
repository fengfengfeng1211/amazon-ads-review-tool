# -*- coding: utf-8 -*-
"""统一错误对象（契约 03 §1）。

JSON 响应形如::

    {"error": {"code": "...", "message": "中文原因", "hint": "中文建议",
               "sheet": "...", "row": 2, "field": "...", "value": "...",
               "trace_id": "..."}}

HTTP 状态：400 参数格式；401 会话凭据；403 Host/Origin；404 不存在；
409 版本/幂等/状态冲突；422 业务校验；413 请求体过大；500 内部错误。
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class ApiError(Exception):
    def __init__(
        self,
        status: int = 400,
        code: str = "BAD_REQUEST",
        message: str = "请求处理失败。",
        hint: str = "",
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.hint = str(hint)
        self.extra = {k: v for k, v in extra.items() if v is not None}

    def to_dict(self, trace_id: Optional[str] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        for key, value in self.extra.items():
            payload[key] = value
        if trace_id:
            payload["trace_id"] = trace_id
        return payload

    def as_response_body(self, trace_id: Optional[str] = None) -> Dict[str, Any]:
        return {"error": self.to_dict(trace_id)}


def error_response_body(
    *,
    code: str,
    message: str,
    hint: str = "",
    trace_id: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"code": code, "message": message, "hint": hint}
    if extra:
        payload.update({k: v for k, v in extra.items() if v is not None})
    if trace_id:
        payload["trace_id"] = trace_id
    return {"error": payload}


__all__ = ["ApiError", "error_response_body"]
