# -*- coding: utf-8 -*-
"""T5 独立验收专用合成夹具补充（全部运行时内存/临时目录生成，无真实数据）。

复用 T2 的 ``tests/v4/fixtures/imports_fixtures.py`` 表头/行构造原语与既有合成基准，
仅补充验收需要的新场景数据：
- 带指定状态/多活动/自动定向/商品定向的广告报表（在投边界、同名词不归因）；
- 仅含同键冲突（无空关键词）的 SIF 文件（前端冲突 UI 实跑）；
- 价值分层边界 + ABA 过滤的 SIF 文件（T07/价值分层）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from fixtures import imports_fixtures as F


def ads_header_row(*, include_sales: bool = True) -> List[Any]:
    row = F._blank_row()
    for idx, name in F.ADS_HEADERS.items():
        if idx == F.ADS_SALES_INDEX and not include_sales:
            continue
        row[idx] = name
    return row


def _split_int(total: Any) -> Tuple[Any, Any]:
    if total is None:
        return None, None
    if isinstance(total, int):
        first = total // 2 + (total % 2)
        return first, total - first
    return total - total / 2, total / 2


def _sum_metrics(specs: Sequence[Dict[str, Any]]) -> Tuple[int, int, float, float, int]:
    imp = sum(int(s["metrics"][0] or 0) for s in specs)
    clk = sum(int(s["metrics"][1] or 0) for s in specs)
    spend = sum(float(s["metrics"][2] or 0) for s in specs)
    sales = sum(float(s["metrics"][3] or 0) for s in specs)
    orders = sum(int(s["metrics"][4] or 0) for s in specs)
    return imp, clk, spend, sales, orders


def simple_ads_sheets(
    day: str,
    keyword_specs: Sequence[Dict[str, Any]] = (),
    targeting_specs: Sequence[Dict[str, Any]] = (),
    *,
    include_metadata: bool = True,
) -> List[Dict[str, Any]]:
    """构造一个单日广告报表（活动/组/2 个商品广告/关键词/商品定向 层齐全）。

    keyword_specs / targeting_specs 字段：
    campaign_id, campaign_name, group_id, keyword_id|targeting_id, term|targeting_expression,
    match_type|targeting_name, state, metrics=(imp, clicks, spend, sales, orders), 可选 sku_prefix='DEMO01'。
    活动/组/商品广告行合计等于其下叶子行之和。
    """
    meta = {"report_start": day, "report_end": day} if include_metadata else {}
    rows: List[List[Any]] = [ads_header_row()]
    all_specs: List[Tuple[str, Dict[str, Any]]] = [("kw", s) for s in keyword_specs] + [("tg", s) for s in targeting_specs]

    campaign_ids: List[str] = []
    for _, s in all_specs:
        if s["campaign_id"] not in campaign_ids:
            campaign_ids.append(s["campaign_id"])

    for cid in campaign_ids:
        leaves = [(kind, s) for kind, s in all_specs if s["campaign_id"] == cid]
        if not leaves:
            continue
        cname = leaves[0][1]["campaign_name"]
        c_metrics = _sum_metrics([s for _, s in leaves])
        rows.append(
            F.ads_row(
                entity="广告活动", campaign_id=cid, campaign_name=cname, state="已启用",
                start_date="2026-12-01", impressions=c_metrics[0], clicks=c_metrics[1],
                spend=c_metrics[2], sales=c_metrics[3], orders=c_metrics[4], **meta,
            )
        )
        group_ids: List[str] = []
        for _, s in leaves:
            if s["group_id"] not in group_ids:
                group_ids.append(s["group_id"])
        for gid in group_ids:
            g_leaves = [(kind, s) for kind, s in leaves if s["group_id"] == gid]
            gname = g_leaves[0][1].get("group_name") or f"组{gid}"
            g_metrics = _sum_metrics([s for _, s in g_leaves])
            rows.append(
                F.ads_row(
                    entity="广告组", campaign_id=cid, campaign_name=cname, group_id=gid, group_name=gname,
                    state="已启用", start_date="2026-12-01", impressions=g_metrics[0], clicks=g_metrics[1],
                    spend=g_metrics[2], sales=g_metrics[3], orders=g_metrics[4], **meta,
                )
            )
            sku_prefix = g_leaves[0][1].get("sku_prefix") or "DEMO01"
            imp_parts = _split_int(g_metrics[0])
            clk_parts = _split_int(g_metrics[1])
            order_parts = _split_int(g_metrics[4])
            for i, suffix in enumerate(("L", "M")):
                rows.append(
                    F.ads_row(
                        entity="商品广告", campaign_id=cid, campaign_name=cname, group_id=gid, group_name=gname,
                        state="已启用", start_date="2026-12-01", sku=f"{sku_prefix}_N_{suffix}",
                        ad_id=f"AD{cid}{gid}{i + 1}", asin=f"B0{cid.upper():0<8}"[:10],
                        impressions=imp_parts[i], clicks=clk_parts[i], spend=g_metrics[2] / 2,
                        sales=g_metrics[3] / 2, orders=order_parts[i], **meta,
                    )
                )
            for kind, s in g_leaves:
                if kind == "kw":
                    rows.append(
                        F.ads_row(
                            entity="关键词", campaign_id=cid, campaign_name=cname, group_id=gid, group_name=gname,
                            state=s.get("state", "已启用"), start_date="2026-12-01",
                            keyword_text=s["term"], keyword_id=s["keyword_id"], match_type=s.get("match_type", "精准"),
                            bid=s.get("bid", "1.00"), impressions=s["metrics"][0], clicks=s["metrics"][1],
                            spend=s["metrics"][2], sales=s["metrics"][3], orders=s["metrics"][4], **meta,
                        )
                    )
                else:
                    rows.append(
                        F.ads_row(
                            entity="商品定向", campaign_id=cid, campaign_name=cname, group_id=gid, group_name=gname,
                            state=s.get("state", "已启用"), start_date="2026-12-01",
                            targeting_expression=s["targeting_expression"], targeting_id=s["targeting_id"],
                            targeting_name=s.get("targeting_name", "定向"), impressions=s["metrics"][0],
                            clicks=s["metrics"][1], spend=s["metrics"][2], sales=s["metrics"][3],
                            orders=s["metrics"][4], **meta,
                        )
                    )
    return [{"title": "广告报表", "rows": rows}]


def auto_targeting_ads_sheets(day: str = "2027-01-04") -> List[Dict[str, Any]]:
    """同日关键词词与自动/商品定向同名词：用于验证自动定向/商品定向不分配给同名词。"""
    kw = [
        {
            "campaign_id": "C1", "campaign_name": "D1-G01-S01-DEMO01-SP-EXACT-K1", "group_id": "G1",
            "keyword_id": "00111", "term": "demo term", "match_type": "精准", "state": "已启用",
            "metrics": (1000, 20, 10, 40, 2),
        },
    ]
    tg = [
        {
            "campaign_id": "C2", "campaign_name": "D1-G02-S02-DEMO01-SP-AUTO-A2", "group_id": "G2",
            "targeting_id": "T0001", "targeting_expression": "close-match", "targeting_name": "自动定向-同名词",
            "state": "已启用", "metrics": (200, 2, 1, 1, 0),
        },
        {
            "campaign_id": "C2", "campaign_name": "D1-G02-S02-DEMO01-SP-AUTO-A2", "group_id": "G2",
            "targeting_id": "T0002", "targeting_expression": "asin=\"B0DEMO00099\"", "targeting_name": "ASIN定向",
            "state": "已启用", "metrics": (50, 1, 0.5, 0, 0),
        },
        # 商品定向（非自动）表达式与关键词同名，用于验证不合并到 entity=keyword
        {
            "campaign_id": "C3", "campaign_name": "D1-G03-S03-DEMO01-SP-TARGET-T3", "group_id": "G3",
            "targeting_id": "T0003", "targeting_expression": "demo term", "targeting_name": "demo term",
            "state": "已启用", "metrics": (80, 1, 2, 0, 0),
        },
    ]
    return simple_ads_sheets(day, kw, tg)


def inservice_ads_sheets(day: str = "2027-01-05") -> List[Dict[str, Any]]:
    """在投边界：已启用 / 已暂停 / 状态为空 / 已归档（state_unknown）/ 同词多活动。"""
    kw = [
        {
            "campaign_id": "C5", "campaign_name": "D1-G05-S05-DEMO01-SP-EXACT-A5", "group_id": "G5",
            "keyword_id": "00151", "term": "paused term", "match_type": "精准", "state": "已暂停",
            "metrics": (100, 1, 1, 0, 0),
        },
        {
            "campaign_id": "C5", "campaign_name": "D1-G05-S05-DEMO01-SP-EXACT-A5", "group_id": "G5",
            "keyword_id": "00152", "term": "state blank term", "match_type": "精准", "state": "",
            "metrics": (100, 1, 1, 0, 0),
        },
        {
            "campaign_id": "C5", "campaign_name": "D1-G05-S05-DEMO01-SP-EXACT-A5", "group_id": "G5",
            "keyword_id": "00153", "term": "active term", "match_type": "精准", "state": "已启用",
            "metrics": (100, 2, 2, 4, 1),
        },
        {
            "campaign_id": "C6", "campaign_name": "D1-G06-S06-DEMO01-SP-EXACT-B6", "group_id": "G6",
            "keyword_id": "00154", "term": "multi two term", "match_type": "精准", "state": "已启用",
            "metrics": (100, 2, 2, 0, 0),
        },
        {
            "campaign_id": "C7", "campaign_name": "D1-G07-S07-DEMO01-SP-BROAD-C7", "group_id": "G7",
            "keyword_id": "00155", "term": "multi two term", "match_type": "广泛", "state": "已启用",
            "metrics": (50, 1, 1, 0, 0),
        },
        {
            "campaign_id": "C6", "campaign_name": "D1-G06-S06-DEMO01-SP-EXACT-B6", "group_id": "G6",
            "keyword_id": "00156", "term": "one paused one active", "match_type": "精准", "state": "已启用",
            "metrics": (50, 1, 1, 0, 0),
        },
        {
            "campaign_id": "C7", "campaign_name": "D1-G07-S07-DEMO01-SP-BROAD-C7", "group_id": "G7",
            "keyword_id": "00157", "term": "one paused one active", "match_type": "广泛", "state": "已暂停",
            "metrics": (50, 1, 1, 0, 0),
        },
    ]
    return simple_ads_sheets(day, kw)


def conflict_only_sif_sheets(day: str = "2027-01-03") -> List[Dict[str, Any]]:
    """仅含同键不同内容冲突（无空关键词）：用于前端冲突处理 UI 实跑。"""
    rows = [
        list(F.SIF_HEADERS),
        F.sif_row(day, "conflict term", 10, variant="B0C1", detail="第10名-行2"),  # 行 2
        F.sif_row(day, "conflict term", 12, variant="B0C1", detail="第12名-行3"),  # 行 3 冲突
        F.sif_row(day, "keep term", 7, variant="B0K1", detail="第7名"),  # 行 4
    ]
    return [{"title": "历史数据源", "rows": rows}]


def conflict_with_empty_keyword_sif_sheets(day: str = "2027-01-03") -> List[Dict[str, Any]]:
    """含空关键词行（中文行号提示）+ 同键冲突。"""
    rows = [
        list(F.SIF_HEADERS),
        F.sif_row(day, "conflict term", 10, variant="B0C1", detail="第10名-行2"),  # 行 2
        F.sif_row(day, None, 5, variant="B0X", detail="空关键词行"),  # 行 3 空关键词
        F.sif_row(day, "conflict term", 12, variant="B0C1", detail="第12名-行4"),  # 行 4 冲突
        F.sif_row(day, "keep term", 7, variant="B0K1", detail="第7名"),  # 行 5
    ]
    return [{"title": "历史数据源", "rows": rows}]


def value_tier_sif_sheets(day: str = "2027-01-06") -> List[Dict[str, Any]]:
    """价值分层边界 + ABA 默认过滤（契约 06 §2 默认分段）验证用。

    期望分段：自然名次 <=5=4, 6-15=3, 16-48=2, >48=1；
    周 ABA <=10000=4, 10001-200000=3, 200001-500000=2, >500000=1；
    合计 >=5 高, 3-4 中, <=2 低；主表默认仅展示 aba<=1,000,000。
    """
    specs = [
        # term, position, aba, 期望 (score, tier)
        ("boundary a", 5, 10000),     # 4+4=8 高
        ("boundary b", 6, 10001),     # 3+3=6 高
        ("boundary c", 15, 200000),   # 3+3=6 高
        ("boundary d", 16, 200001),   # 2+2=4 中
        ("boundary e", 48, 500000),   # 2+2=4 中
        ("boundary f", 49, 500001),   # 1+1=2 低（但 ABA>100万? 500001<=100万 → 默认保留）
        ("boundary g", 4, 1000001),   # 4+1=5 高，但 ABA>1,000,000 默认过滤
        ("boundary h", 20, 1500000),  # 2+1=3 中，默认过滤
        ("boundary i", 20, None),     # 2+缺失 → 无分层 missing_field，默认保留
    ]
    rows: List[List[Any]] = [list(F.SIF_HEADERS)]
    for term, pos, aba in specs:
        rows.append(F.sif_row(day, term, pos, variant="B0TIER01", detail=f"第{pos}名", aba=aba))
    return [{"title": "历史数据源", "rows": rows}]


__all__ = [
    "ads_header_row",
    "simple_ads_sheets",
    "auto_targeting_ads_sheets",
    "inservice_ads_sheets",
    "conflict_only_sif_sheets",
    "conflict_with_empty_keyword_sif_sheets",
    "value_tier_sif_sheets",
]
