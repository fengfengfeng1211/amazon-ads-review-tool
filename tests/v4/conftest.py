# -*- coding: utf-8 -*-
"""tests/v4 隔离数据目录与测试公共夹具。

- 所有测试显式注入 ``AOAS_DATA_DIR`` 到临时目录，不读写真实业务目录、不触碰旧
  ``data/keyword_ledger.db`` 或旧 V3.3 文件。
- 不强制安装 pytest：核心用标准库 unittest，可在无 pytest 环境直接运行::

      python tests/v4/test_foundation.py
      python -m unittest discover -s tests/v4 -t tests/v4 -p "test_*.py"

- 若环境后续安装 pytest，本文件同时提供 ``aoas_data_dir`` fixture。
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aoas_ads.config import AppConfig  # noqa: E402
from aoas_ads.launcher.instance import instance_healthy  # noqa: E402

ISOLATION_ENV = "AOAS_DATA_DIR"
MODE_ENV = "AOAS_MODE"
FIXED_NOW = "2027-01-03T12:00:00+08:00"


class FixedClock:
    """可注入固定时钟（禁止修改操作系统时间）。"""

    def __init__(self, iso: str = FIXED_NOW) -> None:
        self.iso = iso
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return self.iso

    def set(self, iso: str) -> None:
        self.iso = iso


@contextlib.contextmanager
def isolated_env(base_dir: Optional[Path] = None):
    """上下文管理器：设置 AOAS_DATA_DIR 指向临时目录，退出恢复。"""
    root = Path(base_dir) if base_dir is not None else Path(tempfile.mkdtemp(prefix="aoas-v4-test-"))
    data_dir = root / "aoas-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    old_env = os.environ.get(ISOLATION_ENV)
    os.environ[ISOLATION_ENV] = str(data_dir)
    try:
        yield data_dir
    finally:
        if old_env is None:
            os.environ.pop(ISOLATION_ENV, None)
        else:
            os.environ[ISOLATION_ENV] = old_env


class IsolatedAppTestCase(unittest.TestCase):
    """自动创建隔离数据目录与 AppConfig 的测试基类。"""

    def setUp(self) -> None:
        self._old_data_env = os.environ.get(ISOLATION_ENV)
        self._old_mode_env = os.environ.get(MODE_ENV)
        self._tmp = tempfile.TemporaryDirectory(prefix="aoas-v4-test-")
        self.base_dir = Path(self._tmp.name)
        self.data_dir = self.base_dir / "aoas-data"
        os.environ[ISOLATION_ENV] = str(self.data_dir)
        os.environ[MODE_ENV] = "test"
        self.clock = FixedClock()
        self.config = AppConfig.from_env()
        self.config.ensure_dirs()
        self.addCleanup(self._cleanup_isolated)

    def _cleanup_isolated(self) -> None:
        if self._old_data_env is None:
            os.environ.pop(ISOLATION_ENV, None)
        else:
            os.environ[ISOLATION_ENV] = self._old_data_env
        if self._old_mode_env is None:
            os.environ.pop(MODE_ENV, None)
        else:
            os.environ[MODE_ENV] = self._old_mode_env
        self._tmp.cleanup()


@dataclass
class HttpResponse:
    status: int
    body: bytes
    headers: Dict[str, str]

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def http_request(
    port: int,
    method: str,
    path: str,
    *,
    token: Optional[str] = None,
    body: Any = None,
    headers: Optional[Dict[str, str]] = None,
    host: Optional[str] = None,
    origin: Optional[str] = None,
    timeout: float = 5.0,
) -> HttpResponse:
    """直接对本机端口发 HTTP 请求（绕过系统代理）。"""
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        req_headers: Dict[str, str] = dict(headers or {})
        if token is not None:
            req_headers["X-AOAS-Token"] = token
        if host is not None:
            req_headers["Host"] = host
        if origin is not None:
            req_headers["Origin"] = origin
        body_bytes: Optional[bytes] = None
        if isinstance(body, (dict, list)):
            body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif isinstance(body, bytes):
            body_bytes = body
        elif isinstance(body, str):
            body_bytes = body.encode("utf-8")
        conn.request(method, path, body=body_bytes, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        merged = {k.lower(): v for k, v in resp.getheaders()}
        return HttpResponse(status=resp.status, body=data, headers=merged)
    finally:
        conn.close()


def multipart_body(
    fields: Optional[Dict[str, str]] = None,
    files: Optional[Dict[str, tuple]] = None,
    boundary: str = "----AOASV4TESTBOUNDARY",
):
    """构造 multipart/form-data 请求体与 Content-Type（供后续上传测试使用）。

    files: {field: (filename, bytes, content_type)}。
    """
    chunks = []
    for name, value in (fields or {}).items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )
    for name, spec in (files or {}).items():
        if len(spec) == 2:
            filename, data = spec
            content_type = "application/octet-stream"
        else:
            filename, data, content_type = spec
        header = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        chunks.append(header + data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


class RunningServer:
    """测试用运行中的本地 HTTP 服务（线程方式）。"""

    def __init__(self, app, server, thread: threading.Thread) -> None:
        self.app = app
        self.server = server
        self.thread = thread

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def token(self) -> str:
        return self.app.token

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def wait_stopped(self, timeout: float = 5.0) -> bool:
        self.thread.join(timeout)
        return not self.thread.is_alive()

    def stop(self) -> None:
        try:
            self.app.request_shutdown()
        except Exception:  # noqa: BLE001
            pass
        self.wait_stopped(5.0)
        try:
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.app.close()
        except Exception:  # noqa: BLE001
            pass


def start_server(app) -> RunningServer:
    """启动 LocalApplication 对应 HTTP 服务并等待健康检查通过。"""
    from aoas_ads.api.app import create_http_server

    server = create_http_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, name="aoas-test-server", daemon=True
    )
    thread.start()
    port = int(server.server_address[1])
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if instance_healthy({"port": port}, timeout=0.5):
            break
        if not thread.is_alive():
            break
        time.sleep(0.05)
    else:
        server.shutdown()
        server.server_close()
        raise RuntimeError("测试服务未能在 10 秒内通过健康检查")
    return RunningServer(app, server, thread)


def port_is_closed(port: int) -> bool:
    """尝试连接端口，连接失败视为已释放。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", int(port))) != 0


# ---- pytest 可选支持（未安装 pytest 时不影响 unittest）----
try:  # pragma: no cover - 当前环境未安装 pytest
    import pytest
except ImportError:  # pragma: no cover
    pytest = None

if pytest is not None:  # pragma: no cover

    @pytest.fixture
    def aoas_data_dir(tmp_path, monkeypatch):
        data_dir = tmp_path / "aoas-data"
        data_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(ISOLATION_ENV, str(data_dir))
        monkeypatch.setenv(MODE_ENV, "test")
        return data_dir

    @pytest.fixture
    def aoas_config(aoas_data_dir):
        config = AppConfig.from_env()
        config.ensure_dirs()
        return config


__all__ = [
    "REPO_ROOT",
    "ISOLATION_ENV",
    "MODE_ENV",
    "FIXED_NOW",
    "FixedClock",
    "isolated_env",
    "IsolatedAppTestCase",
    "HttpResponse",
    "http_request",
    "multipart_body",
    "RunningServer",
    "start_server",
    "port_is_closed",
]
