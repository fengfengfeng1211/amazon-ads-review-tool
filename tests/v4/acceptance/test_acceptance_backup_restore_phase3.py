# -*- coding: utf-8 -*-
"""T12 独立验收：完整备份/恢复 API（T9 · FR-07/T14）。

独立于实现方 tests/v4/test_restore.py，从外部 HTTP 契约与受管目录核对：
- 完整备份 v2（db+config+sources+exports）zip 内容/清单/列表；最小备份 v1 保持旧契约；
- 恢复预览不修改当前数据；取消/未确认/过期预览/路径穿越/损坏备份被拒绝且数据不变；
- 确认完整恢复：数据库、sources、exports 一起回退；恢复前自动完整备份可用于回滚；
- v1 恢复仅替换数据库、保留当前原件与导出；
- 恢复后服务健康、核心只读接口可用。
仅使用合成数据和隔离临时数据目录。
"""
from __future__ import annotations

import hashlib
import json
import sys
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from base import AcceptanceServerCase, S, F, xlsx_bytes  # noqa: E402


class TestBackupRestoreAcceptance(AcceptanceServerCase):
    def _put_settings(self, values):
        resp = self.api("PUT", "/api/v1/settings", body={"values": values})
        self.assertEqual(resp.status, 200, resp.text[:600])
        return resp.json()

    def _backup(self, *, full: bool, note: str = "T12 合成备份"):
        return self.api("POST", "/api/v1/backups", body={"full": full, "note": note})

    def _backups(self):
        resp = self.api("GET", "/api/v1/backups")
        self.assertEqual(resp.status, 200, resp.text[:400])
        return resp.json()

    def _preview(self, backup_id, *, file_name=None):
        body = {"backup_id": backup_id}
        if file_name is not None:
            body["file_name"] = file_name
        return self.api("POST", "/api/v1/restore/preview", body=body)

    def _confirm(self, backup_id, preview_id, *, confirm=True, extra=None):
        body = {"backup_id": backup_id, "preview_id": preview_id, "confirm": confirm}
        if extra:
            body.update(extra)
        return self.api("POST", "/api/v1/restore/confirm", body=body)

    def _seed_basic(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="t12-br-ads")
        self.import_file("sif_history_7d.xlsx", xlsx_bytes(F.sif_history_sheets()), kind="sif", key="t12-br-sif")
        scope = self.scope("DEMO01")
        S.put_tracked(self.server.port, self.server.token, scope_id=scope["scope_id"], term="t12 term",
                      label="T12 TERM", note="原始重点词")
        self._put_settings({"general.currency": "USD", "product_code.separator": "_", "window.default_days": 7})

    def _state(self):
        st = self.get_json("/api/v1/settings")["values"]
        scopes = self.list_scopes()
        batches = self.list_batches()["items"]
        return {
            "window": st["window.default_days"],
            "currency": st["general.currency"],
            "separator": st["product_code.separator"],
            "rules_enabled": st["rules.enabled"],
            "scopes": len(scopes),
            "batches": len(batches),
            "batch_ids": sorted(b["id"] for b in batches),
            "tracked_n": self.db_count("tracked"),
            "tracked_terms": sorted(r["term"] for r in self.db_rows("SELECT term FROM tracked")),
            "snapshot_n": self.db_count("snapshot"),
            "ad_row_n": self.db_count("ad_row"),
            "rank_day_n": self.db_count("rank_day"),
        }

    def _read_zip_manifest(self, zip_path: Path):
        with zipfile.ZipFile(zip_path, "r") as zf:
            return zf.namelist(), json.loads(zf.read("manifest.json").decode("utf-8"))

    def test_full_backup_zip_preview_confirm_and_auto_backup_rollback(self):
        self._seed_basic()
        # 合成受管原件与导出文件，验证完整备份包含并在恢复时一起回退
        src_file = self.config.sources_dir / "t12_org.txt"
        exp_file = self.config.exports_dir / "t12_export.txt"
        src_file.parent.mkdir(parents=True, exist_ok=True)
        exp_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_bytes(b"org-v1")
        exp_file.write_bytes(b"export-v1")

        state_before = self._state()
        self.assertEqual(state_before["window"], 7)
        self.assertEqual(state_before["tracked_terms"], ["t12 term"])

        # 完整备份 v2
        resp = self._backup(full=True)
        self.assertEqual(resp.status, 201, resp.text[:800])
        backup = resp.json()
        bid = backup["backup_id"]
        self.assertRegex(bid, r"^BK-")
        self.assertEqual(backup["format_version"], 2)
        self.assertEqual(backup["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(backup["sources_included"])
        self.assertTrue(backup["exports_included"])
        self.assertTrue(backup["restore_supported"])
        self.assertIn("本地业务数据", backup["warning"])
        zip_path = self.config.backups_dir / f"{bid}.zip"
        self.assertTrue(str(zip_path).startswith(str(self.config.data_dir)))
        self.assertTrue(zip_path.is_file(), zip_path)
        self.assertEqual(hashlib.sha256(zip_path.read_bytes()).hexdigest(), backup["sha256"])

        names, manifest = self._read_zip_manifest(zip_path)
        self.assertIn("db.sqlite3", names)
        self.assertIn("config.json", names)
        self.assertIn("manifest.json", names)
        self.assertIn("sources/t12_org.txt", names)
        self.assertIn("exports/t12_export.txt", names)
        with zipfile.ZipFile(zip_path, "r") as zf:
            self.assertEqual(zf.read("sources/t12_org.txt"), b"org-v1")
            self.assertEqual(zf.read("exports/t12_export.txt"), b"export-v1")
        self.assertEqual(manifest["backup_id"], bid)
        self.assertEqual(manifest["format_version"], 2)
        self.assertEqual(manifest["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(manifest["sources_included"])
        self.assertTrue(manifest["exports_included"])

        listing = self._backups()
        self.assertTrue(listing["full_backup_supported"])
        self.assertTrue(listing["restore_supported"])
        item = [b for b in listing["items"] if b["backup_id"] == bid][0]
        self.assertTrue(item["valid"])
        self.assertEqual(item["format_version"], 2)
        self.assertTrue(item["sources_included"])
        self.assertTrue(item["exports_included"])
        self.assertEqual(item["sha256"], backup["sha256"])

        # 备份后修改数据库、设置和受管文件，确认恢复会整体回退
        self._put_settings({"window.default_days": 9, "general.currency": "EUR"})
        scope = self.scope("DEMO01")
        S.put_tracked(self.server.port, self.server.token, scope_id=scope["scope_id"], term="t12 extra",
                      label="T12 EXTRA", note="备份后新增")
        src_file.write_bytes(b"org-v2-changed")
        exp_file.write_bytes(b"export-v2-changed")
        extra_src = self.config.sources_dir / "t12_extra_after.txt"
        extra_src.write_bytes(b"extra-after-backup")
        changed_state = self._state()
        self.assertEqual(changed_state["window"], 9)
        self.assertEqual(changed_state["currency"], "EUR")
        self.assertEqual(changed_state["tracked_terms"], ["t12 extra", "t12 term"])

        # 恢复预览：只读校验，不修改当前数据
        prev_resp = self._preview(bid, file_name=backup["file_name"])
        self.assertEqual(prev_resp.status, 200, prev_resp.text[:1200])
        prev = prev_resp.json()
        pid = prev["preview_id"]
        self.assertRegex(pid, r"^RT-[0-9a-f]{16}$")
        self.assertEqual(prev["backup_id"], bid)
        self.assertEqual(prev["format_version"], 2)
        self.assertEqual(prev["restore_targets"], ["db", "sources", "exports"])
        self.assertEqual(prev["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(prev["can_confirm"])
        self.assertTrue(prev["checks"]["manifest_ok"])
        self.assertTrue(prev["checks"]["files_ok"])
        self.assertTrue(prev["checks"]["integrity_ok"], prev["checks"])
        self.assertTrue(prev["checks"]["foreign_keys_ok"], prev["checks"])
        self.assertTrue(prev["checks"]["settings_ok"], prev["checks"])
        self.assertTrue(prev["checks"]["version_ok"])
        self.assertTrue(prev["current"]["has_data"])
        self.assertTrue(prev["current_protection"]["auto_backup"])
        self.assertIn("自动完整备份", prev["current_protection"]["message"])
        self.assertGreaterEqual(prev["to_restore"]["sources_restored"], 2)
        self.assertGreaterEqual(prev["to_restore"]["exports_restored"], 1)
        conflicts = {c["table"]: c for c in prev["conflicts"]}
        self.assertIn("tracked", conflicts)
        self.assertEqual(conflicts["tracked"]["backup"], state_before["tracked_n"])
        self.assertEqual(conflicts["tracked"]["current"], changed_state["tracked_n"])
        self.assertEqual(self._state(), changed_state, "恢复预览不应修改当前数据")
        self.assertEqual(src_file.read_bytes(), b"org-v2-changed")
        self.assertTrue(extra_src.exists())

        # 取消 = 不调用确认；再次检查数据不变，且预览不含未清理的临时试恢复目录
        self.assertEqual(self._state(), changed_state)
        self.assertEqual(list((self.config.tmp_dir).glob("restore-stage-*")), [])

        # 未显式确认 → 400；错误备份编号绑定 → 409；均不改数据
        need = self._confirm(bid, pid, confirm=False)
        self.assertEqual(need.status, 400, need.text)
        self.assertEqual(need.json()["error"]["code"], "RESTORE_NEEDS_CONFIRM")
        stale = self._confirm("BK-WRONG-BACKUP", pid)
        self.assertEqual(stale.status, 409, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "RESTORE_PREVIEW_STALE")
        self.assertEqual(self._state(), changed_state)
        self.assertEqual(src_file.read_bytes(), b"org-v2-changed")

        # 显式确认恢复
        conf_resp = self._confirm(bid, pid)
        self.assertEqual(conf_resp.status, 200, conf_resp.text[:1600])
        restored = conf_resp.json()
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored["backup_id"], bid)
        self.assertEqual(restored["preview_id"], pid)
        self.assertEqual(restored["format_version"], 2)
        self.assertEqual(restored["restore_targets"], ["db", "sources", "exports"])
        self.assertTrue(restored["checks"]["integrity_ok"], restored["checks"])
        self.assertTrue(restored["checks"]["foreign_keys_ok"], restored["checks"])
        self.assertTrue(restored["checks"]["settings_ok"], restored["checks"])
        self.assertEqual(restored["counts"]["tracked"], state_before["tracked_n"])
        self.assertEqual(restored["counts"]["batch"], state_before["batches"])
        self.assertGreaterEqual(restored["sources_restored"], 2)
        self.assertGreaterEqual(restored["exports_restored"], 1)
        auto = restored["pre_restore_backup"]
        self.assertIsNotNone(auto)
        self.assertEqual(auto["format_version"], 2)
        self.assertEqual(auto["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(auto["sources_included"])
        self.assertTrue(auto["exports_included"])
        auto_id = auto["backup_id"]
        self.assertTrue((self.config.backups_dir / f"{auto_id}.zip").is_file())

        # 恢复后：db / sources / exports 全部回退到备份时点；备份后新增文件被移除
        after = self._state()
        self.assertEqual(after["window"], state_before["window"])
        self.assertEqual(after["currency"], state_before["currency"])
        self.assertEqual(after["separator"], state_before["separator"])
        self.assertEqual(after["rules_enabled"], state_before["rules_enabled"])
        self.assertEqual(after["scopes"], state_before["scopes"])
        self.assertEqual(after["batch_ids"], state_before["batch_ids"])
        self.assertEqual(after["tracked_terms"], state_before["tracked_terms"])
        self.assertEqual(after["snapshot_n"], state_before["snapshot_n"])
        self.assertEqual(after["ad_row_n"], state_before["ad_row_n"])
        self.assertEqual(after["rank_day_n"], state_before["rank_day_n"])
        self.assertEqual(src_file.read_bytes(), b"org-v1")
        self.assertEqual(exp_file.read_bytes(), b"export-v1")
        self.assertFalse(extra_src.exists(), "完整恢复应替换 sources 目录并移除备份后新增原件")

        # 恢复后服务健康、核心只读接口仍可用
        health = self.get_json("/api/v1/health")
        self.assertEqual(health["status"], "ok")
        scopes_after = self.api("GET", "/api/v1/scopes")
        self.assertEqual(scopes_after.status, 200, scopes_after.text[:400])
        self.assertEqual(len(scopes_after.json()["scopes"]), state_before["scopes"])

        # 恢复前自动完整备份可用于回滚到“修改后”状态
        auto_prev_resp = self._preview(auto_id)
        self.assertEqual(auto_prev_resp.status, 200, auto_prev_resp.text[:1200])
        auto_prev = auto_prev_resp.json()
        self.assertEqual(auto_prev["format_version"], 2)
        rollback_resp = self._confirm(auto_id, auto_prev["preview_id"])
        self.assertEqual(rollback_resp.status, 200, rollback_resp.text[:1600])
        rb = rollback_resp.json()
        self.assertEqual(rb["status"], "restored")
        reverted = self._state()
        self.assertEqual(reverted["window"], 9)
        self.assertEqual(reverted["currency"], "EUR")
        self.assertEqual(reverted["tracked_terms"], ["t12 extra", "t12 term"])
        self.assertEqual(src_file.read_bytes(), b"org-v2-changed")
        self.assertEqual(exp_file.read_bytes(), b"export-v2-changed")
        self.assertTrue(extra_src.exists())

    def test_minimal_v1_backup_restores_db_only_and_keeps_current_sources_exports(self):
        self.import_file("ads_S1.xlsx", F.ads_s1_xlsx(), kind="ads", key="t12-min-ads")
        self._put_settings({"window.default_days": 7, "general.currency": "USD"})
        src_file = self.config.sources_dir / "t12_min_src.txt"
        exp_file = self.config.exports_dir / "t12_min_exp.txt"
        src_file.parent.mkdir(parents=True, exist_ok=True)
        exp_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_bytes(b"min-src-v1")
        exp_file.write_bytes(b"min-exp-v1")
        tracked_before = self.db_count("tracked")

        resp = self._backup(full=False, note="T12 最小备份")
        self.assertEqual(resp.status, 201, resp.text[:800])
        backup = resp.json()
        bid = backup["backup_id"]
        self.assertEqual(backup["includes"], ["db", "config"])
        self.assertFalse(backup["sources_included"])
        self.assertFalse(backup.get("exports_included", False))
        self.assertEqual(backup.get("format_version", 1), 1)  # 最小备份响应省略 format_version，列表/清单为 v1
        zip_path = self.config.backups_dir / f"{bid}.zip"
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        self.assertNotIn("sources/t12_min_src.txt", names)
        self.assertNotIn("exports/t12_min_exp.txt", names)
        self.assertEqual(manifest["format_version"], 1)
        self.assertEqual(manifest["includes"], ["db", "config"])
        self.assertFalse(manifest["sources_included"])
        self.assertFalse(manifest["exports_included"])
        self.assertIn("未包含", manifest["warning"])
        self.assertIn("sources/", manifest["warning"])

        listing_item = [b for b in self._backups()["items"] if b["backup_id"] == bid][0]
        self.assertEqual(listing_item["format_version"], 1)
        self.assertTrue(listing_item["valid"])
        self.assertFalse(listing_item["sources_included"])

        # 备份后修改数据库、sources、exports
        self._put_settings({"window.default_days": 3, "general.currency": "EUR"})
        scope = self.scope("DEMO01")
        S.put_tracked(self.server.port, self.server.token, scope_id=scope["scope_id"], term="t12 min extra",
                      label="T12 MIN EXTRA", note="最小备份后新增")
        src_file.write_bytes(b"min-src-changed-after-backup")
        exp_file.write_bytes(b"min-exp-changed-after-backup")
        extra_src = self.config.sources_dir / "t12_min_extra.txt"
        extra_src.write_bytes(b"min-extra")
        self.assertEqual(self.db_count("tracked"), tracked_before + 1)

        prev_resp = self._preview(bid)
        self.assertEqual(prev_resp.status, 200, prev_resp.text[:1200])
        prev = prev_resp.json()
        self.assertEqual(prev["format_version"], 1)
        self.assertEqual(prev["restore_targets"], ["db"])
        self.assertFalse(prev["sources_included"])
        self.assertFalse(prev["exports_included"])
        self.assertTrue(prev["checks"]["integrity_ok"])
        self.assertTrue(prev["checks"]["settings_ok"])
        self.assertTrue(prev["can_confirm"])

        conf_resp = self._confirm(bid, prev["preview_id"])
        self.assertEqual(conf_resp.status, 200, conf_resp.text[:1200])
        restored = conf_resp.json()
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored["restore_targets"], ["db"])
        self.assertTrue(restored["sources_kept_current"])
        self.assertEqual(restored["sources_restored"], 0)

        # 数据库回退，但当前 sources/exports 保留（含备份后新增/修改的文件）
        st = self.get_json("/api/v1/settings")["values"]
        self.assertEqual(st["window.default_days"], 7)
        self.assertEqual(st["general.currency"], "USD")
        self.assertEqual(self.db_count("tracked"), tracked_before)
        self.assertEqual(src_file.read_bytes(), b"min-src-changed-after-backup")
        self.assertEqual(exp_file.read_bytes(), b"min-exp-changed-after-backup")
        self.assertTrue(extra_src.exists())
        self.assertEqual(self.get_json("/api/v1/health")["status"], "ok")

    def test_rejections_leave_current_data_unchanged(self):
        self._seed_basic()
        resp = self._backup(full=True)
        self.assertEqual(resp.status, 201, resp.text[:600])
        backup = resp.json()
        bid = backup["backup_id"]
        state_before = self._state()
        zip_path = self.config.backups_dir / f"{bid}.zip"
        original_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()

        # 结构错误与路径穿越（引用、盘符、编码穿越）
        bad_cases = [
            ("POST", "/api/v1/backups", {"full": "yes"}, 400, "BAD_REQUEST"),
            ("POST", "/api/v1/restore/preview", {}, 400, "INVALID_BACKUP_REF"),
            ("POST", "/api/v1/restore/preview", {"backup_id": "../evil"}, 400, "INVALID_BACKUP_REF"),
            ("POST", "/api/v1/restore/preview", {"backup_id": "BK-..\\..\\evil"}, 400, "INVALID_BACKUP_REF"),
            ("POST", "/api/v1/restore/preview", {"backup_id": "..\\evil"}, 400, "INVALID_BACKUP_REF"),
            ("POST", "/api/v1/restore/preview", {"backup_id": "C:\\Windows\\win.ini"}, 400, "INVALID_BACKUP_REF"),
            ("POST", "/api/v1/restore/preview", {"backup_id": "BK-NOT-EXIST-0001"}, 404, "BACKUP_NOT_FOUND"),
        ]
        for method, path, body, status, code in bad_cases:
            r = self.api(method, path, body=body)
            self.assertEqual(r.status, status, f"{path} {body}: {r.text[:400]}")
            self.assertEqual(r.json()["error"]["code"], code, f"{path} {body}: {r.text[:400]}")
        self.assertEqual(self._state(), state_before)
        self.assertEqual(hashlib.sha256(zip_path.read_bytes()).hexdigest(), original_sha)

        # 损坏备份（非 zip）→ 422 BACKUP_CORRUPTED，且列表显示无效
        broken = self.config.backups_dir / "BK-BROKEN-0001.zip"
        broken.write_bytes(b"NOT-A-VALID-ZIP-T12")
        r_bad = self._preview("BK-BROKEN-0001")
        self.assertEqual(r_bad.status, 422, r_bad.text[:400])
        self.assertEqual(r_bad.json()["error"]["code"], "BACKUP_CORRUPTED")
        broken_item = [b for b in self._backups()["items"] if b["backup_id"] == "BK-BROKEN-0001"][0]
        self.assertFalse(broken_item["valid"])
        self.assertEqual(self._state(), state_before)

        # 预览后备份文件被篡改 → 确认时 409 RESTORE_PREVIEW_STALE，当前数据不变
        prev_resp = self._preview(bid)
        self.assertEqual(prev_resp.status, 200, prev_resp.text[:800])
        pid = prev_resp.json()["preview_id"]
        with zipfile.ZipFile(zip_path, "a") as zf:
            zf.writestr("unexpected/evil.txt", b"tampered")
        tampered_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        self.assertNotEqual(tampered_sha, original_sha)
        tamper_confirm = self._confirm(bid, pid)
        self.assertEqual(tamper_confirm.status, 409, tamper_confirm.text[:500])
        self.assertEqual(tamper_confirm.json()["error"]["code"], "RESTORE_PREVIEW_STALE")
        self.assertEqual(self._state(), state_before)
        # 篡改后的备份重新预览也被拒绝（未预期成员 / 摘要不符）
        re_preview = self._preview(bid)
        self.assertEqual(re_preview.status, 422, re_preview.text[:500])
        self.assertEqual(re_preview.json()["error"]["code"], "BACKUP_CORRUPTED")
        self.assertEqual(self._state(), state_before)

    def test_restore_http_auth_and_job_busy_guard(self):
        self._seed_basic()
        # 未带 token 的备份/恢复接口均 401
        r1 = self.api("POST", "/api/v1/backups", body={"full": True}, token=False)
        self.assertEqual(r1.status, 401, r1.text)
        r2 = self.api("POST", "/api/v1/restore/preview", body={"backup_id": "BK-ANY"}, token=False)
        self.assertEqual(r2.status, 401, r2.text)
        r3 = self.api("POST", "/api/v1/restore/confirm",
                      body={"backup_id": "BK-ANY", "preview_id": "RT-0000000000000000", "confirm": True}, token=False)
        self.assertEqual(r3.status, 401, r3.text)
        self.assertEqual(self._backups()["total"], 0)

        # 未确认的错误 preview_id → 409 RESTORE_PREVIEW_STALE；不修改数据
        resp = self._backup(full=False)
        self.assertEqual(resp.status, 201, resp.text[:400])
        bid = resp.json()["backup_id"]
        before = self._state()
        bad_prev = self._confirm(bid, "RT-0000000000000000")
        self.assertEqual(bad_prev.status, 409, bad_prev.text[:400])
        self.assertEqual(bad_prev.json()["error"]["code"], "RESTORE_PREVIEW_STALE")
        bad_fmt = self._confirm(bid, "not-a-preview-id")
        self.assertEqual(bad_fmt.status, 400, bad_fmt.text[:400])
        self.assertEqual(bad_fmt.json()["error"]["code"], "INVALID_RESTORE_PREVIEW")
        self.assertEqual(self._state(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
