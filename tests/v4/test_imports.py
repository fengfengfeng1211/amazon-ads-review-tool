# -*- coding: utf-8 -*-
"""T2 导入全流程测试：广告报表 / SIF 预览、PATCH 修订、确认、重复、取消、失败回滚。

运行（无需 pytest）::

    python tests/v4/test_imports.py
    python -m unittest discover -s tests/v4 -t tests/v4 -p "test_*.py"
"""

from __future__ import annotations

import http.client
import io
import json
import sys
import time
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from conftest import (  # noqa: E402
    FixedClock,
    IsolatedAppTestCase,
    http_request,
    multipart_body,
    start_server,
)

from fixtures import imports_fixtures as F  # noqa: E402
from fixtures.generator import sha256_bytes, xlsx_bytes  # noqa: E402
from aoas_ads.adapters import v33  # noqa: E402
from aoas_ads.api.app import LocalApplication  # noqa: E402
from aoas_ads.db.connection import connect  # noqa: E402
from aoas_ads.imports import ads as ads_mod  # noqa: E402
from aoas_ads.imports import sif as sif_mod  # noqa: E402

DEFAULT_FIELDS = {
    "store": "DEMO",
    "market": "US",
    "currency": "USD",
    "tz": "Asia/Shanghai",
    "attribution": "7d",
}

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ImportApiTestCase(IsolatedAppTestCase):
    """带本地 HTTP 服务的隔离测试基类（每个测试独立数据目录与数据库）。"""

    def setUp(self) -> None:
        super().setUp()
        self.app = LocalApplication(self.config, clock=self.clock, initialize=True)
        self.server = start_server(self.app)
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        try:
            self.server.stop()
        finally:
            time.sleep(0.05)

    # ---- HTTP helpers ----
    def api(self, method: str, path: str, *, body=None, headers=None, token=True, timeout=15.0):
        return http_request(
            self.server.port,
            method,
            path,
            token=self.server.token if token else None,
            body=body,
            headers=headers,
            timeout=timeout,
        )

    def wait_job(self, job_id: str, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            resp = self.api("GET", f"/api/v1/jobs/{job_id}")
            self.assertEqual(resp.status, 200, resp.text)
            last = resp.json()
            if last["state"] in ("ready", "failed", "cancelled"):
                return last
            time.sleep(0.02)
        raise AssertionError(f"任务超时未结束: {last}")

    def upload_raw(self, filename: str, data: bytes, fields=None, kind=None):
        form = dict(DEFAULT_FIELDS)
        if kind is not None:
            form["kind"] = kind
        if kind == "sif":
            form.setdefault("product", "DEMO01")
        if fields:
            for key, value in fields.items():
                if value is None:
                    form.pop(key, None)
                else:
                    form[key] = value
        body, content_type = multipart_body(
            fields={k: str(v) for k, v in form.items()},
            files={"file": (filename, data, XLSX_MIME)},
        )
        return self.api("POST", "/api/v1/imports/preview", body=body, headers={"Content-Type": content_type})

    def start_preview(self, filename: str, data: bytes, fields=None, kind=None):
        resp = self.upload_raw(filename, data, fields=fields, kind=kind)
        self.assertEqual(resp.status, 202, resp.text)
        payload = resp.json()
        job = self.wait_job(payload["job_id"])
        return payload["preview_id"], job, payload

    def preview_ok(self, filename: str, data: bytes, fields=None, kind=None):
        preview_id, job, _payload = self.start_preview(filename, data, fields=fields, kind=kind)
        self.assertEqual(job["state"], "ready", job.get("error"))
        self.assertEqual(job["result_id"], preview_id)
        resp = self.api("GET", f"/api/v1/previews/{preview_id}")
        self.assertEqual(resp.status, 200, resp.text)
        preview = resp.json()
        self.assertEqual(preview["preview_id"], preview_id)
        return preview

    def patch_preview(self, preview_id: str, body):
        return self.api("PATCH", f"/api/v1/previews/{preview_id}", body=body)

    def confirm_raw(self, preview_id: str, body):
        return self.api("POST", f"/api/v1/previews/{preview_id}/confirm", body=body)

    def confirm_ok(self, preview_id: str, revision: int, key: str, choice: str = "skip"):
        resp = self.confirm_raw(
            preview_id,
            {"revision": revision, "idempotency_key": key, "conflict_choice": choice},
        )
        self.assertEqual(resp.status, 202, resp.text)
        job = self.wait_job(resp.json()["job_id"])
        self.assertEqual(job["state"], "ready", job.get("error"))
        return job

    def cancel_preview(self, preview_id: str):
        return self.api("POST", f"/api/v1/previews/{preview_id}/cancel", body={})

    # ---- DB helpers ----
    def db_query(self, sql: str, params=()):
        conn = connect(self.config.db_path)
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def db_one(self, sql: str, params=()):
        rows = self.db_query(sql, params)
        return rows[0] if rows else None

    def import_ads(self, filename: str, data: bytes, key: str, choice: str = "skip", fields=None):
        preview = self.preview_ok(filename, data, fields=fields, kind="ads")
        self.assertTrue(preview["can_confirm"], preview.get("errors"))
        job = self.confirm_ok(preview["preview_id"], preview["revision"], key, choice)
        return job["result_id"], preview

    def import_sif(self, filename: str, data: bytes, key: str, choice: str = "skip", fields=None):
        preview = self.preview_ok(filename, data, fields=fields, kind="sif")
        self.assertTrue(preview["can_confirm"], preview.get("errors"))
        job = self.confirm_ok(preview["preview_id"], preview["revision"], key, choice)
        return job["result_id"], preview


class UnitParsingTests(unittest.TestCase):
    """不依赖 HTTP 的解析口径单测（日期候选/排名状态/关键词归一化/SKU 前缀）。"""

    def test_filename_date_candidates_no_same_year_shortcut(self):
        from datetime import date

        ref = date(2027, 1, 3)
        cross = ads_mod.parse_filename_date_candidates("12.28~1.03广告报表.xlsx", ref)
        self.assertIsNotNone(cross)
        self.assertTrue(cross["needs_confirm"])
        self.assertEqual(
            [(c["start_day"], c["end_day"], c["days"]) for c in cross["candidates"]],
            [("2026-12-28", "2027-01-03", 7), ("2027-12-28", "2028-01-03", 7)],
        )
        # 截止 1/4 的 7 日窗口
        cross2 = ads_mod.parse_filename_date_candidates("12.29~1.04广告报表.xlsx", ref)
        self.assertEqual(cross2["candidates"][0]["start_day"], "2026-12-29")
        self.assertEqual(cross2["candidates"][0]["end_day"], "2027-01-04")
        self.assertEqual(cross2["candidates"][0]["days"], 7)
        # 完整日期不套当年
        full = ads_mod.parse_filename_date_candidates("ads_2027-01-02.xlsx", ref)
        self.assertFalse(full["needs_confirm"])
        self.assertEqual(full["candidates"][0]["end_day"], "2027-01-02")
        # 非跨年 M.D~M.D 默认取接近参考日的年份
        same = ads_mod.parse_filename_date_candidates("1.02~1.04广告报表.xlsx", ref)
        self.assertEqual((same["candidates"][0]["start_day"], same["candidates"][0]["end_day"]), ("2027-01-02", "2027-01-04"))
        self.assertIsNone(ads_mod.parse_filename_date_candidates("ads_S1.xlsx", ref))

    def test_rank_status_parsing(self):
        self.assertEqual(sif_mod.parse_rank_value(43), (43, "ranked"))
        self.assertEqual(sif_mod.parse_rank_value("18"), (18, "ranked"))
        self.assertEqual(sif_mod.parse_rank_value(0), (None, "zero"))
        self.assertEqual(sif_mod.parse_rank_value("0"), (None, "zero"))
        self.assertEqual(sif_mod.parse_rank_value("未收录"), (None, "not_indexed"))
        self.assertEqual(sif_mod.parse_rank_value("Not Indexed"), (None, "not_indexed"))
        self.assertEqual(sif_mod.parse_rank_value("-"), (None, "dash"))
        self.assertEqual(sif_mod.parse_rank_value("—"), (None, "dash"))
        self.assertEqual(sif_mod.parse_rank_value(None), (None, "blank"))
        self.assertEqual(sif_mod.parse_rank_value(""), (None, "blank"))
        self.assertEqual(sif_mod.parse_rank_value("abc"), (None, "invalid"))
        self.assertEqual(sif_mod.parse_rank_value(-3), (None, "invalid"))
        self.assertEqual(sif_mod.parse_rank_value(18.5), (None, "invalid"))

    def test_v33_adapter_normalize_keyword_and_sku_prefix(self):
        self.assertEqual(v33.normalize_keyword('  "DEMO   +Term" '), "demo term")
        self.assertEqual(v33.normalize_keyword("DEMO TERM"), "demo term")
        self.assertEqual(v33.sku_prefix_candidates("DEMO01_N_L"), ["DEMO01"])
        self.assertEqual(v33.sku_prefix_candidates("ABC2026_LP_M"), ["ABC2026"])
        self.assertEqual(v33.sku_prefix_candidates("ABC2026"), ["ABC2026"])  # 无分隔符回退正则
        self.assertEqual(v33.sku_majority_code("DEMO01_N_L|DEMO01_N_M"), "DEMO01")
        self.assertEqual(v33.sku_majority_code("DEMO01_N_L|DEMO02_N_M"), None)  # 非严格多数
        self.assertEqual(v33.sku_majority_code("DEMO01_N_L|DEMO01_N_M|DEMO02_N_L"), "DEMO01")


class TestAdsPreviewAndConfirm(ImportApiTestCase):
    def test_s1_preview_summary_and_confirm(self):
        data = xlsx_bytes(F.ads_s1_sheets())
        preview = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        self.assertEqual(preview["kind"], "ads")
        self.assertEqual(preview["file"]["name"], "ads_S1.xlsx")
        self.assertEqual(preview["file"]["hash"], sha256_bytes(data))
        self.assertEqual(preview["file"]["sheet_name"], "广告报表")
        self.assertEqual(preview["file"]["detected_template"], "v3_ads")
        self.assertEqual(preview["target"]["store"], "DEMO")
        self.assertEqual(preview["target"]["market"], "US")
        self.assertEqual(preview["target"]["currency"], "USD")
        self.assertEqual(preview["target"]["attribution"], "7d")
        dr = preview["day_range"]
        self.assertEqual((dr["start_day"], dr["end_day"], dr["days"]), ("2027-01-03", "2027-01-03", 1))
        self.assertEqual(dr["date_source"], "metadata")
        self.assertEqual(dr["confidence"], "confirmed")
        self.assertFalse(dr["needs_confirm"])
        self.assertEqual(preview["data_rows"], 10)
        self.assertEqual(
            preview["entity_counts"],
            {"广告活动": 2, "广告组": 2, "商品广告": 4, "关键词": 2, "商品定向": 0, "其他": 0},
        )
        self.assertEqual(preview["unknown_product_rows"], 0)
        self.assertEqual(len(preview["products"]), 1)
        prod = preview["products"][0]
        self.assertEqual(prod["product_code"], "DEMO01")
        self.assertEqual(prod["rows"], 10)
        self.assertEqual(prod["corrected_rows"], 0)
        self.assertEqual(prod["basis_counts"], {"新命名第4段": 10})
        self.assertEqual(preview["warnings"], [])
        self.assertEqual(preview["errors"], [])
        self.assertTrue(preview["can_confirm"])
        self.assertEqual(preview["mapping"]["mapped_fields"]["entity"], "实体层级")
        self.assertEqual(preview["mapping"]["columns"]["entity"], 1)
        self.assertEqual(preview["mapping"]["column_checks"], [])
        self.assertFalse(preview["duplicate"]["is_duplicate_file"])
        self.assertFalse(preview["duplicate"]["same_window_exists"])
        self.assertEqual(preview["duplicate"]["options"], ["skip", "override", "save_inactive"])
        self.assertFalse(preview["conflict"]["exists"])
        self.assertEqual(preview["conflict"]["delta"]["added"], 10)

        job = self.confirm_ok(preview["preview_id"], preview["revision"], "confirm-s1", "skip")
        batch_id = job["result_id"]
        self.assertTrue(batch_id)
        # 批次列表
        batches = self.api("GET", "/api/v1/batches").json()
        self.assertEqual(batches["total"], 1)
        batch = batches["items"][0]
        self.assertEqual(batch["id"], batch_id)
        self.assertEqual(batch["state"], "active")
        self.assertEqual(batch["kind"], "ads")
        self.assertEqual(batch["row_count"], 10)
        self.assertEqual(batch["file_name"], "ads_S1.xlsx")
        self.assertEqual(batch["parser_ver"], "ads-v4.0.1")
        self.assertEqual(batch["mapping_version"], "headers-v1")
        self.assertEqual(batch["affected_scopes"][0]["product"], "DEMO01")
        snap = batch["snapshots"][0]
        self.assertEqual(snap["series"], "ads")
        self.assertEqual((snap["start_day"], snap["end_day"], snap["days"]), ("2027-01-03", "2027-01-03", 1))
        self.assertEqual(snap["revision"], 1)
        self.assertTrue(snap["active"])
        self.assertEqual(snap["coverage"], "full")
        # 正式表数据
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)
        kws = self.db_query("SELECT * FROM ad_row WHERE entity = '关键词' ORDER BY target_id")
        self.assertEqual([r["target_id"] for r in kws], ["00101", "00102"])  # 前导零保留
        self.assertEqual([r["term"] for r in kws], ["demo term", "demo term"])
        self.assertEqual([r["match_type"] for r in kws], ["精准", "广泛"])
        self.assertEqual([r["state"] for r in kws], ["已启用", "已启用"])
        self.assertEqual(sum(r["spend_u"] for r in kws), 18_000_000)
        self.assertEqual(sum(r["sales_u"] for r in kws), 40_000_000)
        self.assertEqual(sum(r["orders"] for r in kws), 2)
        self.assertEqual(kws[0]["campaign_id"], "C1")
        self.assertEqual(kws[0]["group_id"], "G1")
        self.assertEqual(kws[0]["bid_u"], 1_000_000)
        self.assertEqual(kws[1]["bid_u"], 800_000)
        self.assertIsNotNone(kws[0]["raw_json"])
        raw = json.loads(kws[0]["raw_json"])
        self.assertEqual(raw["广告活动名称"], F.C1_NAME)
        # 范围与原件
        scope = self.db_one("SELECT * FROM scope")
        self.assertEqual((scope["store"], scope["market"], scope["product"], scope["currency"]), ("DEMO", "US", "DEMO01", "USD"))
        blob_file = self.config.sources_dir / batch["blob_key"]
        self.assertTrue(blob_file.is_file())
        self.assertEqual(sha256_bytes(blob_file.read_bytes()), sha256_bytes(data))
        events = self.db_query("SELECT * FROM event WHERE kind = 'import_confirm'")
        self.assertEqual(len(events), 1)
        detail = json.loads(events[0]["detail_json"])
        self.assertEqual(detail["batch_id"], batch_id)
        self.assertEqual(detail["active_snapshots"], [snap["id"]])
        self.assertEqual(events[0]["scope_id"], scope["id"])

        # 已确认预览：PATCH / cancel 被拒绝
        patched = self.patch_preview(preview["preview_id"], {"drop_rows": []})
        self.assertEqual(patched.status, 409)
        self.assertEqual(patched.json()["error"]["code"], "PREVIEW_ALREADY_CONFIRMED")
        cancelled = self.cancel_preview(preview["preview_id"])
        self.assertEqual(cancelled.status, 409)
        # 已确认预览摘要可读并带确认信息
        after = self.api("GET", f"/api/v1/previews/{preview['preview_id']}").json()
        self.assertEqual(after.get("confirmed_batch_id"), batch_id)

    def test_confirm_validation_revision_and_idempotency(self):
        preview = self.preview_ok("ads_S1.xlsx", xlsx_bytes(F.ads_s1_sheets()), kind="ads")
        # 缺 revision → 400
        bad = self.confirm_raw(preview["preview_id"], {"idempotency_key": "x"})
        self.assertEqual(bad.status, 400)
        # revision 不匹配 → 409
        mismatch = self.confirm_raw(preview["preview_id"], {"revision": 99, "idempotency_key": "x"})
        self.assertEqual(mismatch.status, 409)
        self.assertEqual(mismatch.json()["error"]["code"], "PREVIEW_REVISION_MISMATCH")
        # 非法 conflict_choice
        bad_choice = self.confirm_raw(preview["preview_id"], {"revision": preview["revision"], "conflict_choice": "x"})
        self.assertEqual(bad_choice.status, 400)
        # 正常确认
        first = self.confirm_ok(preview["preview_id"], preview["revision"], "idem-1", "skip")
        batch_id = first["result_id"]
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 1)
        # 同一幂等键重复请求 → 返回同一任务，不产生第二个批次
        replay = self.confirm_raw(
            preview["preview_id"], {"revision": preview["revision"], "idempotency_key": "idem-1", "conflict_choice": "skip"}
        )
        self.assertEqual(replay.status, 202)
        self.assertEqual(replay.json()["job_id"], first["job_id"])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 1)
        # 不同幂等键重复确认同文件 → 按重复处理（skip 返回已有批次）
        other = self.confirm_ok(preview["preview_id"], preview["revision"], "idem-2", "skip")
        self.assertEqual(other["result_id"], batch_id)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)

    def test_duplicate_skip_save_inactive_override(self):
        data = xlsx_bytes(F.ads_s1_sheets())
        batch1, _ = self.import_ads("ads_S1.xlsx", data, "dup-1")

        # 同文件重复：默认 skip 不新增
        preview2 = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        dup = preview2["duplicate"]
        self.assertTrue(dup["is_duplicate_file"])
        self.assertTrue(dup["same_window_exists"])
        self.assertEqual(dup["same_file_batch_id"], batch1)
        self.assertEqual(dup["default_action"], "skip")
        self.assertEqual(len(dup["same_window_versions"]), 1)
        delta = preview2["conflict"]["delta"]
        self.assertEqual((delta["added"], delta["changed"], delta["removed"], delta["unchanged"]), (0, 0, 0, 10))
        self.assertTrue(preview2["conflict"]["exists"])
        skipped = self.confirm_ok(preview2["preview_id"], preview2["revision"], "dup-2", "skip")
        self.assertEqual(skipped["result_id"], batch1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM event WHERE kind='import_skip'")["n"], 1)

        # 另存为非生效批次：不改变当前生效版本
        preview3 = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        inactive_job = self.confirm_ok(preview3["preview_id"], preview3["revision"], "dup-3", "save_inactive")
        batch2 = inactive_job["result_id"]
        b2 = self.db_one("SELECT * FROM batch WHERE id = ?", (batch2,))
        self.assertEqual(b2["state"], "inactive")
        self.assertEqual(b2["duplicate_of"], batch1)
        snaps = self.db_query("SELECT * FROM snapshot ORDER BY revision")
        self.assertEqual([(s["revision"], s["active"], s["batch_id"]) for s in snaps], [(1, 1, batch1), (2, 0, batch2)])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 20)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active=1")["n"], 1)

        # 覆盖同窗口新版本：生成 revision+1 并切换 active，旧版保留
        preview4 = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        self.assertTrue(preview4["duplicate"]["same_window_exists"])
        self.assertEqual(preview4["conflict"]["delta"]["unchanged"], 10)
        override_job = self.confirm_ok(preview4["preview_id"], preview4["revision"], "dup-4", "override")
        batch3 = override_job["result_id"]
        b3 = self.db_one("SELECT * FROM batch WHERE id = ?", (batch3,))
        self.assertEqual(b3["state"], "active")
        self.assertIn(b3["duplicate_of"], (batch1, batch2))
        active_snaps = self.db_query("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual(len(active_snaps), 1)
        self.assertEqual(active_snaps[0]["batch_id"], batch3)
        self.assertEqual(active_snaps[0]["revision"], 3)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE batch_id = ? AND active = 0", (batch1,))["n"], 1)
        # 旧批次因快照被替代变为 inactive
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "inactive")

    def test_cancel_preview_no_formal_records_then_reimport(self):
        data = xlsx_bytes(F.ads_s1_sheets())
        preview_id, job, _ = self.start_preview("ads_S1.xlsx", data, kind="ads")
        self.assertEqual(job["state"], "ready")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 0)
        cancelled = self.cancel_preview(preview_id)
        self.assertEqual(cancelled.status, 200, cancelled.text)
        gone = self.api("GET", f"/api/v1/previews/{preview_id}")
        self.assertEqual(gone.status, 404)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 0)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 0)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot")["n"], 0)
        # 再次预览并确认正常
        batch_id, _pv = self.import_ads("ads_S1.xlsx", data, "after-cancel")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch_id,))["state"], "active")
        # 不存在预览取消 404
        self.assertEqual(self.cancel_preview("P-NOT-EXIST-0000").status, 404)

    def test_cancel_preview_keepalive_body_drained_D02(self):
        """D-02 回归：同一 keep-alive 连接先 POST cancel 带 {} body，再发正常请求不得被污染为 501。"""
        data = xlsx_bytes(F.ads_s1_sheets())
        preview = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        pid = preview["preview_id"]
        token = self.server.token
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10.0)
        try:
            # 1) cancel 带 "{}" body（Content-Length: 2）→ 200
            conn.request(
                "POST",
                f"/api/v1/previews/{pid}/cancel",
                body=b"{}",
                headers={"X-AOAS-Token": token, "Content-Type": "application/json"},
            )
            resp1 = conn.getresponse()
            body1 = resp1.read()
            self.assertEqual(resp1.status, 200, body1.decode("utf-8", "replace"))
            self.assertTrue(json.loads(body1.decode("utf-8"))["cancelled"])
            # 2) 同一连接下一个请求：GET health（若 body 未排空会被解析成 "{}GET" → 501）
            conn.request("GET", "/api/v1/health")
            resp2 = conn.getresponse()
            body2 = resp2.read()
            self.assertEqual(resp2.status, 200, body2.decode("utf-8", "replace"))
            self.assertEqual(json.loads(body2.decode("utf-8"))["status"], "ok")
            # 3) 同一连接再发 POST backups（带 {} body）→ 201
            conn.request(
                "POST",
                "/api/v1/backups",
                body=b"{}",
                headers={"X-AOAS-Token": token, "Content-Type": "application/json"},
            )
            resp3 = conn.getresponse()
            body3 = resp3.read()
            self.assertEqual(resp3.status, 201, body3.decode("utf-8", "replace"))
            self.assertTrue(json.loads(body3.decode("utf-8"))["backup_id"])
            # 4) 空 body 的 cancel（已取消预览 → 404），随后同连接 GET health 仍正常
            conn.request(
                "POST",
                f"/api/v1/previews/{pid}/cancel",
                headers={"X-AOAS-Token": token},
            )
            resp4 = conn.getresponse()
            body4 = resp4.read()
            self.assertEqual(resp4.status, 404, body4.decode("utf-8", "replace"))
            self.assertEqual(json.loads(body4.decode("utf-8"))["error"]["code"], "PREVIEW_NOT_FOUND")
            conn.request("GET", "/api/v1/health")
            resp5 = conn.getresponse()
            body5 = resp5.read()
            self.assertEqual(resp5.status, 200, body5.decode("utf-8", "replace"))
            self.assertEqual(json.loads(body5.decode("utf-8"))["status"], "ok")
        finally:
            conn.close()

        # 5) 已确认预览取消 409 后，同一 keep-alive 连接的下一个请求仍正常
        preview2 = self.preview_ok("ads_S1.xlsx", data, kind="ads")
        job = self.confirm_ok(preview2["preview_id"], preview2["revision"], "d02-confirmed")
        self.assertEqual(job["state"], "ready")
        conn2 = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10.0)
        try:
            conn2.request(
                "POST",
                f"/api/v1/previews/{preview2['preview_id']}/cancel",
                body=b"{}",
                headers={"X-AOAS-Token": token, "Content-Type": "application/json"},
            )
            r1 = conn2.getresponse()
            b1 = r1.read()
            self.assertEqual(r1.status, 409, b1.decode("utf-8", "replace"))
            self.assertEqual(json.loads(b1.decode("utf-8"))["error"]["code"], "PREVIEW_ALREADY_CONFIRMED")
            conn2.request("GET", "/api/v1/batches", headers={"X-AOAS-Token": token})
            r2 = conn2.getresponse()
            b2 = r2.read()
            self.assertEqual(r2.status, 200, b2.decode("utf-8", "replace"))
            self.assertEqual(json.loads(b2.decode("utf-8"))["total"], 1)
        finally:
            conn2.close()

    def test_patch_day_range_revision_and_stale_confirm(self):
        preview = self.preview_ok("ads_no_date.xlsx", xlsx_bytes(F.ads_no_date_sheets()), kind="ads")
        self.assertFalse(preview["can_confirm"])
        self.assertEqual(preview["day_range"]["date_source"], "none")
        self.assertTrue(preview["day_range"]["needs_confirm"])
        codes = [e["code"] for e in preview["errors"]]
        self.assertIn("DATE_MISSING", codes)
        self.assertFalse(preview["can_confirm"])
        # 未确认前不能 confirm
        blocked = self.confirm_raw(preview["preview_id"], {"revision": 1, "idempotency_key": "no-date"})
        self.assertEqual(blocked.status, 422)
        self.assertEqual(blocked.json()["error"]["code"], "PREVIEW_NOT_CONFIRMABLE")
        # PATCH 人工日期
        patched = self.patch_preview(
            preview["preview_id"], {"revision": 1, "day_range": {"start_day": "2027-01-03", "end_day": "2027-01-03"}}
        )
        self.assertEqual(patched.status, 200, patched.text)
        updated = patched.json()
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(updated["day_range"]["date_source"], "user")
        self.assertEqual(updated["day_range"]["confidence"], "confirmed")
        self.assertFalse(updated["day_range"]["needs_confirm"])
        self.assertTrue(updated["can_confirm"])
        self.assertEqual(updated["errors"], [])
        # 旧 revision 确认必须 409
        stale = self.confirm_raw(preview["preview_id"], {"revision": 1, "idempotency_key": "stale"})
        self.assertEqual(stale.status, 409)
        self.assertEqual(stale.json()["error"]["code"], "PREVIEW_REVISION_MISMATCH")
        job = self.confirm_ok(preview["preview_id"], 2, "patched-confirm")
        snap = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (job["result_id"],))
        self.assertEqual((snap["start_day"], snap["end_day"], snap["days"]), ("2027-01-03", "2027-01-03", 1))
        mapping = json.loads(self.db_one("SELECT mapping_json FROM batch WHERE id = ?", (job["result_id"],))["mapping_json"])
        self.assertEqual(mapping["date_source"], "user")

    def test_patch_target_required_currency_and_product_mapping(self):
        # 缺少目标信息：可预览但不可确认
        preview = self.preview_ok(
            "ads_S1.xlsx",
            xlsx_bytes(F.ads_s1_sheets()),
            kind="ads",
            fields={"store": "", "market": "", "currency": "", "tz": "", "attribution": ""},
        )
        self.assertFalse(preview["can_confirm"])
        err_codes = [e["code"] for e in preview["errors"]]
        self.assertIn("TARGET_REQUIRED", err_codes)
        warn_codes = [w["code"] for w in preview["warnings"]]
        self.assertIn("CURRENCY_UNKNOWN", warn_codes)
        self.assertIn("ATTRIBUTION_UNKNOWN", warn_codes)
        # PATCH target 补齐
        patched = self.patch_preview(
            preview["preview_id"],
            {"revision": preview["revision"], "target": dict(DEFAULT_FIELDS)},
        )
        self.assertEqual(patched.status, 200, patched.text)
        fixed = patched.json()
        self.assertTrue(fixed["can_confirm"], fixed.get("errors"))
        self.assertEqual(fixed["target"]["store"], "DEMO")
        self.assertEqual(fixed["target"]["currency"], "USD")
        self.assertEqual(fixed["target"]["attribution"], "7d")
        # 产品映射：DEMO01 → DEMO99
        mapped = self.patch_preview(
            preview["preview_id"], {"revision": fixed["revision"], "product_mapping": {"DEMO01": "DEMO99"}}
        )
        self.assertEqual(mapped.status, 200)
        mapped_pv = mapped.json()
        self.assertEqual(mapped_pv["products"][0]["product_code"], "DEMO99")
        self.assertEqual(mapped_pv["products"][0]["corrections"][0]["basis"], "映射表")
        job = self.confirm_ok(preview["preview_id"], mapped_pv["revision"], "mapped-99")
        scope = self.db_one("SELECT product FROM scope WHERE id = ?", (self.db_one("SELECT scope_id AS x FROM snapshot WHERE batch_id = ?", (job["result_id"],))["x"],))
        self.assertEqual(scope["product"], "DEMO99")
        # 再次上传同文件映射为空 → 未识别隔离范围（不同 scope，不与 DEMO99 合并）
        preview2 = self.preview_ok("ads_S1.xlsx", xlsx_bytes(F.ads_s1_sheets()), kind="ads")
        mapped2 = self.patch_preview(
            preview2["preview_id"], {"revision": 1, "product_mapping": {"DEMO01": ""}}
        ).json()
        self.assertEqual(mapped2["products"][0]["product_code"], "未识别")
        self.assertEqual(mapped2["unknown_product_rows"], 10)
        job2 = self.confirm_ok(preview2["preview_id"], mapped2["revision"], "mapped-unknown")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM scope WHERE product = '未识别'")["n"], 1)
        # 两个范围都各有一份数据，未互相复制
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 20)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch WHERE kind='ads'")["n"], 2)

    def test_window_7d_cross_year_confirm_and_two_windows_not_summed(self):
        preview = self.preview_ok(F.ADS_WINDOW_7D_NAME, xlsx_bytes(F.ads_window_7d_sheets()), kind="ads")
        self.assertEqual(preview["errors"], [])
        dr = preview["day_range"]
        self.assertEqual((dr["start_day"], dr["end_day"], dr["days"]), ("2026-12-28", "2027-01-03", 7))
        self.assertEqual(dr["date_source"], "filename")
        self.assertEqual(dr["confidence"], "needs_confirm")
        self.assertTrue(dr["needs_confirm"])
        self.assertFalse(preview["can_confirm"])
        self.assertEqual(
            dr["candidates"],
            ["2026-12-28~2027-01-03", "2027-12-28~2028-01-03"],
        )
        self.assertIn("DATE_NEEDS_CONFIRM", [w["code"] for w in preview["warnings"]])
        self.assertIn("DATE_NEEDS_CONFIRM", [b["code"] for b in preview["blocking_reasons"]])
        blocked = self.confirm_raw(preview["preview_id"], {"revision": 1, "idempotency_key": "w7-pre"})
        self.assertEqual(blocked.status, 422)
        # 确认截止年份 2027
        patched = self.patch_preview(preview["preview_id"], {"revision": 1, "confirm_year": 2027})
        self.assertEqual(patched.status, 200, patched.text)
        pv2 = patched.json()
        self.assertEqual(pv2["revision"], 2)
        self.assertEqual((pv2["day_range"]["start_day"], pv2["day_range"]["end_day"], pv2["day_range"]["days"]), ("2026-12-28", "2027-01-03", 7))
        self.assertEqual(pv2["day_range"]["date_source"], "user")
        self.assertFalse(pv2["day_range"]["needs_confirm"])
        self.assertTrue(pv2["can_confirm"])
        job1 = self.confirm_ok(preview["preview_id"], 2, "w7-confirm")
        snap1 = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (job1["result_id"],))
        self.assertEqual((snap1["start_day"], snap1["end_day"], snap1["days"]), ("2026-12-28", "2027-01-03", 7))

        # 第二个 7 日窗口：截止 1/4（2026-12-29 ~ 2027-01-04）
        preview2 = self.preview_ok(F.ADS_WINDOW_7D_0104_NAME, xlsx_bytes(F.ads_window_7d_sheets(end="2027-01-04")), kind="ads")
        self.assertTrue(preview2["day_range"]["needs_confirm"])
        patched2 = self.patch_preview(preview2["preview_id"], {"revision": 1, "confirm_year": 2027}).json()
        self.assertEqual((patched2["day_range"]["start_day"], patched2["day_range"]["end_day"]), ("2026-12-29", "2027-01-04"))
        self.assertEqual(patched2["day_range"]["days"], 7)
        self.assertTrue(patched2["duplicate"]["is_duplicate_file"] is False)
        self.assertTrue(patched2["duplicate"]["same_window_exists"] is False)  # 不同窗口不冲突
        job2 = self.confirm_ok(preview2["preview_id"], patched2["revision"], "w7-confirm-2", "skip")
        snap2 = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (job2["result_id"],))
        self.assertEqual((snap2["start_day"], snap2["end_day"], snap2["days"]), ("2026-12-29", "2027-01-04", 7))
        # 两个 7 日窗口各自独立快照（不相加、不替代）
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND days = 7")["n"], 2)
        # 单日 2027-01-02（与 7 日窗口不同窗口）
        side = self.preview_ok("ads_side.xlsx", xlsx_bytes(F.ads_side_sheets()), kind="ads")
        self.assertEqual((side["day_range"]["start_day"], side["day_range"]["end_day"], side["day_range"]["days"]), ("2027-01-02", "2027-01-02", 1))
        self.assertTrue(side["can_confirm"])
        job3 = self.confirm_ok(side["preview_id"], side["revision"], "side-1", "skip")
        snap3 = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (job3["result_id"],))
        self.assertEqual((snap3["start_day"], snap3["days"]), ("2027-01-02", 1))
        # 日快照（days=1）只有该单日，7 日窗口不冒充单日
        daily = self.db_query("SELECT start_day, days FROM snapshot WHERE active = 1 AND days = 1")
        self.assertEqual([(r["start_day"], r["days"]) for r in daily], [("2027-01-02", 1)])

    def test_product_fallback_conflict_scope_isolation_T05(self):
        data = xlsx_bytes(F.ads_scope_isolation_sheets())
        preview = self.preview_ok("ads_scope.xlsx", data, kind="ads")
        self.assertTrue(preview["can_confirm"], preview.get("errors"))
        prods = {p["product_code"]: p for p in preview["products"]}
        self.assertEqual(set(prods), {"DEMO01", "DEMO02", "未识别"})
        self.assertEqual(prods["DEMO01"]["rows"], 10)
        self.assertEqual(prods["DEMO02"]["rows"], 10)
        self.assertEqual(prods["DEMO02"]["corrected_rows"], 5)
        self.assertEqual(prods["DEMO02"]["corrections"], [{"from": "", "to": "DEMO02", "basis": "SKU前缀严格多数", "rows": 5}])
        self.assertEqual(prods["未识别"]["rows"], 5)
        self.assertEqual(preview["unknown_product_rows"], 5)
        # 冲突单列：新命名第 4 段 DEMO01 vs SKU 前缀 DEMO02，不改变归属
        conflicts = preview["product_conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(
            (conflicts[0]["campaign_id"], conflicts[0]["parsed_product"], conflicts[0]["sku_product"], conflicts[0]["rows"]),
            ("C9", "DEMO01", "DEMO02", 5),
        )
        warn_codes = [w["code"] for w in preview["warnings"]]
        self.assertIn("PRODUCT_CONFLICT", warn_codes)
        self.assertIn("UNKNOWN_PRODUCT", warn_codes)

        batch_us, _ = self.import_ads("ads_scope.xlsx", data, "scope-us")
        scopes = self.db_query("SELECT * FROM scope ORDER BY product")
        self.assertEqual([(s["store"], s["market"], s["product"], s["currency"]) for s in scopes], [
            ("DEMO", "US", "DEMO01", "USD"),
            ("DEMO", "US", "DEMO02", "USD"),
            ("DEMO", "US", "未识别", "USD"),
        ])
        snaps = self.db_query(
            "SELECT sn.id, sc.product FROM snapshot sn JOIN scope sc ON sc.id = sn.scope_id WHERE sn.batch_id = ? ORDER BY sc.product",
            (batch_us,),
        )
        self.assertEqual(len(snaps), 3)
        row_counts = {
            r["product"]: r["cnt"]
            for r in self.db_query(
                "SELECT sc.product AS product, COUNT(*) AS cnt FROM ad_row r JOIN snapshot sn ON sn.id = r.snap "
                "JOIN scope sc ON sc.id = sn.scope_id WHERE sn.batch_id = ? GROUP BY sc.product",
                (batch_us,),
            )
        }
        self.assertEqual(row_counts, {"DEMO01": 10, "DEMO02": 10, "未识别": 5})
        # 每行只归属一个快照/范围，不复制花费；同名词跨产品隔离
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 25)
        kw_by_product = self.db_query(
            "SELECT sc.product AS product, SUM(r.spend_u) AS spend, COUNT(*) AS cnt FROM ad_row r "
            "JOIN snapshot sn ON sn.id = r.snap JOIN scope sc ON sc.id = sn.scope_id "
            "WHERE r.entity = '关键词' GROUP BY sc.product"
        )
        mapping = {r["product"]: (r["spend"], r["cnt"]) for r in kw_by_product}
        self.assertEqual(mapping["DEMO01"], (13_000_000, 2))
        self.assertEqual(mapping["DEMO02"], (7_000_000, 2))
        self.assertEqual(mapping["未识别"], (1_000_000, 1))
        self.assertEqual(sum(v[0] for v in mapping.values()), 21_000_000)  # 不重复计花费

        # 第二站点 UK + 币种不明：独立范围，不与 US 合并
        preview_uk = self.preview_ok(
            "ads_scope.xlsx",
            data,
            kind="ads",
            fields={"market": "UK", "currency": ""},
        )
        self.assertIn("CURRENCY_UNKNOWN", [w["code"] for w in preview_uk["warnings"]])
        self.assertTrue(preview_uk["can_confirm"])
        job_uk = self.confirm_ok(preview_uk["preview_id"], preview_uk["revision"], "scope-uk")
        uk_scopes = self.db_query("SELECT market, product, currency FROM scope WHERE market = 'UK' ORDER BY product")
        self.assertEqual(len(uk_scopes), 3)
        self.assertTrue(all(s["currency"] == "" for s in uk_scopes))
        # US 数据不变，UK 独立一份，总关键词花费为两份 42M（不跨站点合并/不复制）
        us_spend = self.db_one(
            "SELECT SUM(r.spend_u) AS s FROM ad_row r JOIN snapshot sn ON sn.id = r.snap JOIN scope sc ON sc.id = sn.scope_id "
            "WHERE sc.market = 'US' AND r.entity = '关键词' AND sn.active = 1"
        )["s"]
        uk_spend = self.db_one(
            "SELECT SUM(r.spend_u) AS s FROM ad_row r JOIN snapshot sn ON sn.id = r.snap JOIN scope sc ON sc.id = sn.scope_id "
            "WHERE sc.market = 'UK' AND r.entity = '关键词' AND sn.active = 1"
        )["s"]
        self.assertEqual((us_spend, uk_spend), (21_000_000, 21_000_000))
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM scope")["n"], 6)

    def test_anomaly_rows_warnings_and_preservation(self):
        preview = self.preview_ok("ads_anomaly.xlsx", xlsx_bytes(F.ads_anomaly_sheets()), kind="ads")
        self.assertEqual(preview["errors"], [])
        self.assertTrue(preview["can_confirm"])
        by_code = {}
        for w in preview["warnings"]:
            by_code.setdefault(w["code"], []).append(w)
        self.assertIn("MISSING_COLUMN", by_code)
        self.assertEqual(by_code["MISSING_COLUMN"][0]["field"], "销售额")
        self.assertEqual(by_code["EMPTY_ENTITY"][0]["rows"], [12])
        self.assertEqual(by_code["UNKNOWN_ENTITY"][0]["rows"], [11])
        dup_warn = by_code["DUPLICATE_ENTITY_ID"][0]
        self.assertEqual((dup_warn["entity"], dup_warn["value"], dup_warn["rows"]), ("关键词", "00101", [6, 8]))
        self.assertIn("UNKNOWN_PRODUCT", by_code)
        self.assertEqual(preview["entity_counts"], {"广告活动": 2, "广告组": 2, "商品广告": 3, "关键词": 4, "商品定向": 2, "其他": 2})
        self.assertEqual(preview["unknown_product_rows"], 4)
        prods = {p["product_code"]: p for p in preview["products"]}
        self.assertEqual(prods["DEMO01"]["rows"], 11)
        self.assertEqual(prods["未识别"]["rows"], 4)
        job = self.confirm_ok(preview["preview_id"], preview["revision"], "anomaly-1")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 15)
        # 无销售额列 → sales_u 全部 NULL（不按 0）
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row WHERE sales_u IS NOT NULL")["n"], 0)
        # 已暂停状态保留原文
        paused = self.db_query("SELECT * FROM ad_row WHERE raw_term = 'paused term'")
        self.assertEqual(len(paused), 1)
        self.assertEqual(paused[0]["state"], "已暂停")
        self.assertEqual(paused[0]["target_id"], "00103")
        # 自动定向与 ASIN 定向
        targeting = self.db_query("SELECT * FROM ad_row WHERE entity = '商品定向' ORDER BY target_id")
        self.assertEqual([(t["target_id"], t["raw_term"], t["target_kind"]) for t in targeting], [
            ("T0001", "close-match", "close-match"),
            ("T0002", 'asin="B0DEMO0099"', "ASIN"),
        ])
        # 未知实体与空实体保留原行，不静默丢弃
        other = self.db_query("SELECT * FROM ad_row WHERE entity NOT IN ('广告活动','广告组','商品广告','关键词','商品定向') ORDER BY src_row")
        self.assertEqual(len(other), 2)
        self.assertEqual([o["entity"] for o in other], ["未知层级X", "未识别"])
        self.assertEqual(other[0]["src_row"], 11)
        self.assertEqual(other[1]["src_row"], 12)
        raw_empty = json.loads(other[1]["raw_json"])
        self.assertEqual(raw_empty["关键词文本"], "no entity term")
        # 重复实体 ID 的两行都保留
        dup_rows = self.db_query("SELECT * FROM ad_row WHERE entity='关键词' AND target_id='00101' ORDER BY src_row")
        self.assertEqual(len(dup_rows), 2)
        self.assertEqual([r["src_row"] for r in dup_rows], [6, 8])

    def test_standard_upload_rejected_and_file_validation(self):
        # 标准上传表被拒绝
        preview = self.preview_ok("upload_export.xlsx", xlsx_bytes(F.ads_standard_upload_sheets()), kind="ads")
        self.assertFalse(preview["can_confirm"])
        self.assertEqual(preview["file"]["detected_template"], "sp_upload_rejected")
        self.assertIn("STANDARD_UPLOAD_REJECTED", [e["code"] for e in preview["errors"]])
        blocked = self.confirm_raw(preview["preview_id"], {"revision": 1, "idempotency_key": "sp"})
        self.assertEqual(blocked.status, 422)
        # 缺必需表头
        preview_missing = self.preview_ok("ads_missing.xlsx", xlsx_bytes(F.ads_missing_header_sheets()), kind="ads")
        self.assertFalse(preview_missing["can_confirm"])
        miss = [e for e in preview_missing["errors"] if e["code"] == "MISSING_REQUIRED_HEADER"]
        self.assertTrue(miss)
        self.assertIn("实体层级", miss[0]["field"])
        self.assertIn("广告报表", miss[0]["message"])
        # 扩展名错误：立即 400
        resp = self.upload_raw("report.txt", b"hello", kind="ads")
        self.assertEqual(resp.status, 400)
        self.assertEqual(resp.json()["error"]["code"], "UNSUPPORTED_FILE_TYPE")
        # 空文件：立即 400
        resp_empty = self.upload_raw("empty.xlsx", b"", kind="ads")
        self.assertEqual(resp_empty.status, 400)
        self.assertEqual(resp_empty.json()["error"]["code"], "EMPTY_FILE")
        # 损坏的 .xlsx 内容：预览摘要返回中文错误（不写正式表）
        resp_corrupt = self.upload_raw("broken.xlsx", b"not a real xlsx", kind="ads")
        self.assertEqual(resp_corrupt.status, 202)
        job = self.wait_job(resp_corrupt.json()["job_id"])
        self.assertEqual(job["state"], "ready")
        pv = self.api("GET", f"/api/v1/previews/{job['result_id']}").json()
        self.assertFalse(pv["can_confirm"])
        self.assertIn("INVALID_XLSX", [e["code"] for e in pv["errors"]])
        self.assertTrue(pv["errors"][0]["message"])
        # 伪装扩展名/加密 OLE 头
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100
        pv_ole = self.preview_ok("encrypted.xlsx", ole, kind="ads")
        self.assertIn("FILE_ENCRYPTED_OR_XLS", [e["code"] for e in pv_ole["errors"]])
        self.assertFalse(pv_ole["can_confirm"])
        # 缺少 workbook.xml 的 zip
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("hello.txt", "x")
        pv_zip = self.preview_ok("fake.xlsx", buffer.getvalue(), kind="ads")
        self.assertIn("INVALID_XLSX", [e["code"] for e in pv_zip["errors"]])
        self.assertFalse(pv_zip["can_confirm"])
        # 无文件字段 / 非法 kind
        body, ct = multipart_body(fields={"kind": "ads"}, files=None)
        no_file = self.api("POST", "/api/v1/imports/preview", body=body, headers={"Content-Type": ct})
        self.assertEqual(no_file.status, 400)
        self.assertEqual(no_file.json()["error"]["code"], "FILE_REQUIRED")
        bad_kind = self.upload_raw("a.xlsx", xlsx_bytes(F.ads_s1_sheets()), kind="foo")
        self.assertEqual(bad_kind.status, 400)
        # 未知任务 404
        self.assertEqual(self.api("GET", "/api/v1/jobs/J-NOPE").status, 404)
        # 正式表仍为空
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 0)


class TestSifImport(ImportApiTestCase):
    def demo_position(self, day: str, variant: str = F.SIF_DEMO_VARIANT, coverage: str = "full"):
        return self.db_one(
            "SELECT s.position, s.status FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.active = 1 AND sn.start_day = ? AND sn.coverage = ? AND s.term = 'demo term' AND s.variant = ?",
            (day, coverage, variant),
        )

    def test_sif_history_preview_and_confirm_fields(self):
        data = xlsx_bytes(F.sif_history_sheets())
        preview = self.preview_ok("sif_history_7d.xlsx", data, kind="sif")
        self.assertEqual(preview["kind"], "sif")
        self.assertEqual(preview["file"]["detected_template"], "sif_history")
        self.assertEqual(preview["file"]["sheet_name"], "历史数据源")
        self.assertEqual(preview["errors"], [])
        self.assertEqual(preview["warnings"], [])
        self.assertTrue(preview["can_confirm"])
        summary = preview["sif_summary"]
        self.assertEqual(summary["dates"], F.SIF_HISTORY_DAYS)
        self.assertNotIn("2026-12-31", summary["dates"])
        self.assertEqual(summary["keywords"], 3)
        self.assertEqual(summary["variants"], 4)
        self.assertEqual(summary["unmapped_headers"], ["额外备注列"])
        self.assertEqual(preview["day_range"]["date_source"], "metadata")
        self.assertEqual(preview["day_range"]["start_day"], "2026-12-28")
        self.assertEqual(preview["day_range"]["end_day"], "2027-01-03")
        self.assertFalse(preview["day_range"]["needs_confirm"])
        mapping = preview["mapping"]
        self.assertEqual(mapping["field_map"]["term"], "关键词")
        self.assertEqual(mapping["field_map"]["rank"], "自然排名")
        self.assertEqual(mapping["source"], "default")
        self.assertEqual(preview["products"][0]["product_code"], "DEMO01")
        self.assertEqual(preview["products"][0]["rows"], 24)

        job = self.confirm_ok(preview["preview_id"], preview["revision"], "sif-hist", "skip")
        batch_id = job["result_id"]
        snaps = self.db_query("SELECT * FROM snapshot WHERE batch_id = ? ORDER BY start_day", (batch_id,))
        self.assertEqual([(s["start_day"], s["days"], s["series"], s["coverage"], s["active"]) for s in snaps], [
            ("2026-12-28", 1, "sif", "full", 1),
            ("2026-12-29", 1, "sif", "full", 1),
            ("2026-12-30", 1, "sif", "full", 1),
            ("2027-01-01", 1, "sif", "full", 1),
            ("2027-01-02", 1, "sif", "full", 1),
            ("2027-01-03", 1, "sif", "full", 1),
        ])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day")["n"], 24)
        # 字段保留
        sample = self.db_one(
            "SELECT s.* FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.batch_id = ? AND sn.start_day = '2026-12-28' AND s.term = 'demo term'",
            (batch_id,),
        )
        self.assertEqual(sample["label"], "demo term")
        self.assertEqual(sample["variant"], F.SIF_DEMO_VARIANT)
        self.assertEqual((sample["position"], sample["status"]), (43, "ranked"))
        self.assertEqual(sample["detail"], "第43名")
        self.assertEqual(sample["translation"], "演示翻译")
        self.assertAlmostEqual(sample["organic_share"], 0.12)
        self.assertAlmostEqual(sample["total_share"], 0.2)
        self.assertEqual(sample["weekly_volume"], 1200)
        self.assertEqual(sample["aba_rank"], 43000)
        self.assertEqual(sample["sp_rank"], 12)
        self.assertEqual(sample["sp_campaign"], "SP-DEMO")
        self.assertEqual(sample["suggested_bid_u"], 1_100_000)
        self.assertAlmostEqual(sample["click_cvr"], 0.08)
        self.assertEqual(sample["competition"], "低")
        extra = json.loads(sample["extra_json"])
        self.assertEqual(extra["额外备注列"], "补充备注A")
        self.assertEqual(extra["_raw_date"], "2026-12-28")
        # 01-01 明确未收录 → not_indexed（非掉榜），无 position
        ni = self.db_one(
            "SELECT s.* FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.batch_id = ? AND sn.start_day = '2027-01-01' AND s.term = 'demo term'",
            (batch_id,),
        )
        self.assertEqual((ni["position"], ni["status"]), (None, "not_indexed"))
        self.assertIn("未收录", ni["detail"])
        # 12-31 无文件 → 无快照（不伪造 not_indexed）
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE start_day = '2026-12-31'")["n"], 0)
        # 子体词：label 保留原始大小写，term 归一化；两子体分别存储
        variants = self.db_query(
            "SELECT s.term, s.label, s.variant, s.position FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.batch_id = ? AND sn.start_day = '2027-01-03' AND s.variant LIKE 'B0VAR%' ORDER BY s.variant",
            (batch_id,),
        )
        self.assertEqual([(v["term"], v["label"], v["variant"], v["position"]) for v in variants], [
            ("variant term", "Variant Term", "B0VAR00001", 4),
            ("variant term", "Variant Term", "B0VAR00002", 11),
        ])
        # 01-03 的 demo term=18，01-02=24
        self.assertEqual(self.demo_position("2027-01-03")["position"], 18)
        self.assertEqual(self.demo_position("2027-01-02")["position"], 24)
        # 仅 SIF 词存在
        self.assertEqual(
            self.db_one(
                "SELECT COUNT(*) AS n FROM rank_day s JOIN snapshot sn ON sn.id = s.snap WHERE sn.batch_id = ? AND s.term = 'sif only term'",
                (batch_id,),
            )["n"],
            6,
        )
        # 事件与原件
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM event WHERE kind = 'import_confirm'")["n"], 1)
        batch = self.api("GET", "/api/v1/batches?kind=sif").json()["items"][0]
        self.assertTrue((self.config.sources_dir / batch["blob_key"]).is_file())

    def test_sif_duplicate_fix_merge_and_revoke_T04(self):
        history = xlsx_bytes(F.sif_history_sheets())
        batch1, _ = self.import_sif("sif_history_7d.xlsx", history, "sif-hist-1")
        # 重复历史：默认跳过不重复
        preview_dup = self.preview_ok("sif_history_7d.xlsx", history, kind="sif")
        self.assertTrue(preview_dup["duplicate"]["is_duplicate_file"])
        self.assertTrue(preview_dup["duplicate"]["same_window_exists"])
        self.assertEqual(preview_dup["duplicate"]["same_file_batch_id"], batch1)
        self.assertEqual(preview_dup["conflict"]["delta"]["added"], 0)
        self.assertEqual(preview_dup["conflict"]["delta"]["changed"], 0)
        skip_job = self.confirm_ok(preview_dup["preview_id"], preview_dup["revision"], "sif-hist-2", "skip")
        self.assertEqual(skip_job["result_id"], batch1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot")["n"], 6)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day")["n"], 24)

        # 同日修正一词 + 新增一词：override 合并为新版本，未覆盖词保留
        fix_data = xlsx_bytes(F.sif_fix_0103_sheets())
        preview_fix = self.preview_ok("sif_2027-01-03_fix.xlsx", fix_data, kind="sif")
        self.assertFalse(preview_fix["duplicate"]["is_duplicate_file"])
        self.assertTrue(preview_fix["duplicate"]["same_window_exists"])
        self.assertEqual(preview_fix["conflict"]["delta"]["added"], 1)
        self.assertEqual(preview_fix["conflict"]["delta"]["changed"], 1)
        self.assertEqual(preview_fix["conflict"]["delta"]["removed"], 0)
        self.assertEqual(preview_fix["conflict"]["delta"]["retained"], 3)
        self.assertTrue(preview_fix["can_confirm"])
        fix_job = self.confirm_ok(preview_fix["preview_id"], preview_fix["revision"], "sif-fix-1", "override")
        batch2 = fix_job["result_id"]
        # 0103 新版本 revision 2 生效，旧版 rev1 保留但 inactive
        snaps_0103 = self.db_query(
            "SELECT * FROM snapshot WHERE series = 'sif' AND start_day = '2027-01-03' ORDER BY revision"
        )
        self.assertEqual([(s["revision"], s["active"], s["batch_id"]) for s in snaps_0103], [(1, 0, batch1), (2, 1, batch2)])
        self.assertEqual(self.demo_position("2027-01-03")["position"], 16)
        # 未覆盖词保留（子体 A/B、only term），新词加入
        active_0103 = self.db_query(
            "SELECT s.term, s.variant, s.position FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.active = 1 AND sn.start_day = '2027-01-03' ORDER BY s.term, s.variant"
        )
        self.assertEqual(
            {(r["term"], r["variant"]): r["position"] for r in active_0103},
            {
                ("demo term", F.SIF_DEMO_VARIANT): 16,
                ("new sif term", "B0NEW00001"): 9,
                ("sif only term", "B0ONLY0001"): 46,
                ("variant term", "B0VAR00001"): 4,
                ("variant term", "B0VAR00002"): 11,
            },
        )
        self.assertEqual(len(active_0103), 5)
        # 旧快照行保留（rev1 含原 18）
        old = self.db_one(
            "SELECT s.position FROM rank_day s WHERE s.snap = ? AND s.term = 'demo term'", (snaps_0103[0]["id"],)
        )
        self.assertEqual(old["position"], 18)
        # 批次状态：旧批次仍因其它日期快照生效而保持 active；新批次 active
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "active")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE batch_id = ? AND active = 1", (batch1,))["n"], 5)

        # 再次预览同修正文件：相对当前生效版本无变化
        preview_again = self.preview_ok("sif_2027-01-03_fix.xlsx", fix_data, kind="sif")
        self.assertTrue(preview_again["duplicate"]["is_duplicate_file"])
        self.assertEqual(preview_again["conflict"]["delta"]["changed"], 0)
        self.assertEqual(preview_again["conflict"]["delta"]["added"], 0)
        self.assertEqual(preview_again["conflict"]["delta"]["retained"], 3)

        # 撤销修正批次：恢复前一版本值（demo term 18），不影响其他日期
        impact = self.api("GET", f"/api/v1/batches/{batch2}/impact").json()
        self.assertEqual(len(impact["will_revoke"]), 1)
        self.assertEqual((impact["will_revoke"][0]["revision"], impact["will_revoke"][0]["start_day"]), (2, "2027-01-03"))
        self.assertEqual(len(impact["restores"]), 1)
        self.assertEqual((impact["restores"][0]["revision"], impact["restores"][0]["batch_id"]), (1, batch1))
        revoked = self.api("POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "sif-fix-revoke", "confirm": True})
        self.assertEqual(revoked.status, 200, revoked.text)
        self.assertEqual(self.demo_position("2027-01-03")["position"], 18)
        # 旧版恢复生效，旧批次回到 active；无其他日期受影响
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day s JOIN snapshot sn ON sn.id = s.snap WHERE sn.active = 1 AND sn.start_day = '2027-01-03'")["n"], 4)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 6)
        # 第二次撤销（不同幂等键）409 且不再回退
        again = self.api("POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "sif-fix-revoke-2", "confirm": True})
        self.assertEqual(again.status, 409)
        self.assertEqual(again.json()["error"]["code"], "batch_already_revoked")
        self.assertEqual(self.demo_position("2027-01-03")["position"], 18)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 6)

    def test_sif_append_day_and_partial_coverage_separate(self):
        self.import_sif("sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), "sif-append-hist")
        # 追加一天（新日期，不冲突）
        day_data = xlsx_bytes(F.sif_day_0104_sheets())
        preview_day = self.preview_ok("sif_2027-01-04.xlsx", day_data, kind="sif")
        self.assertFalse(preview_day["duplicate"]["is_duplicate_file"])
        self.assertFalse(preview_day["duplicate"]["same_window_exists"])
        self.assertEqual(preview_day["conflict"]["delta"]["added"], 4)
        self.assertTrue(preview_day["can_confirm"])
        day_job = self.confirm_ok(preview_day["preview_id"], preview_day["revision"], "sif-day-0104")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 7)
        snap_0104 = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (day_job["result_id"],))
        self.assertEqual((snap_0104["start_day"], snap_0104["days"], snap_0104["revision"], snap_0104["active"]), ("2027-01-04", 1, 1, 1))
        self.assertEqual(self.demo_position("2027-01-04")["position"], 17)
        # 同日不同采集范围（coverage=partial_x）：独立快照，不与 full 合并/覆盖
        partial_data = xlsx_bytes(F.sif_partial_0103_sheets())
        preview_partial = self.preview_ok(
            "sif_2027-01-03_partial.xlsx", partial_data, kind="sif", fields={"coverage": "partial_x"}
        )
        self.assertEqual(preview_partial["coverage"], "partial_x")
        self.assertFalse(preview_partial["duplicate"]["same_window_exists"])
        self.assertEqual(preview_partial["conflict"]["delta"]["added"], 2)
        self.assertTrue(preview_partial["can_confirm"])
        partial_job = self.confirm_ok(preview_partial["preview_id"], preview_partial["revision"], "sif-partial", "skip")
        active_0103 = self.db_query(
            "SELECT coverage, revision, active, id FROM snapshot WHERE start_day = '2027-01-03' AND series = 'sif' ORDER BY coverage"
        )
        self.assertEqual([(s["coverage"], s["active"], s["revision"]) for s in active_0103], [("full", 1, 1), ("partial_x", 1, 1)])
        # full 覆盖数据未被 partial 改动
        self.assertEqual(self.demo_position("2027-01-03")["position"], 18)
        self.assertEqual(self.demo_position("2027-01-03", coverage="partial_x")["position"], 19)
        # 撤销 partial 批次不影响 full 生效版本
        revoked = self.api("POST", f"/api/v1/batches/{partial_job['result_id']}/revoke", body={"idempotency_key": "partial-rv", "confirm": True})
        self.assertEqual(revoked.status, 200)
        self.assertEqual(self.demo_position("2027-01-03")["position"], 18)
        self.assertEqual(self.demo_position("2027-01-03", coverage="partial_x"), None)

    def test_sif_conflict_empty_resolution_and_rank_statuses(self):
        data = xlsx_bytes(F.sif_conflict_empty_sheets())
        preview = self.preview_ok("sif_conflict.xlsx", data, kind="sif")
        self.assertFalse(preview["can_confirm"])
        self.assertEqual(preview["sif_summary"]["deduped_rows"], 1)
        err_codes = [e["code"] for e in preview["errors"]]
        self.assertIn("EMPTY_KEYWORD", err_codes)
        empty_err = [e for e in preview["errors"] if e["code"] == "EMPTY_KEYWORD"][0]
        self.assertEqual((empty_err["row"], empty_err["sheet"]), (3, "历史数据源"))
        self.assertIn("SIF_CONFLICT_UNRESOLVED", err_codes)
        self.assertEqual(len(preview["conflicts"]), 1)
        conflict = preview["conflicts"][0]
        self.assertEqual(conflict["id"], "C1")
        self.assertEqual([r["src_row"] for r in conflict["rows"]], [2, 4, 5])
        self.assertFalse(conflict["resolved"])
        self.assertIn("RANK_INVALID", [w["code"] for w in preview["warnings"]])
        blocked = self.confirm_raw(preview["preview_id"], {"revision": 1, "idempotency_key": "conf"})
        self.assertEqual(blocked.status, 422)
        # 无效冲突选择 → 重新校验给出错误
        bad = self.patch_preview(preview["preview_id"], {"revision": 1, "drop_rows": [3], "conflict_resolutions": {"C1": 99}})
        self.assertEqual(bad.status, 200)
        bad_pv = bad.json()
        self.assertEqual(bad_pv["revision"], 2)
        self.assertFalse(bad_pv["can_confirm"])
        self.assertIn("CONFLICT_RESOLUTION_INVALID", [e["code"] for e in bad_pv["errors"]])
        self.assertIn("SIF_CONFLICT_UNRESOLVED", [e["code"] for e in bad_pv["errors"]])
        # 正确选择保留第 2 行
        fixed = self.patch_preview(
            preview["preview_id"], {"revision": 2, "drop_rows": [3], "conflict_resolutions": {"C1": 2}}
        )
        self.assertEqual(fixed.status, 200, fixed.text)
        pv_fixed = fixed.json()
        self.assertEqual(pv_fixed["revision"], 3)
        self.assertTrue(pv_fixed["can_confirm"], pv_fixed.get("errors"))
        self.assertEqual(pv_fixed["errors"], [])
        self.assertEqual(pv_fixed["conflicts"][0]["resolved_row"], 2)
        self.assertTrue(pv_fixed["conflicts"][0]["resolved"])
        job = self.confirm_ok(preview["preview_id"], pv_fixed["revision"], "conf-resolved")
        rows = self.db_query(
            "SELECT s.term, s.variant, s.position, s.status, s.src_row FROM rank_day s JOIN snapshot sn ON sn.id = s.snap "
            "WHERE sn.batch_id = ? ORDER BY s.term",
            (job["result_id"],),
        )
        by_term = {r["term"]: r for r in rows}
        self.assertEqual((by_term["conflict term"]["position"], by_term["conflict term"]["src_row"]), (10, 2))
        self.assertEqual(by_term["dup term"]["position"], 7)
        self.assertEqual(by_term["blank term"]["status"], "blank")
        self.assertEqual(by_term["dash term"]["status"], "dash")
        self.assertEqual(by_term["zero term"]["status"], "zero")
        self.assertEqual(by_term["invalid term"]["status"], "invalid")
        self.assertEqual(by_term["notindexed term"]["status"], "not_indexed")
        for status_term in ("blank term", "dash term", "zero term", "invalid term", "notindexed term"):
            self.assertIsNone(by_term[status_term]["position"])
        self.assertEqual(len(rows), 7)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day WHERE src_row = 3")["n"], 0)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day WHERE src_row = 5")["n"], 0)

    def test_sif_nodate_patch_and_multi_missing_date(self):
        # 无日期单日文件：需界面补日期
        preview = self.preview_ok("sif_nodate.xlsx", xlsx_bytes(F.sif_nodate_sheets()), kind="sif")
        self.assertFalse(preview["can_confirm"])
        self.assertIn("DATE_MISSING", [e["code"] for e in preview["errors"]])
        self.assertTrue(preview["day_range"]["needs_confirm"])
        patched = self.patch_preview(preview["preview_id"], {"revision": 1, "day_range": {"start_day": "2027-01-03"}})
        self.assertEqual(patched.status, 200, patched.text)
        pv2 = patched.json()
        self.assertEqual(pv2["revision"], 2)
        self.assertTrue(pv2["can_confirm"], pv2.get("errors"))
        self.assertEqual(pv2["day_range"]["date_source"], "user")
        self.assertEqual(pv2["day_range"]["start_day"], "2027-01-03")
        self.assertIn("DATE_ASSUMED_SINGLE", [w["code"] for w in pv2["warnings"]])
        job = self.confirm_ok(preview["preview_id"], 2, "nodate-ok")
        snap = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (job["result_id"],))
        self.assertEqual((snap["start_day"], snap["end_day"], snap["days"]), ("2027-01-03", "2027-01-03", 1))
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day WHERE snap = ?", (snap["id"],))["n"], 2)

        # 多日文件个别行缺日期：报错定位行，禁止整批套同一天（PATCH 补日期也不放行）
        preview_mm = self.preview_ok("sif_mm.xlsx", xlsx_bytes(F.sif_multi_missing_date_sheets()), kind="sif")
        self.assertFalse(preview_mm["can_confirm"])
        err = [e for e in preview_mm["errors"] if e["code"] == "DATE_MISSING_ROW"]
        self.assertTrue(err)
        self.assertEqual(err[0]["rows"], [4])
        self.assertEqual(err[0]["sheet"], "历史数据源")
        self.assertTrue(preview_mm["day_range"]["needs_confirm"])
        patched_mm = self.patch_preview(preview_mm["preview_id"], {"revision": 1, "day_range": {"start_day": "2027-01-03"}}).json()
        self.assertFalse(patched_mm["can_confirm"])
        self.assertIn("DATE_MISSING_ROW", [e["code"] for e in patched_mm["errors"]])
        blocked = self.confirm_raw(preview_mm["preview_id"], {"revision": patched_mm["revision"], "idempotency_key": "mm"})
        self.assertEqual(blocked.status, 422)

    def test_sif_multi_product_split(self):
        preview = self.preview_ok(
            "sif_multi_product.xlsx", xlsx_bytes(F.sif_multi_product_sheets()), kind="sif", fields={"product": ""}
        )
        self.assertTrue(preview["can_confirm"], preview.get("errors"))
        prods = {p["product_code"]: p["rows"] for p in preview["products"]}
        self.assertEqual(prods, {"DEMO02": 2, "DEMO01": 1})
        self.assertEqual(preview["sif_summary"]["dates"], ["2027-01-03"])
        self.assertEqual(preview["sif_summary"]["keywords"], 2)
        job = self.confirm_ok(preview["preview_id"], preview["revision"], "sif-mp")
        snaps = self.db_query(
            "SELECT sn.id, sc.product FROM snapshot sn JOIN scope sc ON sc.id = sn.scope_id WHERE sn.batch_id = ? ORDER BY sc.product",
            (job["result_id"],),
        )
        self.assertEqual([s["product"] for s in snaps], ["DEMO01", "DEMO02"])
        counts = {
            r["product"]: r["n"]
            for r in self.db_query(
                "SELECT sc.product, COUNT(*) AS n FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap JOIN scope sc ON sc.id = sn.scope_id "
                "WHERE sn.batch_id = ? GROUP BY sc.product",
                (job["result_id"],),
            )
        }
        self.assertEqual(counts, {"DEMO01": 1, "DEMO02": 2})
        positions = self.db_query(
            "SELECT sc.product, rd.term, rd.position FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap "
            "JOIN scope sc ON sc.id = sn.scope_id WHERE sn.batch_id = ? ORDER BY sc.product, rd.term",
            (job["result_id"],),
        )
        self.assertEqual([(p["product"], p["term"], p["position"]) for p in positions], [
            ("DEMO01", "demo term", 18),
            ("DEMO02", "demo term", 40),
            ("DEMO02", "other term", 20),
        ])
        # 两款产品 demo term 隔离：各存各的范围
        self.assertEqual(self.db_one("SELECT product FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap JOIN scope sc ON sc.id = sn.scope_id WHERE rd.term = 'demo term' AND rd.position = 18")["product"], "DEMO01")

    def test_sif_mapping_field_map_and_profile_reuse(self):
        raw_data = xlsx_bytes(F.sif_raw_custom_sheets())
        preview = self.preview_ok("sif_raw_export.xlsx", raw_data, kind="sif")
        self.assertEqual(preview["file"]["detected_template"], "sif_raw")
        self.assertEqual(preview["file"]["sheet_name"], "导出")
        self.assertFalse(preview["can_confirm"])
        miss = [(e["code"], e.get("field")) for e in preview["errors"] if e["code"] == "MISSING_HEADER"]
        self.assertEqual(set(miss), {("MISSING_HEADER", "关键词"), ("MISSING_HEADER", "自然排名")})
        # 人工表头映射：term→单词，rank→排名x
        patched = self.patch_preview(
            preview["preview_id"],
            {"revision": preview["revision"], "mapping": {"field_map": {"term": "单词", "rank": "排名x"}}},
        )
        self.assertEqual(patched.status, 200, patched.text)
        pv2 = patched.json()
        self.assertTrue(pv2["can_confirm"], pv2.get("errors"))
        self.assertEqual(pv2["mapping"]["source"], "user")
        self.assertEqual(pv2["mapping"]["field_map"]["term"], "单词")
        self.assertEqual(pv2["mapping"]["field_map"]["rank"], "排名x")
        self.assertEqual(pv2["products"][0]["product_code"], "DEMO01")
        job = self.confirm_ok(preview["preview_id"], pv2["revision"], "sif-raw-1")
        row = self.db_one("SELECT * FROM rank_day WHERE term = 'mapped term'")
        self.assertEqual((row["label"], row["position"], row["status"], row["variant"]), ("Mapped Term", 22, "ranked", "B0MAP00001"))
        self.assertEqual(row["detail"], "第22名")
        # 映射配置已保存；再次上传同结构文件自动复用 profile
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM mapping_profile WHERE kind = 'sif'")["n"], 1)
        preview_again = self.preview_ok("sif_raw_export.xlsx", raw_data, kind="sif")
        self.assertEqual(preview_again["mapping"]["source"], "profile")
        self.assertTrue(preview_again["mapping"]["profile_id"])
        self.assertTrue(preview_again["can_confirm"], preview_again.get("errors"))
        self.assertTrue(preview_again["duplicate"]["is_duplicate_file"])
        self.assertEqual(preview_again["duplicate"]["same_file_batch_id"], job["result_id"])
        # 模板变化（同工作表名不同表头）：触发重新确认提示，不复用旧映射
        # 先确认一份 历史数据源 基准，建立该工作表的映射配置（与上一步 raw 数据重叠 01-03，选择覆盖）
        self.import_sif(
            "sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), "sif-hist-profile", choice="override"
        )
        changed = self.preview_ok(
            "sif_changed.xlsx", xlsx_bytes(F.sif_history_with_name_change()), kind="sif", fields={"attribution": ""}
        )
        self.assertIn("TEMPLATE_CHANGED", [w["code"] for w in changed["warnings"]])
        self.assertNotEqual(changed["mapping"].get("profile_id"), preview_again["mapping"].get("profile_id"))

    def active_rows_by_day(self):
        rows = self.db_query(
            "SELECT sn.start_day AS day, rd.term, rd.variant, rd.position FROM rank_day rd "
            "JOIN snapshot sn ON sn.id = rd.snap WHERE sn.active = 1 AND sn.series = 'sif'"
        )
        out = {}
        for row in rows:
            out.setdefault(row["day"], {})[(row["term"], row["variant"])] = row["position"]
        return out

    def test_sif_multiday_append_default_override_merge_and_revoke(self):
        data3 = xlsx_bytes(F.sif_history_3d_sheets())
        batch1, _prev3 = self.import_sif("sif_history_3d.xlsx", data3, "sif-3d")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 3)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day")["n"], 12)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")

        data4 = xlsx_bytes(F.sif_history_4d_sheets())
        self.assertNotEqual(sha256_bytes(data4), sha256_bytes(data3))  # 文件哈希变化
        preview = self.preview_ok("sif_history_4d.xlsx", data4, kind="sif")
        self.assertEqual(preview["errors"], [])
        self.assertTrue(preview["can_confirm"], preview.get("errors"))
        self.assertEqual(preview["sif_summary"]["dates"], F.SIF_3D_DAYS + [F.SIF_4D_DAY])
        self.assertEqual(preview["products"][0]["rows"], 13)
        dup = preview["duplicate"]
        self.assertFalse(dup["is_duplicate_file"])  # 哈希变化，不是同一文件
        self.assertTrue(dup["same_window_exists"])  # 前 3 天窗口已存在
        self.assertEqual(dup["default_action"], "override")  # 含新日期/新增变化行，默认不得整批跳过
        self.assertTrue(dup.get("has_changes"))
        self.assertEqual(len(dup["same_window_versions"]), 3)
        delta = preview["conflict"]["delta"]
        self.assertEqual(
            (delta["added"], delta["changed"], delta["removed"], delta["retained"], delta["unchanged"]),
            (4, 1, 0, 3, 8),
        )
        # 明确选择 override 确认：4 天均生效
        job = self.confirm_ok(preview["preview_id"], preview["revision"], "sif-4d-override", "override")
        batch2 = job["result_id"]
        self.assertEqual(batch2 != batch1, True)
        active_snaps = self.db_query(
            "SELECT * FROM snapshot WHERE active = 1 AND series = 'sif' ORDER BY start_day"
        )
        self.assertEqual(
            [(s["start_day"], s["batch_id"], s["revision"]) for s in active_snaps],
            [
                ("2027-01-01", batch2, 2),
                ("2027-01-02", batch2, 2),
                ("2027-01-03", batch2, 2),
                ("2027-01-04", batch2, 1),
            ],
        )
        # 前 3 天原有未覆盖词/子体保留（01-03 仅传入 demo term，其余词合并保留）
        active = self.active_rows_by_day()
        self.assertEqual(set(active), {"2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04"})
        self.assertEqual(active["2027-01-01"][("demo term", F.SIF_DEMO_VARIANT)], 22)
        self.assertEqual(active["2027-01-01"][("variant term", "B0VAR00001")], 9)
        self.assertEqual(active["2027-01-01"][("variant term", "B0VAR00002")], 16)
        self.assertEqual(active["2027-01-01"][("sif only term", "B0ONLY0001")], 51)
        self.assertEqual(active["2027-01-02"][("demo term", F.SIF_DEMO_VARIANT)], 20)
        # 01-03：demo term 修正为 16；未覆盖的子体 A/B 与 only 词仍保留
        self.assertEqual(
            active["2027-01-03"],
            {
                ("demo term", F.SIF_DEMO_VARIANT): 16,
                ("variant term", "B0VAR00001"): 7,
                ("variant term", "B0VAR00002"): 14,
                ("sif only term", "B0ONLY0001"): 49,
            },
        )
        # 新日期 01-04 全天写入
        self.assertEqual(
            active["2027-01-04"],
            {
                ("demo term", F.SIF_DEMO_VARIANT): 17,
                ("variant term", "B0VAR00001"): 4,
                ("variant term", "B0VAR00002"): 11,
                ("sif only term", "B0ONLY0001"): 46,
            },
        )
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day")["n"], 12 + 16)
        # 旧版行仍保留（01-03 旧 rev1 demo term=18）
        old_0103 = self.db_one(
            "SELECT rd.position FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap "
            "WHERE sn.batch_id = ? AND sn.start_day = '2027-01-03' AND rd.term = 'demo term' AND rd.variant = ?",
            (batch1, F.SIF_DEMO_VARIANT),
        )
        self.assertEqual(old_0103["position"], 18)
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "inactive")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch2,))["state"], "active")

        # 撤销新批次：恢复前 3 天旧版本；新日期 01-04 无旧版 → 该日无生效快照
        impact = self.api("GET", f"/api/v1/batches/{batch2}/impact").json()
        self.assertEqual(len(impact["will_revoke"]), 4)
        self.assertEqual(
            sorted((r["start_day"], r["revision"], r["batch_id"]) for r in impact["restores"]),
            [("2027-01-01", 1, batch1), ("2027-01-02", 1, batch1), ("2027-01-03", 1, batch1)],
        )
        self.assertEqual(impact["affected"]["days"], F.SIF_3D_DAYS + [F.SIF_4D_DAY])
        self.assertIn("NO_PREVIOUS_VERSION", [w["code"] for w in impact["warnings"]])
        revoked = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "sif-4d-rv", "confirm": True}
        )
        self.assertEqual(revoked.status, 200, revoked.text)
        self.assertEqual(revoked.json()["batch"]["state"], "revoked")
        self.assertEqual(self.db_one("SELECT state FROM batch WHERE id = ?", (batch1,))["state"], "active")
        restored_snaps = self.db_query("SELECT start_day, batch_id FROM snapshot WHERE active = 1 AND series = 'sif' ORDER BY start_day")
        self.assertEqual(
            [(s["start_day"], s["batch_id"]) for s in restored_snaps],
            [("2027-01-01", batch1), ("2027-01-02", batch1), ("2027-01-03", batch1)],
        )
        restored = self.active_rows_by_day()
        self.assertEqual(set(restored), {"2027-01-01", "2027-01-02", "2027-01-03"})
        self.assertEqual(restored["2027-01-03"][("demo term", F.SIF_DEMO_VARIANT)], 18)
        self.assertEqual(restored["2027-01-03"][("variant term", "B0VAR00001")], 7)
        self.assertEqual(restored["2027-01-03"][("variant term", "B0VAR00002")], 14)
        self.assertEqual(restored["2027-01-03"][("sif only term", "B0ONLY0001")], 49)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM rank_day rd JOIN snapshot sn ON sn.id = rd.snap WHERE sn.active = 1")["n"], 12)
        # 二次撤销 409 不继续回退
        again = self.api(
            "POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": "sif-4d-rv-2", "confirm": True}
        )
        self.assertEqual(again.status, 409)
        self.assertEqual(again.json()["error"]["code"], "batch_already_revoked")

    def test_sif_confirm_default_follows_preview_default_action(self):
        data3 = xlsx_bytes(F.sif_history_3d_sheets())
        batch1, _ = self.import_sif("sif_history_3d.xlsx", data3, "sif-3d-default")
        # 完全重复（同哈希同口径、无新增/变化行）→ 默认 skip
        dup_preview = self.preview_ok("sif_history_3d.xlsx", data3, kind="sif")
        dup = dup_preview["duplicate"]
        self.assertTrue(dup["is_duplicate_file"])
        self.assertTrue(dup["same_window_exists"])
        self.assertEqual(dup["default_action"], "skip")
        self.assertFalse(dup.get("has_changes"))
        self.assertEqual(
            (dup_preview["conflict"]["delta"]["added"], dup_preview["conflict"]["delta"]["changed"]), (0, 0)
        )
        # 确认请求不显式带 conflict_choice → 跟随预览默认动作 skip，不新增数据
        resp = self.confirm_raw(
            dup_preview["preview_id"], {"revision": dup_preview["revision"], "idempotency_key": "sif-3d-dup-default"}
        )
        self.assertEqual(resp.status, 202)
        skipped = self.wait_job(resp.json()["job_id"])
        self.assertEqual(skipped["state"], "ready", skipped.get("error"))
        self.assertEqual(skipped["result_id"], batch1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1")["n"], 3)

        # 含新日期/新增变化行 → 预览默认 override；确认请求不带 conflict_choice 也按 override 合并
        data4 = xlsx_bytes(F.sif_history_4d_sheets())
        preview = self.preview_ok("sif_history_4d.xlsx", data4, kind="sif")
        self.assertEqual(preview["duplicate"]["default_action"], "override")
        resp2 = self.confirm_raw(
            preview["preview_id"], {"revision": preview["revision"], "idempotency_key": "sif-4d-default-choice"}
        )
        self.assertEqual(resp2.status, 202)
        job = self.wait_job(resp2.json()["job_id"])
        self.assertEqual(job["state"], "ready", job.get("error"))
        self.assertTrue(job["result_id"])
        active_days = [s["start_day"] for s in self.db_query("SELECT start_day FROM snapshot WHERE active = 1 AND series = 'sif' ORDER BY start_day")]
        self.assertEqual(active_days, F.SIF_3D_DAYS + [F.SIF_4D_DAY])
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot WHERE active = 1 AND series = 'sif'")["n"], 4)
        active = self.active_rows_by_day()
        self.assertEqual(active["2027-01-03"][("demo term", F.SIF_DEMO_VARIANT)], 16)
        self.assertEqual(active["2027-01-03"][("variant term", "B0VAR00002")], 14)  # 未覆盖子体保留
        self.assertEqual(active["2027-01-04"][("demo term", F.SIF_DEMO_VARIANT)], 17)

    def test_failure_rollback_keeps_previous_version_and_reusable_T12(self):
        base_data = xlsx_bytes(F.ads_s1_sheets())
        batch1, _ = self.import_ads("ads_S1.xlsx", base_data, "base-ok")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)
        before_files = sorted(p.name for p in self.config.sources_dir.iterdir())

        amend_data = xlsx_bytes(F.ads_s1_sheets(amend=True))
        preview = self.preview_ok("ads_S1_amend.xlsx", amend_data, kind="ads")
        self.assertTrue(preview["can_confirm"])
        with mock.patch(
            "aoas_ads.imports.commit._write_event",
            side_effect=RuntimeError("模拟写入失败"),
        ):
            resp = self.confirm_raw(
                preview["preview_id"],
                {"revision": preview["revision"], "idempotency_key": "fail-1", "conflict_choice": "override"},
            )
            self.assertEqual(resp.status, 202)
            job = self.wait_job(resp.json()["job_id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("模拟写入失败", job["error"]["message"])
        # 无半批数据：批次、快照、行均未新增；前一有效版本保留
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM snapshot")["n"], 1)
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM ad_row")["n"], 10)
        active = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual((active["batch_id"], active["revision"]), (batch1, 1))
        kw = self.db_query("SELECT spend_u FROM ad_row WHERE entity='关键词' ORDER BY target_id")
        self.assertEqual([r["spend_u"] for r in kw], [10_000_000, 8_000_000])
        # 失败批次写出的孤立原件已清理，原有效原件仍在
        after_files = sorted(p.name for p in self.config.sources_dir.iterdir())
        self.assertEqual(after_files, before_files)
        # 服务仍可用：修正后重新预览确认成功
        preview2 = self.preview_ok("ads_S1_amend.xlsx", amend_data, kind="ads")
        self.assertTrue(preview2["duplicate"]["same_window_exists"])
        ok_job = self.confirm_ok(preview2["preview_id"], preview2["revision"], "fail-2", "override")
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch")["n"], 2)
        active2 = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual((active2["batch_id"], active2["revision"]), (ok_job["result_id"], 2))
        kw2 = self.db_query("SELECT spend_u FROM ad_row WHERE entity='关键词' AND snap = ? ORDER BY target_id", (active2["id"],))
        self.assertEqual([r["spend_u"] for r in kw2], [12_000_000, 8_000_000])
        # 失败任务产生的 idempotency_key 未占用
        self.assertEqual(self.db_one("SELECT COUNT(*) AS n FROM batch WHERE idempotency_key = 'fail-1'")["n"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
