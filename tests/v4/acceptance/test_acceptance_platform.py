# -*- coding: utf-8 -*-
"""T5 独立验收：底座/平台（启动退出/单实例/双击入口/备份/安全/离线/仓库卫生/隔离）。

- 进程级启动测试使用独立临时数据目录，不触碰仓库数据目录与旧 V3.3 库；
- 备份测试独立解压 zip 校验清单/摘要/DB 副本/时点一致性；
- 仓库卫生检查只读检查 git 与工作树（不修改旧版文件、不提交）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from conftest import IsolatedAppTestCase, http_request, port_is_closed  # noqa: E402

from base import AcceptanceServerCase, S, F, B, xlsx_bytes  # noqa: E402

LEGACY_PROTECTED = [
    "广告复盘标记工具.py",
    "dashboard_gen.py",
    "chartjs.py",
    "tests/test_v3.py",
    "tests/test_dashboard.py",
    "tests/verify_dashboard_render.js",
    "tests/_make_chartjs_module.py",
    "启动工具.bat",
    "安装依赖.bat",
    "requirements.txt",
    "README.md",
    "使用说明.md",
    "技术交接文档.md",
    "广告复盘标记工具.spec",
    "dashboard_assets/chart.umd.min.js",
]


def clean_child_env() -> dict:
    env = os.environ.copy()
    env.pop("AOAS_DATA_DIR", None)
    env["AOAS_MODE"] = "test"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def wait_instance(data_dir: Path, proc: subprocess.Popen, timeout: float = 25.0) -> dict:
    inst_file = data_dir / "tmp" / "instance.json"
    deadline = time.monotonic() + timeout
    out = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise AssertionError(f"子进程提前退出 code={proc.returncode}: {out[:800]}")
        if inst_file.is_file():
            try:
                info = json.loads(inst_file.read_text(encoding="utf-8"))
            except Exception:
                info = None
            if info and info.get("state") == "ready" and info.get("port"):
                resp = http_request(int(info["port"]), "GET", "/api/v1/health")
                if resp.status == 200:
                    return info
        time.sleep(0.08)
    raise AssertionError("等待本地服务实例就绪超时")


class TestBackupAndSecurity(AcceptanceServerCase):
    def test_manual_backup_zip_contents_and_point_in_time(self):
        scope_id = self.seed_full()
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="demo term",
                      label="demo term", note="备份前重点词")
        # 当前正式库计数
        self.assertEqual(self.db_count("scope"), 1)
        self.assertEqual(self.db_count("batch"), 2)
        self.assertEqual(self.db_count("ad_row"), 10)
        self.assertEqual(self.db_count("rank_day"), 24)
        self.assertEqual(self.db_count("tracked"), 1)
        self.assertEqual(self.db_count("snapshot"), 7)  # 1 个单日广告 + 6 个 SIF 日
        self.assertEqual(self.db_count("snapshot", "active=1"), 7)

        resp = self.api("POST", "/api/v1/backups", body={"note": "T5 独立验收备份"})
        self.assertEqual(resp.status, 201, resp.text)
        payload = resp.json()
        for field in ("backup_id", "created_at", "size_bytes", "includes", "note", "path", "file_name",
                      "sha256", "schema_version", "app_version", "sources_included", "source_count", "warning"):
            self.assertIn(field, payload, field)
        self.assertTrue(payload["backup_id"].startswith("BK-"))
        self.assertEqual(payload["includes"], ["db", "config"])
        self.assertEqual(payload["note"], "T5 独立验收备份")
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["app_version"], "4.0.0")
        self.assertFalse(payload["sources_included"])
        self.assertIn("恢复功能", payload["warning"])
        self.assertNotIn("第三阶段", payload["warning"])
        self.assertEqual(len(payload["sha256"]), 64)
        zip_path = self.config.backups_dir / payload["file_name"]
        self.assertTrue(zip_path.is_file())
        self.assertGreater(payload["size_bytes"], 0)
        self.assertEqual(Path(payload["path"]).resolve(), zip_path.resolve())
        # 备份文件 SHA256 与返回一致
        self.assertEqual(hashlib.sha256(zip_path.read_bytes()).hexdigest(), payload["sha256"])

        # 独立解压校验：仅 db/config/manifest 三件；摘要一致；不含 sources/
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"manifest.json", "config.json", "db.sqlite3"})
            member_bytes = {n: zf.read(n) for n in names}
        manifest = json.loads(member_bytes["manifest.json"].decode("utf-8"))
        self.assertEqual(manifest["backup_id"], payload["backup_id"])
        self.assertEqual(manifest["created_at"], payload["created_at"])
        self.assertEqual(manifest["includes"], ["db", "config"])
        self.assertEqual(manifest["format_version"], 1)
        self.assertFalse(manifest["sources_included"])
        self.assertFalse(manifest["restore_supported"])
        self.assertIn("恢复功能", manifest["warning"])
        self.assertNotIn("第三阶段", manifest["warning"])
        files_by_name = {f["name"]: f for f in manifest["files"]}
        self.assertEqual(set(files_by_name), {"db.sqlite3", "config.json"})
        for name, meta in files_by_name.items():
            self.assertEqual(meta["sha256"], hashlib.sha256(member_bytes[name]).hexdigest(), name)
            self.assertEqual(meta["size_bytes"], len(member_bytes[name]), name)
        # 原件清单摘要：列出 2 个批次、原件在 sources/ 存在、明确未包含
        inv = manifest["sources_inventory"]
        self.assertEqual(len(inv), 2)
        self.assertEqual({x["kind"] for x in inv}, {"ads", "sif"})
        self.assertTrue(all(x["source_present"] is True for x in inv))
        self.assertTrue(all(x["file_hash"] for x in inv))
        self.assertEqual({x["logical_name"] for x in inv}, {"ads_S1.xlsx", "sif_history_7d.xlsx"})
        # config.json：设置/配置导出包含价值分层与产品代码默认
        cfg = json.loads(member_bytes["config.json"].decode("utf-8"))
        self.assertEqual(cfg["app_version"], "4.0.0")
        self.assertEqual(cfg["schema_version"], 1)
        self.assertIn("settings", cfg)
        st = cfg["settings"]
        self.assertEqual(st["product_code.separator"], "-")
        self.assertEqual(st["product_code.segment_index"], 4)
        self.assertEqual(st["value_tier.rank_bands"][0], {"max_position": 5, "coef": 4})
        self.assertEqual(st["value_tier.aba_main_max"], 1_000_000)
        self.assertEqual(st["value_tier.total_bands"][0], {"min": 5, "max": None, "label": "高"})
        self.assertFalse(st["rules.enabled"])
        # DB 副本：独立完整性检查 + 业务计数与备份时点一致
        tmp_db = self.base_dir / "backup-copy-check.sqlite3"
        tmp_db.write_bytes(member_bytes["db.sqlite3"])
        conn = sqlite3.connect(str(tmp_db))
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("scope", "batch", "snapshot", "ad_row", "rank_day", "tracked")}
            self.assertEqual(counts, {"scope": 1, "batch": 2, "snapshot": 7, "ad_row": 10, "rank_day": 24, "tracked": 1})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM snapshot WHERE active=1").fetchone()[0], 7)
            self.assertEqual(conn.execute("SELECT term FROM tracked").fetchone()[0], "demo term")
        finally:
            conn.close()

        # 时点一致性：备份后改动正式库，不影响备份副本
        S.put_tracked(self.server.port, self.server.token, scope_id=scope_id, term="later term", note="备份后新增")
        self.assertEqual(self.db_count("tracked"), 2)
        conn2 = sqlite3.connect(str(tmp_db))
        try:
            self.assertEqual(conn2.execute("SELECT COUNT(*) FROM tracked").fetchone()[0], 1)
        finally:
            conn2.close()
        # 列表接口返回有效备份
        listing = self.get_json("/api/v1/backups")
        self.assertEqual(listing["total"], 1)
        item = listing["items"][0]
        self.assertEqual(item["backup_id"], payload["backup_id"])
        self.assertTrue(item["valid"])
        self.assertFalse(item["sources_included"])

    def test_security_errors_static_offline_and_token(self):
        token = self.server.token
        port = self.server.port
        # 健康检查免 token；其余需要会话 token
        h = http_request(port, "GET", "/api/v1/health")
        self.assertEqual(h.status, 200)
        self.assertNotIn("access-control-allow-origin", h.headers)
        hj = h.json()
        self.assertEqual(hj["status"], "ok")
        self.assertEqual(hj["mode"], "test")
        self.assertTrue(hj["db_initialized"])
        self.assertEqual(hj["schema_version"], 1)
        self.assertEqual(hj["app_version"], "4.0.0")
        no_tok = http_request(port, "GET", "/api/v1/scopes")
        self.assertEqual(no_tok.status, 401)
        self.assertTrue(no_tok.json()["error"].get("message"))
        bad_tok = http_request(port, "GET", "/api/v1/scopes", token="wrong")
        self.assertEqual(bad_tok.status, 401)
        # Host / Origin 校验：坏 Host、坏 Origin 拒绝；同源允许；localhost Host 允许
        bad_host = http_request(port, "GET", "/api/v1/scopes", token=token, host="evil.example:80")
        self.assertEqual(bad_host.status, 403)
        bad_origin = http_request(port, "GET", "/api/v1/scopes", token=token, origin="http://evil.example")
        self.assertEqual(bad_origin.status, 403)
        good_origin = http_request(port, "GET", "/api/v1/scopes", token=token, origin=f"http://127.0.0.1:{port}")
        self.assertEqual(good_origin.status, 200)
        localhost_host = http_request(port, "GET", "/api/v1/scopes", token=token, host=f"localhost:{port}")
        self.assertEqual(localhost_host.status, 200)
        self.assertNotIn("access-control-allow-origin", good_origin.headers)
        # 未知接口 / 方法不允许：JSON 中文错误 + 错误码
        unknown = self.api("GET", "/api/v1/definitely-not-exists")
        self.assertEqual(unknown.status, 404)
        err = unknown.json()["error"]
        self.assertTrue(err["message"])
        self.assertTrue(err["hint"])
        self.assertTrue(err["code"])
        self.assertTrue(err.get("trace_id"))
        self.assertIn("content-type", ") ".join(unknown.headers.keys()))
        wrong_method = self.api("DELETE", "/api/v1/scopes")
        self.assertEqual(wrong_method.status, 405)
        self.assertTrue(wrong_method.json()["error"]["message"])
        # 非 API 路径返回中文 HTML 错误页
        page404 = http_request(port, "GET", "/not-a-page")
        self.assertEqual(page404.status, 404)
        self.assertIn("text/html", page404.headers["content-type"])
        self.assertIn("html", page404.text.lower())
        self.assertIn("AOAS", page404.text)
        self.assertNotIn("Traceback", page404.text)
        # 首页：本地静态资源、会话 token 注入一致、无外链
        home = http_request(port, "GET", "/")
        self.assertEqual(home.status, 200)
        self.assertIn("text/html", home.headers["content-type"])
        html = home.text
        self.assertIn('name="aoas-session-token"', html)
        m = re.search(r'name="aoas-session-token" content="([^"]+)"', html)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), token)
        self.assertIn("window.AOAS_SESSION_TOKEN", html)
        self.assertIn("/static/styles.css", html)
        self.assertIn("/static/chart.umd.min.js", html)
        self.assertIn("/static/app.js", html)
        self.assertNotRegex(html, r'(?i)(src|href)\s*=\s*["\']https?://')
        self.assertNotIn("//cdn", html.lower())
        # 静态资源可读且本地；路径穿越被拒
        for path in ("/static/styles.css", "/static/app.js", "/static/chart.umd.min.js"):
            r = http_request(port, "GET", path)
            self.assertEqual(r.status, 200, path)
            self.assertGreater(len(r.body), 1000, path)
        for bad in ("/static/%2e%2e/config.py", "/static/..%2fconfig.py", "/static/../config.py"):
            r = http_request(port, "GET", bad)
            self.assertEqual(r.status, 404, bad)
            self.assertNotIn("AppConfig", r.text)
        # 静态源码离线检查（index/app/css 不含外链/CDN；JS 语法检查通过）
        static_dir = REPO_ROOT / "aoas_ads" / "static"
        for name in ("index.html", "app.js", "styles.css"):
            text = (static_dir / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"https?://[A-Za-z0-9.-]+", name)
            self.assertNotIn("//cdn", text.lower(), name)
            self.assertNotIn("@import url(", text, name)
        self.assertNotRegex((static_dir / "index.html").read_text(encoding="utf-8"),
                            r"(?i)<link[^>]+href=[\"']https?", "index.html 外部样式")
        self.assertNotRegex((static_dir / "index.html").read_text(encoding="utf-8"),
                            r"(?i)<script[^>]+src=[\"']https?", "index.html 外部脚本")
        node = shutil.which("node")
        if node:
            for js in ("app.js", "chart.umd.min.js"):
                proc = subprocess.run([node, "--check", str(static_dir / js)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"{js} JS 语法错误: {proc.stderr[:400]}")

    def test_settings_defaults_and_data_isolation(self):
        # 空库设置默认值（契约 06 / config.py）
        rows = {r["key"]: json.loads(r["value_json"]) for r in self.db_rows("SELECT key, value_json FROM settings")}
        self.assertEqual(rows["product_code.separator"], "-")
        self.assertEqual(rows["product_code.segment_index"], 4)
        self.assertEqual(rows["product_code.sku_fallback"], True)
        self.assertEqual(rows["value_tier.rank_bands"], [
            {"max_position": 5, "coef": 4}, {"max_position": 15, "coef": 3},
            {"max_position": 48, "coef": 2}, {"max_position": None, "coef": 1},
        ])
        self.assertEqual(rows["value_tier.aba_bands"], [
            {"max_rank": 10000, "coef": 4}, {"max_rank": 200000, "coef": 3},
            {"max_rank": 500000, "coef": 2}, {"max_rank": None, "coef": 1},
        ])
        self.assertEqual(rows["value_tier.total_bands"], [
            {"min": 5, "max": None, "label": "高"}, {"min": 3, "max": 4, "label": "中"},
            {"min": 0, "max": 2, "label": "低"},
        ])
        self.assertEqual(rows["value_tier.aba_main_max"], 1_000_000)
        self.assertEqual(rows["window.default_days"], 1)
        self.assertEqual(rows["rules.enabled"], False)
        # 数据目录隔离：配置目录在临时目录，未落在仓库
        self.assertTrue(str(self.config.data_dir).startswith(str(self.base_dir)), self.config.data_dir)
        try:
            self.config.data_dir.resolve().relative_to(REPO_ROOT.resolve())
            self.fail("测试数据目录不应位于仓库内")
        except ValueError:
            pass
        # 实际导入后仓库仍无 data/input/output/config.xlsx/旧库
        self.seed_s1()
        for rel in ("data", "input", "output", "backfill", "archive", "config.xlsx", "data/keyword_ledger.db"):
            self.assertFalse((REPO_ROOT / rel).exists(), f"仓库不应出现 {rel}")
        # 测试临时目录之外没有写入：来源原件在隔离数据目录 sources/
        batches = self.list_batches()["items"]
        self.assertEqual(len(batches), 1)
        blob = self.config.sources_dir / batches[0]["blob_key"]
        self.assertTrue(blob.is_file())
        self.assertTrue(str(blob.resolve()).startswith(str(self.base_dir)))

    def test_repo_hygiene_no_real_data_secrets_or_legacy_changes(self):
        # 1) 旧 V3.3 受保护文件相对 HEAD 无改动（git diff 空）
        diff = subprocess.run(
            ["git", "diff", "--name-only", "HEAD", "--"] + LEGACY_PROTECTED,
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(diff.returncode, 0, diff.stderr)
        self.assertEqual(diff.stdout.strip(), "", f"旧版文件被修改: {diff.stdout}")
        status = subprocess.run(
            ["git", "status", "--porcelain", "--"] + LEGACY_PROTECTED,
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(status.stdout.strip(), "", f"旧版文件工作树有变更: {status.stdout}")
        # 2) 已跟踪文件不含真实数据文件/旧库/配置
        tracked = subprocess.run(["git", "ls-files"], cwd=str(REPO_ROOT), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace").stdout.splitlines()
        bad_tracked = [p for p in tracked if re.search(r"(?i)\.(xlsx|xls|csv|db|sqlite3?|zip|log)$", p)]
        self.assertEqual(bad_tracked, [], f"已跟踪文件含数据/运行产物: {bad_tracked}")
        self.assertNotIn("config.xlsx", tracked)
        self.assertNotIn("data/keyword_ledger.db", tracked)
        # 3) 工作树（排除 .git 与本机 .aoas-dev/ 内部目录）无真实数据/运行输出
        bad_files = []
        for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
            rel = Path(dirpath).relative_to(REPO_ROOT)
            parts = rel.parts
            if parts and parts[0] in (".git", ".aoas-dev", "__pycache__"):
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git")]
            for fn in filenames:
                if re.search(r"(?i)\.(xlsx|xls|csv|db|sqlite3?|zip|log)$", fn) or fn in ("config.xlsx", "instance.json"):
                    bad_files.append(str(rel / fn))
        self.assertEqual(bad_files, [], f"工作树发现数据/运行文件: {bad_files}")
        # 4) .gitignore 与 .git/info/exclude 保护
        ignore = subprocess.run(["git", "check-ignore", "-q", ".aoas-dev/PROGRESS.md"], cwd=str(REPO_ROOT))
        self.assertEqual(ignore.returncode, 0)
        ignore2 = subprocess.run(["git", "check-ignore", "-q", "data/keyword_ledger.db"], cwd=str(REPO_ROOT))
        self.assertEqual(ignore2.returncode, 0)
        # 5) 业务代码/静态资源/验收测试不引用真实业务目录或绝对路径
        scan_files = []
        for root in (REPO_ROOT / "aoas_ads", REPO_ROOT / "tests" / "v4"):
            for p in root.rglob("*"):
                if p.is_file() and p.suffix in (".py", ".js", ".html", ".css", ".sql") and "__pycache__" not in p.parts:
                    scan_files.append(p)
        for extra in ("启动AOAS工作台.bat", "requirements-v4-run.txt", "requirements-v4-dev.txt"):
            scan_files.append(REPO_ROOT / extra)
        for p in scan_files:
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = p.read_bytes().decode("gbk", errors="replace")
            # 构造标记避免测试文件自身包含字面量
            real_dir_marker = "98" + "20"
            self.assertNotIn(real_dir_marker, text, f"{p} 引用了真实业务目录路径片段")
            self.assertNotRegex(text, r"[A-Za-z]:[\\/]产品", f"{p} 含绝对业务路径")
        # 6) 无明显密钥/凭据：扫描常见密钥特征
        secret_patterns = [
            re.compile(r"AKIA[0-9A-Z]{16}"),
            re.compile(r"-----BEGIN (?:RSA |EC |)PRIVATE KEY-----"),
            re.compile(r"(?i)(?:password|passwd|secret|api[_-]?key)\s*[:=]\s*['\"][A-Za-z0-9_\-]{12,}['\"]"),
        ]
        hits = []
        for p in scan_files:
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = p.read_bytes().decode("gbk", errors="replace")
            for pat in secret_patterns:
                for m in pat.finditer(text):
                    hits.append(f"{p}: {m.group(0)[:60]}")
        self.assertEqual(hits, [], f"疑似硬编码凭据: {hits}")


class TestProcessStartup(IsolatedAppTestCase):
    def test_source_startup_single_instance_shutdown_restart_and_localhost_only(self):
        tmp = Path(tempfile.mkdtemp(prefix="aoas-t5-proc-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        data_dir = tmp / "aoas-data"
        env = clean_child_env()
        proc = subprocess.Popen(
            [sys.executable, "-m", "aoas_ads", "--no-browser", "--data-dir", str(data_dir)],
            cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        )
        self.addCleanup(self._terminate, proc)
        info = wait_instance(data_dir, proc)
        port, token = int(info["port"]), info["token"]
        self.assertTrue(info["url"].startswith("http://127.0.0.1:"), info["url"])
        self.assertEqual(port > 0, True)
        # 仅监听本机回环：netstat 中端口应绑定 127.0.0.1，不得是 0.0.0.0/[::]
        net = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace", timeout=30)
        lines = [l.strip() for l in net.stdout.splitlines() if f":{port}" in l and "LISTEN" in l.upper()]
        self.assertTrue(any(f"127.0.0.1:{port}" in l for l in lines), lines)
        self.assertFalse(any(f"0.0.0.0:{port}" in l or f"[::]:{port}" in l for l in lines), lines)
        # 健康检查 + 通过真实导入链路写入合成数据
        health = http_request(port, "GET", "/api/v1/health").json()
        self.assertEqual(health["status"], "ok")
        res = S.import_file(port, token, "ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="proc-ads")
        self.assertTrue(res["batch_id"])
        scope_id = S.list_scopes(port, token)["scopes"][0]["scope_id"]
        S.put_tracked(port, token, scope_id=scope_id, term="demo term", note="进程重启持久化")
        self.assertEqual(S.get_json(port, token, f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)

        # 二次启动：不产生第二个写库进程，聚焦已有 URL 后退出 0
        second = subprocess.run(
            [sys.executable, "-m", "aoas_ads", "--no-browser", "--data-dir", str(data_dir)],
            cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("已在运行", second.stdout)
        self.assertIn("不会启动第二个写库进程", second.stdout)
        info_after = json.loads((data_dir / "tmp" / "instance.json").read_text(encoding="utf-8"))
        self.assertEqual((info_after["pid"], info_after["port"]), (info["pid"], port))
        self.assertEqual(http_request(port, "GET", "/api/v1/health").status, 200)
        self.assertEqual(S.list_batches(port, token)["total"], 1)

        # 退出工作台：202 → 优雅退出、实例文件删除、端口释放
        shut = S.api(port, token, "POST", "/api/v1/shutdown", body={})
        self.assertEqual(shut.status, 202)
        self.assertEqual(shut.json(), {"ok": True})
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertFalse((data_dir / "tmp" / "instance.json").exists())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not port_is_closed(port):
            time.sleep(0.1)
        self.assertTrue(port_is_closed(port), f"退出后端口 {port} 未释放")

        # 重启同一数据目录：数据仍在（范围/批次/总览/重点词）
        proc2 = subprocess.Popen(
            [sys.executable, "-m", "aoas_ads", "--no-browser", "--data-dir", str(data_dir)],
            cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        )
        self.addCleanup(self._terminate, proc2)
        info2 = wait_instance(data_dir, proc2)
        port2, token2 = int(info2["port"]), info2["token"]
        scopes2 = S.list_scopes(port2, token2)["scopes"]
        self.assertEqual(len(scopes2), 1)
        self.assertEqual((scopes2[0]["product"], scopes2[0]["latest_ad_day"]), ("DEMO01", "2027-01-03"))
        self.assertEqual(S.list_batches(port2, token2)["total"], 1)
        ov2 = S.get_json(port2, token2, f"/api/v1/overview?scope_id={scopes2[0]['scope_id']}")
        self.assertEqual(ov2["totals"]["spend_u"]["value"], 18_000_000)
        tr = S.get_json(port2, token2, f"/api/v1/tracked?scope_id={scopes2[0]['scope_id']}")
        self.assertEqual([x["term"] for x in tr["items"]], ["demo term"])
        self.assertEqual(S.api(port2, token2, "POST", "/api/v1/shutdown", body={}).status, 202)
        self.assertEqual(proc2.wait(timeout=15), 0)

    def _terminate(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_double_click_bat_entry_version_and_launch(self):
        # 双击入口 .bat：--version 可执行
        ver = subprocess.run(["cmd", "/c", "启动AOAS工作台.bat", "--version"], cwd=str(REPO_ROOT),
                             capture_output=True, timeout=40)
        self.assertEqual(ver.returncode, 0, ver.stderr[:400])
        self.assertIn(b"AOAS Ads 4.0.0", ver.stdout)
        # 通过 .bat 启动服务（--no-browser --data-dir 隔离目录），健康检查可用后明确退出
        tmp = Path(tempfile.mkdtemp(prefix="aoas-t5-bat-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        data_dir = tmp / "aoas-data"
        proc = subprocess.Popen(
            ["cmd", "/c", "启动AOAS工作台.bat", "--no-browser", "--data-dir", str(data_dir)],
            cwd=str(REPO_ROOT), env=clean_child_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        self.addCleanup(self._terminate, proc)
        info = wait_instance(data_dir, proc)
        port, token = int(info["port"]), info["token"]
        self.assertEqual(http_request(port, "GET", "/api/v1/health").status, 200)
        self.assertEqual(S.api(port, token, "POST", "/api/v1/shutdown", body={}).status, 202)
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertTrue(port_is_closed(port))


class TestLauncherAutoOpen(IsolatedAppTestCase):
    def test_launcher_opens_browser_and_single_instance_inprocess(self):
        import aoas_ads.launcher.launcher as launcher_mod

        tmp = Path(tempfile.mkdtemp(prefix="aoas-t5-launch-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        data_dir = tmp / "aoas-data"
        result = {}

        with mock.patch.object(launcher_mod.webbrowser, "open", return_value=True) as open_mock:
            thread = threading.Thread(
                target=lambda: result.setdefault("rc", launcher_mod.run(data_dir=data_dir, no_browser=False)),
                daemon=True,
            )
            thread.start()
            inst_file = data_dir / "tmp" / "instance.json"
            deadline = time.monotonic() + 20
            info = None
            while time.monotonic() < deadline:
                self.assertFalse(result.get("rc") is not None and not thread.is_alive() and result.get("rc") != 0,
                                 f"启动线程提前结束 rc={result.get('rc')}")
                if inst_file.is_file():
                    try:
                        candidate = json.loads(inst_file.read_text(encoding="utf-8"))
                        if candidate.get("state") == "ready" and candidate.get("port"):
                            if http_request(int(candidate["port"]), "GET", "/api/v1/health").status == 200:
                                info = candidate
                                break
                    except Exception:
                        pass
                time.sleep(0.08)
            self.assertIsNotNone(info, "启动器未在 20 秒内就绪")
            port, token = int(info["port"]), info["token"]
            self.assertTrue(info["url"].startswith("http://127.0.0.1:"))
            # 自动打开浏览器：调用 webbrowser.open(本地 URL, new=2)
            self.assertTrue(open_mock.called, "未调用浏览器打开")
            self.assertEqual(open_mock.call_args[0][0], info["url"])
            self.assertEqual(open_mock.call_args[1].get("new"), 2)
            # 单实例：再次启动不产生第二个服务，直接返回 0 且不重复开新服务
            calls_before = open_mock.call_count
            rc_second = launcher_mod.run(data_dir=data_dir, no_browser=True)
            self.assertEqual(rc_second, 0)
            self.assertEqual(open_mock.call_count, calls_before)  # --no-browser 不再唤起浏览器
            info_now = json.loads(inst_file.read_text(encoding="utf-8"))
            self.assertEqual((info_now["pid"], info_now["port"]), (info["pid"], port))
            self.assertEqual(http_request(port, "GET", "/api/v1/health").status, 200)
            # 通过退出接口优雅停止
            self.assertEqual(S.api(port, token, "POST", "/api/v1/shutdown", body={}).status, 202)
            thread.join(10)
            self.assertFalse(thread.is_alive(), "启动器线程未退出")
            self.assertEqual(result.get("rc"), 0)
            self.assertFalse(inst_file.exists())
            self.assertTrue(port_is_closed(port))


if __name__ == "__main__":
    unittest.main(verbosity=2)
