# -*- coding: utf-8 -*-
"""T1 基础工程/数据层/本地服务/备份/夹具底座测试。

运行（无需 pytest）::

    python tests/v4/test_foundation.py
    python -m unittest discover -s tests/v4 -t tests/v4 -p "test_*.py"
"""

from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from conftest import (  # noqa: E402
    FIXED_NOW,
    REPO_ROOT,
    FixedClock,
    IsolatedAppTestCase,
    http_request,
    multipart_body,
    port_is_closed,
    start_server,
)

from aoas_ads import APP_NAME, APP_VERSION  # noqa: E402
from aoas_ads.api.app import LocalApplication, parse_multipart  # noqa: E402
from aoas_ads.config import DEFAULT_SETTINGS, AppConfig  # noqa: E402
from aoas_ads.db.backup import (  # noqa: E402
    CONFIG_MEMBER,
    DB_MEMBER,
    MANIFEST_MEMBER,
    create_backup,
    list_backups,
)
from aoas_ads.db.bootstrap import db_health, initialize_database  # noqa: E402
from aoas_ads.db.connection import connect, integrity_check, transaction  # noqa: E402
from aoas_ads.db.migrations import apply_migrations, current_version  # noqa: E402
from aoas_ads.db.settings import all_settings, get_setting, set_setting, stored_settings  # noqa: E402
from aoas_ads.jobs import JobCancelled, JobManager  # noqa: E402
from fixtures.generator import (  # noqa: E402
    DEMO_SCOPE,
    sha256_bytes,
    sha256_file,
    write_csv,
    write_xlsx,
    xlsx_bytes,
)

EXPECTED_TABLES = {
    "scope",
    "settings",
    "mapping_profile",
    "batch",
    "snapshot",
    "ad_row",
    "rank_day",
    "tracked",
    "job",
    "rule_set",
    "review",
    "candidate",
    "export_run",
    "action",
    "event",
    "schema_version",
}


def _table_names(conn: sqlite3.Connection) -> set:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _seed_scope_batch(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO scope (id, store, market, product, currency, tz, created_at) VALUES (?,?,?,?,?,?,?)",
        ("S1", "DEMO", "US", "DEMO01", "USD", "Asia/Shanghai", FIXED_NOW),
    )
    conn.execute(
        "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, mapping_json, "
        "state, revoked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("B1", "ads", "hash1", "ads_S1.xlsx", "sources/ads_S1.xlsx", FIXED_NOW, "v4-test", "{}", "active", None),
    )
    conn.execute(
        "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
        "attribution, coverage, revision, active) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("P1", "B1", "S1", "ads", "2027-01-03", "2027-01-03", 1, None, "7d", "full", 1, 1),
    )


class TestIsolationAndConfig(IsolatedAppTestCase):
    def test_env_isolated_data_dir_and_layout(self):
        resolved = self.data_dir.resolve()
        self.assertEqual(self.config.data_dir, resolved)
        self.assertEqual(os.environ["AOAS_DATA_DIR"], str(self.data_dir))
        for sub in ("db", "sources", "exports", "backups", "logs", "tmp"):
            self.assertTrue((resolved / sub).is_dir(), f"缺少子目录 {sub}")
        self.assertEqual(self.config.db_path, resolved / "db" / "aoas_v4.sqlite3")
        self.assertEqual(self.config.mode, "test")
        # 数据目录必须在临时隔离目录内，不在仓库内
        try:
            resolved.relative_to(REPO_ROOT)
            self.fail("隔离数据目录不应落在仓库内")
        except ValueError:
            pass

    def test_explicit_data_dir_overrides_env(self):
        other = self.base_dir / "other-data"
        cfg = AppConfig.from_env(other)
        self.assertEqual(cfg.data_dir, other.resolve())

    def test_default_data_dir_when_env_unset(self):
        old = os.environ.pop("AOAS_DATA_DIR", None)
        try:
            default = AppConfig.from_env().data_dir
        finally:
            if old is not None:
                os.environ["AOAS_DATA_DIR"] = old
        try:
            default.relative_to(REPO_ROOT)
            self.fail("默认数据目录不应位于仓库内")
        except ValueError:
            pass


class TestMigrationAndSchema(IsolatedAppTestCase):
    def test_fresh_database_and_expected_tables(self):
        result = initialize_database(self.config, clock=self.clock)
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["integrity"], "ok")
        self.assertTrue(self.config.db_path.is_file())
        conn = connect(self.config.db_path)
        try:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            tables = _table_names(conn)
            self.assertTrue(EXPECTED_TABLES.issubset(tables), f"缺表：{EXPECTED_TABLES - tables}")
            self.assertEqual(current_version(conn), 1)
            row = conn.execute("SELECT version, name FROM schema_version").fetchone()
            self.assertEqual((row["version"], row["name"]), (1, "initial"))
            triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertIn("trg_candidate_snapshot_insert", triggers)
            self.assertIn("trg_action_in_review_insert", triggers)
            self.assertIn("trg_event_scope_insert", triggers)
        finally:
            conn.close()
        health = db_health(self.config)
        self.assertTrue(health["db_initialized"])
        self.assertEqual(health["schema_version"], 1)
        # 默认设置已写入
        conn = connect(self.config.db_path)
        try:
            self.assertEqual(get_setting(conn, "product_code.segment_index"), 4)
        finally:
            conn.close()

    def test_initialize_is_idempotent(self):
        first = initialize_database(self.config, clock=self.clock)
        self.assertEqual(first["schema_version"], 1)
        second = initialize_database(self.config, clock=self.clock)
        self.assertEqual(second["schema_version"], 1)
        self.assertEqual(second["migrations"]["from"], 1)
        self.assertEqual(second["migrations"]["to"], 1)
        self.assertEqual(second["migrations"]["applied"], [])
        self.assertIsNone(second["migrations"]["pre_backup"])
        self.assertEqual(second["settings_seeded"], 0)
        pre_dir = self.config.db_dir / "pre_migration"
        self.assertFalse(pre_dir.exists() and any(pre_dir.iterdir()))

    def test_upgrade_migration_creates_consistency_backup(self):
        initialize_database(self.config, clock=self.clock)
        migrations_dir = self.base_dir / "custom-migrations"
        migrations_dir.mkdir()
        original = Path(__file__).resolve().parents[2] / "aoas_ads" / "db" / "migrations" / "0001_initial.sql"
        shutil.copyfile(original, migrations_dir / "0001_initial.sql")
        (migrations_dir / "0002_add_test_table.sql").write_text(
            "-- 测试迁移\nCREATE TABLE test_extra (id TEXT PRIMARY KEY, value TEXT);\n", encoding="utf-8"
        )
        backup_dir = self.config.db_dir / "pre_migration_test"
        conn = connect(self.config.db_path)
        try:
            result = apply_migrations(
                conn,
                db_path=self.config.db_path,
                migrations_dir=migrations_dir,
                backup_dir=backup_dir,
                now_provider=self.clock,
            )
            self.assertEqual(result["from"], 1)
            self.assertEqual(result["to"], 2)
            self.assertEqual(result["applied"], [{"version": 2, "name": "add_test_table"}])
            self.assertIn("test_extra", _table_names(conn))
            self.assertEqual(current_version(conn), 2)
            self.assertIsNotNone(result["pre_backup"])
            backup_file = Path(result["pre_backup"])
            self.assertTrue(backup_file.is_file())
            self.assertEqual(backup_file.parent, backup_dir.resolve() if backup_dir.is_absolute() else backup_dir)
        finally:
            conn.close()
        # 迁移前副本应仍是版本 1 且完整
        backup_conn = connect(Path(result["pre_backup"]), read_only=True)
        try:
            self.assertEqual(current_version(backup_conn), 1)
            self.assertEqual(integrity_check(backup_conn), "ok")
            self.assertNotIn("test_extra", _table_names(backup_conn))
        finally:
            backup_conn.close()

    def test_failed_migration_rolls_back_and_keeps_backup(self):
        initialize_database(self.config, clock=self.clock)
        migrations_dir = self.base_dir / "bad-migrations"
        migrations_dir.mkdir()
        original = Path(__file__).resolve().parents[2] / "aoas_ads" / "db" / "migrations" / "0001_initial.sql"
        shutil.copyfile(original, migrations_dir / "0001_initial.sql")
        (migrations_dir / "0002_broken.sql").write_text(
            "-- 故意失败：先建表后写非法 SQL\nCREATE TABLE partial_should_rollback (id TEXT);\n"
            "THIS IS NOT VALID SQL;\n",
            encoding="utf-8",
        )
        backup_dir = self.config.db_dir / "pre_migration_bad"
        conn = connect(self.config.db_path)
        try:
            with self.assertRaises(sqlite3.Error):
                apply_migrations(
                    conn,
                    db_path=self.config.db_path,
                    migrations_dir=migrations_dir,
                    backup_dir=backup_dir,
                    now_provider=self.clock,
                )
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            self.assertEqual(current_version(conn), 1)
            self.assertNotIn("partial_should_rollback", _table_names(conn))
        finally:
            conn.close()
        backups = list(backup_dir.glob("*.sqlite3"))
        self.assertEqual(len(backups), 1)
        backup_conn = connect(backups[0], read_only=True)
        try:
            self.assertEqual(current_version(backup_conn), 1)
            self.assertEqual(integrity_check(backup_conn), "ok")
        finally:
            backup_conn.close()

    def test_schema_constraints(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            _seed_scope_batch(conn)
            # 同键最多一个 active
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                    "attribution, coverage, revision, active) VALUES ('P_dup','B1','S1','ads','2027-01-03',"
                    "'2027-01-03',1,NULL,'7d','full',2,1)"
                )
            # days 必须与起止日一致
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                    "attribution, coverage, revision, active) VALUES ('P_bad_days','B1','S1','ads','2027-01-02',"
                    "'2027-01-03',1,NULL,'7d','full',1,0)"
                )
            # SIF 快照必须单日
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                    "attribution, coverage, revision, active) VALUES ('P_sif_multi','B1','S1','sif','2027-01-02',"
                    "'2027-01-03',2,NULL,'7d','full',1,0)"
                )
            # 非法日期
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                    "attribution, coverage, revision, active) VALUES ('P_bad_date','B1','S1','ads','2027-13-01',"
                    "'2027-13-01',1,NULL,'7d','full',1,0)"
                )
            # revoked 批次必须有 revoked_at
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO batch (id, kind, file_hash, logical_name, blob_key, imported_at, parser_ver, "
                    "mapping_json, state, revoked_at) VALUES ('B_bad','ads','h','f','k','now','v','{}','revoked',NULL)"
                )
            # ad_row 唯一 (snap, src_row) 与外键
            conn.execute(
                "INSERT INTO ad_row (id, snap, src_row, entity, term, raw_json) VALUES ('R1','P1',2,'关键词','demo term','{}')"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO ad_row (id, snap, src_row, entity, term, raw_json) VALUES ('R1b','P1',2,'关键词','x','{}')"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO ad_row (id, snap, src_row, entity, raw_json) VALUES ('R_bad','P_missing',2,'关键词','{}')"
                )
            # rank_day 状态与名次一致性
            conn.execute(
                "INSERT INTO rank_day (snap, term, label, status, position, src_row) "
                "VALUES ('P1','demo term','DEMO TERM','ranked',18,2)"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO rank_day (snap, term, label, status, position, src_row) "
                    "VALUES ('P1','term0','T','ranked',0,3)"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO rank_day (snap, term, label, status, position, src_row) "
                    "VALUES ('P1','term_null','T','ranked',NULL,4)"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO rank_day (snap, term, label, status, position, src_row) "
                    "VALUES ('P1','term_ni','T','not_indexed',5,5)"
                )
            # tracked enabled 取值
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO tracked (scope_id, term, tag, enabled) VALUES ('S1','demo term','重点',2)"
                )
            # candidate 行快照必须与 review.snap 一致；action 必须属于同一 review 候选
            conn.execute(
                "INSERT INTO snapshot (id, batch_id, scope_id, series, start_day, end_day, days, observed_at, "
                "attribution, coverage, revision, active) VALUES ('P2','B1','S1','ads','2027-01-02','2027-01-02',1,"
                "NULL,'7d','full',1,0)"
            )
            conn.execute(
                "INSERT INTO ad_row (id, snap, src_row, entity, term, raw_json) VALUES ('R2','P2',2,'关键词','demo term','{}')"
            )
            conn.execute(
                "INSERT INTO rule_set (id, owner, ver, created_at, state, rules_json) "
                "VALUES ('RS1','general',1,'%s','draft','{}')" % FIXED_NOW
            )
            conn.execute(
                "INSERT INTO review (id, snap, rules, created_at, status, revision) "
                "VALUES ('V1','P1','RS1','%s','draft',1)" % FIXED_NOW
            )
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                conn.execute(
                    "INSERT INTO candidate (review_id, row_id, rule_key, why, proposed_json, selected) "
                    "VALUES ('V1','R2','k','why','{}',0)"
                )
            self.assertIn("candidate_snapshot_mismatch", str(ctx.exception))
            conn.execute(
                "INSERT INTO candidate (review_id, row_id, rule_key, why, proposed_json, selected) "
                "VALUES ('V1','R1','k','why','{}',1)"
            )
            conn.execute(
                "INSERT INTO export_run (id, review_id, token, created_at, state, manifest_json) "
                "VALUES ('E1','V1','tok1','%s','draft','{}')" % FIXED_NOW
            )
            with self.assertRaises(sqlite3.IntegrityError) as ctx2:
                conn.execute(
                    "INSERT INTO action (id, export_id, row_id, before_json, desired_json) "
                    "VALUES ('A1','E1','R2','{}','{}')"
                )
            self.assertIn("action_not_in_review", str(ctx2.exception))
            conn.execute(
                "INSERT INTO action (id, export_id, row_id, before_json, desired_json) "
                "VALUES ('A1','E1','R1','{}','{}')"
            )
        finally:
            conn.close()

    def test_transaction_rolls_back(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            with self.assertRaises(RuntimeError):
                with transaction(conn):
                    conn.execute(
                        "INSERT INTO scope (id, store, market, product, currency, tz, created_at) "
                        "VALUES ('S_err','DEMO','US','X','USD','Asia/Shanghai',?)",
                        (FIXED_NOW,),
                    )
                    raise RuntimeError("模拟失败")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scope WHERE id='S_err'").fetchone()[0], 0)
        finally:
            conn.close()


class TestSettings(IsolatedAppTestCase):
    def test_defaults_seeded_and_readable(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            self.assertEqual(get_setting(conn, "product_code.separator"), "-")
            self.assertEqual(get_setting(conn, "product_code.segment_index"), 4)
            self.assertEqual(get_setting(conn, "value_tier.aba_main_max"), 1_000_000)
            self.assertIs(get_setting(conn, "rules.enabled"), False)
            rank_bands = get_setting(conn, "value_tier.rank_bands")
            self.assertEqual([b["coef"] for b in rank_bands], [4, 3, 2, 1])
            self.assertEqual([b.get("max_position") for b in rank_bands], [5, 15, 48, None])
            aba_bands = get_setting(conn, "value_tier.aba_bands")
            self.assertEqual([b.get("max_rank") for b in aba_bands], [10000, 200000, 500000, None])
            merged = all_settings(conn)
            self.assertEqual(merged["window.default_days"], 1)
            self.assertEqual(set(merged.keys()), set(DEFAULT_SETTINGS.keys()))
        finally:
            conn.close()

    def test_set_and_persist(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            set_setting(conn, "product_code.separator", "/", now_provider=self.clock)
            set_setting(conn, "value_tier.aba_main_max", 500_000, now_provider=self.clock)
            set_setting(conn, "custom.test_key", {"a": [1, 2, 3]}, now_provider=self.clock)
        finally:
            conn.close()
        conn = connect(self.config.db_path)
        try:
            self.assertEqual(get_setting(conn, "product_code.separator"), "/")
            self.assertEqual(get_setting(conn, "value_tier.aba_main_max"), 500_000)
            self.assertEqual(get_setting(conn, "custom.test_key"), {"a": [1, 2, 3]})
            self.assertEqual(stored_settings(conn)["product_code.separator"], "/")
            self.assertEqual(get_setting(conn, "unknown.key", default="fallback"), "fallback")
            with self.assertRaises(KeyError):
                get_setting(conn, "unknown.key")
        finally:
            conn.close()


class TestBackupService(IsolatedAppTestCase):
    def _seed_source(self):
        initialize_database(self.config, clock=self.clock)
        conn = connect(self.config.db_path)
        try:
            _seed_scope_batch(conn)
        finally:
            conn.close()
        source_file = self.config.sources_dir / "ads_S1.xlsx"
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_bytes(b"synthetic-source-bytes")

    def test_create_backup_zip_structure_and_listing(self):
        self._seed_source()
        connect_db = connect(self.config.db_path)
        try:
            set_setting(connect_db, "product_code.separator", "-", now_provider=self.clock)
        finally:
            connect_db.close()

        result = create_backup(self.config, note="T1 合成备份", clock=self.clock)
        self.assertTrue(result["backup_id"].startswith("BK-"))
        self.assertEqual(result["created_at"], FIXED_NOW)
        self.assertEqual(result["includes"], ["db", "config"])
        self.assertEqual(result["note"], "T1 合成备份")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["source_count"], 1)
        self.assertFalse(result["sources_included"])
        self.assertIn("sources", result["warning"])
        backup_path = Path(result["path"])
        self.assertTrue(backup_path.is_file())
        self.assertEqual(backup_path.parent, self.config.backups_dir.resolve())
        self.assertEqual(result["size_bytes"], backup_path.stat().st_size)
        self.assertEqual(result["sha256"], sha256_file(backup_path))

        with zipfile.ZipFile(backup_path, "r") as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {MANIFEST_MEMBER, CONFIG_MEMBER, DB_MEMBER})
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
            config_export = json.loads(zf.read(CONFIG_MEMBER).decode("utf-8"))
            db_bytes = zf.read(DB_MEMBER)
        self.assertEqual(manifest["backup_id"], result["backup_id"])
        self.assertEqual(manifest["includes"], ["db", "config"])
        self.assertFalse(manifest["sources_included"])
        self.assertEqual(len(manifest["sources_inventory"]), 1)
        inv = manifest["sources_inventory"][0]
        self.assertEqual(inv["batch_id"], "B1")
        self.assertTrue(inv["source_present"])
        self.assertIn("sources/", manifest["warning"])
        self.assertIn("恢复功能", manifest["warning"])
        self.assertNotIn("第三阶段", manifest["warning"])
        self.assertEqual(config_export["schema_version"], 1)
        self.assertEqual(config_export["settings"]["product_code.segment_index"], 4)

        # 副本可打开且完整
        extracted = self.base_dir / "extracted-backup.sqlite3"
        extracted.write_bytes(db_bytes)
        conn = connect(extracted, read_only=True)
        try:
            self.assertEqual(integrity_check(conn), "ok")
            self.assertEqual(current_version(conn), 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM batch").fetchone()[0], 1)
        finally:
            conn.close()

        # 备份后继续改动正式库，不得影响已生成的备份副本
        live = connect(self.config.db_path)
        try:
            live.execute(
                "INSERT INTO scope (id, store, market, product, currency, tz, created_at) "
                "VALUES ('S_after','DEMO','US','DEMO02','USD','Asia/Shanghai',?)",
                (FIXED_NOW,),
            )
        finally:
            live.close()
        conn = connect(extracted, read_only=True)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scope WHERE id='S_after'").fetchone()[0], 0)
        finally:
            conn.close()

        listed = list_backups(self.config)
        self.assertEqual(len(listed), 1)
        item = listed[0]
        self.assertTrue(item["valid"])
        self.assertEqual(item["backup_id"], result["backup_id"])
        self.assertEqual(item["sha256"], result["sha256"])
        self.assertEqual(item["source_count"], 1)
        self.assertEqual(item["path"], str(backup_path))

    def test_list_backups_empty_and_second_backup_sorted(self):
        self.assertEqual(list_backups(self.config), [])
        initialize_database(self.config, clock=self.clock)
        first = create_backup(self.config, clock=FixedClock("2027-01-03T10:00:00+08:00"))
        second = create_backup(self.config, clock=FixedClock("2027-01-03T11:00:00+08:00"))
        listed = list_backups(self.config)
        self.assertEqual([it["backup_id"] for it in listed], [second["backup_id"], first["backup_id"]])


class TestJobs(IsolatedAppTestCase):
    def _wait_job(self, manager: JobManager, job_id: str, states, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        job = None
        while time.monotonic() < deadline:
            job = manager.get(job_id)
            if job is not None and job["state"] in states:
                return job
            time.sleep(0.02)
        self.fail(f"任务未进入状态 {states}: {job}")

    def test_submit_success_progress_and_result(self):
        initialize_database(self.config, clock=self.clock)
        manager = JobManager(self.config, clock=self.clock)
        self.addCleanup(manager.shutdown)

        def work(ctx):
            ctx.set_stage("working")
            ctx.set_progress(1, total=2)
            ctx.set_progress(2)
            self.assertFalse(ctx.is_cancelled)
            return "R-result-1"

        job_id = manager.submit("test.success", work, payload={"k": "v"}, total=2)
        self.assertTrue(job_id.startswith("J-"))
        job = self._wait_job(manager, job_id, {"ready", "failed", "cancelled"})
        self.assertEqual(job["state"], "ready")
        self.assertEqual(job["stage"], "done")
        self.assertEqual(job["processed"], 2)
        self.assertEqual(job["total"], 2)
        self.assertEqual(job["result_id"], "R-result-1")
        self.assertIsNone(job["error"])
        self.assertTrue(job["cancellable"])
        self.assertEqual(job["created_at"], FIXED_NOW)
        self.assertEqual(manager.get_payload(job_id), {"k": "v"})

    def test_failure_records_chinese_error(self):
        initialize_database(self.config, clock=self.clock)
        manager = JobManager(self.config, clock=self.clock)
        self.addCleanup(manager.shutdown)

        def boom(ctx):
            raise RuntimeError("模拟失败")

        job_id = manager.submit("test.failure", boom)
        job = self._wait_job(manager, job_id, {"ready", "failed", "cancelled"})
        self.assertEqual(job["state"], "failed")
        self.assertIsNotNone(job["error"])
        self.assertEqual(job["error"]["code"], "JOB_FAILED")
        self.assertIn("任务执行失败", job["error"]["message"])
        self.assertTrue(job["error"]["hint"])
        self.assertTrue(job["error"]["trace_id"])
        self.assertIsNone(job["result_id"])

    def test_cancel_queued_and_running(self):
        initialize_database(self.config, clock=self.clock)
        manager = JobManager(self.config, clock=self.clock)
        self.addCleanup(manager.shutdown)

        queued_id = manager.create("test.queued")
        self.assertEqual(manager.get(queued_id)["state"], "queued")
        cancelled = manager.cancel(queued_id)
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(manager.get(queued_id)["stage"], "cancelled")

        def long_work(ctx):
            while True:
                ctx.check_cancelled()
                time.sleep(0.01)

        running_id = manager.submit("test.running", long_work, cancellable=True)
        self._wait_job(manager, running_id, {"running"})
        manager.cancel(running_id)
        job = self._wait_job(manager, running_id, {"cancelled", "ready", "failed"})
        self.assertEqual(job["state"], "cancelled")

    def test_shutdown_cancels_running_cancellable_job(self):
        initialize_database(self.config, clock=self.clock)
        manager = JobManager(self.config, clock=self.clock)

        def long_work(ctx):
            while True:
                ctx.check_cancelled()
                time.sleep(0.01)

        running_id = manager.submit("test.shutdown", long_work, cancellable=True)
        self._wait_job(manager, running_id, {"running"})
        manager.shutdown(wait=True, timeout=3.0)
        job = manager.get(running_id)
        self.assertIsNotNone(job)
        self.assertEqual(job["state"], "cancelled")


class TestApiFoundation(IsolatedAppTestCase):
    def _start_app(self, *, token="test-session-token", static_dir=None):
        app = LocalApplication(self.config, clock=self.clock, token=token, static_dir=static_dir)
        server = start_server(app)
        self.addCleanup(server.stop)
        return server

    def test_health_empty_database(self):
        server = self._start_app()
        resp = http_request(server.port, "GET", "/api/v1/health")
        self.assertEqual(resp.status, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["app_version"], APP_VERSION)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["mode"], "test")
        self.assertIs(data["db_initialized"], True)
        self.assertTrue(self.config.db_path.is_file())

    def test_token_host_origin_and_json_errors(self):
        server = self._start_app(token="secret-token-1")
        port = server.port

        # 缺少/错误会话凭据
        resp = http_request(port, "GET", "/api/v1/backups")
        self.assertEqual(resp.status, 401)
        body = resp.json()["error"]
        self.assertEqual(body["code"], "UNAUTHORIZED")
        self.assertTrue(body["message"])
        self.assertTrue(body["hint"])
        self.assertTrue(body["trace_id"])
        resp_wrong = http_request(port, "GET", "/api/v1/backups", token="wrong")
        self.assertEqual(resp_wrong.status, 401)

        # 正确凭据
        resp_ok = http_request(port, "GET", "/api/v1/backups", token="secret-token-1")
        self.assertEqual(resp_ok.status, 200)
        payload = resp_ok.json()
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["total"], 0)
        self.assertEqual(Path(payload["backups_dir"]), self.config.backups_dir.resolve())

        # Host 头校验（即使 health 免会话凭据也必须校验）
        bad_host = http_request(port, "GET", "/api/v1/health", host="evil.example")
        self.assertEqual(bad_host.status, 403)
        self.assertEqual(bad_host.json()["error"]["code"], "FORBIDDEN_HOST")

        # Origin 校验：禁止跨站
        bad_origin = http_request(port, "GET", "/api/v1/health", origin="http://evil.example")
        self.assertEqual(bad_origin.status, 403)
        self.assertEqual(bad_origin.json()["error"]["code"], "FORBIDDEN_ORIGIN")
        good_origin = http_request(port, "GET", "/api/v1/health", origin=f"http://127.0.0.1:{port}")
        self.assertEqual(good_origin.status, 200)

        # 未知接口 / 方法不允许
        missing = http_request(port, "GET", "/api/v1/not-a-route", token="secret-token-1")
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.json()["error"]["code"], "NOT_FOUND")
        self.assertIn("接口不存在", missing.json()["error"]["message"])
        wrong_method = http_request(port, "POST", "/api/v1/health", token="secret-token-1", body={})
        self.assertEqual(wrong_method.status, 405)
        self.assertEqual(wrong_method.json()["error"]["code"], "METHOD_NOT_ALLOWED")

    def test_placeholder_page_injects_token_and_chinese_error_page(self):
        server = self._start_app(token="page-token-9")
        port = server.port
        page = http_request(port, "GET", "/")
        self.assertEqual(page.status, 200)
        self.assertIn("text/html", page.headers.get("content-type", ""))
        self.assertIn("page-token-9", page.text)
        self.assertIn("AOAS_SESSION_TOKEN", page.text)
        self.assertIn(APP_NAME, page.text)
        self.assertIn("<html", page.text)

        missing = http_request(port, "GET", "/nope")
        self.assertEqual(missing.status, 404)
        self.assertIn("text/html", missing.headers.get("content-type", ""))
        self.assertIn("未找到请求的页面或资源", missing.text)
        self.assertIn("返回工作台首页", missing.text)
        self.assertIn("HTTP 404", missing.text)

        bad_method = http_request(port, "POST", "/", body={})
        self.assertEqual(bad_method.status, 405)
        self.assertIn("text/html", bad_method.headers.get("content-type", ""))
        self.assertIn("该资源不支持此请求方法", bad_method.text)

    def test_static_dir_serving_and_traversal_protection(self):
        static_dir = self.base_dir / "static"
        static_dir.mkdir()
        (static_dir / "index.html").write_text(
            "<!doctype html><html><head><meta charset='utf-8'><title>T</title></head>"
            "<body><div id='marker'>STATIC_INDEX_MARKER</div></body></html>",
            encoding="utf-8",
        )
        (static_dir / "app.js").write_text("window.STATIC_JS_OK = true;\n", encoding="utf-8")
        (self.base_dir / "secret.txt").write_text("TOP_SECRET_OUTSIDE_STATIC", encoding="utf-8")
        server = self._start_app(token="static-token-1", static_dir=static_dir)
        port = server.port

        index = http_request(port, "GET", "/")
        self.assertEqual(index.status, 200)
        self.assertIn("STATIC_INDEX_MARKER", index.text)
        self.assertIn("static-token-1", index.text)
        self.assertIn("AOAS_SESSION_TOKEN", index.text)

        js = http_request(port, "GET", "/static/app.js")
        self.assertEqual(js.status, 200)
        self.assertIn("javascript", js.headers.get("content-type", ""))
        self.assertIn("STATIC_JS_OK", js.text)
        js_root = http_request(port, "GET", "/app.js")
        self.assertEqual(js_root.status, 200)
        self.assertIn("STATIC_JS_OK", js_root.text)

        traversal = http_request(port, "GET", "/static/../secret.txt")
        self.assertEqual(traversal.status, 404)
        self.assertNotIn("TOP_SECRET_OUTSIDE_STATIC", traversal.text.upper())
        traversal_encoded = http_request(port, "GET", "/static/%2e%2e/secret.txt")
        self.assertEqual(traversal_encoded.status, 404)
        self.assertNotIn("TOP_SECRET_OUTSIDE_STATIC", traversal_encoded.text.upper())

    def test_backups_api_create_and_list(self):
        server = self._start_app(token="backup-token-1")
        port = server.port
        resp = http_request(port, "POST", "/api/v1/backups", token="backup-token-1", body={"note": "接口备份"})
        self.assertEqual(resp.status, 201)
        data = resp.json()
        self.assertTrue(data["backup_id"].startswith("BK-"))
        self.assertEqual(data["includes"], ["db", "config"])
        self.assertEqual(data["note"], "接口备份")
        self.assertEqual(data["created_at"], FIXED_NOW)
        self.assertGreater(data["size_bytes"], 0)
        self.assertEqual(len(data["sha256"]), 64)
        backup_path = Path(data["path"])
        self.assertTrue(backup_path.is_file())
        self.assertEqual(backup_path.parent, self.config.backups_dir.resolve())
        self.assertIn("warning", data)

        listed = http_request(port, "GET", "/api/v1/backups", token="backup-token-1")
        self.assertEqual(listed.status, 200)
        payload = listed.json()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["backup_id"], data["backup_id"])
        self.assertTrue(payload["items"][0]["valid"])

        bad_note = http_request(port, "POST", "/api/v1/backups", token="backup-token-1", body={"note": 123})
        self.assertEqual(bad_note.status, 400)
        self.assertEqual(bad_note.json()["error"]["code"], "BAD_REQUEST")
        no_token = http_request(port, "POST", "/api/v1/backups", body={})
        self.assertEqual(no_token.status, 401)

    def test_parse_multipart_helper(self):
        body, content_type = multipart_body(
            fields={"kind": "ads"},
            files={"file": ("合成报表.xlsx", b"PK\x03\x04fake-xlsx-bytes", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        form = parse_multipart(content_type, body)
        self.assertEqual(form.fields.get("kind"), "ads")
        uploaded = form.get_file("file")
        self.assertIsNotNone(uploaded)
        self.assertEqual(uploaded.filename, "合成报表.xlsx")
        self.assertEqual(uploaded.data, b"PK\x03\x04fake-xlsx-bytes")
        self.assertEqual(uploaded.size_bytes, len(b"PK\x03\x04fake-xlsx-bytes"))

    def test_shutdown_endpoint_graceful(self):
        server = self._start_app(token="shutdown-token-1")
        port = server.port
        resp = http_request(port, "POST", "/api/v1/shutdown", token="shutdown-token-1", body={})
        self.assertEqual(resp.status, 202)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertTrue(server.wait_stopped(5.0), "shutdown 后服务线程应在 5 秒内退出")
        # 端口在 server_close 后释放（启动器退出流程会调用 server_close）
        try:
            server.server.server_close()
        except Exception:  # noqa: BLE001
            pass
        self.assertTrue(port_is_closed(port), "关闭服务后端口应释放")

    def _keepalive_router(self):
        """构造最小路由：一条不读取 body 的 POST、一条回显 POST、一条 GET，含 health。"""
        from aoas_ads.api.app import Router
        from aoas_ads.api.routes.health import register as register_health

        router = Router()
        register_health(router)

        @router.post("/api/v1/test/unread")
        def unread(ctx, req):
            return {"ok": True, "route": "unread"}

        @router.post("/api/v1/test/echo")
        def echo(ctx, req):
            return {"ok": True, "received": req.json()}

        @router.get("/api/v1/test/ping")
        def ping(ctx, req):
            return {"ok": True, "route": "ping"}

        return router

    def test_keep_alive_drains_unread_request_body(self):
        """D-02 回归：未读 body 的 POST 后，同一 keep-alive 连接上的下一请求不得被污染。"""
        app = LocalApplication(
            self.config,
            clock=self.clock,
            token="keepalive-token",
            router=self._keepalive_router(),
        )
        server = start_server(app)
        self.addCleanup(server.stop)
        port = server.port
        token = "keepalive-token"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            # 1) 路由不读取 body 的 POST（模拟 cancel 等路由收到 {} 但未消费）
            conn.request(
                "POST",
                "/api/v1/test/unread",
                body=b"{}",
                headers={"Content-Type": "application/json", "X-AOAS-Token": token},
            )
            r1 = conn.getresponse()
            b1 = r1.read()
            self.assertEqual(r1.status, 200, b1)
            self.assertEqual(json.loads(b1), {"ok": True, "route": "unread"})
            sock_after_first = conn.sock
            self.assertIsNotNone(sock_after_first, "首个响应后应保持 keep-alive 连接")

            # 2) 同一连接 GET 正常（旧缺陷会解析成 {}GET 返回 501）
            conn.request("GET", "/api/v1/test/ping", headers={"X-AOAS-Token": token})
            r2 = conn.getresponse()
            b2 = r2.read()
            self.assertEqual(r2.status, 200, b2)
            self.assertEqual(json.loads(b2), {"ok": True, "route": "ping"})
            self.assertIs(conn.sock, sock_after_first, "服务端不应关闭 keep-alive 连接")

            # 3) 鉴权失败路径（handler 未执行、body 仍未读）也要排空
            conn.request(
                "POST",
                "/api/v1/test/unread",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            r3 = conn.getresponse()
            b3 = r3.read()
            self.assertEqual(r3.status, 401, b3)
            self.assertEqual(json.loads(b3)["error"]["code"], "UNAUTHORIZED")
            self.assertIs(conn.sock, sock_after_first, "401 后仍应保持连接并可继续复用")

            # 4) 同一连接再发带 body 的 POST（路由正常消费请求体）
            payload = {"hello": "world"}
            conn.request(
                "POST",
                "/api/v1/test/echo",
                body=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-AOAS-Token": token},
            )
            r4 = conn.getresponse()
            b4 = r4.read()
            self.assertEqual(r4.status, 200, b4)
            self.assertEqual(json.loads(b4), {"ok": True, "received": payload})
            self.assertIs(conn.sock, sock_after_first)

            # 5) 再 GET 确认连接仍然干净
            conn.request("GET", "/api/v1/test/ping", headers={"X-AOAS-Token": token})
            r5 = conn.getresponse()
            b5 = r5.read()
            self.assertEqual(r5.status, 200, b5)
            self.assertIs(conn.sock, sock_after_first)
        finally:
            conn.close()

    def test_unread_body_over_drain_limit_closes_connection(self):
        """未读请求体超过排空上限时安全关闭连接，不读取超限内容。"""
        import aoas_ads.api.app as app_module

        original_limit = app_module.MAX_UNREAD_BODY_DRAIN_BYTES
        app_module.MAX_UNREAD_BODY_DRAIN_BYTES = 4
        self.addCleanup(setattr, app_module, "MAX_UNREAD_BODY_DRAIN_BYTES", original_limit)

        app = LocalApplication(
            self.config,
            clock=self.clock,
            token="drain-limit-token",
            router=self._keepalive_router(),
        )
        server = start_server(app)
        self.addCleanup(server.stop)
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/v1/test/unread",
                body=b"1234567890",  # 10 字节 > 4 字节上限
                headers={"Content-Type": "application/json", "X-AOAS-Token": "drain-limit-token"},
            )
            resp = conn.getresponse()
            data = resp.read()
            self.assertEqual(resp.status, 200, data)
            self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
            # 响应声明 close 后，http.client 不应继续复用该连接
            self.assertIsNone(conn.sock)
        finally:
            conn.close()


class TestLauncherSubprocess(IsolatedAppTestCase):
    def _env(self):
        env = dict(os.environ)
        env["AOAS_DATA_DIR"] = str(self.data_dir)
        env["AOAS_MODE"] = "test"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        return env

    def test_version_command(self):
        result = subprocess.run(
            [sys.executable, "-m", "aoas_ads", "--version"],
            cwd=str(REPO_ROOT),
            env=self._env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(APP_VERSION, result.stdout)

    def test_startup_single_instance_health_and_shutdown_release_port(self):
        env = self._env()
        cmd = [sys.executable, "-m", "aoas_ads", "--no-browser", "--data-dir", str(self.data_dir)]
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        info = None
        stdout = ""
        stderr = ""
        try:
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    stdout, stderr = proc.communicate(timeout=5)
                    self.fail(f"启动进程提前退出（code={proc.returncode}）\nstdout={stdout}\nstderr={stderr}")
                if self.config.instance_file.is_file():
                    try:
                        candidate = json.loads(self.config.instance_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        candidate = None
                    if candidate and candidate.get("state") == "ready" and candidate.get("port"):
                        info = candidate
                        break
                time.sleep(0.1)
            self.assertIsNotNone(info, "启动超时：未在 30 秒内写入实例文件")
            port = int(info["port"])
            self.assertEqual(info["pid"], proc.pid)
            self.assertEqual(info["url"], f"http://127.0.0.1:{port}/")
            self.assertTrue(info.get("token"))

            health = http_request(port, "GET", "/api/v1/health")
            self.assertEqual(health.status, 200)
            self.assertEqual(health.json()["status"], "ok")
            self.assertTrue(health.json()["db_initialized"])
            self.assertTrue(self.config.db_path.is_file())

            # 单实例：第二次启动应退出 0 且不启动第二个服务/写库进程
            second = subprocess.run(
                cmd,
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
            )
            self.assertEqual(second.returncode, 0, f"stdout={second.stdout}\nstderr={second.stderr}")
            self.assertIn("已在运行", second.stdout)
            info_after = json.loads(self.config.instance_file.read_text(encoding="utf-8"))
            self.assertEqual(info_after["pid"], proc.pid)
            self.assertEqual(int(info_after["port"]), port)

            # 退出接口：202 后释放端口并移除实例文件
            shutdown = http_request(port, "POST", "/api/v1/shutdown", token=info["token"], body={})
            self.assertEqual(shutdown.status, 202)
            self.assertEqual(shutdown.json(), {"ok": True})
            stdout, stderr = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, f"stdout={stdout}\nstderr={stderr}")
            self.assertIn("AOAS Ads 工作台已启动", stdout)
            self.assertFalse(self.config.instance_file.exists(), "退出后应清理实例文件")
            self.assertTrue(port_is_closed(port), "退出后端口应已释放")
        finally:
            if proc.poll() is None:
                try:
                    if info and info.get("port"):
                        http_request(int(info["port"]), "POST", "/api/v1/shutdown", token=info.get("token"), body={})
                        proc.wait(timeout=8)
                except Exception:  # noqa: BLE001
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    proc.kill()
            try:
                if proc.poll() is not None and not stdout:
                    proc.communicate(timeout=2)
            except Exception:  # noqa: BLE001
                pass


class TestFixtureGenerator(IsolatedAppTestCase):
    def test_xlsx_bytes_and_write(self):
        sheets = [
            {"title": "SheetA", "rows": [["实体", "ID"], ["关键词", "00101"], ["商品广告", "00202"]]},
            {"title": "HiddenCfg", "rows": [["k", "v"], ["a", 1]], "hidden": True},
        ]
        data = xlsx_bytes(sheets)
        self.assertEqual(data[:2], b"PK")
        self.assertEqual(sha256_bytes(data), sha256_bytes(data))

        target = self.base_dir / "sample.xlsx"
        written = write_xlsx(target, sheets)
        self.assertEqual(written, target)
        self.assertTrue(target.is_file())
        self.assertEqual(sha256_file(target), sha256_bytes(data))

        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data))
        try:
            self.assertEqual(wb.sheetnames, ["SheetA", "HiddenCfg"])
            self.assertEqual(wb["SheetA"]["A2"].value, "关键词")
            self.assertEqual(wb["SheetA"]["B2"].value, "00101")
            self.assertEqual(wb["HiddenCfg"].sheet_state, "hidden")
        finally:
            wb.close()

    def test_write_csv_with_bom(self):
        path = write_csv(self.base_dir / "list.csv", [["关键词", "备注"], ["demo term", "重点"]])
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn("demo term", raw.decode("utf-8-sig"))
        self.assertEqual(DEMO_SCOPE["product"], "DEMO01")


if __name__ == "__main__":
    unittest.main(verbosity=2)
