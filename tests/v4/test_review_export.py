# -*- coding: utf-8 -*-
"""T6 第二阶段测试：人工复核草稿、标准 SP 上传表导出、读回校验、幂等与导出历史（T10/T11/T14 子集）。

运行（无需 pytest）::

    python tests/v4/test_review_export.py
"""

from __future__ import annotations

import io
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fixtures import imports_fixtures as F  # noqa: E402
from fixtures import zhichi_fixtures as Z  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402
from test_rules import RuleApiTestCase  # noqa: E402
from aoas_ads.api.app import LocalApplication  # noqa: E402
from aoas_ads.export import template as tpl  # noqa: E402

from conftest import start_server  # noqa: E402


def _col(header: str) -> int:
    return tpl.HEADER_TO_INDEX[header] - 1


class ReviewExportBase(RuleApiTestCase):
    def create_review(self, *, extra=None):
        body = {"scope_id": self.scope_id()}
        if extra:
            body.update(extra)
        resp = self.api("POST", "/api/v1/reviews", body=body)
        self.assertEqual(resp.status, 200, resp.text)
        return resp.json()

    def get_review(self, review_id, query=""):
        resp = self.api("GET", f"/api/v1/reviews/{review_id}?page_size=500{query}")
        self.assertEqual(resp.status, 200, resp.text)
        return resp.json()

    def rows_by_target(self, review):
        return {str(r["target_id"]): r for r in review["rows"]}

    def patch_rows(self, review_id, revision, rows, **extra):
        body = {"revision": revision, "rows": rows}
        body.update(extra)
        return self.api("PATCH", f"/api/v1/reviews/{review_id}/rows", body=body)

    def preview(self, review_id):
        resp = self.api("POST", f"/api/v1/reviews/{review_id}/preview", body={})
        return resp

    def export_and_wait(self, review_id, digest, key):
        resp = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": digest, "idempotency_key": key})
        self.assertEqual(resp.status, 202, resp.text)
        job_id = resp.json()["job_id"]
        job = self.wait_job(job_id)
        return resp, job

    def download_workbook(self, export_id):
        from openpyxl import load_workbook

        resp = self.api("GET", f"/api/v1/exports/{export_id}/download")
        self.assertEqual(resp.status, 200, resp.text[:200] if resp.status != 200 else "")
        wb = load_workbook(io.BytesIO(resp.body), data_only=False)
        return resp, wb

    def export_count(self):
        return self.db_query("SELECT COUNT(*) AS c FROM export_run")[0]["c"]

    def action_count(self):
        return self.db_query("SELECT COUNT(*) AS c FROM action")[0]["c"]


class TestT10ReviewAndStandardExport(ReviewExportBase):
    def test_T10_review_preview_stale_digest_double_export_standard_structure(self):
        self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t10-ads-s1")
        self.published_r1()
        scope_id = self.scope_id()

        review = self.create_review()
        review_id = review["review_id"]
        self.assertEqual(review["revision"], 1)
        self.assertEqual(review["summary"]["total_candidates"], 2)
        self.assertEqual(review["summary"]["selected"], 0)
        self.assertEqual(len(review["rows"]), 2)
        self.assertFalse(any(r["selected"] for r in review["rows"]))
        rows = self.rows_by_target(review)
        a1 = rows["00101"]
        a2 = rows["00102"]
        self.assertEqual(a1["proposed_action"], "lower_bid")
        self.assertEqual(a1["proposed_bid_u"], 900_000)
        self.assertEqual(a1["bid_before_u"], 1_000_000)
        # 前导零 ID 保持文本
        self.assertEqual(a1["target_id"], "00101")
        self.assertIsInstance(a1["target_id"], str)

        # 只选 A1（默认全不选 → 逐行勾选）
        patched = self.patch_rows(review_id, 1, [{"row_id": a1["row_id"], "selected": True}])
        self.assertEqual(patched.status, 200, patched.text)
        pj = patched.json()
        self.assertEqual(pj["revision"], 2)
        self.assertEqual(pj["summary"]["selected"], 1)

        # 筛选不丢选择：q/selected 过滤后总数变化，整体 selected 仍为 1
        filtered = self.get_review(review_id, "&q=00102")
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["summary"]["selected"], 1)
        self.assertEqual(filtered["summary"]["filtered_selected"], 0)
        self.assertEqual(filtered["summary"]["selected_hidden_by_filter"], 1)
        only_selected = self.get_review(review_id, "&selected=true")
        self.assertEqual([r["target_id"] for r in only_selected["rows"]], ["00101"])

        # 预览：A1 = 0.90，A2 未选被剔除并说明原因
        prev1 = self.preview(review_id)
        self.assertEqual(prev1.status, 200, prev1.text)
        p1 = prev1.json()
        self.assertTrue(p1["can_export"])
        self.assertTrue(p1["digest"])
        self.assertEqual(p1["total_changes"], 1)
        self.assertEqual(p1["excluded_summary"].get("unselected"), 1)
        self.assertEqual(p1["rows"][0]["row_id"], a1["row_id"])
        self.assertEqual(p1["rows"][0]["action"], "lower_bid")
        self.assertEqual(p1["rows"][0]["before_u"], 1_000_000)
        self.assertEqual(p1["rows"][0]["after_u"], 900_000)
        self.assertEqual(p1["source"]["file_name"], "ads_S1.xlsx")
        digest1 = p1["digest"]

        # 预览后改价（950000）再用旧摘要提交 → 409，且不得生成任务/导出记录
        patched2 = self.patch_rows(review_id, 2, [{"row_id": a1["row_id"], "bid_u": 950_000}])
        self.assertEqual(patched2.status, 200, patched2.text)
        self.assertEqual(patched2.json()["revision"], 3)
        stale = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": digest1, "idempotency_key": "k-old"})
        self.assertEqual(stale.status, 409, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "PREVIEW_STALE")
        self.assertIn("current_digest", stale.json()["error"])
        self.assertEqual(self.export_count(), 0)
        jobs = self.db_query("SELECT COUNT(*) AS c FROM job WHERE kind = 'export_create'")[0]["c"]
        self.assertEqual(jobs, 0)

        # 并发 revision 冲突：另一窗口拿旧 revision 保存被拒绝
        old_rev = self.patch_rows(review_id, 2, [{"row_id": a1["row_id"], "selected": False}])
        self.assertEqual(old_rev.status, 409)
        self.assertEqual(old_rev.json()["error"]["code"], "REVISION_CONFLICT")
        self.assertEqual(old_rev.json()["error"]["current_revision"], 3)

        # 改回 0.90 → 重新预览 → 双击导出（同一幂等键）只产出一份文件与一次动作
        patched3 = self.patch_rows(review_id, 3, [{"row_id": a1["row_id"], "bid_u": 900_000, "note": "10% 降价"}])
        self.assertEqual(patched3.status, 200, patched3.text)
        prev2 = self.preview(review_id)
        self.assertEqual(prev2.status, 200, prev2.text)
        p2 = prev2.json()
        digest2 = p2["digest"]
        self.assertEqual(p2["rows"][0]["after_u"], 900_000)

        first = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": digest2, "idempotency_key": "k-double"})
        second = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": digest2, "idempotency_key": "k-double"})
        self.assertEqual(first.status, 202, first.text)
        self.assertEqual(second.status, 202, second.text)
        self.assertEqual(first.json()["job_id"], second.json()["job_id"])
        self.assertTrue(second.json().get("idempotent"))
        job = self.wait_job(first.json()["job_id"])
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        self.assertTrue(export_id)

        self.assertEqual(self.export_count(), 1)
        self.assertEqual(self.action_count(), 1)

        detail = self.api("GET", f"/api/v1/exports/{export_id}")
        self.assertEqual(detail.status, 200, detail.text)
        dj = detail.json()
        self.assertEqual(dj["row_count"], 1)
        self.assertEqual(len(dj["actions"]), 1)
        self.assertEqual(dj["actions"][0]["row_id"], a1["row_id"])
        self.assertEqual(dj["actions"][0]["before"]["target_id"], "00101")
        self.assertEqual(dj["actions"][0]["desired"]["action"], "lower_bid")
        self.assertEqual(dj["actions"][0]["desired"]["bid_u"], 900_000)
        self.assertEqual(dj["manifest"]["readback"]["ok"], True)
        self.assertEqual(dj["export_status"], "generated")
        self.assertTrue(dj["submit"]["submitted"] is False)
        self.assertEqual(dj["source"]["file_name"], "ads_S1.xlsx")
        self.assertTrue(dj["manifest"]["source"]["source_sha256"])
        self.assertEqual(dj["file"]["exists"], True)
        self.assertTrue(dj["file"]["sha256_match"])

        # 下载并读回标准上传表
        dl_resp, wb = self.download_workbook(export_id)
        self.assertEqual(dl_resp.headers.get("content-type"), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn("attachment", dl_resp.headers.get("content-disposition", ""))
        self.assertEqual(dl_resp.headers.get("x-aoas-file-sha256"), dj["manifest"]["file_sha256"])
        try:
            names = wb.sheetnames
            self.assertEqual(names, [tpl.MAIN_SHEET, tpl.HIDDEN_SHEET_IDS, tpl.HIDDEN_SHEET_CONFIG, tpl.HIDDEN_SHEET_VERSION])
            self.assertNotIn("标记与上传", names)
            self.assertNotIn("动作清单", names)
            self.assertEqual(wb[tpl.MAIN_SHEET].sheet_state, "visible")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_IDS].sheet_state, "veryHidden")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_CONFIG].sheet_state, "veryHidden")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_VERSION].sheet_state, "hidden")
            ws = wb[tpl.MAIN_SHEET]
            self.assertEqual(ws.max_column, 59)
            headers = [ws.cell(row=1, column=i).value for i in range(1, 60)]
            self.assertEqual(headers, tpl.HEADERS)
            self.assertEqual(ws.max_row, 2)  # 只有表头 + 1 条修改行；A2 不出现
            row = [ws.cell(row=2, column=i).value for i in range(1, 60)]
            self.assertEqual(row[_col("产品")], "DEMO01")
            self.assertEqual(row[_col("实体层级")], "关键词")
            self.assertEqual(row[_col("操作")], "更新")
            self.assertEqual(row[_col("广告活动编号")], "C1")
            self.assertEqual(row[_col("广告组编号")], "G1")
            self.assertEqual(row[_col("关键词编号")], "00101")
            self.assertEqual(row[_col("关键词文本")], "demo term")
            self.assertEqual(row[_col("匹配类型")], "精准")
            self.assertEqual(row[_col("竞价")], 0.9)
            self.assertIsInstance(row[_col("竞价")], float)
            # 调价不改状态列（R 留空）
            self.assertIsNone(row[_col("状态")])
            # 展示指标列 AW:BG 留空
            for header in tpl.METRIC_HEADERS:
                self.assertIsNone(row[_col(header)], f"{header} 应留空")
            # 无关字段保持空（不写广告组默认竞价等）
            self.assertIsNone(row[_col("广告组默认竞价")])
            self.assertIsNone(row[_col("每日预算")])
            # 隐藏表内容
            ids_ws = wb[tpl.HIDDEN_SHEET_IDS]
            self.assertEqual([c.value for c in ids_ws[1]], tpl.HEADERS)
            self.assertEqual([c.value for c in ids_ws[2]], [c["field"] for c in tpl.COLUMNS])
            self.assertEqual(wb[tpl.HIDDEN_SHEET_CONFIG].max_row, 33)
            self.assertEqual(wb[tpl.HIDDEN_SHEET_VERSION]["A1"].value, "Version")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_VERSION]["A2"].value, "Version (1.0)")
        finally:
            wb.close()

        # 导出历史列表
        listing = self.api("GET", f"/api/v1/exports?review_id={review_id}")
        self.assertEqual(listing.status, 200, listing.text)
        items = listing.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["export_id"], export_id)
        self.assertEqual(items[0]["row_count"], 1)

        # 重新下载不产生第二条动作/第二份导出记录
        dl2 = self.api("GET", f"/api/v1/exports/{export_id}/download")
        self.assertEqual(dl2.status, 200)
        self.assertEqual(dl2.body, dl_resp.body)
        self.assertEqual(self.export_count(), 1)
        self.assertEqual(self.action_count(), 1)

        # 标记用户已提交（导出/提交/观察状态独立）
        sub = self.api("POST", f"/api/v1/exports/{export_id}/submit", body={"note": "已人工打开确认并上传", "submitted_at": "2027-01-04T10:00:00+08:00"})
        self.assertEqual(sub.status, 200, sub.text)
        sj = sub.json()
        self.assertTrue(sj["submit"]["submitted"])
        self.assertEqual(sj["submit"]["submitted_at"], "2027-01-04T10:00:00+08:00")
        self.assertEqual(sj["submit"]["note"], "已人工打开确认并上传")
        self.assertEqual(sj["export_status"], "generated")
        sub2 = self.api("POST", f"/api/v1/exports/{export_id}/submit", body={})
        self.assertEqual(sub2.status, 200)
        self.assertEqual(sub2.json()["submit"]["submitted_at"], "2027-01-04T10:00:00+08:00")
        events = self.db_query("SELECT COUNT(*) AS c FROM event WHERE kind = 'export_submitted'")[0]["c"]
        self.assertEqual(events, 1)

        # 关闭重开（隔离数据目录内重启应用）后草稿/导出历史/选择恢复
        try:
            self.server.stop()
        finally:
            time.sleep(0.05)
        self.app = LocalApplication(self.config, clock=self.clock, initialize=False)
        self.server = start_server(self.app)
        reopened = self.get_review(review_id)
        self.assertEqual(reopened["revision"], 4)
        self.assertEqual(reopened["summary"]["selected"], 1)
        rrow = [r for r in reopened["rows"] if r["target_id"] == "00101"][0]
        self.assertTrue(rrow["selected"])
        self.assertEqual(rrow["final_override"]["bid_u"], 900_000)
        self.assertEqual(rrow["note"], "10% 降价")
        detail2 = self.api("GET", f"/api/v1/exports/{export_id}")
        self.assertEqual(detail2.status, 200, detail2.text)
        self.assertEqual(detail2.json()["submit"]["submitted_at"], "2027-01-04T10:00:00+08:00")
        dl3 = self.api("GET", f"/api/v1/exports/{export_id}/download")
        self.assertEqual(dl3.status, 200)
        self.assertEqual(dl3.body, dl_resp.body)

    def test_T10_custom_provided_template_hidden_tables_preserved(self):
        self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t10-custom-template")
        self.published_r1()
        # 将带自定义隐藏标记的合成模板放入受管目录，模拟需求方提供真实模板
        tpl_dir = Path(self.config.data_dir) / "templates"
        tpl_dir.mkdir(parents=True, exist_ok=True)
        tpl_path = tpl_dir / "sp_upload_template.xlsx"
        tpl_path.write_bytes(Z.template_with_custom_hidden_marker())
        self.addCleanup(lambda: tpl_path.unlink(missing_ok=True))
        review = self.create_review()
        a1 = self.rows_by_target(review)["00101"]
        self.patch_rows(review["review_id"], 1, [{"row_id": a1["row_id"], "selected": True}])
        p = self.preview(review["review_id"]).json()
        _resp, job = self.export_and_wait(review["review_id"], p["digest"], "k-custom-tpl")
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        detail = self.api("GET", f"/api/v1/exports/{export_id}").json()
        self.assertEqual(detail["manifest"]["template"]["source"], "provided")
        dl, wb = self.download_workbook(export_id)
        try:
            self.assertEqual(wb[tpl.HIDDEN_SHEET_CONFIG]["A1"].value, "合成标记配置表（自定义）")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_VERSION]["B2"].value, "custom-marker")
            self.assertEqual(wb[tpl.HIDDEN_SHEET_IDS].sheet_state, "veryHidden")
            self.assertEqual(wb[tpl.MAIN_SHEET].max_row, 2)
        finally:
            wb.close()


class TestT11EntityActionsAndBlocking(ReviewExportBase):
    def test_T11_keyword_pause_A2_only_and_manual_action_validation(self):
        self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t11-keyword")
        self.published_r1()
        review = self.create_review()
        review_id = review["review_id"]
        rows = self.rows_by_target(review)
        a1, a2 = rows["00101"], rows["00102"]
        self.assertEqual(a2["proposed_action"], "lower_bid")

        # 手动把 A2 改为暂停（动作边界：关键词暂停允许）
        patched = self.patch_rows(review_id, 1, [{"row_id": a2["row_id"], "selected": True, "action": "暂停"}])
        self.assertEqual(patched.status, 200, patched.text)
        pj = patched.json()
        a2_row = [r for r in pj["rows"] if r["row_id"] == a2["row_id"]][0]
        self.assertEqual(a2_row["effective_action"], "pause")
        self.assertEqual(a2_row["status"], "change")
        self.assertEqual(a2_row["field"], "state")
        self.assertEqual(a2_row["before"], "已启用")
        self.assertEqual(a2_row["after"], "已暂停")

        prev = self.preview(review_id).json()
        self.assertEqual(prev["total_changes"], 1)
        self.assertEqual(prev["rows"][0]["target_id"], "00102")
        self.assertEqual(prev["rows"][0]["action"], "pause")
        self.assertEqual(prev["rows"][0]["field"], "state")
        self.assertEqual(prev["rows"][0]["before"], "已启用")
        self.assertEqual(prev["rows"][0]["after"], "已暂停")
        _resp, job = self.export_and_wait(review_id, prev["digest"], "k-pause-a2")
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        _dl, wb = self.download_workbook(export_id)
        try:
            ws = wb[tpl.MAIN_SHEET]
            self.assertEqual(ws.max_row, 2)  # 只有 A2
            row = [ws.cell(row=2, column=i).value for i in range(1, 60)]
            self.assertEqual(row[_col("实体层级")], "关键词")
            self.assertEqual(row[_col("操作")], "更新")
            self.assertEqual(row[_col("广告活动编号")], "C2")
            self.assertEqual(row[_col("广告组编号")], "G2")
            self.assertEqual(row[_col("关键词编号")], "00102")
            self.assertEqual(row[_col("关键词文本")], "DEMO TERM")
            self.assertEqual(row[_col("匹配类型")], "广泛")
            self.assertEqual(row[_col("状态")], "已暂停")
            self.assertIsNone(row[_col("竞价")])  # 暂停不改竞价
            for header in tpl.METRIC_HEADERS:
                self.assertIsNone(row[_col(header)])
        finally:
            wb.close()
        detail = self.api("GET", f"/api/v1/exports/{export_id}").json()
        act = detail["actions"][0]
        self.assertEqual(act["desired"]["action"], "pause")
        self.assertEqual(act["desired"]["state"], "已暂停")
        self.assertIsNone(act["desired"]["bid_u"])
        self.assertEqual(act["before"]["bid_u"], 800_000)

        # 人工不支持动作/实体拒绝；未知行 ID 拒绝
        rev = self.get_review(review_id)["revision"]
        bad_observe = self.patch_rows(review_id, rev, [{"row_id": a1["row_id"], "action": "观察"}])
        self.assertEqual(bad_observe.status, 422)
        self.assertEqual(bad_observe.json()["error"]["code"], "ACTION_NOT_ALLOWED")
        bad_action = self.patch_rows(review_id, rev, [{"row_id": a1["row_id"], "action": "优化Listing"}])
        self.assertEqual(bad_action.status, 422)
        self.assertEqual(bad_action.json()["error"]["code"], "ACTION_NOT_ALLOWED")
        bad_row = self.patch_rows(review_id, rev, [{"row_id": "R-NOT-EXIST", "selected": True}])
        self.assertEqual(bad_row.status, 422)
        self.assertEqual(bad_row.json()["error"]["code"], "ROW_NOT_IN_REVIEW")
        # 广告活动不支持调价（由 campaign 候选测试覆盖）

    def test_T11_campaign_group_targeting_pause_levels(self):
        self.import_ads("ads_S1_entities.xlsx", xlsx_bytes(Z.ads_entities_sheets()), "t11-entities")
        scope_id = self.scope_id()
        rules = [
            {"id": "camp_pause", "entities": ["广告活动"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
            {"id": "grp_pause", "entities": ["广告组"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
            {"id": "tgt_pause", "entities": ["商品定向"], "action": "暂停", "conditions": [{"field": "点击量", "op": ">=", "value": 15}]},
        ]
        created = self.api("POST", "/api/v1/rulesets", body={"owner": "common", "name": "层级暂停", "enabled": True, "rules": rules})
        self.assertEqual(created.status, 200, created.text)
        rs = created.json()
        pub = self.api("POST", f"/api/v1/rulesets/{rs['id']}/publish", body={})
        self.assertEqual(pub.status, 200, pub.text)

        review = self.create_review()
        review_id = review["review_id"]
        entities = [r["entity"] for r in review["rows"]]
        # 商品广告不会成为候选（首期不支持商品广告层级）
        self.assertNotIn("商品广告", entities)
        self.assertEqual(sorted(entities), sorted(["广告活动", "广告组", "商品定向"]))
        ids = [r["row_id"] for r in review["rows"]]
        patched = self.patch_rows(review_id, 1, [{"row_id": i, "selected": True} for i in ids])
        self.assertEqual(patched.status, 200, patched.text)

        # 广告活动候选不允许人工改成调价（动作/实体边界）
        campaign_row = [r for r in review["rows"] if r["entity"] == "广告活动"][0]
        rev = patched.json()["revision"]
        bad = self.patch_rows(review_id, rev, [{"row_id": campaign_row["row_id"], "action": "提高竞价", "bid_u": 1_200_000}])
        self.assertEqual(bad.status, 422)
        self.assertEqual(bad.json()["error"]["code"], "ACTION_ENTITY_NOT_ALLOWED")

        prev = self.preview(review_id)
        self.assertEqual(prev.status, 200, prev.text)
        p = prev.json()
        self.assertEqual(p["total_changes"], 3)
        _resp, job = self.export_and_wait(review_id, p["digest"], "k-levels")
        self.assertEqual(job["state"], "ready", job.get("error"))
        export_id = job["result_id"]
        # O-03：导出详情 actions 按源行顺序（ad_row.src_row）排列，与主表行顺序一致
        detail = self.api("GET", f"/api/v1/exports/{export_id}").json()
        expected_order = [(r["src_row"], r["entity"]) for r in p["rows"]]
        actual_order = [(a["src_row"], a["before"]["entity"]) for a in detail["actions"]]
        self.assertEqual(actual_order, expected_order)
        self.assertEqual([a["src_row"] for a in detail["actions"]], sorted(a["src_row"] for a in detail["actions"]))
        _dl, wb = self.download_workbook(export_id)
        try:
            ws = wb[tpl.MAIN_SHEET]
            self.assertEqual(ws.max_row, 4)  # 表头 + 3 层暂停行
            rows = []
            for r in range(2, 5):
                rows.append({h: ws.cell(row=r, column=tpl.HEADER_TO_INDEX[h]).value for h in ("实体层级", "操作", "广告活动编号", "广告组编号", "关键词编号", "商品投放 ID", "状态", "竞价")})
            by_entity = {x["实体层级"]: x for x in rows}
            self.assertEqual(by_entity["广告活动"]["广告活动编号"], "C1")
            self.assertIsNone(by_entity["广告活动"]["广告组编号"])
            self.assertEqual(by_entity["广告活动"]["操作"], "更新")
            self.assertEqual(by_entity["广告活动"]["状态"], "已暂停")
            self.assertIsNone(by_entity["广告活动"]["竞价"])
            self.assertEqual(by_entity["广告组"]["广告活动编号"], "C1")
            self.assertEqual(by_entity["广告组"]["广告组编号"], "G1")
            self.assertEqual(by_entity["广告组"]["状态"], "已暂停")
            self.assertIsNone(by_entity["广告组"]["竞价"])
            self.assertEqual(by_entity["商品定向"]["广告活动编号"], "C1")
            self.assertEqual(by_entity["商品定向"]["广告组编号"], "G1")
            self.assertEqual(by_entity["商品定向"]["商品投放 ID"], "T0001")
            self.assertEqual(by_entity["商品定向"]["状态"], "已暂停")
            self.assertIsNone(by_entity["商品定向"]["竞价"])
        finally:
            wb.close()

    def test_T11_zero_rows_source_hash_mismatch_and_duplicate_entity_conflict(self):
        batch_id, _prev = self.import_ads("ads_S1.xlsx", F.ads_s1_xlsx(), "t11-zero")
        self.published_r1()
        review = self.create_review()
        review_id = review["review_id"]

        # 0 行：默认全不选 → 预览可导出 false；导出被拒绝，无记录/无文件
        prev0 = self.preview(review_id)
        self.assertEqual(prev0.status, 200, prev0.text)
        p0 = prev0.json()
        self.assertFalse(p0["can_export"])
        self.assertEqual(p0["total_changes"], 0)
        self.assertIn("EXPORT_NO_ROWS", [r["code"] for r in p0["blocking_reasons"]])
        exp0 = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": p0["digest"], "idempotency_key": "k-zero"})
        self.assertEqual(exp0.status, 422)
        self.assertEqual(exp0.json()["error"]["code"], "EXPORT_NO_ROWS")
        self.assertEqual(self.export_count(), 0)
        self.assertEqual(self.action_count(), 0)
        export_files = list(Path(self.config.exports_dir).glob("*.xlsx"))
        self.assertEqual(export_files, [])

        # 选中 A1 → 正常预览；随后篡改源文件副本 → 源文件摘要校验阻止导出
        rows = self.rows_by_target(review)
        a1 = rows["00101"]
        patched = self.patch_rows(review_id, 1, [{"row_id": a1["row_id"], "selected": True}])
        self.assertEqual(patched.status, 200)
        p = self.preview(review_id).json()
        self.assertTrue(p["can_export"])
        batch = self.db_query("SELECT blob_key, file_hash FROM batch WHERE id = ?", (batch_id,))[0]
        blob_path = Path(self.config.sources_dir) / batch["blob_key"]
        original = blob_path.read_bytes()
        self.addCleanup(lambda: blob_path.write_bytes(original))
        blob_path.write_bytes(original + b"\x00")
        tamper = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": p["digest"], "idempotency_key": "k-tamper"})
        self.assertEqual(tamper.status, 409, tamper.text)
        self.assertEqual(tamper.json()["error"]["code"], "SOURCE_HASH_MISMATCH")
        self.assertEqual(self.export_count(), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])
        blob_path.write_bytes(original)

    def test_T11_duplicate_entity_conflict_blocks_export(self):
        self.import_ads("ads_S1_dup.xlsx", xlsx_bytes(Z.ads_duplicate_entity_sheets()), "t11-dup")
        self.published_r1()
        review = self.create_review()
        review_id = review["review_id"]
        # 断言快照内同实体键出现两条候选（00101 精准 + 00101 广泛）
        dup_candidates = [r for r in review["rows"] if r["target_id"] == "00101"]
        self.assertEqual(len(dup_candidates), 2)
        patched = self.patch_rows(
            review_id,
            1,
            [{"row_id": r["row_id"], "selected": True, "action": "暂停"} for r in review["rows"]],
        )
        self.assertEqual(patched.status, 200, patched.text)
        prev = self.preview(review_id)
        self.assertEqual(prev.status, 200, prev.text)
        p = prev.json()
        self.assertFalse(p["can_export"])
        self.assertEqual(p["blocked"], 2)
        self.assertEqual({b["code"] for b in p["blocked_rows"]}, {"DUPLICATE_ENTITY_CONFLICT"})
        exp = self.api("POST", "/api/v1/exports", body={"review_id": review_id, "digest": p["digest"], "idempotency_key": "k-dup"})
        self.assertEqual(exp.status, 422)
        self.assertEqual(exp.json()["error"]["code"], "EXPORT_BLOCKED")
        self.assertEqual(self.export_count(), 0)
        self.assertEqual(self.action_count(), 0)
        self.assertEqual(list(Path(self.config.exports_dir).glob("*.xlsx")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
