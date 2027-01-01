# -*- coding: utf-8 -*-
"""T5 独立验收测试基类：隔离数据目录 + 线程 HTTP 服务 + 直接只读核对 SQLite。"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from conftest import IsolatedAppTestCase, start_server, http_request  # noqa: E402

from fixtures import imports_fixtures as F  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402

import support as S  # noqa: E402
import fixture_builders as B  # noqa: E402


class AcceptanceServerCase(IsolatedAppTestCase):
    def setUp(self) -> None:
        super().setUp()
        from aoas_ads.api.app import LocalApplication

        self.app = LocalApplication(self.config, clock=self.clock, initialize=True)
        self.server = start_server(self.app)
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        try:
            self.server.stop()
        finally:
            time.sleep(0.05)

    # ---- HTTP ----
    def api(self, method: str, path: str, *, body: Any = None, headers: Optional[Dict[str, str]] = None,
            token: bool = True, timeout: float = 20.0):
        return http_request(
            self.server.port,
            method,
            path,
            token=self.server.token if token else None,
            body=body,
            headers=headers,
            timeout=timeout,
        )

    def import_file(self, filename: str, data: bytes, *, kind: Optional[str] = None, fields=None,
                    patch_fn=None, choice: Optional[str] = None, key: Optional[str] = None) -> Dict[str, Any]:
        return S.import_file(self.server.port, self.server.token, filename, data, kind=kind, fields=fields,
                             patch_fn=patch_fn, choice=choice, key=key)

    def preview_ready(self, filename: str, data: bytes, *, kind: Optional[str] = None, fields=None) -> Dict[str, Any]:
        return S.preview_ready(self.server.port, self.server.token, filename, data, kind=kind, fields=fields)

    def confirm(self, preview_id: str, revision: int, *, choice: Optional[str] = None, key: Optional[str] = None,
                expect: int = 202):
        return S.confirm(self.server.port, self.server.token, preview_id, revision, choice=choice, key=key, expect=expect)

    def get_json(self, path: str) -> Dict[str, Any]:
        return S.get_json(self.server.port, self.server.token, path)

    def list_batches(self, query: str = "") -> Dict[str, Any]:
        return S.list_batches(self.server.port, self.server.token, query)

    def list_scopes(self) -> List[Dict[str, Any]]:
        return S.list_scopes(self.server.port, self.server.token)["scopes"]

    def scope(self, product: str = "DEMO01", store: str = "DEMO", market: str = "US") -> Dict[str, Any]:
        for item in self.list_scopes():
            if item["product"] == product and item["store"] == store and item["market"] == market:
                return item
        raise AssertionError(f"未找到范围 {store}/{market}/{product}: {self.list_scopes()}")

    # ---- DB 直接只读核对（独立于业务查询层） ----
    def db_rows(self, sql: str, params=()) -> List[Dict[str, Any]]:
        uri = self.config.db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def db_one(self, sql: str, params=()) -> Optional[Dict[str, Any]]:
        rows = self.db_rows(sql, params)
        return rows[0] if rows else None

    def db_count(self, table: str, where: str = "", params=()) -> int:
        sql = f"SELECT COUNT(*) AS n FROM {table}" + (f" WHERE {where}" if where else "")
        return int(self.db_one(sql, params)["n"])

    # ---- 常用种子 ----
    def seed_s1(self) -> str:
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="seed-ads-s1")
        return self.scope("DEMO01")["scope_id"]

    def seed_sif_history(self) -> str:
        self.import_file("sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), kind="sif", key="seed-sif-hist")
        return self.scope("DEMO01")["scope_id"]

    def seed_full(self) -> str:
        self.seed_s1()
        return self.seed_sif_history()


__all__ = ["AcceptanceServerCase", "S", "F", "B", "xlsx_bytes"]
