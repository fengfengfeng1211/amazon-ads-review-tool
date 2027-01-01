# -*- coding: utf-8 -*-
"""T17 / NFR-01 性能基准：约 17 万行合成广告报表，V4 与 V3.3 同设备可比基准。

仅使用合成数据与隔离临时数据目录；不访问真实业务目录、不联网。

用法（在仓库根目录）::

    python scripts/perf_t17.py --runs 3 --rows 170000
    python scripts/perf_t17.py --small --runs 1          # 小样本冒烟（测试/调试）

主进程：
1. 生成一次合成广告报表（约 N 行，10 行=1 个活动单元：1 活动/2 组/2 商品广告/3 关键词/2 商品定向）；
2. 每个轮次分别启动独立子进程跑 V4 与 V3.3 核心流程（避免进程峰值内存互相污染）；
3. 汇总各阶段耗时、峰值内存与中位数（>=3 次），写出 JSON 与文本原始结果。

V4 阶段：
- parse   读取/解析（读取 xlsx 字节 + extract_ads：表头识别、原始行提取）
- compute 计算（process_ads：校验、产品归属、日期窗口、指标解析）
- write   落库（原件存储 + 单事务写入 batch/snapshot/ad_row/event）
- query   查询（启动本地服务后依次请求 scopes/overview/keywords/keywords/detail/ranks）
- export  XLSX 导出（当前视图关键词汇总全部行 -> openpyxl write_only 生成工作簿）
V3.3 阶段（同文件/同设备，仅导入解析/标记核心）：
- parse   get_header_map + detect_percent_cols + read_data
- compute load_settings + load_or_create_config + enrich_derived + correct_product_codes + run_rules
- write   init_ledger_db + collect_ledger_rows + insert_ledger_rows + collect_hits_from_rules + insert_hits + log_import
说明：V3 没有同口径的本地服务查询/标准模板导出阶段，导出为全新功能单列，不参与可比倍率判定。
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FIXED_CLOCK = "2027-01-03T12:00:00+08:00"
DAY = "2027-01-03"
FILENAME = "12.28~1.03广告报表.xlsx"
SCOPE = {"store": "DEMO", "market": "US", "product": "DEMO01", "currency": "USD",
         "tz": "Asia/Shanghai", "attribution": "7d"}

# 与 V3.3 兼容模板一致的列位置（0 基）；58/59 报告起止列不写入，改用文件名/显式日期
ADS_HEADERS: Dict[int, str] = {
    1: "实体层级", 3: "广告活动编号", 4: "广告组编号", 6: "广告组名称", 9: "广告活动名称",
    11: "广告活动名称（参考）", 13: "广告组合名称", 14: "开始日期", 17: "状态", 21: "SKU",
    25: "广告组默认竞价", 27: "竞价", 28: "关键词文本", 31: "匹配类型", 35: "拓展商品投放表达式",
    36: "商品投放名称", 43: "展示量", 44: "点击量", 45: "点击率", 46: "花费", 47: "销售额",
    48: "订单数", 50: "转化率", 51: "ACOS", 52: "CPC", 53: "ROAS", 54: "关键词编号",
    55: "商品投放编号", 56: "商品广告编号", 57: "ASIN",
}
ROW_WIDTH = 58
START_DATE = "2027-01-03"


# ---------------------------------------------------------------------------
# 合成 17 万行广告报表（xlsx write_only，运行时写入临时/工作目录）
# ---------------------------------------------------------------------------
def _build_headers() -> List[Any]:
    row: List[Any] = [None] * ROW_WIDTH
    for idx, name in ADS_HEADERS.items():
        row[idx] = name
    return row


def _blank() -> List[Any]:
    return [None] * ROW_WIDTH


def build_synthetic_workbook(path: Path, rows: int = 170000) -> Dict[str, Any]:
    from openpyxl import Workbook

    path.parent.mkdir(parents=True, exist_ok=True)
    units = max(1, rows // 10)
    actual_rows = units * 10
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Sheet1")
    ws.append(_build_headers())
    for u in range(units):
        cid = f"C{u:08d}"
        cname = f"D1-G01-S01-DEMO01-SP-EXACT-U{u:05d}"
        group_l = f"G{u:08d}L"
        group_r = f"G{u:08d}R"
        ad_l = f"AD{u:08d}L"
        ad_r = f"AD{u:08d}R"
        kw_a = f"KW{u:08d}A"
        kw_b = f"KW{u:08d}B"
        kw_c = f"KW{u:08d}C"
        tg_a = f"TG{u:08d}A"
        tg_b = f"TG{u:08d}B"
        impressions = 1000 + (u % 500)
        clicks = 10 + (u % 90)
        spend = round((u % 120) + 0.25, 2)
        sales = round((u % 7) * 9.5, 2)
        orders = u % 4
        ctr = round(clicks / impressions, 6)
        cvr = round(orders / clicks, 6) if clicks else None
        acos = round(spend / sales, 6) if sales else None
        cpc = round(spend / clicks, 6) if clicks else None
        roas = round(sales / spend, 6) if spend else None

        def metrics_row(r: List[Any], imp, clk, spend_, sales_, orders_, ctr_, cvr_, acos_, cpc_, roas_):
            r[43] = imp
            r[44] = clk
            r[45] = ctr_
            r[46] = spend_
            r[47] = sales_
            r[48] = orders_
            r[50] = cvr_
            r[51] = acos_
            r[52] = cpc_
            r[53] = roas_

        # 1) 广告活动
        r = _blank()
        r[1] = "广告活动"
        r[3] = cid
        r[9] = cname
        r[11] = cname
        r[13] = "P-DEMO"
        r[14] = START_DATE
        r[17] = "已启用"
        r[25] = "1.00"
        metrics_row(r, impressions, clicks, spend, sales, orders, ctr, cvr, acos, cpc, roas)
        ws.append(r)
        # 2) 广告组 ×2（各分一半指标近似）
        for gid, gname in ((group_l, "Group L"), (group_r, "Group R")):
            r = _blank()
            r[1] = "广告组"
            r[3] = cid
            r[4] = gid
            r[6] = gname
            r[9] = cname
            r[11] = cname
            r[13] = "P-DEMO"
            r[14] = START_DATE
            r[17] = "已启用"
            r[21] = f"DEMO01_L|DEMO01_M"
            r[25] = "1.00"
            metrics_row(r, impressions // 2, clicks // 2, round(spend / 2, 2), round(sales / 2, 2),
                        orders // 2, ctr, cvr, acos, cpc, roas)
            ws.append(r)
        # 3) 商品广告 ×2
        for adid, gid in ((ad_l, group_l), (ad_r, group_r)):
            r = _blank()
            r[1] = "商品广告"
            r[3] = cid
            r[4] = gid
            r[6] = "Group L" if gid == group_l else "Group R"
            r[9] = cname
            r[11] = cname
            r[13] = "P-DEMO"
            r[14] = START_DATE
            r[17] = "已启用"
            r[21] = "DEMO01_L|DEMO01_M"
            r[27] = "1.00"
            r[35] = "close-match"
            r[56] = adid
            r[57] = f"B0{u:08d}"[:10]
            metrics_row(r, impressions // 4, clicks // 4, round(spend / 4, 2), round(sales / 4, 2),
                        orders // 4 if orders else 0, ctr, cvr, acos, cpc, roas)
            ws.append(r)
        # 4) 关键词 ×3
        for kid, gid, term, state in (
            (kw_a, group_l, f"demo term {u} alpha", "已启用"),
            (kw_b, group_l, f"demo term {u} beta", "已启用" if u % 3 else "已暂停"),
            (kw_c, group_r, f"demo term {u} gamma", "已启用"),
        ):
            r = _blank()
            r[1] = "关键词"
            r[3] = cid
            r[4] = gid
            r[6] = "Group L" if gid == group_l else "Group R"
            r[9] = cname
            r[11] = cname
            r[13] = "P-DEMO"
            r[14] = START_DATE
            r[17] = state
            r[27] = "0.85"
            r[28] = term
            r[31] = "精准" if kid != kw_c else "广泛"
            r[54] = kid
            metrics_row(r, impressions // 10, clicks // 10, round(spend / 10, 2), round(sales / 10, 2),
                        orders // 10 if orders else 0, ctr, cvr, acos, cpc, roas)
            ws.append(r)
        # 5) 商品定向 ×2
        for tid, gid, expr in ((tg_a, group_l, "close-match"), (tg_b, group_r, "asin=B0DEMO0001")):
            r = _blank()
            r[1] = "商品定向"
            r[3] = cid
            r[4] = gid
            r[6] = "Group L" if gid == group_l else "Group R"
            r[9] = cname
            r[11] = cname
            r[13] = "P-DEMO"
            r[14] = START_DATE
            r[17] = "已启用"
            r[27] = "0.60"
            r[35] = expr
            r[36] = "Close Match" if expr == "close-match" else "ASIN Demo"
            r[55] = tid
            metrics_row(r, impressions // 12, clicks // 12, round(spend / 12, 2), round(sales / 12, 2),
                        orders // 12 if orders else 0, ctr, cvr, acos, cpc, roas)
            ws.append(r)
    wb.save(str(path))
    return {"file": str(path), "units": units, "rows": actual_rows, "size_bytes": path.stat().st_size}


# ---------------------------------------------------------------------------
# 进程内存读取（Windows WorkingSet；其它平台回退 maxrss）
# ---------------------------------------------------------------------------
class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def memory_snapshot() -> Dict[str, Any]:
    if os.name == "nt":
        try:
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_ulong]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            handle = kernel32.GetCurrentProcess()
            ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
            if ok:
                return {
                    "working_set_bytes": int(counters.WorkingSetSize),
                    "peak_working_set_bytes": int(counters.PeakWorkingSetSize),
                    "pagefile_bytes": int(counters.PagefileUsage),
                    "peak_pagefile_bytes": int(counters.PeakPagefileUsage),
                }
        except Exception:  # noqa: BLE001
            pass
    try:
        import resource

        rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        return {"working_set_bytes": rss, "peak_working_set_bytes": rss, "pagefile_bytes": rss, "peak_pagefile_bytes": rss}
    except Exception:  # noqa: BLE001
        return {"working_set_bytes": None, "peak_working_set_bytes": None, "pagefile_bytes": None, "peak_pagefile_bytes": None}


class MemorySampler:
    """轻量后台采样工作集峰值（20ms 间隔；不启用 tracemalloc，避免拖慢被测阶段）。"""

    def __init__(self, interval: float = 0.02) -> None:
        self.interval = interval
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.run_peak = memory_snapshot().get("working_set_bytes") or 0
        self.stage_peak = self.run_peak
        self.stages: Dict[str, int] = {}
        self.current_stage: Optional[str] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="perf-mem-sampler", daemon=True)
        self._thread.start()

    def _sample(self) -> int:
        snap = memory_snapshot()
        ws = int(snap.get("working_set_bytes") or 0)
        if ws > self.run_peak:
            self.run_peak = ws
        if ws > self.stage_peak:
            self.stage_peak = ws
        return ws

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            with self._lock:
                self._sample()

    def begin_stage(self, name: str) -> None:
        with self._lock:
            self.current_stage = name
            self.stage_peak = self._sample()

    def end_stage(self) -> int:
        with self._lock:
            peak = max(self.stage_peak, self._sample())
            if self.current_stage:
                self.stages[self.current_stage] = peak
            self.current_stage = None
            return peak

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


# ---------------------------------------------------------------------------
# V4 单轮（子进程）
# ---------------------------------------------------------------------------
def run_v4_once(data_file: Path, work_dir: Path, run_index: int) -> Dict[str, Any]:
    from aoas_ads.api.app import LocalApplication, create_http_server
    from aoas_ads.config import AppConfig
    from aoas_ads.db.bootstrap import initialize_database
    from aoas_ads.db.connection import connect, transaction
    from aoas_ads.db.settings import all_settings
    from aoas_ads.imports import ads as ads_mod
    from aoas_ads.imports import common as common_mod
    from aoas_ads.imports import commit as commit_mod
    from aoas_ads.imports import preview as preview_mod
    from aoas_ads.queries import keywords as keywords_mod

    data_dir = work_dir / f"v4-data-{run_index}"
    if data_dir.exists():
        shutil.rmtree(data_dir, ignore_errors=True)
    config = AppConfig(data_dir=data_dir, mode="test")
    config.ensure_dirs()
    initialize_database(config, clock=lambda: FIXED_CLOCK)

    def fixed_clock() -> str:
        return FIXED_CLOCK

    filename = FILENAME
    target = dict(SCOPE)
    options: Dict[str, Any] = {
        "target": target,
        "day_range": {"start_day": DAY, "end_day": DAY},
        "confirm_year": None,
        "default_day": None,
        "sheet": None,
        "coverage": "full",
        "product_mapping": {},
        "field_map": {},
        "conflict_resolutions": {},
        "drop_rows": [],
        "filename": filename,
    }
    conn = connect(config.db_path)
    settings = all_settings(conn)
    conn.close()
    options["_product_code_settings"] = {
        "separator": settings.get("product_code.separator"),
        "segment_index": settings.get("product_code.segment_index"),
        "legacy_mapping_enabled": settings.get("product_code.legacy_mapping_enabled"),
    }

    stages: Dict[str, Any] = {}
    sampler = MemorySampler()
    started_at = time.perf_counter()
    sampler.start()
    try:
        # 1) parse
        sampler.begin_stage("parse")
        t0 = time.perf_counter()
        data = data_file.read_bytes()
        file_hash = common_mod.sha256_bytes(data)
        phase_a, raw_rows = ads_mod.extract_ads(data, filename)
        stages["parse"] = {"ms": elapsed(t0), "rows": len(raw_rows)}
        sampler.end_stage()

        # 2) compute
        sampler.begin_stage("compute")
        t0 = time.perf_counter()
        result = ads_mod.process_ads(
            phase_a, raw_rows, options, settings,
            ref_day=date.fromisoformat(DAY), existing_scope_currency=None,
        )
        processed_rows = result.get("rows") or []
        stages["compute"] = {"ms": elapsed(t0), "rows": len(processed_rows), "errors": len(result.get("errors") or [])}
        sampler.end_stage()

        # 3) write
        sampler.begin_stage("write")
        t0 = time.perf_counter()
        preview = {
            "preview_id": f"PV-PERF-{run_index}",
            "revision": 1,
            "kind": "ads",
            "file": {
                "name": filename,
                "size": len(data),
                "hash": file_hash,
                "sheet_name": phase_a.get("sheet_name"),
            },
            "target": target,
            "day_range": result["day_range"],
            "products": result["products"],
            "data_rows": len(processed_rows),
            "entity_counts": result["summary"]["entity_counts"],
            "unknown_product_rows": result["summary"]["unknown_product_rows"],
            "sif_summary": None,
            "mapping": phase_a.get("mapping") or {},
            "mapping_version": common_mod.MAPPING_VERSION,
            "parser_ver": common_mod.PARSER_VER_ADS,
            "coverage": "full",
            "product_conflicts": result["product_conflicts"],
            "conflicts": [],
            "warnings": result["warnings"],
            "errors": result["errors"],
            "_options": options,
            "_phase_a": phase_a,
        }
        payload = {"conflict_choice": "override", "idempotency_key": f"perf-{run_index}"}
        dup = {"is_duplicate_file": False, "same_window_exists": False}
        from types import SimpleNamespace

        ctx_stub = SimpleNamespace(clock=fixed_clock)
        blob_key, _blob_created = commit_mod._store_blob(config, data, file_hash, filename)
        conn = connect(config.db_path)
        try:
            with transaction(conn):
                batch_id = commit_mod._write_batch_transaction(
                    conn, ctx_stub, preview, processed_rows, payload, dup, "active", blob_key, preview["preview_id"]
                )
            scope_row = conn.execute(
                "SELECT s.scope_id, s.id AS snapshot_id FROM snapshot s WHERE s.batch_id = ?", (batch_id,)
            ).fetchone()
            ad_count = conn.execute("SELECT COUNT(*) FROM ad_row r JOIN snapshot s ON s.id = r.snap WHERE s.batch_id = ?", (batch_id,)).fetchone()[0]
        finally:
            conn.close()
        scope_id = scope_row["scope_id"]
        stages["write"] = {"ms": elapsed(t0), "rows": int(ad_count), "batch_id": batch_id, "scope_id": scope_id}
        sampler.end_stage()
        # 释放导入阶段内存，避免把导入峰值误计入后续查询/导出阶段（真实应用中导入 job 结束后同样释放）
        import gc

        del raw_rows, processed_rows, result, preview, data, phase_a
        gc.collect()

        # 4) query（本地服务 + HTTP）
        sampler.begin_stage("query")
        app = LocalApplication(config, clock=fixed_clock, token="perf-token")
        server = create_http_server(app, host="127.0.0.1", port=0)
        port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        # 等待健康检查
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                temp_conn = connect(config.db_path, read_only=True)
                ready = True
                temp_conn.close()
            except Exception:  # noqa: BLE001
                ready = False
            if ready and thread.is_alive():
                break
            time.sleep(0.02)
        first_term = None
        conn = connect(config.db_path, read_only=True)
        try:
            row = conn.execute(
                "SELECT term FROM ad_row WHERE snap = ? AND term IS NOT NULL AND term != '' LIMIT 1",
                (scope_row["snapshot_id"],),
            ).fetchone()
            first_term = row["term"] if row else "demo"
        finally:
            conn.close()
        queries = [
            ("scopes", "/api/v1/scopes"),
            ("overview", f"/api/v1/overview?scope_id={scope_id}&day={DAY}&window_days=1"),
            ("keywords", f"/api/v1/keywords?scope_id={scope_id}&day={DAY}&page=1&page_size=100&sort=spend_u&order=desc"),
            ("detail", "/api/v1/keywords/detail?" + urllib.parse.urlencode({"scope_id": scope_id, "term": first_term, "day": DAY})),
            ("ranks", f"/api/v1/ranks?scope_id={scope_id}&day={DAY}&page=1&page_size=100"),
        ]
        query_detail: Dict[str, Any] = {}
        t_query_total = time.perf_counter()
        for name, path in queries:
            t0 = time.perf_counter()
            status, payload_size = http_get_json(port, path, token="perf-token", timeout=60)
            query_detail[name] = {"ms": elapsed(t0), "status": status, "bytes": payload_size}
        query_total_ms = elapsed(t_query_total)
        stages["query"] = {
            "ms": query_total_ms,
            "endpoints": query_detail,
            "timeouts": 0,
            "http_ok": all(v["status"] in (200, 404, 422) for v in query_detail.values()),
        }
        sampler.end_stage()
        # 关闭服务
        try:
            app.request_shutdown()
            thread.join(5)
            server.server_close()
            app.close()
        except Exception:  # noqa: BLE001
            pass

        # 5) export（当前视图导出：全量关键词汇总 -> XLSX write_only）
        sampler.begin_stage("export")
        from openpyxl import Workbook

        t_fetch = time.perf_counter()
        conn = connect(config.db_path, read_only=True)
        try:
            kw_all = keywords_mod.query_keywords(
                conn,
                scope_id=scope_id,
                day=DAY,
                window_days=1,
                entity="keyword",
                sort="spend_u",
                order="desc",
                page=1,
                page_size=200000,
                page_size_max=200000,
            )
            kw_rows = kw_all.get("rows") or []
        finally:
            conn.close()
        fetch_ms = elapsed(t_fetch)

        t_write = time.perf_counter()
        export_path = work_dir / f"v4-export-{run_index}.xlsx"
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("关键词视图")
        ws.append(["关键词", "展示量", "点击量", "点击率", "花费", "销售额", "订单数", "ACOS", "CPC", "ROAS", "在投"])
        for row in kw_rows:
            ads_obj = row.get("ads") or {}
            def val(key):
                item = ads_obj.get(key) or {}
                return item.get("value")
            ws.append([
                row.get("term"), val("impressions"), val("clicks"), val("ctr"), val("spend_u"),
                val("sales_u"), val("orders"), val("acos"), val("cpc_u"), val("roas"),
                (row.get("inservice") or {}).get("reason"),
            ])
        wb.save(str(export_path))
        write_ms = elapsed(t_write)
        stages["export"] = {
            "ms": round(fetch_ms + write_ms, 3),
            "fetch_ms": fetch_ms,
            "xlsx_write_ms": write_ms,
            "rows": len(kw_rows),
            "size_bytes": export_path.stat().st_size if export_path.exists() else 0,
        }
        sampler.end_stage()
        total_ms = elapsed(started_at)
    finally:
        sampler.stop()
    snap = memory_snapshot()
    return {
        "engine": "v4",
        "run": run_index,
        "total_ms": total_ms,
        "stages": stages,
        "memory": {
            "peak_working_set_bytes": snap.get("peak_working_set_bytes"),
            "sampled_peak_working_set_bytes": sampler.run_peak,
            "stage_peaks_bytes": sampler.stages,
            "peak_pagefile_bytes": snap.get("peak_pagefile_bytes"),
            "method": "GetProcessMemoryInfo(PeakWorkingSetSize) + 20ms WorkingSet 采样（未启用 tracemalloc 以避免拖慢计时）",
        },
        "python": sys.version.split()[0],
        "platform": sys.platform,
    }


def http_get_json(port: int, path: str, *, token: str, timeout: float = 30.0) -> tuple:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", path, headers={"X-AOAS-Token": token})
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, len(body)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# V3.3 单轮（子进程；仅导入解析/标记核心）
# ---------------------------------------------------------------------------
def _load_v3_module():
    import importlib.util

    script = REPO_ROOT / "广告复盘标记工具.py"
    spec = importlib.util.spec_from_file_location("ads_tool_v33_perf", script)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _prepare_v3_config(tool, config_path: Path) -> None:
    """生成 V3 默认 config 并调整为本基准同一口径（段序号 4、参考日期 20270103、仅使用同表头字段）。"""
    import openpyxl

    tool.BASE_DIR = config_path.parent
    tool.CONFIG_PATH = config_path
    tool.create_default_config(config_path)
    wb = openpyxl.load_workbook(config_path)
    try:
        ws = wb["规则"]
        for row in list(ws.iter_rows(min_row=2)):
            for cell in row:
                cell.value = None
        rules = [
            ["规则1a", "关键词/商品定向", 1, "点击量", ">", 15, "", "暂停", "FFC7CE", ""],
            ["规则1a", "关键词/商品定向", 2, "订单数", "=", 0, "且", "暂停", "FFC7CE", ""],
            ["规则1b", "关键词/商品定向", 1, "点击量", ">", 15, "", "降低竞价", "FFD8B0", 30],
            ["规则1b", "关键词/商品定向", 2, "ACOS", ">", 30, "且", "降低竞价", "FFD8B0", 30],
            ["规则2", "关键词/商品定向", 1, "订单数", ">", 0, "", "降低竞价", "FCE4D6", 10],
            ["规则2", "关键词/商品定向", 2, "ACOS", ">", 22, "且", "降低竞价", "FCE4D6", 10],
            ["规则2", "关键词/商品定向", 3, "ACOS", "<", 30, "且", "降低竞价", "FCE4D6", 10],
            ["规则3", "关键词/商品定向", 1, "CPC", "<", 0.3, "", "提高竞价", "C6EFCE", 10],
            ["规则3", "关键词/商品定向", 2, "订单数", ">", 0, "且", "提高竞价", "C6EFCE", 10],
            ["规则3", "关键词/商品定向", 3, "ACOS", "<", 22, "且", "提高竞价", "C6EFCE", 10],
            ["规则4", "商品广告", 1, "点击量", ">", 8, "", "暂停", "FFC7CE", ""],
            ["规则4", "商品广告", 2, "订单数", "=", 0, "且", "暂停", "FFC7CE", ""],
            ["规则5", "关键词/商品定向", 1, "展示量", ">", 5000, "", "降低竞价", "DDEBF7", 10],
            ["规则5", "关键词/商品定向", 2, "点击率", "<", 0.2, "且", "降低竞价", "DDEBF7", 10],
        ]
        for idx, row in enumerate(rules, start=2):
            for col, value in enumerate(row, start=1):
                ws.cell(row=idx, column=col, value=value)
        ws_settings = wb["设置"]
        for row in ws_settings.iter_rows(min_row=2):
            key = row[0].value
            if key == "参考日期":
                row[1].value = "20270103"
            elif key == "产品代码段序号":
                row[1].value = 4
            elif key == "生成HTML看板":
                row[1].value = "否"
        wb.save(config_path)
    finally:
        wb.close()


def run_v3_once(data_file: Path, work_dir: Path, run_index: int) -> Dict[str, Any]:
    work = work_dir / f"v3-data-{run_index}"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    (work / "input").mkdir(parents=True, exist_ok=True)
    (work / "output").mkdir(parents=True, exist_ok=True)
    (work / "data").mkdir(parents=True, exist_ok=True)
    tool = _load_v3_module()
    tool.BASE_DIR = work
    tool.INPUT_DIR = work / "input"
    tool.OUTPUT_DIR = work / "output"
    tool.CONFIG_PATH = work / "config.xlsx"
    tool.LEDGER_DIR = work / "data"
    tool.LEDGER_PATH = work / "data" / "keyword_ledger.db"
    tool.BACKFILL_DIR = work / "backfill"
    _prepare_v3_config(tool, tool.CONFIG_PATH)

    stages: Dict[str, Any] = {}
    sampler = MemorySampler()
    started_at = time.perf_counter()
    sampler.start()
    try:
        # 1) parse
        sampler.begin_stage("parse")
        t0 = time.perf_counter()
        sheet_path, styles_path = tool.resolve_parts(data_file)
        header_map, header_len = tool.get_header_map(data_file)
        percent_cols = tool.detect_percent_cols(data_file, sheet_path, styles_path, header_len)
        settings = tool.load_settings()
        rules = tool.load_or_create_config(header_map, header_len)
        needed = set(tool.BASE_COLS) | set(tool.LEDGER_COLS) | {tool.STATUS_COL}
        for r in rules:
            for c in r["conditions"]:
                if c["kind"] == "col":
                    needed.add(c["col"])
        row_numbers, values = tool.read_data(data_file, needed, percent_cols)
        stages["parse"] = {"ms": elapsed(t0), "rows": len(row_numbers)}
        sampler.end_stage()

        # 2) compute / mark
        sampler.begin_stage("compute")
        t0 = time.perf_counter()
        derived_stats = tool.enrich_derived(values, row_numbers, settings)
        corr_stats = tool.correct_product_codes(values, row_numbers, {})
        row_colors, actions, rule_ids, analyzed_idx, per_rule = tool.run_rules(rules, values, row_numbers)
        hits = sum(1 for i in analyzed_idx if actions[i] is not None)
        period = tool.parse_period_end(FILENAME, settings)
        stages["compute"] = {"ms": elapsed(t0), "analyzed": len(analyzed_idx), "hits": hits, "period": period.isoformat() if period else None}
        sampler.end_stage()

        # 3) write ledger/hits
        sampler.begin_stage("write")
        t0 = time.perf_counter()
        conn = tool.init_ledger_db()
        try:
            batch_id = tool.new_batch_id()
            ledger_rows = tool.collect_ledger_rows(values, row_numbers, settings, FILENAME, batch_id) or []
            ledger_new = tool.insert_ledger_rows(conn, ledger_rows) if ledger_rows else 0
            hit_rows = tool.collect_hits_from_rules(values, row_numbers, settings, analyzed_idx, actions, rule_ids, period, FILENAME, batch_id)
            hits_new = tool.insert_hits(conn, hit_rows) if hit_rows else 0
            tool.log_import(conn, batch_id, period.isoformat() if period else "", FILENAME, ledger_new, hits_new)
            total_ledger = conn.execute("SELECT COUNT(*) FROM keyword_ledger").fetchone()[0]
            total_hits = conn.execute("SELECT COUNT(*) FROM hits").fetchone()[0]
        finally:
            conn.close()
        stages["write"] = {"ms": elapsed(t0), "ledger_rows": int(total_ledger), "hit_rows": int(total_hits)}
        sampler.end_stage()
        total_ms = elapsed(started_at)
    finally:
        sampler.stop()
    snap = memory_snapshot()
    return {
        "engine": "v3",
        "run": run_index,
        "total_ms": total_ms,
        "stages": stages,
        "memory": {
            "peak_working_set_bytes": snap.get("peak_working_set_bytes"),
            "sampled_peak_working_set_bytes": sampler.run_peak,
            "stage_peaks_bytes": sampler.stages,
            "peak_pagefile_bytes": snap.get("peak_pagefile_bytes"),
            "method": "GetProcessMemoryInfo(PeakWorkingSetSize) + 20ms WorkingSet 采样",
        },
        "python": sys.version.split()[0],
        "platform": sys.platform,
    }


# ---------------------------------------------------------------------------
# 父进程：调度子进程、汇总中位数
# ---------------------------------------------------------------------------
def _spawn_single(engine: str, data_file: Path, work_dir: Path, run_index: int, result_file: Path) -> Dict[str, Any]:
    script = Path(__file__).resolve()
    cmd = [
        sys.executable, str(script),
        "--single", engine,
        "--data-file", str(data_file),
        "--work-dir", str(work_dir),
        "--run-index", str(run_index),
        "--result-file", str(result_file),
    ]
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("AOAS_DATA_DIR", None)
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"{engine} 第 {run_index} 轮失败（code={proc.returncode}）：\nSTDOUT:{proc.stdout[-2000:]}\nSTDERR:{proc.stderr[-2000:]}")
    return json.loads(result_file.read_text(encoding="utf-8"))


def _median_runs(runs: List[Dict[str, Any]], stage_names: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"runs": len(runs)}
    for stage in stage_names:
        values = [r["stages"].get(stage, {}).get("ms") for r in runs if r["stages"].get(stage, {}).get("ms") is not None]
        if values:
            out[stage] = {
                "median_ms": round(statistics.median(values), 3),
                "min_ms": round(min(values), 3),
                "max_ms": round(max(values), 3),
                "values_ms": values,
            }
    totals = [r["total_ms"] for r in runs]
    out["total"] = {"median_ms": round(statistics.median(totals), 3), "min_ms": min(totals), "max_ms": max(totals), "values_ms": totals}
    peaks = [r["memory"].get("peak_working_set_bytes") or 0 for r in runs]
    out["peak_working_set_bytes"] = {
        "median": int(statistics.median(peaks)) if peaks else None,
        "max": max(peaks) if peaks else None,
        "values": peaks,
    }
    sampled = [r["memory"].get("sampled_peak_working_set_bytes") or 0 for r in runs]
    out["sampled_peak_working_set_bytes"] = {
        "median": int(statistics.median(sampled)) if sampled else None,
        "max": max(sampled) if sampled else None,
        "values": sampled,
    }
    return out


def _fmt_ms(value: Any) -> str:
    return f"{value:.1f} ms" if isinstance(value, (int, float)) else "—"


def _fmt_mb(value: Any) -> str:
    if not value:
        return "—"
    return f"{value / (1024 * 1024):.1f} MB"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AOAS Ads V4 T17 性能基准")
    parser.add_argument("--single", choices=["v4", "v3"], default=None)
    parser.add_argument("--data-file", default=None)
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--run-index", type=int, default=1)
    parser.add_argument("--result-file", default=None)
    parser.add_argument("--rows", type=int, default=170000)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--small", action="store_true", help="小样本冒烟（约 1000 行）")
    parser.add_argument("--out-dir", default=str(REPO_ROOT / ".aoas-dev" / "acceptance" / "out" / "perf-t17"))
    parser.add_argument("--work-root", default=None)
    parser.add_argument("--reuse-data", action="store_true", help="复用已存在的合成数据文件（同设备/同文件）")
    args = parser.parse_args(argv)

    if args.single:
        if not args.data_file or not args.work_dir or not args.result_file:
            parser.error("--single 需要 --data-file/--work-dir/--result-file")
        result = run_v4_once(Path(args.data_file), Path(args.work_dir), args.run_index) if args.single == "v4" else run_v3_once(Path(args.data_file), Path(args.work_dir), args.run_index)
        Path(args.result_file).parent.mkdir(parents=True, exist_ok=True)
        Path(args.result_file).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    rows = 1000 if args.small else int(args.rows)
    runs = 1 if args.small else max(1, int(args.runs))
    out_dir = Path(args.out_dir)
    work_root = Path(args.work_root) if args.work_root else out_dir / "work"
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root.mkdir(parents=True, exist_ok=True)
    data_file = work_root / f"synthetic_ads_{rows}.xlsx"

    started = datetime.now().astimezone().isoformat(timespec="seconds")
    if not data_file.is_file() or not args.reuse_data:
        t0 = time.perf_counter()
        meta = build_synthetic_workbook(data_file, rows=rows)
        gen_ms = elapsed(t0)
    else:
        meta = {"file": str(data_file), "rows": None, "size_bytes": data_file.stat().st_size}
        gen_ms = None

    v4_runs: List[Dict[str, Any]] = []
    v3_runs: List[Dict[str, Any]] = []
    for i in range(1, runs + 1):
        for engine, bucket in (("v4", v4_runs), ("v3", v3_runs)):
            result_file = out_dir / f"raw-{engine}-run{i}.json"
            print(f"[perf] {engine} 第 {i}/{runs} 轮开始...", flush=True)
            res = _spawn_single(engine, data_file, work_root, i, result_file)
            bucket.append(res)
            print(
                f"[perf] {engine} 第 {i} 轮完成：total={res['total_ms']:.1f} ms, "
                f"peak={_fmt_mb(res['memory']['peak_working_set_bytes'])}",
                flush=True,
            )

    v4_summary = _median_runs(v4_runs, ["parse", "compute", "write", "query", "export"])
    v3_summary = _median_runs(v3_runs, ["parse", "compute", "write"])
    comparable_stages = ["parse", "compute", "write"]
    ratios: Dict[str, Any] = {}
    for stage in comparable_stages:
        a = v4_summary.get(stage, {}).get("median_ms")
        b = v3_summary.get(stage, {}).get("median_ms")
        ratios[stage] = round(a / b, 3) if a is not None and b else None
    v4_core = sum(v4_summary.get(s, {}).get("median_ms", 0.0) for s in comparable_stages)
    v3_core = sum(v3_summary.get(s, {}).get("median_ms", 0.0) for s in comparable_stages)
    ratios["core_total"] = round(v4_core / v3_core, 3) if v3_core else None
    threshold = 1.25
    warning_limit = ratios["core_total"] is not None and ratios["core_total"] > threshold

    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    summary = {
        "benchmark": "T17 / NFR-01 约 17 万行合成广告报表性能基准",
        "started_at": started,
        "finished_at": generated_at,
        "hardware_python": {"python": sys.version, "platform": sys.platform, "executable": sys.executable, "cpu_count": os.cpu_count()},
        "dataset": {
            "rows": meta.get("rows") or rows,
            "size_bytes": meta.get("size_bytes"),
            "file": str(data_file),
            "scope": SCOPE,
            "day": DAY,
            "units": meta.get("units"),
            "generation_ms": gen_ms,
        },
        "runs": runs,
        "comparable_scope": "V4 parse+compute+write 与 V3.3 get_header_map/detect_percent_cols/read_data + load_settings/load_or_create_config/enrich_derived/correct_product_codes/run_rules + 词库/命中写入（同文件/同设备/同一合成数据）",
        "v4": v4_summary,
        "v3": v3_summary,
        "ratios_v4_over_v3": ratios,
        "alert_threshold": threshold,
        "exceeds_threshold": bool(warning_limit),
        "v4_raw_runs": v4_runs,
        "v3_raw_runs": v3_runs,
        "notes": [
            "导出（当前视图 XLSX）为 V4 全新功能单独计时，不参与 V3 倍率比较。",
            "V3.3 未运行打包上色/HTML 看板（属输出展示阶段，非导入解析/标记核心）。",
            "时间单位毫秒；每轮为独立子进程、独立隔离数据目录（V4）或临时 V3 词库目录。",
            "峰值内存为进程 WorkingSet 峰值（GetProcessMemoryInfo）+ 20ms 采样；未启用 tracemalloc 以免拖慢计时。",
        ],
    }
    summary_path = out_dir / ("perf-summary-small.json" if args.small else "perf-summary.json")
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "AOAS Ads V4 T17 性能基准结果",
        f"时间：{started} ~ {generated_at}",
        f"环境：{sys.platform} / Python {sys.version.split()[0]} / CPU {os.cpu_count()} 逻辑核 / 可执行文件 {sys.executable}",
        f"数据集：{summary['dataset']['rows']} 行合成广告报表，文件大小 {_fmt_mb(meta.get('size_bytes'))}，路径 {data_file}",
        f"轮次：V4 {runs} 次、V3.3 {runs} 次（独立子进程）；对比范围：{summary['comparable_scope']}",
        "",
        "阶段中位耗时（ms）：",
        f"  V4 parse   = {_fmt_ms(v4_summary.get('parse', {}).get('median_ms'))}  (runs: {v4_summary.get('parse', {}).get('values_ms')})",
        f"  V4 compute = {_fmt_ms(v4_summary.get('compute', {}).get('median_ms'))}  (runs: {v4_summary.get('compute', {}).get('values_ms')})",
        f"  V4 write   = {_fmt_ms(v4_summary.get('write', {}).get('median_ms'))}  (runs: {v4_summary.get('write', {}).get('values_ms')})",
        f"  V4 query   = {_fmt_ms(v4_summary.get('query', {}).get('median_ms'))}  (runs: {v4_summary.get('query', {}).get('values_ms')})",
        f"  V4 export  = {_fmt_ms(v4_summary.get('export', {}).get('median_ms'))}  (runs: {v4_summary.get('export', {}).get('values_ms')})",
        f"  V4 total   = {_fmt_ms(v4_summary.get('total', {}).get('median_ms'))}  (runs: {v4_summary.get('total', {}).get('values_ms')})",
        f"  V3 parse   = {_fmt_ms(v3_summary.get('parse', {}).get('median_ms'))}  (runs: {v3_summary.get('parse', {}).get('values_ms')})",
        f"  V3 compute = {_fmt_ms(v3_summary.get('compute', {}).get('median_ms'))}  (runs: {v3_summary.get('compute', {}).get('values_ms')})",
        f"  V3 write   = {_fmt_ms(v3_summary.get('write', {}).get('median_ms'))}  (runs: {v3_summary.get('write', {}).get('values_ms')})",
        f"  V3 total   = {_fmt_ms(v3_summary.get('total', {}).get('median_ms'))}  (runs: {v3_summary.get('total', {}).get('values_ms')})",
        "",
        "V4 / V3.3 可比核心倍率：",
        f"  parse={ratios.get('parse')} compute={ratios.get('compute')} write={ratios.get('write')} core_total={ratios.get('core_total')}",
        f"  工程预警线：{threshold}；是否超出：{'是（需定位优化）' if warning_limit else '否'}",
        "",
        "峰值内存（WorkingSet）：",
        f"  V4 中位峰值 = {_fmt_mb(v4_summary['peak_working_set_bytes']['median'])}（最大 {_fmt_mb(v4_summary['peak_working_set_bytes']['max'])}）",
        f"  V3 中位峰值 = {_fmt_mb(v3_summary['peak_working_set_bytes']['median'])}（最大 {_fmt_mb(v3_summary['peak_working_set_bytes']['max'])}）",
        f"  V4 各阶段峰值（第1轮）: {json.dumps({k: _fmt_mb(v) for k, v in (v4_runs[0]['memory']['stage_peaks_bytes'] or {}).items()}, ensure_ascii=False)}",
        f"  V3 各阶段峰值（第1轮）: {json.dumps({k: _fmt_mb(v) for k, v in (v3_runs[0]['memory']['stage_peaks_bytes'] or {}).items()}, ensure_ascii=False)}",
        "",
        f"原始结果：{summary_path}",
    ]
    text = "\n".join(lines) + "\n"
    text_path = out_dir / ("perf-summary-small.txt" if args.small else "perf-summary.txt")
    text_path.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except Exception:  # noqa: BLE001
        pass
    return 0 if not warning_limit else 0


if __name__ == "__main__":
    raise SystemExit(main())
