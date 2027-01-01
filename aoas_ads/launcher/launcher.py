# -*- coding: utf-8 -*-
"""本地工作台启动器：动态端口 + 单实例 + 健康检查 + 自动打开浏览器 + 优雅退出。"""

from __future__ import annotations

import errno
import os
import shutil
import sqlite3
import sys
import threading
import time
import webbrowser
from typing import Any, Callable, Dict, Optional

from .. import APP_VERSION
from ..api.app import LocalApplication, create_http_server
from ..config import AppConfig
from . import instance as inst

MIN_FREE_BYTES = 20 * 1024 * 1024  # 启动前最低可用磁盘空间提示阈值
MIN_PYTHON = (3, 9)


def _print(message: str) -> None:
    try:
        print(message, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _write_launch_error(config: AppConfig, exc: BaseException, message: str) -> Optional[str]:
    """写入脱敏启动诊断日志（只记时间/异常类型/简短信息，不含业务数据）。"""
    try:
        directory = config.logs_dir
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "launch-errors.log"
        line = (
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {type(exc).__name__} "
            f"{str(exc)[:500]}\n"
        )
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line)
        return str(target)
    except Exception:  # noqa: BLE001
        return None


def _explain_startup_error(exc: BaseException) -> str:
    """把常见启动失败转换为中文原因与可操作建议。"""
    text = str(exc) or type(exc).__name__
    lowered = text.lower()
    if isinstance(exc, PermissionError) or isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        errno.EACCES,
        errno.EPERM,
        errno.EROFS,
    ):
        return (
            "数据目录无写入权限（可能位于只读目录、受控文件夹，或被安全软件限制）。"
            "请把数据目录设置为当前用户可写的位置（例如通过 AOAS_DATA_DIR 或 --data-dir 指定本机用户目录下的新目录）。"
        )
    if isinstance(exc, OSError) and (
        getattr(exc, "errno", None) == errno.ENOSPC
        or getattr(exc, "winerror", None) in (39, 112)  # ERROR_DISK_FULL / 磁盘空间不足
    ):
        return "磁盘空间不足，无法启动或写入数据。请清理磁盘空间后重试。"
    if isinstance(exc, ModuleNotFoundError):
        missing = getattr(exc, "name", "") or str(exc)
        return f"缺少运行依赖：{missing}。请在项目目录执行：pip install -r requirements-v4-run.txt 后重试。"
    if isinstance(exc, ImportError) and ("openpyxl" in lowered or "openpyxl" in text):
        return "缺少运行依赖 openpyxl，无法读取 Excel。请执行：pip install -r requirements-v4-run.txt 后重试。"
    if isinstance(exc, sqlite3.OperationalError) or isinstance(exc, sqlite3.DatabaseError):
        if "locked" in lowered or "busy" in lowered:
            return "数据库文件正被占用（可能另一个 AOAS 进程或 Excel/WPS 正在使用）。请关闭占用该文件的程序后重试。"
        if "readonly" in lowered or "unable to open" in lowered or "permission" in lowered:
            return "数据库文件只读或无法打开（权限不足/文件被占用）。请确认数据目录可写且数据库未被其他程序独占。"
        if "disk" in lowered or "full" in lowered:
            return "磁盘空间不足，数据库无法写入。请清理磁盘空间后重试。"
        return f"数据库不可用：{text}。请检查数据目录是否可写、是否被其他程序占用，或查看 logs/errors.log。"
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (32, 33):  # 文件被占用
        return "文件正被其他程序占用（可能 Excel/WPS 打开了报表或数据库）。请关闭占用程序后重试。"
    if isinstance(exc, OSError):
        return f"文件读写失败或报表被占用：{text}。请检查磁盘、权限与文件占用情况后重试。"
    return f"启动失败：{text}。如仍无法解决，请查看数据目录 logs/ 下的诊断日志。"


def _preflight_data_dir(config: AppConfig) -> Optional[str]:
    """启动前预检：目录创建/写权限/磁盘空间；返回中文错误文本或 None。"""
    try:
        config.ensure_dirs()
    except OSError as exc:
        return _explain_startup_error(exc)
    probe = config.tmp_dir / f".write-probe-{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        try:
            if probe.exists():
                probe.unlink()
        except OSError:
            pass
        return _explain_startup_error(exc if isinstance(exc, PermissionError) else exc)
    try:
        usage = shutil.disk_usage(str(config.data_dir))
        if usage.free < MIN_FREE_BYTES:
            free_mb = usage.free / (1024 * 1024)
            return (
                f"磁盘空间不足：数据目录所在磁盘仅剩 {free_mb:.1f} MB（至少需要 {MIN_FREE_BYTES // (1024 * 1024)} MB）。"
                "请清理磁盘空间后重试。"
            )
    except OSError:
        # 无法读取磁盘信息不阻断启动
        pass
    if sys.version_info < MIN_PYTHON:
        return f"当前 Python 版本过低（{sys.version.split()[0]}），需要 Python 3.9 及以上。"
    return None


def _open_browser(url: str, no_browser: bool) -> bool:
    if no_browser:
        return True
    try:
        opened = webbrowser.open(url, new=2)
    except Exception:  # noqa: BLE001
        opened = False
    if not opened:
        _print("无法自动打开浏览器。请手动在 Edge/Chrome 中打开以下地址：")
        _print(url)
        return False
    return True


def _wait_for_existing(config: AppConfig, existing: Dict[str, Any], timeout: float = 15.0) -> Optional[Dict[str, Any]]:
    """等待已启动实例就绪；进程已消失则返回 None（视为失效锁）。"""
    deadline = time.monotonic() + timeout
    info: Optional[Dict[str, Any]] = existing
    while time.monotonic() < deadline:
        if inst.instance_healthy(info, timeout=0.6):
            return info
        pid = int((info or {}).get("pid") or 0)
        if pid and not inst.pid_alive(pid):
            return None
        time.sleep(0.15)
        info = inst.read_instance(config) or info
    return info  # 仍在启动/超时，交由调用方提示


def _acquire_or_find_existing(config: AppConfig) -> tuple:
    """返回 (action, info)：action ∈ acquired | existing | busy。"""
    for _attempt in range(4):
        info = inst.placeholder_info("starting")
        if inst.create_instance_lock(config, info):
            return "acquired", info
        existing = inst.read_instance(config)
        if existing is None:
            time.sleep(0.1)
            continue
        if inst.instance_healthy(existing, timeout=0.8):
            return "existing", existing
        pid = int(existing.get("pid") or 0)
        if pid and pid != os.getpid() and inst.pid_alive(pid):
            ready = _wait_for_existing(config, existing, timeout=15.0)
            if ready is not None and inst.instance_healthy(ready, timeout=0.8):
                return "existing", ready
            if ready is not None and int(ready.get("pid") or 0) and inst.pid_alive(int(ready.get("pid") or 0)):
                return "busy", ready
            # 等待期间进程退出：按失效锁清理后重试
        try:
            config.instance_file.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            time.sleep(0.1)
            continue
        time.sleep(0.05)
    return "busy", inst.read_instance(config)


def run(
    data_dir: Optional[object] = None,
    *,
    no_browser: bool = False,
    port: int = 0,
    clock: Optional[Callable[[], str]] = None,
) -> int:
    """启动本地工作台。

    返回码：0 正常退出 / 已有实例已打开；1 启动失败或端口/数据库不可用。
    """
    config = AppConfig.from_env(data_dir)
    preflight_problem = _preflight_data_dir(config)
    if preflight_problem:
        _print(f"启动失败：{preflight_problem}")
        _print(f"数据目录：{config.data_dir}")
        return 1

    action, info = _acquire_or_find_existing(config)
    if action == "existing":
        url = (info or {}).get("url") or f"http://127.0.0.1:{(info or {}).get('port')}/"
        _print(f"AOAS Ads 工作台已在运行：{url}")
        _print("已为你重新打开工作台页面（不会启动第二个写库进程）。")
        _open_browser(url, no_browser)
        return 0
    if action == "busy":
        _print("检测到另一个 AOAS Ads 进程正在启动或尚未就绪，请稍候再试。")
        return 1

    app: Optional[LocalApplication] = None
    server = None
    server_thread: Optional[threading.Thread] = None
    try:
        app = LocalApplication(config, clock=clock)
        server = create_http_server(app, host="127.0.0.1", port=port)
        actual_port = server.server_address[1]
        server_thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="aoas-http-server",
            daemon=True,
        )
        server_thread.start()
        if not inst.wait_health(actual_port, timeout=10.0):
            raise RuntimeError("本地服务健康检查超时。")

        url = f"http://127.0.0.1:{actual_port}/"
        ready_info = {
            "pid": os.getpid(),
            "state": "ready",
            "port": actual_port,
            "url": url,
            "token": app.token,
            "app_version": APP_VERSION,
            "started_at": inst.placeholder_info()["started_at"],
        }
        inst.write_instance(config, ready_info)
        _print(f"AOAS Ads 工作台已启动：{url}")
        _print("关闭方式：页面顶栏「退出工作台」，或在本窗口按 Ctrl+C。")
        _open_browser(url, no_browser)

        try:
            while server_thread.is_alive():
                server_thread.join(timeout=0.25)
        except KeyboardInterrupt:
            _print("收到退出信号，正在关闭本地服务…")
            app.request_shutdown()
            server_thread.join(timeout=5.0)
        return 0
    except Exception as exc:  # noqa: BLE001
        message = _explain_startup_error(exc)
        _print(f"启动失败：{message}")
        log_path = _write_launch_error(config, exc, message)
        if log_path:
            _print(f"已记录脱敏启动诊断：{log_path}")
        if isinstance(exc, ModuleNotFoundError) or "openpyxl" in str(exc).lower():
            _print("安装依赖命令：pip install -r requirements-v4-run.txt（离线环境请使用本地安装包）")
        return 1
    finally:
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        if app is not None:
            try:
                app.close()
            except Exception:  # noqa: BLE001
                pass
        inst.remove_instance(config, pid=os.getpid())


__all__ = ["run"]
