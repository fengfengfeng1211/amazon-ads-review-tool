# -*- coding: utf-8 -*-
"""T8 第二阶段独立验收夹具与 HTTP 辅助（仅合成数据/本地脱敏空模板参考）。

- 合成旧 config.xlsx（独立生成，不依赖 T6 夹具）
- 合成标准 SP 上传表模板（按契约 07 的 59 列独立构造，带自定义隐藏表标记）
- 规则/复核/导出/回检 HTTP 调用辅助（仅通过公开接口）
- 参考模板仅从 .aoas-dev/reference 读取到隔离临时 AOAS_DATA_DIR/templates/，不复制进仓库。
"""
from __future__ import annotations

import io
import json
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(HERE), str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import support as S  # noqa: E402
from fixtures import imports_fixtures as F  # noqa: E402
from fixtures.generator import xlsx_bytes  # noqa: E402
import fixture_builders as B  # noqa: E402

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
REFERENCE_TEMPLATE = REPO_ROOT / ".aoas-dev" / "reference" / "sp_upload_template_sanitized.xlsx"

# 契约 07 标准主表 59 列（A–BG）表头（独立硬编码，用于合成模板/独立核对）
STANDARD_HEADERS: List[str] = [
    "产品", "实体层级", "操作", "广告活动编号", "广告组编号", "广告组合编号", "广告编号", "关键词编号",
    "商品投放 ID", "广告活动名称", "广告组名称", "广告活动名称（仅供参考）", "广告组名称（仅供参考）",
    "广告组合名称（仅供参考）", "开始日期", "结束日期", "投放类型", "状态", "广告活动状态（仅供参考）",
    "广告组状态（仅供参考）", "每日预算", "SKU", "ASIN（仅供参考）", "资格状态（仅供参考）",
    "不符合条件的原因（仅供参考）", "广告组默认竞价", "广告组默认竞价（仅供参考）", "竞价", "关键词文本",
    "母语关键词", "母语区域", "匹配类型", "竞价方案", "广告位", "百分比", "拓展商品投放编号",
    "拓展商品投放名称（仅供参考）", "受众编号", "购物者群体占比", "购物者群体类型", "站点名称（仅供参考）",
    "站点", "亚马逊站外广告投放", "Video Asset ID", "Video Headline", "Video Description",
    "Video Optimized Text", "Video Status", "展示量", "点击量", "点击率", "花费", "销量", "订单数量",
    "商品数量", "转化率", "ACOS", "CPC", "ROAS",
]
assert len(STANDARD_HEADERS) == 59
METRIC_HEADERS = STANDARD_HEADERS[48:]  # AW:BG


def col_index(header: str, zero_based: bool = True) -> int:
    idx = STANDARD_HEADERS.index(header) + 1
    return idx - 1 if zero_based else idx


# ---------------------------------------------------------------------------
# 合成旧 config.xlsx（独立构造）
# ---------------------------------------------------------------------------
LEGACY_CONFIG_HEADERS = [
    "规则ID", "适用实体类型", "条件序号", "条件字段", "比较符", "阈值",
    "与前条件逻辑", "对应动作", "标记颜色（HEX）", "调价幅度（百分比）",
]


def legacy_config_xlsx(rules: Optional[Sequence[Sequence[Any]]] = None, *, include_settings: bool = True) -> bytes:
    """合成旧 config.xlsx：默认含 1 条 R1 支持规则 + 5 类不支持项 + 旧设置表。"""
    default_rules = [
        ["R1", "关键词/商品定向", 1, "点击量", ">=", 10, "", "降低竞价", "FCE4D6", 10],
        ["旧4", "商品广告", 1, "点击量", ">", 8, "", "暂停", "FFC7CE", ""],
        ["旧5", "关键词/商品定向", 1, "展示量", ">", 5000, "", "优化Listing", "DDEBF7", ""],
        ["旧6", "关键词/商品定向", 1, "点击量", ">", 50, "", "检查详情页", "FFF2CC", ""],
        ["旧7", "关键词/商品定向", 1, "产品阶段", "=", "新品期", "", "降低竞价", "FCE4D6", 10],
        ["旧8", "关键词/商品定向", 1, "销售额", "<", 10, "", "降低竞价", "FCE4D6", 10],
    ]
    rows = [list(LEGACY_CONFIG_HEADERS)] + [list(r) for r in (rules if rules is not None else default_rules)]
    sheets = [{"title": "规则", "rows": rows}]
    if include_settings:
        sheets.append({
            "title": "设置",
            "rows": [
                ["设置项", "值", "说明"],
                ["广告活动名称分隔符", "_", "旧设置仅回传，不覆盖新默认"],
                ["产品代码段序号", 2, "旧设置仅回传"],
                ["N列兜底", "否", ""],
                ["参考日期", "", ""],
            ],
        })
    return xlsx_bytes(sheets, creator="T8 synthetic legacy config")


# ---------------------------------------------------------------------------
# 合成标准上传表模板（独立构造；可在隐藏表放入自定义标记）
# ---------------------------------------------------------------------------
def synthetic_template_bytes(*, marker: str = "T8-synthetic") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "商品推广活动"
    ws.append(list(STANDARD_HEADERS))
    ids = wb.create_sheet("SP_COLUMN_IDS")
    ids.append(list(STANDARD_HEADERS))
    ids.append([f"field_{i:02d}" for i in range(1, 60)])
    ids.sheet_state = "veryHidden"
    cfg = wb.create_sheet("Config")
    cfg.append(["T8 合成配置标记", marker, "说明"])
    for i in range(1, 32):
        cfg.append([f"cfg_{i:02d}", f"val_{i:02d}", f"{marker} row {i}"])
    assert cfg.max_row == 32  # +1 header => 32? 契约 Config 33 行：加一行标记补齐到 33
    cfg.append(["end_marker", marker, "第 33 行"])
    assert cfg.max_row == 33
    cfg.sheet_state = "veryHidden"
    ver = wb.create_sheet("Sheet5")
    ver.append(["Version", "Version (1.0)"])
    ver.append(["Marker", marker])
    ver.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_workbook_cells(raw: bytes) -> Dict[str, Any]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw), data_only=False)
    try:
        out = {"sheetnames": list(wb.sheetnames), "sheets": {}}
        for ws in wb.worksheets:
            rows = [[c.value for c in row] for row in ws.iter_rows()]
            out["sheets"][ws.title] = {"state": ws.sheet_state, "max_row": ws.max_row, "max_col": ws.max_column, "rows": rows}
        return out
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# 第二阶段 HTTP 辅助
# ---------------------------------------------------------------------------
def api(port: int, token: str, method: str, path: str, *, body=None, headers=None, timeout: float = 20.0):
    return S.api(port, token, method, path, body=body, headers=headers, timeout=timeout)


def upload_config(port: int, token: str, filename: str, data: bytes, fields: Optional[Dict[str, Any]] = None):
    body, ctype = S.multipart_body(fields={k: str(v) for k, v in (fields or {}).items()},
                                   files={"file": (filename, data, XLSX_MIME)})
    return api(port, token, "POST", "/api/v1/config/import", body=body, headers={"Content-Type": ctype})


def import_default_config(port: int, token: str, *, owner: str = "common", enabled: bool = False):
    return api(port, token, "POST", "/api/v1/config/import",
               body={"template": "default", "owner": owner, "enabled": enabled})


def create_ruleset(port: int, token: str, body: Dict[str, Any]):
    return api(port, token, "POST", "/api/v1/rulesets", body=body)


def patch_ruleset(port: int, token: str, rid: str, body: Dict[str, Any]):
    return api(port, token, "PATCH", f"/api/v1/rulesets/{rid}", body=body)


def publish_ruleset(port: int, token: str, rid: str, body: Optional[Dict[str, Any]] = None):
    return api(port, token, "POST", f"/api/v1/rulesets/{rid}/publish", body=body or {})


def simulate(port: int, token: str, rid: str, body: Dict[str, Any]):
    return api(port, token, "POST", f"/api/v1/rulesets/{rid}/simulate", body=body)


def r1_published(port: int, token: str):
    """导入仅含 R1 的旧 config → 启用 → 发布；返回发布后的规则集。"""
    resp = upload_config(port, token, "config.xlsx", legacy_config_xlsx([
        ["R1", "关键词/商品定向", 1, "点击量", ">=", 10, "", "降低竞价", "FCE4D6", 10],
    ], include_settings=False), {"owner": "common"})
    assert resp.status == 200, resp.text
    rs = resp.json()
    patched = patch_ruleset(port, token, rs["id"], {"enabled": True})
    assert patched.status == 200, patched.text
    pub = publish_ruleset(port, token, rs["id"])
    assert pub.status == 200, pub.text
    return pub.json()


def create_review(port: int, token: str, scope_id: str, extra: Optional[Dict[str, Any]] = None):
    body = {"scope_id": scope_id}
    if extra:
        body.update(extra)
    return api(port, token, "POST", "/api/v1/reviews", body=body)


def get_review(port: int, token: str, review_id: str, query: str = ""):
    return api(port, token, "GET", f"/api/v1/reviews/{review_id}?page_size=500{query}")


def patch_rows(port: int, token: str, review_id: str, revision: int, rows: List[Dict[str, Any]], **extra):
    body = {"revision": revision, "rows": rows}
    body.update(extra)
    return api(port, token, "PATCH", f"/api/v1/reviews/{review_id}/rows", body=body)


def preview_review(port: int, token: str, review_id: str):
    return api(port, token, "POST", f"/api/v1/reviews/{review_id}/preview", body={})


def create_export(port: int, token: str, review_id: str, digest: str, key: Optional[str] = None):
    body = {"review_id": review_id, "digest": digest, "idempotency_key": key or ("t8-" + uuid.uuid4().hex)}
    return api(port, token, "POST", "/api/v1/exports", body=body)


def export_and_wait(port: int, token: str, review_id: str, digest: str, key: Optional[str] = None):
    resp = create_export(port, token, review_id, digest, key)
    if resp.status != 202:
        raise AssertionError(f"export 提交失败: {resp.status} {resp.text[:400]}")
    job = S.wait_job(port, token, resp.json()["job_id"], timeout=30.0)
    return resp, job


def download_export(port: int, token: str, export_id: str):
    return api(port, token, "GET", f"/api/v1/exports/{export_id}/download")


def export_detail(port: int, token: str, export_id: str):
    return api(port, token, "GET", f"/api/v1/exports/{export_id}")


def list_exports(port: int, token: str, query: str = ""):
    return api(port, token, "GET", "/api/v1/exports" + (("?" + query) if query else ""))


def submit_export(port: int, token: str, export_id: str, body: Optional[Dict[str, Any]] = None):
    return api(port, token, "POST", f"/api/v1/exports/{export_id}/submit", body=body or {})


def checks(port: int, token: str, export_id: str):
    return api(port, token, "GET", f"/api/v1/exports/{export_id}/checks")


def record_evidence(port: int, token: str, export_id: str, body: Dict[str, Any]):
    return api(port, token, "POST", f"/api/v1/exports/{export_id}/checks/evidence", body=body)


def revoke_evidence(port: int, token: str, export_id: str, ref: str):
    return api(port, token, "POST", f"/api/v1/exports/{export_id}/checks/evidence/{ref}/revoke", body={})


# ---------------------------------------------------------------------------
# 隔离 DB 测试夹具：设置快照 observed_at（模拟后续采集时点）/ 设置时钟
# ---------------------------------------------------------------------------
def db_execute(db_path: Path, sql: str, params: Sequence[Any] = ()) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(sql, tuple(params))
        conn.commit()
    finally:
        conn.close()


def set_snapshot_observed_at_by_batch(db_path: Path, batch_id: str, observed_at: Optional[str]) -> str:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "UPDATE snapshot SET observed_at = ? WHERE batch_id = ? RETURNING id", (observed_at, batch_id)
        ).fetchone()
        if row is None:
            # 兼容旧 SQLite 不支持 RETURNING
            conn.execute("UPDATE snapshot SET observed_at = ? WHERE batch_id = ?", (observed_at, batch_id))
            row = conn.execute("SELECT id FROM snapshot WHERE batch_id = ?", (batch_id,)).fetchone()
        conn.commit()
        assert row is not None, f"未找到批次 {batch_id} 的快照"
        return str(row[0])
    finally:
        conn.close()


def simple_keyword_ads(day: str, bid: str, *, campaign_id: str = "C1", group_id: str = "G1",
                       keyword_id: str = "00101", term: str = "demo term", clicks: int = 20,
                       match_type: str = "精准", state: str = "已启用") -> bytes:
    """单关键词合成广告报表（活动/组/商品广告行齐全），用于后续证据快照日期。"""
    spec = {
        "campaign_id": campaign_id,
        "campaign_name": "D1-G01-S01-DEMO01-SP-EXACT-A1",
        "group_id": group_id,
        "keyword_id": keyword_id,
        "term": term,
        "match_type": match_type,
        "state": state,
        "bid": str(bid),
        "metrics": (1000, clicks, 10, 40, 2),
    }
    return xlsx_bytes(B.simple_ads_sheets(day, [spec]))


__all__ = [name for name in dir() if not name.startswith("_")]
