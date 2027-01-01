# -*- coding: utf-8 -*-
"""T5 独立验收：导入链路 T01–T05、T12 与 SIF 冲突/空关键词提示。

全部通过公开 HTTP 接口 + 真实导入链路（预览/修订/确认/撤销）；数据库仅用于只读事后核对。
合成夹具来源：tests/v4/fixtures（T2）与 acceptance/fixture_builders.py（本任务补充）。
"""
from __future__ import annotations

import http.client
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from base import AcceptanceServerCase, S, F, B, xlsx_bytes  # noqa: E402

DEFAULT_TARGET = dict(S.DEFAULT_FIELDS)


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class TestImportAcceptance(AcceptanceServerCase):
    def test_T01_cancel_then_confirm_then_duplicate_skip(self):
        data = F.ads_s1_xlsx()
        pv = self.preview_ready("ads_S1.xlsx", data, kind="ads")
        # 预览只读：正式表无记录，范围为空
        self.assertEqual(pv["kind"], "ads")
        self.assertEqual(pv["data_rows"], 10)
        self.assertEqual(
            pv["entity_counts"],
            {"广告活动": 2, "广告组": 2, "商品广告": 4, "关键词": 2, "商品定向": 0, "其他": 0},
        )
        dr = pv["day_range"]
        self.assertEqual((dr["start_day"], dr["end_day"], dr["days"]), ("2027-01-03", "2027-01-03", 1))
        self.assertTrue(pv["can_confirm"], pv.get("errors"))
        self.assertFalse(pv["duplicate"]["is_duplicate_file"])
        self.assertEqual(self.db_count("ad_row"), 0)
        self.assertEqual(self.db_count("batch"), 0)
        self.assertEqual(self.db_count("snapshot"), 0)
        self.assertEqual(self.list_scopes(), [])

        # 取消预览：返回 200，预览消失，正式数据仍为空
        cancelled = self.api("POST", f"/api/v1/previews/{pv['preview_id']}/cancel", body={})
        self.assertEqual(cancelled.status, 200, cancelled.text)
        gone = self.api("GET", f"/api/v1/previews/{pv['preview_id']}")
        self.assertEqual(gone.status, 404)
        self.assertEqual(gone.json()["error"]["code"], "PREVIEW_NOT_FOUND")
        self.assertEqual(self.db_count("ad_row"), 0)
        self.assertEqual(self.db_count("batch"), 0)
        self.assertEqual(self.db_count("snapshot"), 0)
        self.assertEqual(self.list_batches()["total"], 0)
        self.assertEqual(self.list_scopes(), [])

        # 再次导入并确认：只有一个有效版本
        res = self.import_file("ads_S1.xlsx", data, kind="ads", key=key("t01-confirm"))
        batch_id = res["batch_id"]
        self.assertTrue(batch_id)
        scopes = self.list_scopes()
        self.assertEqual(len(scopes), 1)
        self.assertEqual((scopes[0]["store"], scopes[0]["market"], scopes[0]["product"], scopes[0]["currency"]),
                         ("DEMO", "US", "DEMO01", "USD"))
        self.assertEqual(scopes[0]["latest_ad_day"], "2027-01-03")
        self.assertEqual(scopes[0]["latest_sif_day"], None)
        batches = self.list_batches()
        self.assertEqual(batches["total"], 1)
        self.assertEqual(batches["items"][0]["id"], batch_id)
        self.assertEqual(batches["items"][0]["state"], "active")
        self.assertEqual(batches["items"][0]["kind"], "ads")
        self.assertEqual(batches["items"][0]["row_count"], 10)
        sn = batches["items"][0]["snapshots"][0]
        self.assertEqual((sn["series"], sn["start_day"], sn["end_day"], sn["days"], sn["revision"], sn["active"]),
                         ("ads", "2027-01-03", "2027-01-03", 1, 1, True))
        ov = self.get_json(f"/api/v1/overview?scope_id={scopes[0]['scope_id']}")
        self.assertEqual(ov["day"], "2027-01-03")
        self.assertEqual(ov["totals"]["spend_u"]["value"], 18_000_000)
        self.assertEqual(ov["totals"]["clicks"]["value"], 30)
        self.assertEqual(self.db_count("ad_row"), 10)

        # 同文件重复预览：默认 skip，不静默重复写入
        pv2 = self.preview_ready("ads_S1.xlsx", data, kind="ads")
        dup = pv2["duplicate"]
        self.assertTrue(dup["is_duplicate_file"])
        self.assertTrue(dup["same_window_exists"])
        self.assertEqual(dup["default_action"], "skip")
        self.assertEqual(dup["same_file_batch_id"], batch_id)
        delta = pv2["conflict"]["delta"]
        self.assertEqual((delta["added"], delta["changed"], delta["removed"], delta["unchanged"]), (0, 0, 0, 10))
        # 确认请求省略 conflict_choice → 跟随预览默认 skip，返回同一批次/不新增花费
        job = self.confirm(pv2["preview_id"], pv2["revision"], choice=None, key=key("t01-dup-default"))
        self.assertEqual(job["result_id"], batch_id)
        self.assertEqual(self.list_batches()["total"], 1)
        self.assertEqual(self.db_count("ad_row"), 10)
        ov2 = self.get_json(f"/api/v1/overview?scope_id={scopes[0]['scope_id']}")
        self.assertEqual(ov2["totals"]["spend_u"]["value"], 18_000_000)
        # 不同幂等键重复确认同文件仍按重复处理，不产生第二批次
        job2 = self.confirm(pv2["preview_id"], pv2["revision"], choice="skip", key=key("t01-dup-other"))
        self.assertEqual(job2["result_id"], batch_id)
        self.assertEqual(self.list_batches()["total"], 1)
        self.assertEqual(self.db_count("ad_row"), 10)
        self.assertEqual(self.db_count("batch"), 1)

    def test_keepalive_connection_after_cancel_preview_remains_usable(self):
        """取消预览（前端发送 JSON 空对象）后，同一 keep-alive 连接的下一请求应正常，不被残留请求体污染。

        当前实现（aoas_ads/api/routes/imports.py POST /previews/{id}/cancel 未读取请求体）在
        同一连接上下一请求会被解析为 ``{}GET`` 返回 501；见验收缺陷 D-02。
        """
        pv = self.preview_ready("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads")
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        try:
            body = json.dumps({}).encode("utf-8")
            conn.request(
                "POST",
                f"/api/v1/previews/{pv['preview_id']}/cancel",
                body=body,
                headers={
                    "X-AOAS-Token": self.server.token,
                    "Content-Type": "application/json; charset=utf-8",
                    "Content-Length": str(len(body)),
                },
            )
            r1 = conn.getresponse()
            r1.read()
            self.assertEqual(r1.status, 200)
            # 同一连接的下一个请求（浏览器 fetch 复用 keep-alive 连接）
            conn.request("GET", "/api/v1/scopes", headers={"X-AOAS-Token": self.server.token})
            r2 = conn.getresponse()
            payload = r2.read().decode("utf-8", errors="replace")
            self.assertEqual(
                r2.status, 200,
                f"取消预览后同一 keep-alive 连接的下一请求失败：{r2.status} {payload[:200]}",
            )
            self.assertEqual(json.loads(payload)["scopes"], [])
            # 继续在同一连接上做备份（POST 带 {} body）与批次查询（GET），均应正常、无 501 污染
            conn.request(
                "POST", "/api/v1/backups", body=body,
                headers={
                    "X-AOAS-Token": self.server.token,
                    "Content-Type": "application/json; charset=utf-8",
                    "Content-Length": str(len(body)),
                },
            )
            r3 = conn.getresponse()
            backup_payload = r3.read().decode("utf-8", errors="replace")
            self.assertEqual(r3.status, 201, f"取消预览后同连接备份失败：{r3.status} {backup_payload[:200]}")
            self.assertEqual(json.loads(backup_payload)["includes"], ["db", "config"])
            conn.request("GET", "/api/v1/batches", headers={"X-AOAS-Token": self.server.token})
            r4 = conn.getresponse()
            batches_payload = r4.read().decode("utf-8", errors="replace")
            self.assertEqual(r4.status, 200, f"取消预览后同连接批次查询失败：{r4.status} {batches_payload[:200]}")
            self.assertEqual(json.loads(batches_payload)["total"], 0)
        finally:
            conn.close()

    def test_T02_same_window_override_revoke_restore_and_second_revoke(self):
        s1 = F.ads_s1_xlsx()
        amend = F.ads_s1_xlsx(amend=True)
        res1 = self.import_file("ads_S1.xlsx", s1, kind="ads", key=key("t02-b1"))
        batch1 = res1["batch_id"]
        scope_id = self.scope("DEMO01")["scope_id"]
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)
        detail = self.get_json(
            f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03"
        )
        spends = {b["campaign_id"]: b["metrics"]["spend_u"]["value"] for b in detail["ads"]["breakdown"]}
        self.assertEqual(spends, {"C1": 10_000_000, "C2": 8_000_000})

        # 同窗口修订（A1 花费 10→12）：预览展示差异并默认 override
        pv = self.preview_ready("ads_S1_amend.xlsx", amend, kind="ads")
        self.assertFalse(pv["duplicate"]["is_duplicate_file"])
        self.assertTrue(pv["duplicate"]["same_window_exists"])
        self.assertEqual(pv["duplicate"]["default_action"], "override")
        self.assertGreater(pv["conflict"]["delta"]["changed"], 0)
        self.assertEqual(pv["conflict"]["delta"]["added"], 0)
        self.assertTrue(pv["can_confirm"])
        # 修订预览（改目标范围同值）使 revision 递增
        patched = self.api("PATCH", f"/api/v1/previews/{pv['preview_id']}",
                           body={"revision": pv["revision"], "target": DEFAULT_TARGET})
        self.assertEqual(patched.status, 200, patched.text)
        pv2 = patched.json()
        self.assertEqual(pv2["revision"], pv["revision"] + 1)
        self.assertTrue(pv2["can_confirm"], pv2.get("errors"))
        # 旧草稿（旧 revision）不能悄悄确认修订值 → 409，不写数据
        stale = self.confirm(pv["preview_id"], pv["revision"], choice="override",
                             key=key("t02-stale"), expect=None)
        self.assertEqual(stale.status, 409)
        self.assertEqual(stale.json()["error"]["code"], "PREVIEW_REVISION_MISMATCH")
        self.assertEqual(self.list_batches()["total"], 1)
        self.assertEqual(self.db_count("ad_row"), 10)
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)

        # 用最新 revision 确认覆盖：关键词花费 18→20
        job2 = self.confirm(pv["preview_id"], pv2["revision"], choice="override", key=key("t02-override"))
        batch2 = job2["result_id"]
        self.assertNotEqual(batch2, batch1)
        self.assertEqual(self.list_batches("state=active")["total"], 1)
        ov = self.get_json(f"/api/v1/overview?scope_id={scope_id}")
        self.assertEqual(ov["totals"]["spend_u"]["value"], 20_000_000)
        detail2 = self.get_json(
            f"/api/v1/keywords/detail?scope_id={scope_id}&term=demo+term&day=2027-01-03"
        )
        spends2 = {b["campaign_id"]: b["metrics"]["spend_u"]["value"] for b in detail2["ads"]["breakdown"]}
        self.assertEqual(spends2, {"C1": 12_000_000, "C2": 8_000_000})
        snap_active = self.db_rows(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series='ads' AND active=1", (scope_id,)
        )
        self.assertEqual(len(snap_active), 1)
        self.assertEqual((snap_active[0]["batch_id"], snap_active[0]["revision"]), (batch2, 2))
        self.assertEqual(self.db_count("ad_row"), 20)  # 旧版本行保留

        # 撤销前影响预览
        impact = self.get_json(f"/api/v1/batches/{batch2}/impact")
        self.assertEqual(impact["state"], "active")
        self.assertEqual(len(impact["will_revoke"]), 1)
        self.assertEqual(impact["will_revoke"][0]["revision"], 2)
        self.assertEqual(len(impact["restores"]), 1)
        self.assertEqual((impact["restores"][0]["batch_id"], impact["restores"][0]["revision"]), (batch1, 1))
        self.assertEqual(impact["affected"]["products"], ["DEMO01"])
        self.assertEqual(impact["affected"]["days"], ["2027-01-03"])
        self.assertEqual(impact["affected"]["exports"], [])
        # 未确认 confirm=true 不允许撤销
        no_confirm = self.api("POST", f"/api/v1/batches/{batch2}/revoke", body={"idempotency_key": key("t02-noconfirm")})
        self.assertEqual(no_confirm.status, 409)
        self.assertEqual(no_confirm.json()["error"]["code"], "CONFIRM_REQUIRED")
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 20_000_000)

        # 撤销：花费 20→18，恢复旧版本
        rv_key = key("t02-rv")
        revoked = self.api("POST", f"/api/v1/batches/{batch2}/revoke",
                           body={"idempotency_key": rv_key, "confirm": True})
        self.assertEqual(revoked.status, 200, revoked.text)
        self.assertTrue(revoked.json()["revoked"])
        self.assertEqual(revoked.json()["batch"]["state"], "revoked")
        self.assertIsNotNone(revoked.json()["batch"]["revoked_at"])
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)
        active_after = self.db_rows(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series='ads' AND active=1", (scope_id,)
        )
        self.assertEqual(len(active_after), 1)
        self.assertEqual((active_after[0]["batch_id"], active_after[0]["revision"]), (batch1, 1))
        self.assertEqual(self.db_count("ad_row"), 20)  # 旧行保留不删
        self.assertEqual(self.list_batches("state=active")["total"], 1)
        self.assertEqual(self.list_batches("state=revoked")["total"], 1)
        # 撤销不改原件
        blobs = {r["blob_key"] for r in self.db_rows("SELECT blob_key FROM batch WHERE id IN (?, ?)", (batch1, batch2))}
        for blob in blobs:
            self.assertTrue((self.config.sources_dir / blob).is_file(), blob)

        # 第二次撤销（不同幂等键）409 且不再回退
        again = self.api("POST", f"/api/v1/batches/{batch2}/revoke",
                         body={"idempotency_key": key("t02-rv2"), "confirm": True})
        self.assertEqual(again.status, 409)
        self.assertEqual(again.json()["error"]["code"], "batch_already_revoked")
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)
        self.assertEqual(self.db_count("snapshot", "active = 1"), 1)
        # 同幂等键重放返回首次撤销结果，不再写事件
        replay = self.api("POST", f"/api/v1/batches/{batch2}/revoke",
                          body={"idempotency_key": rv_key, "confirm": True})
        self.assertEqual(replay.status, 200, replay.text)
        self.assertTrue(replay.json().get("idempotent"))
        self.assertEqual(self.db_count("event", "kind = 'batch_revoke'"), 1)
        self.assertEqual(self.db_count("snapshot", "active = 1"), 1)
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)

    def test_T03_cross_year_window_and_daily_trend(self):
        # 12.28~1.03 跨年候选需确认年份
        pv7 = self.preview_ready(F.ADS_WINDOW_7D_NAME, xlsx_bytes(F.ads_window_7d_sheets()), kind="ads")
        dr = pv7["day_range"]
        self.assertEqual((dr["start_day"], dr["end_day"], dr["days"]), ("2026-12-28", "2027-01-03", 7))
        self.assertEqual(dr["date_source"], "filename")
        self.assertTrue(dr["needs_confirm"])
        self.assertFalse(pv7["can_confirm"])
        self.assertEqual(dr["candidates"], ["2026-12-28~2027-01-03", "2027-12-28~2028-01-03"])
        blocked = self.confirm(pv7["preview_id"], pv7["revision"], key=key("t03-blocked"), expect=422)
        self.assertEqual(self.list_batches()["total"], 0)
        # 确认截止年 2027
        patched = self.api("PATCH", f"/api/v1/previews/{pv7['preview_id']}",
                           body={"revision": pv7["revision"], "confirm_year": 2027})
        self.assertEqual(patched.status, 200, patched.text)
        pv7b = patched.json()
        self.assertEqual((pv7b["day_range"]["start_day"], pv7b["day_range"]["end_day"], pv7b["day_range"]["days"]),
                         ("2026-12-28", "2027-01-03", 7))
        self.assertFalse(pv7b["day_range"]["needs_confirm"])
        self.assertTrue(pv7b["can_confirm"])
        job1 = self.confirm(pv7["preview_id"], pv7b["revision"], key=key("t03-w7"))
        batch7 = job1["result_id"]
        snap7 = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (batch7,))
        self.assertEqual((snap7["start_day"], snap7["end_day"], snap7["days"]), ("2026-12-28", "2027-01-03", 7))

        # 第二个 7 日窗口（截止 1/4）
        pv7c = self.preview_ready(F.ADS_WINDOW_7D_0104_NAME, xlsx_bytes(F.ads_window_7d_sheets(end="2027-01-04")), kind="ads")
        self.assertTrue(pv7c["day_range"]["needs_confirm"])
        patched_c = self.api("PATCH", f"/api/v1/previews/{pv7c['preview_id']}",
                             body={"revision": pv7c["revision"], "confirm_year": 2027})
        self.assertEqual(patched_c.status, 200, patched_c.text)
        pv7d = patched_c.json()
        self.assertEqual((pv7d["day_range"]["start_day"], pv7d["day_range"]["end_day"], pv7d["day_range"]["days"]),
                         ("2026-12-29", "2027-01-04", 7))
        self.assertFalse(pv7d["duplicate"]["same_window_exists"])
        self.assertFalse(pv7d["duplicate"]["is_duplicate_file"])
        job2 = self.confirm(pv7c["preview_id"], pv7d["revision"], key=key("t03-w7b"))
        batch7b = job2["result_id"]
        snap7b = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (batch7b,))
        self.assertEqual((snap7b["start_day"], snap7b["end_day"], snap7b["days"]), ("2026-12-29", "2027-01-04", 7))
        scope_id = self.scope("DEMO01")["scope_id"]
        active7 = self.db_rows(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series='ads' AND active=1 AND days=7 ORDER BY start_day", (scope_id,)
        )
        self.assertEqual([(s["start_day"], s["end_day"]) for s in active7], [("2026-12-28", "2027-01-03"), ("2026-12-29", "2027-01-04")])

        # 再导入单日 2027-01-03（S1）
        res_s1 = self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key=key("t03-s1"))
        single_snap = self.db_one("SELECT * FROM snapshot WHERE batch_id = ?", (res_s1["batch_id"],))
        self.assertEqual((single_snap["start_day"], single_snap["end_day"], single_snap["days"]), ("2027-01-03", "2027-01-03", 1))

        # 两个 7 日窗口各自独立，不相加；窗口长度明确标注
        ov7 = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&window_days=7")
        self.assertEqual((ov7["window"]["start_day"], ov7["window"]["end_day"], ov7["window"]["days"]), ("2026-12-28", "2027-01-03", 7))
        self.assertEqual(ov7["window"]["label"], "7 日窗口")
        self.assertEqual(ov7["layer"], "campaign")
        self.assertEqual(ov7["totals"]["impressions"]["value"], 7000)
        self.assertEqual(ov7["totals"]["clicks"]["value"], 70)
        self.assertEqual(ov7["totals"]["spend_u"]["value"], 70_000_000)
        self.assertEqual(ov7["totals"]["sales_u"]["value"], 140_000_000)
        self.assertEqual(ov7["totals"]["orders"]["value"], 7)
        ov7b = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-04&window_days=7")
        self.assertEqual((ov7b["window"]["start_day"], ov7b["window"]["end_day"]), ("2026-12-29", "2027-01-04"))
        self.assertEqual(ov7b["totals"]["impressions"]["value"], 3000)
        self.assertEqual(ov7b["totals"]["clicks"]["value"], 30)
        self.assertEqual(ov7b["totals"]["spend_u"]["value"], 30_000_000)
        # 不是两个窗口之和（10000/100/100）
        self.assertNotEqual(ov7b["totals"]["impressions"]["value"], 10_000)
        self.assertNotEqual(ov7["totals"]["impressions"]["value"], 10_000)
        self.assertEqual(sum([ov7["totals"]["clicks"]["value"], ov7b["totals"]["clicks"]["value"]]), 100)  # 仅用于证明两者独立

        # 单日与 7 日窗口分开：单日窗口 totals 为 1500/30/18，不是 7 日合计
        ov1 = self.get_json(f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&window_days=1")
        self.assertEqual(ov1["window"]["label"], "单日")
        self.assertEqual(ov1["totals"]["impressions"]["value"], 1500)
        self.assertEqual(ov1["totals"]["clicks"]["value"], 30)
        self.assertEqual(ov1["totals"]["spend_u"]["value"], 18_000_000)
        # 可用窗口列出两个 7 日窗口与单日
        windows = {(w["start_day"], w["end_day"], w["days"]) for w in ov1["available"]["windows"]}
        self.assertIn(("2026-12-28", "2027-01-03", 7), windows)
        self.assertIn(("2026-12-29", "2027-01-04", 7), windows)
        self.assertIn(("2027-01-03", "2027-01-03", 1), windows)
        # 日趋势只用单日快照：不含 7 日总数
        trend = ov1["trend"]
        self.assertEqual(len(trend["x"]), 7)
        self.assertEqual(trend["x"][-1], "2027-01-03")
        clicks_series = trend["ad_metrics"]["clicks"]["values"]
        self.assertEqual(clicks_series[-1], 30)
        self.assertNotIn(70, clicks_series)
        self.assertNotIn(7000, trend["ad_metrics"]["impressions"]["values"])
        self.assertIn("日趋势仅使用单日快照", trend["note"])
        # 不存在的 30 日窗口 → 422 window_unavailable 并给可用窗口
        bad = self.api("GET", f"/api/v1/overview?scope_id={scope_id}&day=2027-01-03&window_days=30")
        self.assertEqual(bad.status, 422)
        err = bad.json()["error"]
        self.assertEqual(err["code"], "window_unavailable")
        self.assertTrue(err["message"])
        self.assertTrue(err["hint"])
        self.assertIn("available_windows", err)
        self.assertTrue(len(err["available_windows"]) >= 2)

    def test_T04_sif_history_repeat_append_fix_revoke(self):
        hist = xlsx_bytes(F.sif_history_sheets())
        res1 = self.import_file("sif_history_7d.xlsx", hist, kind="sif", key=key("t04-hist"))
        batch1 = res1["batch_id"]
        scope_id = self.scope("DEMO01")["scope_id"]
        self.assertEqual(self.scope("DEMO01")["sif_days"], F.SIF_HISTORY_DAYS)
        self.assertEqual(self.scope("DEMO01")["latest_sif_day"], "2027-01-03")
        # 同一天同口径不重复
        self.assertEqual(self.db_count("snapshot", "series='sif' AND active=1"), 6)
        self.assertEqual(self.db_count("rank_day"), 24)
        ranks = self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")
        demo = {r["term"]: r for r in ranks["rows"]}["demo term"]
        self.assertEqual(demo["position"], 18)
        self.assertEqual(demo["compare_position"], 24)
        seven = demo["seven_day"]
        self.assertEqual((seven["best"], seven["worst"], seven["change"], seven["ranked_days"],
                          seven["collected_days"], seven["missing_days"], seven["window_days"]),
                         (18, 43, 25, 5, 6, 1, 7))
        self.assertAlmostEqual(seven["avg"], 30.8)

        # 重复历史：默认 skip 不重复；跳过不新增快照/行
        pv_dup = self.preview_ready("sif_history_7d.xlsx", hist, kind="sif")
        self.assertTrue(pv_dup["duplicate"]["is_duplicate_file"])
        self.assertEqual(pv_dup["duplicate"]["same_file_batch_id"], batch1)
        self.assertEqual(pv_dup["conflict"]["delta"]["added"], 0)
        self.assertEqual(pv_dup["conflict"]["delta"]["changed"], 0)
        job_skip = self.confirm(pv_dup["preview_id"], pv_dup["revision"], choice="skip", key=key("t04-skip"))
        self.assertEqual(job_skip["result_id"], batch1)
        self.assertEqual(self.list_batches()["total"], 1)
        self.assertEqual(self.db_count("snapshot"), 6)
        self.assertEqual(self.db_count("rank_day"), 24)

        # 追加一天 2027-01-04：只新增该日，旧日期不变
        res_day = self.import_file("sif_2027-01-04.xlsx", xlsx_bytes(F.sif_day_0104_sheets()), kind="sif", key=key("t04-day"))
        self.assertFalse(res_day["preview"]["duplicate"]["is_duplicate_file"])
        self.assertEqual(self.scope("DEMO01")["sif_days"],
                         ["2026-12-28", "2026-12-29", "2026-12-30", "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04"])
        r0104 = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-04")["rows"]}
        self.assertEqual(r0104["demo term"]["position"], 17)
        self.assertEqual(r0104["variant term"]["position"], 3)  # 子体最优（A=3,B=10）
        r0103_after_day = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")["rows"]}
        self.assertEqual(r0103_after_day["demo term"]["position"], 18)

        # 同日修正一词 + 新增一词：override 合并为新版本，未覆盖词/子体保留
        fix = xlsx_bytes(F.sif_fix_0103_sheets())
        pv_fix = self.preview_ready("sif_2027-01-03_fix.xlsx", fix, kind="sif")
        self.assertFalse(pv_fix["duplicate"]["is_duplicate_file"])
        self.assertTrue(pv_fix["duplicate"]["same_window_exists"])
        self.assertEqual(pv_fix["duplicate"]["default_action"], "override")
        self.assertEqual(pv_fix["conflict"]["delta"]["added"], 1)    # new sif term
        self.assertEqual(pv_fix["conflict"]["delta"]["changed"], 1)  # demo term 18→16
        self.assertEqual(pv_fix["conflict"]["delta"]["removed"], 0)
        self.assertEqual(pv_fix["conflict"]["delta"]["retained"], 3)  # variant A/B、sif only term 保留
        self.assertTrue(pv_fix["can_confirm"], pv_fix.get("errors"))
        job_fix = self.confirm(pv_fix["preview_id"], pv_fix["revision"], choice="override", key=key("t04-fix"))
        batch2 = job_fix["result_id"]
        r0103_fix = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")["rows"]}
        self.assertEqual(r0103_fix["demo term"]["position"], 16)
        self.assertEqual(r0103_fix["new sif term"]["position"], 9)
        self.assertEqual(r0103_fix["variant term"]["position"], 4)
        self.assertEqual(r0103_fix["variant term"]["variant_count"], 2)
        self.assertEqual(r0103_fix["sif only term"]["position"], 46)
        snap0103 = self.db_rows("SELECT * FROM snapshot WHERE series='sif' AND start_day='2027-01-03' ORDER BY revision")
        self.assertEqual([(s["revision"], s["active"], s["batch_id"]) for s in snap0103], [(1, 0, batch1), (2, 1, batch2)])
        old_rows = self.db_one("SELECT position FROM rank_day WHERE snap = ? AND term = 'demo term'", (snap0103[0]["id"],))
        self.assertEqual(old_rows["position"], 18)  # 旧版本行保留

        # 撤销修正批次：恢复前一值 18，新增词消失，其他日期不受影响
        impact = self.get_json(f"/api/v1/batches/{batch2}/impact")
        self.assertEqual(len(impact["will_revoke"]), 1)
        self.assertEqual((impact["will_revoke"][0]["revision"], impact["will_revoke"][0]["start_day"]), (2, "2027-01-03"))
        self.assertEqual(len(impact["restores"]), 1)
        self.assertEqual((impact["restores"][0]["revision"], impact["restores"][0]["batch_id"]), (1, batch1))
        rv = self.api("POST", f"/api/v1/batches/{batch2}/revoke",
                      body={"idempotency_key": key("t04-rv"), "confirm": True})
        self.assertEqual(rv.status, 200, rv.text)
        r0103_back = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")["rows"]}
        self.assertEqual(r0103_back["demo term"]["position"], 18)
        self.assertNotIn("new sif term", r0103_back)
        self.assertEqual(r0103_back["variant term"]["position"], 4)
        self.assertEqual(self.db_count("snapshot", "series='sif' AND active=1"), 7)  # 6 天历史 + 01-04
        self.assertEqual(self.db_count("snapshot", "series='sif' AND start_day='2027-01-03' AND active=1"), 1)
        # 01-04 追加日期仍生效
        r0104_after = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-04")["rows"]}
        self.assertEqual(r0104_after["demo term"]["position"], 17)
        # 第二次撤销 409 且不再回退
        again = self.api("POST", f"/api/v1/batches/{batch2}/revoke",
                         body={"idempotency_key": key("t04-rv2"), "confirm": True})
        self.assertEqual(again.status, 409)
        self.assertEqual(again.json()["error"]["code"], "batch_already_revoked")
        self.assertEqual({r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")["rows"]}["demo term"]["position"], 18)

    def test_T04_sif_conflict_and_empty_keyword_row_numbers(self):
        data = xlsx_bytes(B.conflict_with_empty_keyword_sif_sheets())
        pv = self.preview_ready("sif_conflict_empty.xlsx", data, kind="sif")
        self.assertFalse(pv["can_confirm"])
        codes = [e["code"] for e in pv["errors"]]
        self.assertIn("EMPTY_KEYWORD", codes)
        self.assertIn("SIF_CONFLICT_UNRESOLVED", codes)
        empty = [e for e in pv["errors"] if e["code"] == "EMPTY_KEYWORD"][0]
        self.assertEqual((empty["sheet"], empty["row"]), ("历史数据源", 3))
        self.assertIn("关键词", empty["message"])
        self.assertTrue(empty.get("hint"))
        # 冲突行号中文定位
        self.assertEqual(len(pv["conflicts"]), 1)
        conflict = pv["conflicts"][0]
        self.assertEqual(conflict["id"], "C1")
        self.assertEqual([r["src_row"] for r in conflict["rows"]], [2, 4])
        self.assertFalse(conflict["resolved"])
        # 未解决时确认被拒（422），不写正式数据
        blocked = self.confirm(pv["preview_id"], pv["revision"], key=key("t04-conf-blocked"), expect=None)
        self.assertEqual(blocked.status, 422)
        self.assertEqual(self.list_batches()["total"], 0)
        # 指定丢弃第 3 行（空关键词）并保留冲突第 2 行 → revision 递增、可确认
        patched = self.api("PATCH", f"/api/v1/previews/{pv['preview_id']}", body={
            "revision": pv["revision"], "drop_rows": [3], "conflict_resolutions": {"C1": 2},
        })
        self.assertEqual(patched.status, 200, patched.text)
        pv2 = patched.json()
        self.assertEqual(pv2["revision"], pv["revision"] + 1)
        self.assertTrue(pv2["can_confirm"], pv2.get("errors"))
        self.assertEqual(pv2["errors"], [])
        self.assertTrue(pv2["conflicts"][0]["resolved"])
        self.assertEqual(pv2["conflicts"][0]["resolved_row"], 2)
        job = self.confirm(pv["preview_id"], pv2["revision"], key=key("t04-conf-ok"))
        scope_id = self.scope("DEMO01")["scope_id"]
        rows = {r["term"]: r for r in self.get_json(f"/api/v1/ranks?scope_id={scope_id}&day=2027-01-03")["rows"]}
        self.assertEqual(set(rows), {"conflict term", "keep term"})
        self.assertEqual(rows["conflict term"]["position"], 10)  # 保留第 2 行
        self.assertEqual(rows["keep term"]["position"], 7)
        # 被丢弃的空关键词行与冲突第 4 行未落库
        mat = self.db_rows("SELECT src_row, term, position FROM rank_day ORDER BY src_row")
        self.assertEqual([(r["src_row"], r["term"], r["position"]) for r in mat],
                         [(2, "conflict term", 10), (5, "keep term", 7)])
        self.assertEqual(self.db_count("rank_day", "src_row IN (3, 4)"), 0)

    def test_T05_scope_isolation_product_conflict_currency(self):
        data = xlsx_bytes(F.ads_scope_isolation_sheets())
        pv = self.preview_ready("ads_scope.xlsx", data, kind="ads")
        prods = {p["product_code"]: p for p in pv["products"]}
        self.assertEqual(set(prods), {"DEMO01", "DEMO02", "未识别"})
        self.assertEqual((prods["DEMO01"]["rows"], prods["DEMO02"]["rows"], prods["未识别"]["rows"]), (10, 10, 5))
        self.assertEqual(prods["DEMO02"]["corrected_rows"], 5)
        self.assertEqual(prods["DEMO02"]["corrections"][0]["basis"], "SKU前缀严格多数")
        self.assertEqual(prods["DEMO02"]["corrections"][0]["to"], "DEMO02")
        # 产品冲突单列且不复制花费
        self.assertEqual(len(pv["product_conflicts"]), 1)
        pc = pv["product_conflicts"][0]
        self.assertEqual((pc["campaign_id"], pc["parsed_product"], pc["sku_product"]), ("C9", "DEMO01", "DEMO02"))
        warn_codes = [w["code"] for w in pv["warnings"]]
        self.assertIn("PRODUCT_CONFLICT", warn_codes)
        self.assertIn("UNKNOWN_PRODUCT", warn_codes)
        self.assertTrue(pv["can_confirm"], pv.get("errors"))
        batch_us = self.import_file("ads_scope.xlsx", data, kind="ads", key=key("t05-us"))["batch_id"]
        scopes = self.list_scopes()
        us = {s["product"]: s for s in scopes if s["market"] == "US"}
        self.assertEqual(set(us), {"DEMO01", "DEMO02", "未识别"})
        self.assertTrue(all(s["store"] == "DEMO" and s["currency"] == "USD" for s in us.values()))
        self.assertEqual(len({s["scope_id"] for s in us.values()}), 3)
        # 各范围汇总隔离且不复制花费：DEMO01=13、DEMO02=7、未识别=1，总计 21
        totals = {}
        for product, item in us.items():
            ov = self.get_json(f"/api/v1/overview?scope_id={item['scope_id']}")
            totals[product] = ov["totals"]["spend_u"]["value"]
            self.assertEqual(ov["layer"], "campaign")
            self.assertEqual(ov["scope"]["product"], product)
        self.assertEqual(totals, {"DEMO01": 13_000_000, "DEMO02": 7_000_000, "未识别": 1_000_000})
        self.assertEqual(sum(totals.values()), 21_000_000)
        # 同名词跨产品隔离：demo term 在 DEMO01 只显示本范围广告（关键词行 10+3=13，不含 SKU 行与其它产品）
        kw01 = {r["term"]: r for r in self.get_json(f"/api/v1/keywords?scope_id={us['DEMO01']['scope_id']}&day=2027-01-03")["rows"]}
        self.assertEqual(set(kw01), {"demo term"})
        self.assertEqual(kw01["demo term"]["ads"]["spend_u"]["value"], 13_000_000)
        self.assertEqual(kw01["demo term"]["match_types"], ["精准", "广泛"])
        self.assertEqual(kw01["demo term"]["ads"]["clicks"]["value"], 26)
        kw02 = {r["term"]: r for r in self.get_json(f"/api/v1/keywords?scope_id={us['DEMO02']['scope_id']}&day=2027-01-03")["rows"]}
        self.assertEqual(set(kw02), {"demo term"})
        self.assertEqual(kw02["demo term"]["ads"]["spend_u"]["value"], 7_000_000)
        kw_un = {r["term"]: r for r in self.get_json(f"/api/v1/keywords?scope_id={us['未识别']['scope_id']}&day=2027-01-03")["rows"]}
        self.assertEqual(set(kw_un), {"unknown term"})
        # SKU 不重复分摊：DEMO01 关键词汇总花费 13M 只来自 2 条关键词行（非 4 条 SKU 或活动层相加）；DB 行数 25
        self.assertEqual(self.db_count("ad_row"), 25)
        self.assertEqual(self.db_count("ad_row", "entity='关键词'"), 5)
        self.assertEqual(self.db_count("ad_row", "entity='商品广告'"), 10)

        # 第二站点 UK + 币种未提供：独立范围，币种保持未验证（""），不猜币种/不换汇
        pv_uk = self.preview_ready("ads_scope.xlsx", data, kind="ads", fields={"market": "UK", "currency": ""})
        self.assertIn("CURRENCY_UNKNOWN", [w["code"] for w in pv_uk["warnings"]])
        self.assertEqual(pv_uk["target"]["currency"], "")
        self.assertTrue(pv_uk["can_confirm"], pv_uk.get("errors"))
        batch_uk = self.confirm(pv_uk["preview_id"], pv_uk["revision"], key=key("t05-uk"))["result_id"]
        scopes2 = self.list_scopes()
        self.assertEqual(len(scopes2), 6)
        uk = {s["product"]: s for s in scopes2 if s["market"] == "UK"}
        self.assertEqual(set(uk), {"DEMO01", "DEMO02", "未识别"})
        self.assertTrue(all(s["currency"] == "" for s in uk.values()))
        self.assertTrue(all(s["scope_id"] not in {x["scope_id"] for x in us.values()} for s in uk.values()))
        ov_uk = self.get_json(f"/api/v1/overview?scope_id={uk['DEMO01']['scope_id']}")
        self.assertEqual(ov_uk["scope"]["currency"], "")
        self.assertEqual(ov_uk["scope"]["market"], "UK")
        self.assertEqual(ov_uk["totals"]["spend_u"]["value"], 13_000_000)  # 独立一份，不与 US 合并
        # US/UK 各自保持 21M 总花费，未跨站点复制或合并；没有跨币种聚合接口字段
        us_total = sum(
            self.get_json(f"/api/v1/overview?scope_id={s['scope_id']}")["totals"]["spend_u"]["value"]
            for s in scopes2 if s["market"] == "US"
        )
        uk_total = sum(
            self.get_json(f"/api/v1/overview?scope_id={s['scope_id']}")["totals"]["spend_u"]["value"]
            for s in scopes2 if s["market"] == "UK"
        )
        self.assertEqual((us_total, uk_total), (21_000_000, 21_000_000))

    def test_T12_failure_rollback_keeps_previous_version_and_reusable(self):
        base = F.ads_s1_xlsx()
        res1 = self.import_file("ads_S1.xlsx", base, kind="ads", key=key("t12-base"))
        batch1 = res1["batch_id"]
        scope_id = self.scope("DEMO01")["scope_id"]
        self.assertEqual(self.db_count("ad_row"), 10)
        before_files = sorted(p.name for p in self.config.sources_dir.iterdir())

        amend = F.ads_s1_xlsx(amend=True)
        pv = self.preview_ready("ads_S1_amend.xlsx", amend, kind="ads")
        self.assertTrue(pv["can_confirm"])
        with mock.patch("aoas_ads.imports.commit._write_event", side_effect=RuntimeError("模拟写入失败")):
            resp = self.api("POST", f"/api/v1/previews/{pv['preview_id']}/confirm", body={
                "revision": pv["revision"], "idempotency_key": key("t12-fail"), "conflict_choice": "override",
            })
            self.assertEqual(resp.status, 202, resp.text)
            job = S.wait_job(self.server.port, self.server.token, resp.json()["job_id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("模拟写入失败", job["error"]["message"])
        # 无半批有效数据：批次/快照/行不新增；旧有效版本与原件仍在
        self.assertEqual(self.db_count("batch"), 1)
        self.assertEqual(self.db_count("snapshot"), 1)
        self.assertEqual(self.db_count("ad_row"), 10)
        active = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual((active["batch_id"], active["revision"]), (batch1, 1))
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 18_000_000)
        self.assertEqual(sorted(p.name for p in self.config.sources_dir.iterdir()), before_files)
        # 失败后服务/接口仍可用：重新预览并确认成功 rev2
        pv2 = self.preview_ready("ads_S1_amend.xlsx", amend, kind="ads")
        self.assertTrue(pv2["duplicate"]["same_window_exists"])
        job2 = self.confirm(pv2["preview_id"], pv2["revision"], choice="override", key=key("t12-ok"))
        self.assertEqual(self.get_json(f"/api/v1/overview?scope_id={scope_id}")["totals"]["spend_u"]["value"], 20_000_000)
        active2 = self.db_one("SELECT * FROM snapshot WHERE active = 1")
        self.assertEqual((active2["batch_id"], active2["revision"]), (job2["result_id"], 2))
        self.assertEqual(self.db_count("ad_row"), 20)
        # 失败任务的幂等键未占用
        self.assertEqual(self.db_count("batch", "idempotency_key LIKE 't12-fail%'"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
