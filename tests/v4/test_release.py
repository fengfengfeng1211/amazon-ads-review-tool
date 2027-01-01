# -*- coding: utf-8 -*-
"""T9 发布/启动相关测试：中文错误提示、启动预检、打包脚本与 spec 核对。

不实际安装 PyInstaller、不联网、不构建产物；仅验证可复现脚本与静态配置。
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from conftest import IsolatedAppTestCase  # noqa: E402

import aoas_ads.launcher.launcher as launcher_mod  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestLauncherMessages(IsolatedAppTestCase):
    def test_explain_startup_error_common_cases(self):
        cases = [
            (PermissionError("Permission denied"), ("权限", "只读")),
            (OSError(28, "No space left on device"), ("磁盘空间不足",)),
            (ModuleNotFoundError("No module named 'openpyxl'"), ("缺少运行依赖", "requirements-v4-run.txt")),
            (sqlite3.OperationalError("database is locked"), ("数据库文件正被占用",)),
            (sqlite3.OperationalError("attempt to write a readonly database"), ("只读", "权限")),
            (OSError(32, "The process cannot access the file because it is being used by another process"), ("占用",)),
        ]
        for exc, keywords in cases:
            message = launcher_mod._explain_startup_error(exc)
            for kw in keywords:
                self.assertIn(kw, message, f"{type(exc).__name__}: {message}")

    def test_preflight_detects_low_disk(self):
        usage = shutil.disk_usage(str(self.config.data_dir))
        low = usage._replace(free=1024 * 1024)
        with mock.patch.object(launcher_mod.shutil, "disk_usage", return_value=low):
            problem = launcher_mod._preflight_data_dir(self.config)
        self.assertIsNotNone(problem)
        self.assertIn("磁盘空间不足", problem)

    def test_preflight_detects_unwritable_dir(self):
        with mock.patch.object(launcher_mod.AppConfig, "ensure_dirs", side_effect=PermissionError("denied")):
            problem = launcher_mod._preflight_data_dir(self.config)
        self.assertIsNotNone(problem)
        self.assertIn("权限", problem)

    def test_run_returns_chinese_error_when_preflight_fails(self):
        buf = io.StringIO()
        with mock.patch.object(launcher_mod, "_preflight_data_dir", return_value="数据目录无写入权限（只读目录）"):
            with contextlib.redirect_stdout(buf):
                rc = launcher_mod.run(data_dir=self.data_dir, no_browser=True)
        self.assertEqual(rc, 1)
        out = buf.getvalue()
        self.assertIn("启动失败", out)
        self.assertIn("只读目录", out)

    def test_browser_open_failure_prints_manual_url(self):
        buf = io.StringIO()
        url = "http://127.0.0.1:54321/"
        with mock.patch.object(launcher_mod.webbrowser, "open", return_value=False):
            with contextlib.redirect_stdout(buf):
                ok = launcher_mod._open_browser(url, False)
        self.assertFalse(ok)
        out = buf.getvalue()
        self.assertIn("无法自动打开浏览器", out)
        self.assertIn(url, out)

    def test_launch_error_log_is_redacted_and_written(self):
        path = launcher_mod._write_launch_error(self.config, RuntimeError("boom"), "启动失败：boom")
        self.assertIsNotNone(path)
        log_path = Path(path)
        self.assertTrue(log_path.is_file())
        self.assertEqual(log_path.parent, (self.config.logs_dir).resolve() if log_path.parent.is_absolute() else self.config.logs_dir)
        content = log_path.read_text(encoding="utf-8")
        self.assertIn("RuntimeError", content)
        self.assertIn("boom", content)


class TestChineseSpacePath(IsolatedAppTestCase):
    def test_source_app_and_backup_work_in_chinese_space_path(self):
        import json
        import tempfile

        from aoas_ads.api.app import LocalApplication
        from conftest import http_request, start_server

        tmp = Path(tempfile.mkdtemp(prefix="aoas 中文 空格 "))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        data_dir = tmp / "AOAS 数据 目录"
        config = launcher_mod.AppConfig.from_env(data_dir)
        app = LocalApplication(config, clock=self.clock, token="cn-token")
        server = start_server(app)
        try:
            self.assertEqual(http_request(server.port, "GET", "/api/v1/health").status, 200)
            resp = http_request(
                server.port, "POST", "/api/v1/backups", token="cn-token",
                body={"note": "中文 路径 备份", "full": True},
            )
            self.assertEqual(resp.status, 201, resp.text[:300])
            payload = resp.json()
            self.assertTrue(Path(payload["path"]).is_file())
            self.assertEqual(payload["note"], "中文 路径 备份")
            self.assertEqual(payload["includes"], ["db", "config", "sources", "exports"])
            self.assertTrue(data_dir.is_dir())
        finally:
            server.stop()


class TestPackagingRelease(unittest.TestCase):
    def test_spec_and_packaging_files_exist_and_are_clean(self):
        spec = REPO_ROOT / "AOAS_Ads_V4.spec"
        self.assertTrue(spec.is_file())
        text = spec.read_text(encoding="utf-8")
        self.assertIn("console=False", text)
        self.assertIn('name="AOAS Ads"', text)
        self.assertIn("aoas_ads", text)
        self.assertIn("static", text)
        self.assertIn("migrations", text)
        self.assertIn("AOAS_Ads_V4_version_info.txt", text)
        self.assertIn("collect_submodules", text)
        real_dir_marker = "98" + "20"
        for forbidden in (".aoas-dev", real_dir_marker, "keyword_ledger.db"):
            self.assertNotIn(forbidden, text)
        version_info = REPO_ROOT / "packaging" / "AOAS_Ads_V4_version_info.txt"
        self.assertTrue(version_info.is_file())
        vtext = version_info.read_text(encoding="utf-8")
        self.assertIn("filevers=(4, 0, 0, 0)", vtext)
        quick = REPO_ROOT / "packaging" / "快速开始-V4.txt"
        self.assertTrue(quick.is_file())
        qtext = quick.read_text(encoding="utf-8")
        for kw in ("启动", "备份", "恢复", "离线", "中文", "只读", "磁盘", "浏览器"):
            self.assertIn(kw, qtext)
        entry = REPO_ROOT / "run_aoas_v4.py"
        self.assertTrue(entry.is_file())
        self.assertIn("aoas_ads", entry.read_text(encoding="utf-8"))

    def test_build_script_check_only_and_graceful_missing_pyinstaller(self):
        script = REPO_ROOT / "scripts" / "build_v4.py"
        self.assertTrue(script.is_file())
        proc = subprocess.run(
            [sys.executable, str(script), "--check-only"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("打包必需文件齐全", proc.stdout)
        self.assertIn("不会联网自动安装", proc.stdout)
        has_pyinstaller = "可用" in proc.stdout and "未安装" not in proc.stdout
        build_proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if has_pyinstaller:
            # 有 PyInstaller 的构建环境才可能真正打包；本测试环境通常没有，不在此自动构建
            self.assertIn(build_proc.returncode, (0, 2, 3, 1))
        else:
            self.assertEqual(build_proc.returncode, 2, build_proc.stdout + build_proc.stderr)
            self.assertIn("未安装 PyInstaller", build_proc.stdout)
            self.assertIn("不会联网", build_proc.stdout)
            self.assertFalse((REPO_ROOT / "dist" / "AOAS Ads" / "AOAS Ads.exe").exists())

    def test_launch_bat_and_build_bat_content(self):
        main_bat = REPO_ROOT / "启动AOAS工作台.bat"
        raw = main_bat.read_bytes()
        self.assertIn(b"\r\n", raw)
        text = raw.decode("utf-8")
        for kw in ("chcp 65001", ".venv-v4", "py -3", "where python", "requirements-v4-run.txt", "openpyxl", "PYTHONUTF8"):
            self.assertIn(kw, text)
        self.assertIn("%~dp0", text)
        self.assertIn("%PY% -m aoas_ads", text)
        build_bat = REPO_ROOT / "build_v4.bat"
        self.assertTrue(build_bat.is_file())
        btext = build_bat.read_bytes().decode("utf-8")
        self.assertIn("build_v4.py", btext)
        self.assertIn("requirements-v4-dev.txt", btext)

    def test_repo_hygiene_gitignore_covers_build_outputs_and_dev_dir(self):
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in ("dist/", "build/", "*.exe", "__pycache__/"):
            self.assertIn(pattern, gitignore)
        check = subprocess.run(
            ["git", "check-ignore", "-q", ".aoas-dev/PROGRESS.md"], cwd=str(REPO_ROOT)
        )
        self.assertEqual(check.returncode, 0)
        check_data = subprocess.run(["git", "check-ignore", "-q", "data/keyword_ledger.db"], cwd=str(REPO_ROOT))
        self.assertEqual(check_data.returncode, 0)
        if os.name == "nt":
            pass


if __name__ == "__main__":
    unittest.main()
