# -*- coding: utf-8 -*-
"""AOAS Ads V4 本地 API 服务基础（仅标准库实现）。

离线环境未安装 FastAPI/uvicorn/pytest，本模块用 ``http.server.ThreadingHTTPServer``
提供可复现的本机 HTTP 服务，接口路径与响应契约保持与契约 03 一致；
后续若引入 FastAPI 可平滑替换，路由注册约定与业务模块不变。

对外关键入口：
- ``LocalApplication``：路由分发、静态资源、安全校验、错误页、备份/健康/退出。
- ``create_http_server(app, port=0)``：绑定 127.0.0.1 动态端口并挂载 shutdown 回调。
- ``Response`` / ``Request`` / ``Router`` / ``build_router``。
"""

from __future__ import annotations

import html as html_lib
import importlib
import json
import mimetypes
import re
import secrets
import sqlite3
import threading
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as default_email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from .. import APP_NAME, APP_VERSION
from ..config import AppConfig, now_iso
from ..db.bootstrap import initialize_database
from ..jobs import JobManager
from . import security
from .deps import AppContext
from .errors import ApiError

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ROUTE_MODULES = ("health", "system", "settings", "imports", "batches", "dashboard", "tracked", "rules", "reviews", "exports")
# HTTP/1.1 keep-alive 兜底：路由未消费请求体时最多自动排空的剩余字节数。
# 超过上限的未读请求体不再排空，直接关闭连接（避免阻塞/内存滥用，也避免污染下一个请求）。
MAX_UNREAD_BODY_DRAIN_BYTES = 1024 * 1024


# ---------------------------------------------------------------------------
# Response / Request
# ---------------------------------------------------------------------------
@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: Dict[str, str] = field(default_factory=dict)
    after_send: Optional[Callable[[], None]] = None

    @classmethod
    def json(cls, data: Any, status: int = 200, *, after_send: Optional[Callable[[], None]] = None) -> "Response":
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return cls(status=status, body=body, content_type="application/json; charset=utf-8", after_send=after_send)

    @classmethod
    def html(cls, text: str, status: int = 200, *, after_send: Optional[Callable[[], None]] = None) -> "Response":
        return cls(
            status=status,
            body=text.encode("utf-8"),
            content_type="text/html; charset=utf-8",
            after_send=after_send,
        )

    @classmethod
    def text(cls, text: str, status: int = 200) -> "Response":
        return cls(status=status, body=text.encode("utf-8"), content_type="text/plain; charset=utf-8")

    @classmethod
    def bytes(cls, data: bytes, content_type: str, status: int = 200) -> "Response":
        return cls(status=status, body=data, content_type=content_type)


@dataclass
class UploadedFile:
    field: str
    filename: str
    content_type: str
    data: bytes

    @property
    def size_bytes(self) -> int:
        return len(self.data)


class MultipartForm:
    """multipart/form-data 解析结果（供导入接口上传文件使用）。"""

    def __init__(self, fields: Optional[Dict[str, str]] = None, files: Optional[List[UploadedFile]] = None):
        self.fields: Dict[str, str] = fields or {}
        self.files: List[UploadedFile] = files or []

    def get_file(self, field: str = "file") -> Optional[UploadedFile]:
        for item in self.files:
            if item.field == field:
                return item
        return None

    def get_files(self, field: str) -> List[UploadedFile]:
        return [item for item in self.files if item.field == field]


def parse_multipart(content_type: str, body: bytes) -> MultipartForm:
    """用标准库 email 解析 multipart/form-data（不写盘，返回内存 bytes）。"""
    header = ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8")
    try:
        message = BytesParser(policy=default_email_policy).parsebytes(header + body)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(400, "BAD_MULTIPART", "上传请求格式不正确。", "请重新选择文件上传。") from exc
    if not message.is_multipart():
        raise ApiError(400, "BAD_MULTIPART", "上传请求不是有效的 multipart 表单。", "请通过页面选择文件重新上传。")
    fields: Dict[str, str] = {}
    files: List[UploadedFile] = []
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if isinstance(name, tuple):
            name = name[-1] if name else ""
        field_name = str(name or "")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            files.append(
                UploadedFile(
                    field=field_name,
                    filename=str(filename),
                    content_type=part.get_content_type() or "application/octet-stream",
                    data=payload,
                )
            )
        else:
            charset = part.get_content_charset() or "utf-8"
            try:
                fields[field_name] = payload.decode(charset, errors="replace")
            except LookupError:
                fields[field_name] = payload.decode("utf-8", errors="replace")
    return MultipartForm(fields=fields, files=files)


class Request:
    """路由处理函数的请求对象（只在 API 层出现）。"""

    def __init__(
        self,
        method: str,
        path: str,
        query: Dict[str, List[str]],
        headers: Any,
        body_reader: Callable[[], bytes],
        client_address: Tuple[Any, Any] = (None, None),
        content_length: Optional[int] = None,
    ):
        self.method = method.upper()
        self.path = path
        self.query = query
        self.headers = headers
        self._body_reader = body_reader
        self._body: Optional[bytes] = None
        self._content_length = content_length
        self._body_read_failed = False
        self.client_address = client_address

    @property
    def body(self) -> bytes:
        if self._body is None:
            try:
                self._body = self._body_reader() or b""
            except BaseException:
                self._body_read_failed = True
                raise
        return self._body

    @property
    def content_length(self) -> Optional[int]:
        return self._content_length

    @property
    def body_read_failed(self) -> bool:
        return self._body_read_failed

    def unread_body_bytes(self) -> int:
        """尚未从底层连接读取的请求体字节数（供 HTTP keep-alive 排空兜底）。"""
        if not self._content_length or self._content_length <= 0:
            return 0
        if self._body is not None:
            return max(0, self._content_length - len(self._body))
        return self._content_length

    def header(self, name: str, default: Optional[str] = None) -> Optional[str]:
        if self.headers is None:
            return default
        try:
            value = self.headers.get(name)
        except AttributeError:
            value = None
        if value is not None:
            return value
        lower = name.lower()
        items = getattr(self.headers, "items", lambda: [])()
        for key, val in items:
            if str(key).lower() == lower:
                return val
        return default

    def query_one(self, name: str, default: Any = None) -> Any:
        values = self.query.get(name)
        return values[-1] if values else default

    def query_list(self, name: str) -> List[str]:
        return list(self.query.get(name, []))

    def json(self) -> Dict[str, Any]:
        raw = self.body
        if not raw or not raw.strip():
            raise ApiError(400, "BAD_REQUEST", "请求体不能为空，且需为 JSON 对象。", "请提供 JSON 请求体。")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "BAD_REQUEST", "请求体不是合法的 JSON。", "请检查 Content-Type 与 JSON 格式。") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "请求体必须是 JSON 对象。", "请提供 {...} 形式的 JSON。")
        return data

    def json_or_empty(self) -> Dict[str, Any]:
        raw = self.body
        if not raw or not raw.strip():
            return {}
        return self.json()

    def form(self) -> MultipartForm:
        content_type = self.header("Content-Type", "") or ""
        lower = content_type.lower()
        if lower.startswith("multipart/form-data"):
            return parse_multipart(content_type, self.body)
        if lower.startswith("application/x-www-form-urlencoded"):
            parsed = parse_qs(self.body.decode("utf-8", errors="replace"), keep_blank_values=True)
            return MultipartForm(fields={k: v[-1] if v else "" for k, v in parsed.items()})
        raise ApiError(
            400,
            "BAD_REQUEST",
            "请求内容不是受支持的上传表单格式。",
            "请使用 multipart/form-data 上传文件。",
        )


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: Callable[..., Any]
    auth: bool
    regex: re.Pattern


def _compile_route_path(path: str) -> re.Pattern:
    parts: List[str] = []
    last = 0
    for match in re.finditer(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", path):
        parts.append(re.escape(path[last:match.start()]))
        parts.append("(?P<%s>[^/]+)" % match.group(1))
        last = match.end()
    parts.append(re.escape(path[last:]))
    return re.compile("^" + "".join(parts) + "$")


class Router:
    def __init__(self) -> None:
        self.routes: List[Route] = []
        self._keys: set = set()

    def add(self, method: str, path: str, handler: Callable[..., Any], *, auth: bool = True) -> Route:
        method = method.upper()
        if not path.startswith("/"):
            raise ValueError(f"路由路径必须以 / 开头: {path}")
        key = (method, path)
        if key in self._keys:
            raise RuntimeError(f"路由重复注册: {method} {path}")
        self._keys.add(key)
        route = Route(method=method, path=path, handler=handler, auth=auth, regex=_compile_route_path(path))
        self.routes.append(route)
        return route

    def _decorator(self, method: str, path: str, auth: bool):
        def decorator(fn: Callable[..., Any]):
            self.add(method, path, fn, auth=auth)
            return fn

        return decorator

    def get(self, path: str, *, auth: bool = True):
        return self._decorator("GET", path, auth)

    def post(self, path: str, *, auth: bool = True):
        return self._decorator("POST", path, auth)

    def put(self, path: str, *, auth: bool = True):
        return self._decorator("PUT", path, auth)

    def patch(self, path: str, *, auth: bool = True):
        return self._decorator("PATCH", path, auth)

    def delete(self, path: str, *, auth: bool = True):
        return self._decorator("DELETE", path, auth)

    def resolve(self, method: str, path: str) -> Tuple[Route, Dict[str, str]]:
        method = method.upper()
        allowed: List[str] = []
        for route in self.routes:
            match = route.regex.match(path)
            if not match:
                continue
            if route.method == method:
                params = {k: unquote(v) for k, v in match.groupdict().items()}
                return route, params
            allowed.append(route.method)
        if allowed:
            raise ApiError(
                405,
                "METHOD_NOT_ALLOWED",
                "该接口不支持此请求方法。",
                f"允许的方法：{', '.join(sorted(set(allowed)))}",
            )
        raise ApiError(404, "NOT_FOUND", "接口不存在。", "请核对接口路径是否属于 /api/v1。")


def _include_optional(router: Router, module_name: str) -> None:
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if getattr(exc, "name", None) == module_name:
            return
        raise
    register = getattr(module, "register", None)
    if not callable(register):
        raise RuntimeError(f"路由模块 {module_name} 缺少 register(router) 函数")
    register(router)


def build_router(extra_modules: Optional[Tuple[str, ...]] = None) -> Router:
    """构建路由：按 ROUTE_MODULES 顺序自动 include 存在的路由模块。"""
    router = Router()
    names = list(ROUTE_MODULES)
    if extra_modules:
        names.extend(extra_modules)
    for name in names:
        module_name = name if "." in name else f"aoas_ads.api.routes.{name}"
        _include_optional(router, module_name)
    return router


# ---------------------------------------------------------------------------
# LocalApplication
# ---------------------------------------------------------------------------
_BUILTIN_PLACEHOLDER = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__APP_NAME__ 本地工作台</title>
<style>
  body { font-family: "Microsoft YaHei", "Segoe UI", sans-serif; background: #f5f7fa; color: #1f2933; margin: 0; padding: 32px; }
  .card { max-width: 760px; margin: 0 auto; background: #fff; border-radius: 10px; box-shadow: 0 2px 12px rgba(0,0,0,.08); padding: 28px 32px; }
  h1 { font-size: 22px; margin: 0 0 8px; }
  .muted { color: #627d98; font-size: 14px; }
  .status { margin-top: 18px; padding: 12px 14px; border-radius: 6px; background: #f0f4f8; font-size: 14px; }
  .ok { color: #1f7a3d; } .err { color: #b42318; }
  code { background: #eef2f6; padding: 1px 5px; border-radius: 4px; }
</style>
</head>
<body>
<div class="card">
  <h1>__APP_NAME__ V__APP_VERSION__ 本地工作台</h1>
  <p class="muted">基础服务已启动。这是 T1 占位页；前端页面（<code>aoas_ads/static/index.html</code>）由 T4 提供后会自动替换本页。</p>
  <div class="status" id="health">正在检查服务状态…</div>
  <p class="muted">接口健康检查：<code>GET /api/v1/health</code>；手动备份：<code>POST /api/v1/backups</code>；退出：<code>POST /api/v1/shutdown</code>。</p>
</div>
<script>
(function () {
  var box = document.getElementById('health');
  var token = window.AOAS_SESSION_TOKEN || '';
  fetch('/api/v1/health', { headers: { 'X-AOAS-Token': token } })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      box.textContent = '服务状态：' + data.status + '；应用版本：' + data.app_version + '；数据库版本：' + data.schema_version + '；模式：' + data.mode;
      box.className = 'status ' + (data.status === 'ok' ? 'ok' : 'err');
    })
    .catch(function () {
      box.textContent = '无法连接本地服务，请稍后重试。';
      box.className = 'status err';
    });
})();
</script>
</body>
</html>
"""


class LocalApplication:
    """本地工作台 HTTP 应用逻辑（不负责绑定端口/线程生命周期）。"""

    def __init__(
        self,
        config: AppConfig,
        *,
        clock: Optional[Callable[[], str]] = None,
        token: Optional[str] = None,
        static_dir: Optional[Path] = None,
        mode: Optional[str] = None,
        initialize: bool = True,
        router: Optional[Router] = None,
    ) -> None:
        self.config = config
        self.clock = clock or now_iso
        self.config.ensure_dirs()
        self.init_result: Optional[Dict[str, Any]] = None
        if initialize:
            self.init_result = initialize_database(self.config, clock=self.clock)
        self.mode = mode or config.mode
        self.token = token or secrets.token_urlsafe(32)
        self.static_dir = Path(static_dir) if static_dir is not None else DEFAULT_STATIC_DIR
        self.router = router or build_router()
        self.port: Optional[int] = None
        self.jobs: Optional[JobManager] = JobManager(self.config, clock=self.clock) if initialize else None
        self._shutdown_requested = threading.Event()
        self._shutdown_callback: Optional[Callable[[], None]] = None
        self._log_lock = threading.Lock()
        self.context = AppContext(
            config=self.config,
            clock=self.clock,
            token=self.token,
            mode=self.mode,
            app=self,
            jobs=self.jobs,
        )
        self._log("INFO", "startup", f"app started mode={self.mode} data_dir={self.config.data_dir}")

    # ---- lifecycle ----
    def set_port(self, port: int) -> None:
        self.port = int(port)

    def install_shutdown(self, callback: Callable[[], None]) -> None:
        self._shutdown_callback = callback

    def request_shutdown(self) -> None:
        """请求优雅退出：由 shutdown 路由响应发送完成后触发。"""
        self._shutdown_requested.set()
        callback = self._shutdown_callback
        if callback is not None:
            try:
                callback()
            except Exception:  # noqa: BLE001
                self._log_exception("shutdown_callback_failed")
        else:
            self._log("INFO", "shutdown", "shutdown requested (no server callback installed)")

    def close(self) -> None:
        if self.jobs is not None:
            try:
                self.jobs.shutdown(wait=True, timeout=5.0)
            except Exception:  # noqa: BLE001
                self._log_exception("jobs_shutdown_failed")
        self._log("INFO", "close", "application closed")

    # ---- logging（仅状态/错误摘要，不记录请求体/真实关键词） ----
    def _log(self, level: str, event: str, message: str) -> None:
        try:
            directory = self.config.logs_dir
            directory.mkdir(parents=True, exist_ok=True)
            line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {level} {event} {message}\n"
            with self._log_lock:
                with open(directory / "app.log", "a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError:
            pass

    def _log_exception(self, event: str) -> None:
        try:
            directory = self.config.logs_dir
            directory.mkdir(parents=True, exist_ok=True)
            with self._log_lock:
                with open(directory / "errors.log", "a", encoding="utf-8") as fh:
                    fh.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {event}\n")
                    fh.write(traceback.format_exc())
                    fh.write("\n")
        except OSError:
            pass

    # ---- dispatch ----
    def dispatch(self, req: Request) -> Response:
        trace_id = uuid.uuid4().hex[:12]
        is_api = req.path == "/api" or req.path.startswith("/api/")
        try:
            host = req.header("Host", "")
            if not security.host_allowed(host, self.port):
                raise ApiError(
                    403,
                    "FORBIDDEN_HOST",
                    "拒绝访问：请求的 Host 不属于本机工作台。",
                    "请通过本机地址 127.0.0.1 打开页面。",
                )
            origin = req.header("Origin")
            if not security.origin_allowed(origin, self.port):
                raise ApiError(
                    403,
                    "FORBIDDEN_ORIGIN",
                    "拒绝访问：请求来源不是本机工作台页面。",
                    "请直接从工作台页面发起操作，不要从其他站点调用。",
                )
            if is_api:
                return self._dispatch_api(req, trace_id)
            return self._dispatch_static(req, trace_id)
        except ApiError as exc:
            self._log("WARN", "api_error" if is_api else "page_error", f"{exc.status} {exc.code} {req.method} {req.path} trace={trace_id}")
            if is_api:
                return Response.json(exc.as_response_body(trace_id), status=exc.status)
            return Response.html(self._error_page(exc.status, exc.message, exc.hint, trace_id), status=exc.status)
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", "unhandled_error", f"{type(exc).__name__} {req.method} {req.path} trace={trace_id}")
            self._log_exception(f"unhandled_error trace={trace_id} {type(exc).__name__}")
            payload = {
                "code": "INTERNAL_ERROR",
                "message": "服务内部错误。",
                "hint": "请重试；如仍失败，请查看数据目录 logs/errors.log 或联系维护者。",
                "trace_id": trace_id,
            }
            if is_api:
                return Response.json({"error": payload}, status=500)
            return Response.html(
                self._error_page(500, payload["message"], payload["hint"], trace_id),
                status=500,
            )

    def _dispatch_api(self, req: Request, trace_id: str) -> Response:
        route, params = self.router.resolve(req.method, req.path)
        if route.auth and not security.token_valid(req.header("X-AOAS-Token"), self.token):
            raise ApiError(
                401,
                "UNAUTHORIZED",
                "缺少或无效的会话凭据。",
                "会话凭据由页面自动注入；请刷新或重新打开工作台页面。",
            )
        result = route.handler(self.context, req, **params)
        if isinstance(result, Response):
            return result
        if result is None:
            return Response.json({})
        if isinstance(result, (dict, list)):
            return Response.json(result)
        if isinstance(result, str):
            return Response.text(result)
        raise ApiError(500, "INTERNAL_ERROR", "接口返回了无法序列化的结果。", "请联系维护者。")

    def _dispatch_static(self, req: Request, trace_id: str) -> Response:
        if req.method not in ("GET", "HEAD"):
            raise ApiError(405, "METHOD_NOT_ALLOWED", "该资源不支持此请求方法。", "请使用 GET 打开页面。")
        if req.path in ("/", "/index.html"):
            index_path = self.static_dir / "index.html"
            if index_path.is_file():
                text = index_path.read_text(encoding="utf-8", errors="replace")
            else:
                text = (
                    _BUILTIN_PLACEHOLDER.replace("__APP_NAME__", APP_NAME).replace("__APP_VERSION__", APP_VERSION)
                )
            return Response.html(security.inject_session_token(text, self.token))

        if req.path.startswith("/static/"):
            rel = req.path[len("/static/"):]
        else:
            rel = req.path.lstrip("/")
        if not rel:
            raise ApiError(404, "NOT_FOUND", "未找到请求的页面或资源。", "请返回首页重试。")
        return self._serve_static_file(rel)

    def _serve_static_file(self, rel: str) -> Response:
        root = self.static_dir.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ApiError(404, "NOT_FOUND", "未找到请求的页面或资源。", "请返回首页重试。")
        if not target.is_file():
            raise ApiError(404, "NOT_FOUND", "未找到请求的页面或资源。", "请返回首页重试。")
        suffix = target.suffix.lower()
        if suffix in (".html", ".htm"):
            text = target.read_text(encoding="utf-8", errors="replace")
            return Response.html(security.inject_session_token(text, self.token))
        content_type = _guess_content_type(target.name)
        return Response.bytes(target.read_bytes(), content_type)

    @staticmethod
    def _error_page(status: int, message: str, hint: str, trace_id: str) -> str:
        msg = html_lib.escape(message or "请求处理失败。")
        hnt = html_lib.escape(hint or "")
        tid = html_lib.escape(trace_id or "")
        hint_html = f"<p class=\"muted\">{hnt}</p>" if hnt else ""
        return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>{status} · {APP_NAME} 本地工作台</title>
<style>
  body {{ font-family: "Microsoft YaHei", "Segoe UI", sans-serif; background: #f5f7fa; color: #1f2933; margin: 0; padding: 48px 24px; }}
  .card {{ max-width: 680px; margin: 0 auto; background: #fff; border-radius: 10px; box-shadow: 0 2px 12px rgba(0,0,0,.08); padding: 28px 32px; }}
  h1 {{ font-size: 20px; margin: 0 0 12px; color: #b42318; }}
  .code {{ font-size: 14px; color: #627d98; margin-bottom: 10px; }}
  .muted {{ color: #627d98; font-size: 14px; }}
  a {{ color: #1d4ed8; }}
</style>
</head>
<body>
<div class="card">
  <div class="code">HTTP {status}</div>
  <h1>{msg}</h1>
  {hint_html}
  <p class="muted">追踪号：<code>{tid}</code></p>
  <p><a href="/">返回工作台首页</a></p>
</div>
</body>
</html>"""


def _guess_content_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    overrides = {
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".woff2": "font/woff2",
    }
    if suffix in overrides:
        return overrides[suffix]
    guessed = mimetypes.guess_type(filename)[0]
    return guessed or "application/octet-stream"


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------
class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AOASAds/" + APP_VERSION
    sys_version = ""
    app: LocalApplication = None  # type: ignore[assignment]

    def log_message(self, fmt, *args):  # noqa: N802 - 覆盖标准库日志，避免 stderr 噪声
        return

    def _build_request(self) -> Request:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path or "/")
        query = parse_qs(parsed.query, keep_blank_values=True)
        app = self.app

        content_length: Optional[int] = None
        cl_header = self.headers.get("Content-Length")
        if cl_header is not None:
            try:
                parsed_length = int(cl_header)
                if parsed_length >= 0:
                    content_length = parsed_length
            except (TypeError, ValueError):
                content_length = None

        def read_body() -> bytes:
            transfer_encoding = self.headers.get("Transfer-Encoding")
            if transfer_encoding and transfer_encoding.strip().lower() not in ("", "identity"):
                raise ApiError(400, "UNSUPPORTED_ENCODING", "暂不支持分块传输的请求体。", "请直接上传文件。")
            length_header = self.headers.get("Content-Length")
            if not length_header:
                return b""
            try:
                length = int(length_header)
            except (TypeError, ValueError):
                raise ApiError(400, "BAD_REQUEST", "请求体长度无效。", "请重试。")
            if length < 0:
                raise ApiError(400, "BAD_REQUEST", "请求体长度无效。", "请重试。")
            if length > app.config.max_body_bytes:
                raise ApiError(
                    413,
                    "PAYLOAD_TOO_LARGE",
                    "上传内容超过允许的最大体积。",
                    "请确认文件是否正确，或分批处理。",
                )
            data = self.rfile.read(length) if length else b""
            if len(data) != length:
                raise ApiError(400, "BAD_REQUEST", "请求体读取不完整。", "请重新上传。")
            return data

        return Request(
            self.command,
            path,
            query,
            self.headers,
            read_body,
            self.client_address if hasattr(self, "client_address") else (None, None),
            content_length=content_length,
        )

    def _drain_unread_body(self, req: Optional[Request]) -> None:
        """若请求体未被路由消费，按 Content-Length 安全排空，避免污染 keep-alive 下一请求。

        - 不支持的分块传输（Transfer-Encoding 非 identity）、非法长度、已失败的请求体读取：
          无法可靠判断边界，直接关闭连接。
        - 剩余字节超过 MAX_UNREAD_BODY_DRAIN_BYTES：不消费，关闭连接。
        - 读取中断/连接断开：标记关闭连接，不向上抛异常。
        """
        if self.close_connection:
            return
        transfer_encoding = self.headers.get("Transfer-Encoding")
        if transfer_encoding and transfer_encoding.strip().lower() not in ("", "identity"):
            self.close_connection = True
            return
        cl_header = self.headers.get("Content-Length")
        if cl_header is None:
            return
        try:
            length = int(cl_header)
        except (TypeError, ValueError):
            self.close_connection = True
            return
        if length <= 0:
            return
        if req is not None and req.body_read_failed:
            self.close_connection = True
            return
        remaining = req.unread_body_bytes() if req is not None else length
        if remaining <= 0:
            return
        if remaining > MAX_UNREAD_BODY_DRAIN_BYTES:
            self.close_connection = True
            return
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(64 * 1024, remaining))
                if not chunk:
                    self.close_connection = True
                    return
                remaining -= len(chunk)
        except (OSError, ValueError):
            self.close_connection = True

    def _handle(self) -> None:
        req: Optional[Request] = None
        response: Optional[Response] = None
        try:
            req = self._build_request()
            response = self.app.dispatch(req)
        except ApiError as exc:
            trace_id = uuid.uuid4().hex[:12]
            is_api = getattr(self, "path", "").startswith("/api")
            if is_api:
                response = Response.json(exc.as_response_body(trace_id), status=exc.status)
            else:
                response = Response.html(
                    LocalApplication._error_page(exc.status, exc.message, exc.hint, trace_id),
                    status=exc.status,
                )
        except Exception as exc:  # noqa: BLE001
            trace_id = uuid.uuid4().hex[:12]
            self.app._log_exception(f"handler_error trace={trace_id} {type(exc).__name__}")
            payload = {
                "code": "INTERNAL_ERROR",
                "message": "服务内部错误。",
                "hint": "请重试；如仍失败，请查看数据目录 logs/errors.log。",
                "trace_id": trace_id,
            }
            response = Response.json({"error": payload}, status=500)
        finally:
            # 无论成功/鉴权失败/业务错误，都先排空未读请求体再发送响应，
            # 保证 HTTP/1.1 keep-alive 连接上的下一个请求从正确位置解析。
            self._drain_unread_body(req)
        if response is None:
            response = Response.json(
                {"error": {"code": "INTERNAL_ERROR", "message": "服务内部错误。", "hint": "", "trace_id": uuid.uuid4().hex[:12]}},
                status=500,
            )
        self._write_response(response)

    def _write_response(self, response: Response) -> None:
        body = response.body or b""
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.close_connection:
                self.send_header("Connection", "close")
            for key, value in (response.headers or {}).items():
                self.send_header(str(key), str(value))
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        if response.after_send is not None:
            threading.Thread(target=self._safe_after_send, args=(response.after_send,), daemon=True).start()

    @staticmethod
    def _safe_after_send(callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception:  # noqa: BLE001
            pass

    def do_GET(self):  # noqa: N802
        self._handle()

    def do_HEAD(self):  # noqa: N802
        self._handle()

    def do_POST(self):  # noqa: N802
        self._handle()

    def do_PUT(self):  # noqa: N802
        self._handle()

    def do_PATCH(self):  # noqa: N802
        self._handle()

    def do_DELETE(self):  # noqa: N802
        self._handle()

    def do_OPTIONS(self):  # noqa: N802
        self._handle()


class LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def create_http_server(app: LocalApplication, *, host: str = "127.0.0.1", port: int = 0) -> LocalHTTPServer:
    """创建仅监听 127.0.0.1 的本地 HTTP 服务（默认端口 0=动态）。"""
    if host != "127.0.0.1":
        raise ValueError("本地服务仅允许绑定 127.0.0.1。")
    handler_cls = type("AOASRequestHandler", (_RequestHandler,), {"app": app})
    server = LocalHTTPServer((host, int(port)), handler_cls)

    def _trigger_shutdown() -> None:
        threading.Thread(target=server.shutdown, name="aoas-http-shutdown", daemon=True).start()

    app.set_port(server.server_address[1])
    app.install_shutdown(_trigger_shutdown)
    return server


__all__ = [
    "Response",
    "Request",
    "UploadedFile",
    "MultipartForm",
    "parse_multipart",
    "Route",
    "Router",
    "build_router",
    "LocalApplication",
    "LocalHTTPServer",
    "create_http_server",
    "DEFAULT_STATIC_DIR",
    "ROUTE_MODULES",
]
