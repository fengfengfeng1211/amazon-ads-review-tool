# -*- coding: utf-8 -*-
"""T9 完整备份与恢复（M7/T14）独立测试：全部使用合成数据与隔离临时数据目录。

覆盖：
- 完整备份 v2（db+config+sources+exports）与最小备份 v1（保留旧契约）格式；
- 预览校验（清单/版本/路径/大小/摘要/完整性/外键/行数/设置核对）与试恢复；
- 确认恢复：恢复前自动保护当前库、成功切换、失败回退保留旧目录、删除过期预览令牌；
- 恢复到空目录、原地恢复、v1 恢复保留现有原件；
- 拒绝：损坏/缺件/摘要不符/路径穿越（备份引用与 ZIP 成员）/版本不兼容/过期预览/未确认/任务忙；
- HTTP API：POST /api/v1/backups {full:true}、POST /api/v1/restore/preview、POST /api/v1/restore/confirm。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from conftest import IsolatedAppTestCase, http_request, start_server  # noqa: E402

from aoas_ads.api.app import LocalApplication  # noqa: E402
from aoas_ads.config import AppConfig  # noqa: E402
from aoas_ads.db.backup import (  # noqa: E402
    BACKUP_WARNING,
    CONFIG_MEMBER,
    DB_MEMBER,
    FULL_BACKUP_WARNING,
    MANIFEST_MEMBER,
    create_backup,
    list_backups,
)
from aoas_ads.db.bootstrap import initialize_database  # noqa: E402
from aoas_ads.db.connection import connect, foreign_key_check, integrity_check  # noqa: E402
from aoas_ads.db.migrations import current_version  # noqa: E402
from aoas_ads.db.restore import (  # noqa: E402
    RestoreError,
    confirm_restore,
    load_backup_descriptor,
    preview_restore,
    resolve_backup_path,
)
from aoas_ads.db.settings import all_settings, get_setting, set_setting  # noqa: E402


class RestoreTestBase(IsolatedAppTestCase):
    def _seed_data(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            now = self.clock()
            conn.execute(
                "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?,?,?,?,?,?,?)",
                ("S1", "DEMO", "US", "DEMO01", "USD", "Asia/Shanghai", now),
            )
            conn.execute(
                "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, "
                "mapping_json, state, revoked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("B1", "ads", "hash-1", "ads_S1.xlsx", "sources/ads_S1.xlsx", now, "ads-v4", "{}", "active", None),
            )
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                "attribution, coverage, revision, active) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("P1", "B1", "S1", "ads", "2027-01-03", "2027-01-03", 1, None, "7d", "full", 1, 1),
            )
            conn.execute(
                "INSERT INTO ad_row (id, snap, src_row, entity, campaign_id, term, state, clicks, raw_json) "
                "VALUES ('R1','P1',2,'关键词','C1','demo term','已启用',30,'{}')"
            )
            conn.execute(
                "INSERT INTO rank_day (snap, term, label, status, position, src_row) "
                "VALUES ('P1','demo term','DEMO TERM','ranked',18,2)"
            )
            conn.execute(
                "INSERT INTO tracked (scope_id, term, tag, label, enabled, note, updated_at) "
                "VALUES ('S1','demo term','重点','DEMO TERM',1,'原件备注',?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) "
                "VALUES ('RS1','common',1,?,'published','{}')",
                (now,),
            )
            conn.execute(
                "INSERT INTO review (id, snap, rules, created_at, status, revision) VALUES ('V1','P1','RS1',?,'submitted',2)",
                (now,),
            )
            conn.execute(
                "INSERT INTO candidate (review_id, row_id, rule_key, why, proposed_json, selected, final_json) "
                "VALUES ('V1','R1','pause','test','{}',1,'{}')"
            )
            conn.execute(
                "INSERT INTO export_run (id, review_id, token, created_at, file_key, state, manifest_json) "
                "VALUES ('E1','V1','tok-1',?,'out.xlsx','submitted','{}')",
                (now,),
            )
            conn.execute(
                "INSERT INTO action (id, export_id, row_id, before_json, desired_json) "
                "VALUES ('A1','E1','R1','{}','{}')"
            )
            set_setting(conn, "product_code.separator", "/", now_provider=self.clock)
        finally:
            conn.close()
        source_file = self.config.sources_dir / "ads_S1.xlsx"
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_bytes(b"synthetic-source-ads-S1")
        nested = self.config.sources_dir / "nested" / "extra.txt"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_bytes(b"nested synthetic original")
        export_file = self.config.exports_dir / "2027" / "out.xlsx"
        export_file.parent.mkdir(parents=True, exist_ok=True)
        export_file.write_bytes(b"synthetic-export-file")

    def _counts(self, config=None):
        cfg = config or self.config
        conn = connect(cfg.db_path, read_only=True)
        try:
            out = {}
            for table in ("scope", "batch", "snapshot", "ad_row", "rank_day", "tracked", "rule_set",
                          "review", "candidate", "export_run", "action", "event"):
                out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            return out
        finally:
            conn.close()

    def _rewrite_zip(self, src: Path, dst: Path, *, replacements=None, remove=None, manifest_data=None):
        replacements = replacements or {}
        with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                name = info.filename
                if remove and name in remove:
                    continue
                data = zin.read(name)
                if name == MANIFEST_MEMBER and manifest_data is not None:
                    data = json.dumps(manifest_data, ensure_ascii=False, indent=2).encode("utf-8")
                elif name in replacements:
                    data = replacements[name]
                zout.writestr(name, data)


class TestRestoreService(RestoreTestBase):
    def test_full_backup_format_and_restore_to_empty_dir(self):
        self._seed_data()
        backup = create_backup(self.config, note="完整备份", clock=self.clock, full=True)
        self.assertEqual(backup["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(backup["sources_included"])
        self.assertTrue(backup["exports_included"])
        self.assertTrue(backup["restore_supported"])
        self.assertEqual(backup["format_version"], 2)
        self.assertIn("本地业务数据", backup["warning"])
        self.assertIn("妥善保存", FULL_BACKUP_WARNING)
        backup_path = Path(backup["path"])
        with zipfile.ZipFile(backup_path, "r") as zf:
            names = set(zf.namelist())
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
        self.assertIn("sources/ads_S1.xlsx", names)
        self.assertIn("sources/nested/extra.txt", names)
        self.assertIn("exports/2027/out.xlsx", names)
        self.assertEqual(manifest["format_version"], 2)
        self.assertTrue(manifest["sources_included"])
        self.assertTrue(manifest["restore_supported"])
        self.assertEqual(manifest["includes"], ["db", "config", "sources", "exports"])
        named = {entry["name"] for entry in manifest["files"]}
        self.assertIn("sources/ads_S1.xlsx", named)
        self.assertIn("exports/2027/out.xlsx", named)

        # 备份后修改当前库：确认恢复后回到备份时点，且当前库自动备份保护
        conn = connect(self.config.db_path)
        try:
            conn.execute(
                "UPDATE tracked SET note = '修改后备注' WHERE scope_id='S1' AND term='demo term'"
            )
            conn.execute(
                "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?,?,?,?,?,?,?)",
                ("S2", "DEMO", "US", "DEMO02", "USD", "Asia/Shanghai", self.clock()),
            )
        finally:
            conn.close()
        (self.config.sources_dir / "after_backup.txt").write_bytes(b"added after backup")

        preview = preview_restore(self.config, backup_id=backup["backup_id"], clock=self.clock)
        self.assertTrue(preview["can_confirm"])
        self.assertEqual(preview["format_version"], 2)
        self.assertEqual(preview["restore_targets"], ["db", "sources", "exports"])
        self.assertTrue(preview["sources_included"])
        self.assertTrue(preview["checks"]["integrity_ok"])
        self.assertTrue(preview["checks"]["foreign_keys_ok"])
        self.assertTrue(preview["checks"]["settings_ok"])
        self.assertEqual(preview["to_restore"]["counts"]["scope"], 1)
        self.assertEqual(preview["to_restore"]["counts"]["tracked"], 1)
        self.assertEqual(preview["to_restore"]["sources_restored"], 2)
        self.assertEqual(preview["to_restore"]["exports_restored"], 1)
        self.assertTrue(preview["current_protection"]["auto_backup"])
        conflicts = {c["table"]: c for c in preview["conflicts"]}
        self.assertEqual(conflicts["scope"]["current"], 2)
        self.assertEqual(conflicts["scope"]["backup"], 1)
        # 预览不得修改当前数据或文件
        self.assertEqual(self._counts()["scope"], 2)
        self.assertTrue((self.config.sources_dir / "after_backup.txt").is_file())

        result = confirm_restore(
            self.config,
            preview_id=preview["preview_id"],
            backup_id=backup["backup_id"],
            confirm=True,
            clock=self.clock,
        )
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["backup_id"], backup["backup_id"])
        self.assertTrue(result["checks"]["integrity_ok"])
        self.assertTrue(result["checks"]["foreign_keys_ok"])
        self.assertTrue(result["checks"]["settings_ok"])
        self.assertEqual(result["counts"]["scope"], 1)
        self.assertEqual(result["counts"]["tracked"], 1)
        self.assertEqual(result["counts"]["ad_row"], 1)
        self.assertEqual(result["counts"]["rule_set"], 1)
        self.assertEqual(result["counts"]["review"], 1)
        self.assertEqual(result["counts"]["candidate"], 1)
        self.assertEqual(result["counts"]["export_run"], 1)
        self.assertEqual(result["counts"]["action"], 1)
        # 当前库保护：恢复前自动生成完整备份，且保存修改后状态
        pre = result["pre_restore_backup"]
        self.assertIsNotNone(pre)
        self.assertTrue(pre["sources_included"])
        self.assertTrue(Path(pre["path"]).is_file())
        # 检查恢复前备份为完整备份且包含修改后的数据
        pre_path = Path(pre["path"])
        with zipfile.ZipFile(pre_path, "r") as zf:
            pre_manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
        self.assertEqual(pre_manifest["format_version"], 2)
        self.assertIn("sources/after_backup.txt", set(pre_manifest["files"][i]["name"] for i in range(len(pre_manifest["files"]))))
        # 当前数据库状态已恢复为备份时点
        conn = connect(self.config.db_path, read_only=True)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scope WHERE id='S2'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT note FROM tracked").fetchone()[0], "原件备注")
            self.assertEqual(integrity_check(conn), "ok")
            self.assertEqual(foreign_key_check(conn), [])
            sep = get_setting(conn, "product_code.separator")
            self.assertEqual(sep, "/")
            self.assertEqual(current_version(conn), 1)
        finally:
            conn.close()
        self.assertFalse((self.config.sources_dir / "after_backup.txt").exists())
        self.assertEqual((self.config.sources_dir / "ads_S1.xlsx").read_bytes(), b"synthetic-source-ads-S1")
        self.assertEqual((self.config.exports_dir / "2027" / "out.xlsx").read_bytes(), b"synthetic-export-file")
        # 备份列表包含当前备份与恢复前自动备份
        listed = {it["backup_id"]: it for it in list_backups(self.config)}
        self.assertIn(backup["backup_id"], listed)
        self.assertIn(pre["backup_id"], listed)
        self.assertTrue(listed[pre["backup_id"]]["restore_supported"])
        # 过期预览令牌清理：二次确认应要求重新预览
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(
                self.config,
                preview_id=preview["preview_id"],
                backup_id=backup["backup_id"],
                confirm=True,
                clock=self.clock,
            )
        self.assertEqual(ctx.exception.code, "RESTORE_PREVIEW_STALE")
        # 清理临时 stage
        self.assertEqual(list(self.config.tmp_dir.glob("restore-stage-*")), [])

    def test_restore_full_backup_into_empty_data_dir(self):
        self._seed_data()
        backup = create_backup(self.config, note="恢复到空目录", clock=self.clock, full=True)
        target_dir = self.base_dir / "fresh-data-dir"
        target = AppConfig(data_dir=target_dir)
        target.ensure_dirs()
        shutil.copy2(Path(backup["path"]), target.backups_dir / Path(backup["path"]).name)

        preview = preview_restore(target, backup_id=backup["backup_id"], clock=self.clock)
        self.assertFalse(preview["current"]["has_data"])
        self.assertEqual(preview["current"]["counts"], {})
        self.assertFalse(preview["current_protection"]["auto_backup"])
        result = confirm_restore(
            target,
            preview_id=preview["preview_id"],
            backup_id=backup["backup_id"],
            confirm=True,
            clock=self.clock,
        )
        self.assertIsNone(result["pre_restore_backup"])
        self.assertEqual(result["counts"]["scope"], 1)
        self.assertEqual(result["counts"]["tracked"], 1)
        self.assertEqual((target.sources_dir / "ads_S1.xlsx").read_bytes(), b"synthetic-source-ads-S1")
        self.assertEqual((target.sources_dir / "nested" / "extra.txt").read_bytes(), b"nested synthetic original")
        self.assertEqual((target.exports_dir / "2027" / "out.xlsx").read_bytes(), b"synthetic-export-file")
        conn = connect(target.db_path, read_only=True)
        try:
            self.assertEqual(integrity_check(conn), "ok")
            self.assertEqual(foreign_key_check(conn), [])
            self.assertEqual(conn.execute("SELECT product FROM scope").fetchone()[0], "DEMO01")
            self.assertEqual(all_settings(conn)["product_code.separator"], "/")
        finally:
            conn.close()

    def test_minimal_v1_backup_restore_keeps_existing_sources(self):
        self._seed_data()
        minimal = create_backup(self.config, note="最小备份", clock=self.clock)
        self.assertEqual(minimal["format_version"] if "format_version" in minimal else 1, 1)
        self.assertIn("sources/", minimal["warning"])
        self.assertIn("恢复功能", minimal["warning"])
        self.assertNotIn("M7", minimal["warning"])
        # 修改当前库并新增原件
        conn = connect(self.config.db_path)
        try:
            conn.execute(
                "INSERT INTO tracked (scope_id, term, tag, label, enabled, updated_at) VALUES ('S1','new term','重点','NEW',1,?)",
                (self.clock(),),
            )
        finally:
            conn.close()
        (self.config.sources_dir / "keep-me.xlsx").write_bytes(b"current-original")

        preview = preview_restore(self.config, backup_id=minimal["backup_id"], clock=self.clock)
        self.assertEqual(preview["format_version"], 1)
        self.assertEqual(preview["restore_targets"], ["db"])
        self.assertFalse(preview["sources_included"])
        self.assertEqual(preview["sources_in_backup"], 0)
        self.assertTrue(any("最小备份" in w for w in preview["warnings"]))
        result = confirm_restore(
            self.config,
            preview_id=preview["preview_id"],
            backup_id=minimal["backup_id"],
            confirm=True,
            clock=self.clock,
        )
        self.assertEqual(result["restore_targets"], ["db"])
        self.assertTrue(result["sources_kept_current"])
        self.assertEqual(result["counts"]["tracked"], 1)
        # 最小备份不包含原件：现有 sources/exports 保留
        self.assertEqual((self.config.sources_dir / "keep-me.xlsx").read_bytes(), b"current-original")
        self.assertEqual((self.config.sources_dir / "ads_S1.xlsx").read_bytes(), b"synthetic-source-ads-S1")
        self.assertEqual((self.config.exports_dir / "2027" / "out.xlsx").read_bytes(), b"synthetic-export-file")
        # 当前库保护仍生成完整备份（含当前原件）
        self.assertIsNotNone(result["pre_restore_backup"])
        self.assertTrue(result["pre_restore_backup"]["sources_included"])

    def test_preview_only_accepts_managed_backups_and_rejects_traversal(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        outside = self.base_dir / f"{backup['backup_id']}.zip"
        shutil.copy2(Path(backup["path"]), outside)
        bad_refs = [
            "../outside",
            "BK-../evil",
            "BK-abc/../../x",
            "BK-abc\\..\\x",
            str(outside),
            "BK-abc:stream",
            "..\\BK-abc",
        ]
        for ref in bad_refs:
            with self.assertRaises(RestoreError) as ctx:
                resolve_backup_path(self.config, ref)
            self.assertEqual(ctx.exception.status, 400, ref)
            self.assertEqual(ctx.exception.code, "INVALID_BACKUP_REF", ref)
        # 受管目录外同名文件不可通过编号读取
        outside_name = self.base_dir / "BK-outside.zip"
        shutil.copy2(Path(backup["path"]), outside_name)
        with self.assertRaises(RestoreError) as ctx:
            resolve_backup_path(self.config, "BK-outside")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "BACKUP_NOT_FOUND")
        # 通过 HTTP 预览越界引用应 400
        with self.assertRaises(RestoreError):
            preview_restore(self.config, backup_id="../../etc/passwd", clock=self.clock)

    def test_corrupted_missing_and_tampered_backups_are_rejected(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        good_path = Path(backup["path"])
        before = self._counts()
        backups_dir = self.config.backups_dir

        # 1) 完全不是 zip
        corrupt_id = "BK-corrupt-notzip"
        (backups_dir / f"{corrupt_id}.zip").write_bytes(b"this is not a zip file")
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=corrupt_id, clock=self.clock)
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

        # 2) 成员摘要不符：替换 db.sqlite3 内容但保留原清单
        tampered_id = "BK-tampered-db"
        self._rewrite_zip(good_path, backups_dir / f"{tampered_id}.zip", replacements={DB_MEMBER: b"tampered-db-bytes"})
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=tampered_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

        # 3) 缺件：删除 sources 成员
        missing_id = "BK-missing-member"
        self._rewrite_zip(good_path, backups_dir / f"{missing_id}.zip", remove={"sources/ads_S1.xlsx"})
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=missing_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

        # 4) 清单不是合法 JSON
        badjson_id = "BK-bad-manifest"
        self._rewrite_zip(good_path, backups_dir / f"{badjson_id}.zip", replacements={MANIFEST_MEMBER: b"{not-json"})
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=badjson_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

        # 5) 缺 db.sqlite3
        nodb_id = "BK-no-db"
        with zipfile.ZipFile(good_path, "r") as zin:
            manifest = json.loads(zin.read(MANIFEST_MEMBER).decode("utf-8"))
        manifest_nodb = dict(manifest)
        manifest_nodb["files"] = [f for f in manifest["files"] if f["name"] in (CONFIG_MEMBER, "sources/ads_S1.xlsx", "sources/nested/extra.txt", "exports/2027/out.xlsx")]
        self._rewrite_zip(good_path, backups_dir / f"{nodb_id}.zip", remove={DB_MEMBER}, manifest_data=manifest_nodb)
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=nodb_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

        # 当前库始终不变
        self.assertEqual(self._counts(), before)
        self.assertTrue((self.config.sources_dir / "ads_S1.xlsx").is_file())

    def test_zip_member_path_traversal_rejected_without_extracting(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        good_path = Path(backup["path"])
        with zipfile.ZipFile(good_path, "r") as zf:
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
        evil_id = "BK-zip-slip"
        evil_payload = b"evil-outside"
        evil_manifest = dict(manifest)
        evil_manifest["files"] = list(manifest["files"]) + [
            {"name": "../evil.txt", "sha256": __import__("hashlib").sha256(evil_payload).hexdigest(), "size_bytes": len(evil_payload)}
        ]
        evil_zip = self.config.backups_dir / f"{evil_id}.zip"
        with zipfile.ZipFile(good_path, "r") as zin, zipfile.ZipFile(evil_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename == MANIFEST_MEMBER:
                    data = json.dumps(evil_manifest, ensure_ascii=False).encode("utf-8")
                zout.writestr(info.filename, data)
            zout.writestr("../evil.txt", evil_payload)
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=evil_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")
        self.assertFalse((self.config.data_dir / "evil.txt").exists())
        self.assertFalse((self.config.tmp_dir / "evil.txt").exists())
        self.assertFalse((self.base_dir / "evil.txt").exists())

    def test_version_incompatible_rejected_and_current_unchanged(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        good_path = Path(backup["path"])
        before = self._counts()
        with zipfile.ZipFile(good_path, "r") as zf:
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
        newer = dict(manifest)
        newer["schema_version"] = 999
        future_id = "BK-future-schema"
        self._rewrite_zip(good_path, self.config.backups_dir / f"{future_id}.zip", manifest_data=newer)
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=future_id, clock=self.clock)
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "BACKUP_VERSION_INCOMPATIBLE")
        future_fmt = dict(manifest)
        future_fmt["format_version"] = 99
        fmt_id = "BK-future-format"
        self._rewrite_zip(good_path, self.config.backups_dir / f"{fmt_id}.zip", manifest_data=future_fmt)
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=fmt_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_VERSION_INCOMPATIBLE")
        self.assertEqual(self._counts(), before)

    def test_settings_mismatch_in_backup_rejected(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        good_path = Path(backup["path"])
        with zipfile.ZipFile(good_path, "r") as zf:
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
            config_payload = json.loads(zf.read(CONFIG_MEMBER).decode("utf-8"))
        bad_config = dict(config_payload)
        bad_settings = dict(config_payload["settings"])
        bad_settings["product_code.separator"] = "WRONG"
        bad_config["settings"] = bad_settings
        config_bytes = json.dumps(bad_config, ensure_ascii=False, indent=2).encode("utf-8")
        bad_manifest = dict(manifest)
        bad_manifest["files"] = []
        for entry in manifest["files"]:
            if entry["name"] == CONFIG_MEMBER:
                import hashlib

                bad_manifest["files"].append(
                    {"name": CONFIG_MEMBER, "sha256": hashlib.sha256(config_bytes).hexdigest(), "size_bytes": len(config_bytes)}
                )
            else:
                bad_manifest["files"].append(entry)
        bad_id = "BK-bad-settings"
        self._rewrite_zip(
            good_path,
            self.config.backups_dir / f"{bad_id}.zip",
            replacements={CONFIG_MEMBER: config_bytes},
            manifest_data=bad_manifest,
        )
        with self.assertRaises(RestoreError) as ctx:
            preview_restore(self.config, backup_id=bad_id, clock=self.clock)
        self.assertEqual(ctx.exception.code, "BACKUP_CORRUPTED")

    def test_confirm_requires_preview_and_matches_digest(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        preview = preview_restore(self.config, backup_id=backup["backup_id"], clock=self.clock)
        # 未显式确认
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(self.config, preview_id=preview["preview_id"], backup_id=backup["backup_id"], confirm=False, clock=self.clock)
        self.assertEqual(ctx.exception.code, "RESTORE_NEEDS_CONFIRM")
        # 无效预览编号
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(self.config, preview_id="../bad", backup_id=backup["backup_id"], confirm=True, clock=self.clock)
        self.assertEqual(ctx.exception.code, "INVALID_RESTORE_PREVIEW")
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(self.config, preview_id="RT-0000000000000000", backup_id=backup["backup_id"], confirm=True, clock=self.clock)
        self.assertEqual(ctx.exception.code, "RESTORE_PREVIEW_STALE")
        # 预览后备份文件被替换（摘要变化）→ 409 需重新预览
        other = create_backup(self.config, note="另一个备份", clock=self.clock, full=True)
        Path(backup["path"]).write_bytes(Path(other["path"]).read_bytes())
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(self.config, preview_id=preview["preview_id"], backup_id=backup["backup_id"], confirm=True, clock=self.clock)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "RESTORE_PREVIEW_STALE")
        self.assertEqual(self._counts()["scope"], 1)

    def test_restore_busy_when_job_running(self):
        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        preview = preview_restore(self.config, backup_id=backup["backup_id"], clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            conn.execute(
                "INSERT INTO job (id, kind, state, stage, cancellable, payload_json, created_at, updated_at) "
                "VALUES ('J-running','import_preview','running','parsing',1,'{}',?,?)",
                (self.clock(), self.clock()),
            )
        finally:
            conn.close()
        before = self._counts()
        with self.assertRaises(RestoreError) as ctx:
            confirm_restore(self.config, preview_id=preview["preview_id"], backup_id=backup["backup_id"], confirm=True, clock=self.clock)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "RESTORE_BUSY")
        self.assertEqual(self._counts(), before)

    def test_swap_failure_rolls_back_and_keeps_old_data(self):
        import aoas_ads.db.restore as restore_mod

        self._seed_data()
        backup = create_backup(self.config, clock=self.clock, full=True)
        # 修改当前库以区分恢复前后
        conn = connect(self.config.db_path)
        try:
            conn.execute("UPDATE tracked SET note = 'failure-rollback-note'")
        finally:
            conn.close()
        (self.config.sources_dir / "current-only.txt").write_bytes(b"current-only")
        preview = preview_restore(self.config, backup_id=backup["backup_id"], clock=self.clock)
        real_move = restore_mod._move_dir
        calls = {"n": 0}

        def flaky_move(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated swap failure")
            return real_move(src, dst)

        with mock.patch.object(restore_mod, "_move_dir", side_effect=flaky_move):
            with self.assertRaises(RestoreError) as ctx:
                confirm_restore(self.config, preview_id=preview["preview_id"], backup_id=backup["backup_id"], confirm=True, clock=self.clock)
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(ctx.exception.code, "RESTORE_FAILED")
        # 旧库与旧目录保留
        conn = connect(self.config.db_path, read_only=True)
        try:
            self.assertEqual(conn.execute("SELECT note FROM tracked").fetchone()[0], "failure-rollback-note")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scope").fetchone()[0], 1)
            self.assertEqual(integrity_check(conn), "ok")
        finally:
            conn.close()
        self.assertEqual((self.config.sources_dir / "current-only.txt").read_bytes(), b"current-only")
        self.assertEqual((self.config.sources_dir / "ads_S1.xlsx").read_bytes(), b"synthetic-source-ads-S1")
        # 恢复前自动备份已生成且留在 backups/；临时 stage 已清理
        listed = [it["backup_id"] for it in list_backups(self.config)]
        self.assertGreaterEqual(len(listed), 2)
        self.assertEqual(list(self.config.tmp_dir.glob("restore-stage-*")), [])
        self.assertEqual(list(self.config.data_dir.glob(".restore-old-*")), [])


class TestRestoreHttpApi(RestoreTestBase):
    def _start(self, token="restore-token-1"):
        app = LocalApplication(self.config, clock=self.clock, token=token)
        server = start_server(app)
        self.addCleanup(server.stop)
        return server

    def test_http_full_backup_preview_confirm_flow(self):
        # 启动应用初始化库后通过接口做完整备份
        server = self._start(token="restore-token-1")
        port, token = server.port, server.token
        self.assertEqual(http_request(port, "POST", "/api/v1/restore/preview", token=token, body={"backup_id": "BK-none"}).status, 404)
        # 未确认直接 confirm → 400
        r_need = http_request(
            port, "POST", "/api/v1/restore/confirm", token=token,
            body={"backup_id": "BK-none", "preview_id": "RT-0000000000000000", "confirm": False},
        )
        self.assertEqual(r_need.status, 400)
        self.assertEqual(r_need.json()["error"]["code"], "RESTORE_NEEDS_CONFIRM")
        # 路径穿越 backup_id → 400
        r_bad = http_request(port, "POST", "/api/v1/restore/preview", token=token, body={"backup_id": "../evil"})
        self.assertEqual(r_bad.status, 400)
        self.assertEqual(r_bad.json()["error"]["code"], "INVALID_BACKUP_REF")
        # 未带会话凭据 → 401
        r_unauth = http_request(port, "POST", "/api/v1/restore/preview", body={"backup_id": "BK-none"})
        self.assertEqual(r_unauth.status, 401)

        # 写入合成数据并生成完整备份（HTTP）
        conn = connect(self.config.db_path)
        try:
            now = self.clock()
            conn.execute(
                "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?,?,?,?,?,?,?)",
                ("S1", "DEMO", "US", "DEMO01", "USD", "Asia/Shanghai", now),
            )
            conn.execute(
                "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, "
                "mapping_json, state, revoked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("B1", "ads", "hash-1", "ads_S1.xlsx", "sources/ads_S1.xlsx", now, "ads-v4", "{}", "active", None),
            )
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                "attribution, coverage, revision, active) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("P1", "B1", "S1", "ads", "2027-01-03", "2027-01-03", 1, None, "7d", "full", 1, 1),
            )
            conn.execute(
                "INSERT INTO tracked (scope_id, term, tag, label, enabled, note, updated_at) "
                "VALUES ('S1','demo term','重点','DEMO',1,'DEMO',?)",
                (now,),
            )
        finally:
            conn.close()
        (self.config.sources_dir / "ads_S1.xlsx").write_bytes(b"synthetic-source-http")
        (self.config.exports_dir / "out.xlsx").write_bytes(b"synthetic-export-http")

        r_full = http_request(port, "POST", "/api/v1/backups", token=token, body={"note": "HTTP 完整备份", "full": True})
        self.assertEqual(r_full.status, 201, r_full.text[:300])
        payload = r_full.json()
        self.assertEqual(payload["includes"], ["db", "config", "sources", "exports"])
        self.assertTrue(payload["sources_included"])
        self.assertEqual(payload["format_version"], 2)
        bad_full = http_request(port, "POST", "/api/v1/backups", token=token, body={"full": "yes"})
        self.assertEqual(bad_full.status, 400)

        listing = http_request(port, "GET", "/api/v1/backups", token=token).json()
        self.assertTrue(listing["restore_supported"])
        self.assertTrue(listing["full_backup_supported"])

        # 修改当前数据后预览+确认恢复
        conn = connect(self.config.db_path)
        try:
            conn.execute("UPDATE tracked SET note = 'http-changed'")
        finally:
            conn.close()
        r_prev = http_request(
            port, "POST", "/api/v1/restore/preview", token=token,
            body={"backup_id": payload["backup_id"], "file_name": payload["file_name"]},
        )
        self.assertEqual(r_prev.status, 200, r_prev.text[:400])
        prev = r_prev.json()
        self.assertTrue(prev["preview_id"].startswith("RT-"))
        self.assertTrue(prev["checks"]["integrity_ok"])
        self.assertEqual(prev["to_restore"]["counts"]["scope"], 1)
        self.assertEqual(prev["to_restore"]["sources_restored"], 1)
        self.assertEqual(prev["to_restore"]["exports_restored"], 1)
        # 未知字段/缺 backup_id → 400
        r_missing = http_request(port, "POST", "/api/v1/restore/preview", token=token, body={})
        self.assertEqual(r_missing.status, 400)

        r_conf = http_request(
            port, "POST", "/api/v1/restore/confirm", token=token,
            body={"backup_id": payload["backup_id"], "preview_id": prev["preview_id"], "confirm": True},
        )
        self.assertEqual(r_conf.status, 200, r_conf.text[:400])
        result = r_conf.json()
        self.assertEqual(result["status"], "restored")
        self.assertIsNotNone(result["pre_restore_backup"])
        self.assertTrue(result["checks"]["integrity_ok"])
        conn = connect(self.config.db_path, read_only=True)
        try:
            self.assertEqual(conn.execute("SELECT note FROM tracked").fetchone()[0], "DEMO")
        finally:
            conn.close()
        # 恢复后健康检查正常
        health = http_request(port, "GET", "/api/v1/health", token=token)
        self.assertEqual(health.status, 200)
        self.assertEqual(health.json()["status"], "ok")


if __name__ == "__main__":
    unittest.main()
