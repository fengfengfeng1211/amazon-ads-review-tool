# -*- coding: utf-8 -*-
"""单实例锁与实例健康探测。

实例文件位于 ``<AOAS_DATA_DIR>/tmp/instance.json``，包含 pid/port/url/token 等。
- 首次启动通过 O_CREAT|O_EXCL 原子创建占位锁，再初始化数据库/服务，避免两个进程同时迁移。
- 第二次启动读取实例文件并健康检查：健康则打开已有页面后退出；失效锁（进程已不在且不健康）可清理。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.request import ProxyHandler, Request as UrlRequest, build_opener

from ..config import AppConfig, now_iso

OPENER = build_opener(ProxyHandler({}))  # 本机探测不走系统代理


def pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_instance(config: AppConfig) -> Optional[Dict[str, Any]]:
    path = config.instance_file
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def write_instance(config: AppConfig, info: Dict[str, Any]) -> Path:
    path = config.instance_file
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"instance.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def create_instance_lock(config: AppConfig, info: Dict[str, Any]) -> bool:
    """原子独占创建实例文件；已存在返回 False。"""
    path = config.instance_file
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    except PermissionError:
        return False
    try:
        os.write(fd, json.dumps(info, ensure_ascii=False).encode("utf-8"))
    finally:
        os.close(fd)
    return True


def remove_instance(config: AppConfig, pid: Optional[int] = None) -> None:
    path = config.instance_file
    info = read_instance(config)
    if pid is not None and info is not None and int(info.get("pid") or 0) != int(pid):
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def instance_healthy(info: Optional[Dict[str, Any]], timeout: float = 1.0) -> bool:
    if not info:
        return False
    port = info.get("port")
    if not port:
        return False
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        return False
    url = f"http://127.0.0.1:{port_int}/api/v1/health"
    request = UrlRequest(url, headers={"Host": f"127.0.0.1:{port_int}"}, method="GET")
    try:
        with OPENER.open(request, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            payload = json.loads(resp.read().decode("utf-8"))
        return bool(payload.get("status") == "ok" and payload.get("db_initialized"))
    except Exception:  # noqa: BLE001
        return False


def wait_health(port: int, timeout: float = 10.0, interval: float = 0.1) -> bool:
    """轮询等待指定端口健康检查通过。"""
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if instance_healthy({"port": port}, timeout=min(0.5, max(0.1, timeout))):
            return True
        time.sleep(interval)
    return False


def placeholder_info(state: str = "starting") -> Dict[str, Any]:
    return {"pid": os.getpid(), "state": state, "started_at": now_iso()}


__all__ = [
    "pid_alive",
    "read_instance",
    "write_instance",
    "create_instance_lock",
    "remove_instance",
    "instance_healthy",
    "wait_health",
    "placeholder_info",
]
