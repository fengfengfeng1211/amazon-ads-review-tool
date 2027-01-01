# -*- coding: utf-8 -*-
"""T2 合成广告报表 / SIF 自然位夹具生成器（全部合成数据，仅运行时写入临时目录/内存）。

约定（契约 05 §2）：
- 店铺 DEMO、站点 US、产品 DEMO01、币种 USD、tz Asia/Shanghai、归因 7d；
- ID 为文本并保留前导零（如 ``00101``）；
- S1 单日 2027-01-03：1500 曝光 / 30 点击 / 18 花费 / 40 销售额 / 2 订单（活动/组/商品广告/关键词各层合计一致）；
- 本文件不读取任何真实业务文件。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .generator import xlsx_bytes  # noqa: F401  (便于测试直接取字节)

# ---------------------------------------------------------------------------
# 广告报表表头（V3 兼容列号 + 补齐实体 ID/元数据列）
# ---------------------------------------------------------------------------
ADS_FIELD_INDEX: Dict[str, int] = {
    "entity": 1,
    "campaign_id": 3,
    "group_id": 4,
    "group_name": 6,
    "campaign_name": 9,
    "campaign_name_ref": 11,
    "campaign_portfolio": 13,
    "start_date": 14,
    "state": 17,
    "sku": 21,
    "group_default_bid": 25,
    "bid": 27,
    "keyword_text": 28,
    "match_type": 31,
    "targeting_expression": 35,
    "targeting_name": 36,
    "impressions": 43,
    "clicks": 44,
    "ctr": 45,
    "spend": 46,
    "sales": 47,
    "orders": 48,
    "cvr": 50,
    "acos": 51,
    "cpc": 52,
    "roas": 53,
    "keyword_id": 54,
    "targeting_id": 55,
    "ad_id": 56,
    "asin": 57,
    "report_start": 58,
    "report_end": 59,
}

ADS_HEADERS: Dict[int, str] = {
    1: "实体层级",
    3: "广告活动编号",
    4: "广告组编号",
    6: "广告组名称",
    9: "广告活动名称",
    11: "广告活动名称（参考）",
    13: "广告组合名称",
    14: "开始日期",
    17: "状态",
    21: "SKU",
    25: "广告组默认竞价",
    27: "竞价",
    28: "关键词文本",
    31: "匹配类型",
    35: "拓展商品投放表达式",
    36: "商品投放名称",
    43: "展示量",
    44: "点击量",
    45: "点击率",
    46: "花费",
    47: "销售额",
    48: "订单数",
    50: "转化率",
    51: "ACOS",
    52: "CPC",
    53: "ROAS",
    54: "关键词编号",
    55: "商品投放编号",
    56: "商品广告编号",
    57: "ASIN",
    58: "报告开始日期",
    59: "报告截止日期",
}
ADS_SALES_INDEX = 47
ADS_METADATA_START_INDEX = 58
ADS_METADATA_END_INDEX = 59

C1_NAME = "D1-G01-S01-DEMO01-SP-EXACT-A1"
C2_NAME = "D1-G02-S02-DEMO01-SP-BROAD-A2"


def _blank_row() -> List[Any]:
    return [None] * 60


def _ads_header_row(*, include_sales: bool = True, include_metadata: bool = True) -> List[Any]:
    row = _blank_row()
    for idx, name in ADS_HEADERS.items():
        if idx == ADS_SALES_INDEX and not include_sales:
            continue
        if idx in (ADS_METADATA_START_INDEX, ADS_METADATA_END_INDEX) and not include_metadata:
            continue
        row[idx] = name
    return row


def ads_row(**values: Any) -> List[Any]:
    """按字段名构造一行广告报表数据（未填列留空）。"""
    row = _blank_row()
    for field, value in values.items():
        idx = ADS_FIELD_INDEX.get(field)
        if idx is None:
            raise KeyError(f"未知广告字段: {field}")
        row[idx] = value
    return row


def _meta(start: Optional[str], end: Optional[str]) -> Dict[str, Any]:
    if not start:
        return {}
    return {"report_start": start, "report_end": end or start}


def _ads_row_set(
    campaign_id: str,
    campaign_name: str,
    group_id: str,
    keyword_id: str,
    term: str,
    match_type: str,
    metrics: Sequence[float],
    *,
    state: str = "已启用",
    bid: Any = "1.00",
    sales_present: bool = True,
    meta: Optional[Dict[str, Any]] = None,
    ad_prefix: str = "AD",
    sku_prefix: str = "DEMO01",
    skus: Optional[Sequence[str]] = None,
    extra_rows: Optional[List[List[Any]]] = None,
) -> List[List[Any]]:
    """生成活动/组/2 个商品广告/关键词行，层层合计一致。"""
    imp, clk, spend, sales, orders = metrics
    meta_values = meta or {}
    rows: List[List[Any]] = []
    rows.append(
        ads_row(
            entity="广告活动",
            campaign_id=campaign_id,
            campaign_name=campaign_name,
            group_name=None,
            state=state,
            start_date="2026-12-01",
            impressions=imp,
            clicks=clk,
            spend=spend,
            orders=orders,
            **({"sales": sales} if sales_present else {}),
            **meta_values,
        )
    )
    rows.append(
        ads_row(
            entity="广告组",
            campaign_id=campaign_id,
            campaign_name=campaign_name,
            group_id=group_id,
            group_name=f"组{group_id}",
            state=state,
            start_date="2026-12-01",
            impressions=imp,
            clicks=clk,
            spend=spend,
            orders=orders,
            **({"sales": sales} if sales_present else {}),
            **meta_values,
        )
    )
    # 2 个商品广告行拆分（合计等于组总量；整数列按 ceil/floor 拆分避免小数）
    def _split_int(total: Any) -> tuple:
        if total is None:
            return None, None
        first = int(total // 2 + (total % 2)) if isinstance(total, int) else total / 2
        second = total - first
        return first, second

    imp_parts = _split_int(imp)
    clk_parts = _split_int(clk)
    order_parts = _split_int(orders)
    half_spend = spend / 2 if spend is not None else None
    half_sales = sales / 2 if sales is not None else None
    for i, suffix in enumerate(("L", "M")):
        sku_value = skus[i] if skus else f"{sku_prefix}_N_{suffix}"
        rows.append(
            ads_row(
                entity="商品广告",
                campaign_id=campaign_id,
                campaign_name=campaign_name,
                group_id=group_id,
                group_name=f"组{group_id}",
                state=state,
                start_date="2026-12-01",
                sku=sku_value,
                ad_id=f"{ad_prefix}{campaign_id}{i + 1}",
                asin=f"B0{campaign_id.upper():0<8}"[:10],
                impressions=imp_parts[i],
                clicks=clk_parts[i],
                spend=half_spend,
                orders=order_parts[i],
                **({"sales": half_sales} if (sales_present and half_sales is not None) else {}),
                **meta_values,
            )
        )
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id=campaign_id,
            campaign_name=campaign_name,
            group_id=group_id,
            group_name=f"组{group_id}",
            state=state,
            keyword_text=term,
            keyword_id=keyword_id,
            match_type=match_type,
            bid=bid,
            impressions=imp,
            clicks=clk,
            spend=spend,
            orders=orders,
            **({"sales": sales} if sales_present else {}),
            **meta_values,
        )
    )
    if extra_rows:
        rows.extend(extra_rows)
    return rows


# ---------------------------------------------------------------------------
# 广告夹具
# ---------------------------------------------------------------------------
def ads_s1_sheets(*, amend: bool = False) -> List[Dict[str, Any]]:
    """基准单日 2027-01-03（amend=True 时仅 A1 花费 10→12，同窗口修订用）。"""
    meta = _meta("2027-01-03", "2027-01-03")
    a1_spend = 12 if amend else 10
    rows: List[List[Any]] = [_ads_header_row()]
    # C1/G1：A1（关键词 00101，精准）总 1000/20/a1_spend/40/2
    c1_ads = [
        ads_row(
            entity="商品广告",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            start_date="2026-12-01",
            sku="DEMO01_N_L" if i == 0 else "DEMO01_N_M",
            ad_id="AD0001" if i == 0 else "AD0002",
            asin="B0DEMO0001" if i == 0 else "B0DEMO0002",
            impressions=600 if i == 0 else 400,
            clicks=12 if i == 0 else 8,
            spend=(7.2 if amend else 6) if i == 0 else (4.8 if amend else 4),
            sales=24 if i == 0 else 16,
            orders=1 if i == 0 else 1,
            **meta,
        )
        for i in (0, 1)
    ]
    rows.append(
        ads_row(
            entity="广告活动",
            campaign_id="C1",
            campaign_name=C1_NAME,
            state="已启用",
            start_date="2026-12-01",
            impressions=1000,
            clicks=20,
            spend=a1_spend,
            sales=40,
            orders=2,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="广告组",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            start_date="2026-12-01",
            impressions=1000,
            clicks=20,
            spend=a1_spend,
            sales=40,
            orders=2,
            **meta,
        )
    )
    rows.extend(c1_ads)
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            keyword_text="demo term",
            keyword_id="00101",
            match_type="精准",
            bid="1.00",
            impressions=1000,
            clicks=20,
            spend=a1_spend,
            sales=40,
            orders=2,
            ctr=0.02,
            cvr=0.1,
            acos=0.25,
            cpc=0.5,
            roas=4.0,
            **meta,
        )
    )
    # C2/G2：A2（关键词 00102，广泛）总 500/10/8/0/0
    rows.append(
        ads_row(
            entity="广告活动",
            campaign_id="C2",
            campaign_name=C2_NAME,
            state="已启用",
            start_date="2026-12-01",
            impressions=500,
            clicks=10,
            spend=8,
            sales=0,
            orders=0,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="广告组",
            campaign_id="C2",
            campaign_name=C2_NAME,
            group_id="G2",
            group_name="组G2",
            state="已启用",
            start_date="2026-12-01",
            impressions=500,
            clicks=10,
            spend=8,
            sales=0,
            orders=0,
            **meta,
        )
    )
    for i, (sku, ad_id, asin, imp, clk, spend) in enumerate(
        [
            ("DEMO01_N_L", "AD0003", "B0DEMO0003", 300, 6, 4.8),
            ("DEMO01_N_M", "AD0004", "B0DEMO0004", 200, 4, 3.2),
        ]
    ):
        rows.append(
            ads_row(
                entity="商品广告",
                campaign_id="C2",
                campaign_name=C2_NAME,
                group_id="G2",
                group_name="组G2",
                state="已启用",
                start_date="2026-12-01",
                sku=sku,
                ad_id=ad_id,
                asin=asin,
                impressions=imp,
                clicks=clk,
                spend=spend,
                sales=0,
                orders=0,
                **meta,
            )
        )
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id="C2",
            campaign_name=C2_NAME,
            group_id="G2",
            group_name="组G2",
            state="已启用",
            keyword_text="DEMO TERM",
            keyword_id="00102",
            match_type="广泛",
            bid="0.80",
            impressions=500,
            clicks=10,
            spend=8,
            sales=0,
            orders=0,
            **meta,
        )
    )
    return [{"title": "广告报表", "rows": rows}]


def ads_s1_xlsx(*, amend: bool = False) -> bytes:
    return xlsx_bytes(ads_s1_sheets(amend=amend))


def ads_missing_header_sheets() -> List[Dict[str, Any]]:
    """缺少必需表头「实体层级」的广告报表（中文错误定位）。"""
    sheets = ads_s1_sheets()
    rows = sheets[0]["rows"]
    rows[0][ADS_FIELD_INDEX["entity"]] = None
    return sheets


def ads_no_date_sheets() -> List[Dict[str, Any]]:
    """无表内日期元数据、文件名也无日期的广告报表（用于预览人工补日期）。"""
    sheets = ads_s1_sheets()
    for row in sheets[0]["rows"]:
        row[ADS_METADATA_START_INDEX] = None
        row[ADS_METADATA_END_INDEX] = None
    return sheets


def ads_window_7d_sheets(end: str = "2027-01-03") -> List[Dict[str, Any]]:
    """7 日窗口（无表内元数据，靠文件名 ``12.28~1.03`` 识别跨年候选）。"""
    if end == "2027-01-03":
        campaign_id, campaign_name, group_id = "C7", "D1-G07-S07-DEMO01-SP-BROAD-W7", "G7"
        keyword_id, term, match = "00701", "demo term", "广泛"
        metrics = (7000, 70, 70, 140, 7)
        ad_prefix = "AD7"
    else:
        campaign_id, campaign_name, group_id = "C8", "D1-G08-S08-DEMO01-SP-EXACT-W8", "G8"
        keyword_id, term, match = "00801", "demo term", "精准"
        metrics = (3000, 30, 30, 60, 3)
        ad_prefix = "AD8"
    meta: Dict[str, Any] = {}
    rows = [_ads_header_row(include_metadata=False)]
    rows.extend(
        _ads_row_set(
            campaign_id,
            campaign_name,
            group_id,
            keyword_id,
            term,
            match,
            metrics,
            meta=meta,
            ad_prefix=ad_prefix,
        )
    )
    return [{"title": "广告报表", "rows": rows}]


ADS_WINDOW_7D_NAME = "12.28~1.03广告报表.xlsx"
ADS_WINDOW_7D_0104_NAME = "12.29~1.04广告报表.xlsx"


def ads_side_sheets() -> List[Dict[str, Any]]:
    """单日 2027-01-02，仅广告词 ``only ads term``（独立日期，不污染基准）。"""
    meta = _meta("2027-01-02", "2027-01-02")
    rows = [_ads_header_row()]
    rows.extend(
        _ads_row_set(
            "C3",
            "D1-G03-S03-DEMO01-SP-EXACT-S1",
            "G3",
            "00301",
            "only ads term",
            "精准",
            (100, 2, 1, 0, 0),
            meta=meta,
            ad_prefix="AD3",
        )
    )
    return [{"title": "广告报表", "rows": rows}]


def ads_anomaly_sheets() -> List[Dict[str, Any]]:
    """异常/侧词夹具：自动定向、无销售额列、已暂停行、重复实体 ID、未知实体、空实体、缺失产品。"""
    meta = _meta("2027-01-03", "2027-01-03")
    rows: List[List[Any]] = [_ads_header_row(include_sales=False)]
    rows.extend(
        _ads_row_set(
            "C1",
            C1_NAME,
            "G1",
            "00101",
            "demo term",
            "精准",
            (1000, 20, 10, None, 2),
            sales_present=False,
            meta=meta,
            ad_prefix="AD0",
        )
    )
    # 已暂停关键词（同一活动/组）
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已暂停",
            keyword_text="paused term",
            keyword_id="00103",
            match_type="精准",
            bid="0.60",
            impressions=100,
            clicks=1,
            spend=1,
            orders=0,
            **meta,
        )
    )
    # 重复实体 ID（与 00101 重复）
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            keyword_text="demo term",
            keyword_id="00101",
            match_type="广泛",
            bid="0.50",
            impressions=0,
            clicks=0,
            spend=0,
            orders=0,
            **meta,
        )
    )
    # 自动定向 / ASIN 商品定向
    rows.append(
        ads_row(
            entity="商品定向",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            targeting_expression="close-match",
            targeting_id="T0001",
            targeting_name="自动定向",
            impressions=200,
            clicks=2,
            spend=1,
            orders=0,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="商品定向",
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            targeting_expression='asin="B0DEMO0099"',
            targeting_id="T0002",
            targeting_name="ASIN 定向",
            impressions=50,
            clicks=1,
            spend=0.5,
            orders=0,
            **meta,
        )
    )
    # 未知实体类型
    rows.append(
        ads_row(
            entity="未知层级X",
            campaign_id="C1",
            campaign_name=C1_NAME,
            state="已启用",
            impressions=10,
            clicks=0,
            spend=0,
            orders=0,
            **meta,
        )
    )
    # 空实体层级
    rows.append(
        ads_row(
            campaign_id="C1",
            campaign_name=C1_NAME,
            group_id="G1",
            group_name="组G1",
            state="已启用",
            keyword_text="no entity term",
            keyword_id="00999",
            match_type="精准",
            impressions=5,
            clicks=0,
            spend=0,
            orders=0,
            **meta,
        )
    )
    # 缺失产品：活动名第 4 段为空，SKU 无分隔符且无数字 → 无法兜底
    c9_name = "D1-G09-S09--SP-EXACT-P9"
    rows.append(
        ads_row(
            entity="广告活动",
            campaign_id="C9",
            campaign_name=c9_name,
            state="已启用",
            impressions=10,
            clicks=1,
            spend=1,
            orders=0,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="广告组",
            campaign_id="C9",
            campaign_name=c9_name,
            group_id="G9",
            group_name="组G9",
            state="已启用",
            impressions=10,
            clicks=1,
            spend=1,
            orders=0,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="商品广告",
            campaign_id="C9",
            campaign_name=c9_name,
            group_id="G9",
            group_name="组G9",
            state="已启用",
            sku="NOSEPARATOR",
            ad_id="AD0901",
            impressions=10,
            clicks=1,
            spend=1,
            orders=0,
            **meta,
        )
    )
    rows.append(
        ads_row(
            entity="关键词",
            campaign_id="C9",
            campaign_name=c9_name,
            group_id="G9",
            group_name="组G9",
            state="已启用",
            keyword_text="unknown product term",
            keyword_id="00901",
            match_type="精准",
            impressions=10,
            clicks=1,
            spend=1,
            orders=0,
            **meta,
        )
    )
    return [{"title": "广告报表", "rows": rows}]


def ads_scope_isolation_sheets() -> List[Dict[str, Any]]:
    """T05：两款产品 DEMO01/DEMO02、同名词 demo term、产品冲突（命名段 vs SKU 前缀）、未识别产品。"""
    meta = _meta("2027-01-03", "2027-01-03")
    rows: List[List[Any]] = [_ads_header_row()]
    # DEMO01 正常活动
    rows.extend(
        _ads_row_set(
            "C1", C1_NAME, "G1", "00101", "demo term", "精准", (1000, 20, 10, 40, 2),
            meta=meta, ad_prefix="AD1", sku_prefix="DEMO01",
        )
    )
    # DEMO02 正常活动
    rows.extend(
        _ads_row_set(
            "C2", "D1-G02-S02-DEMO02-SP-EXACT-B2", "G2", "00201", "demo term", "精准", (500, 10, 5, 20, 1),
            meta=meta, ad_prefix="AD2", sku_prefix="DEMO02",
        )
    )
    # 产品冲突：新命名第 4 段 DEMO01，但 SKU 前缀多数为 DEMO02
    c9_name = "D1-G09-S09-DEMO01-SP-EXACT-C9"
    rows.extend(
        _ads_row_set(
            "C9", c9_name, "G9", "00901", "demo term", "广泛", (300, 6, 3, 6, 1),
            meta=meta, ad_prefix="AD9", sku_prefix="DEMO02",
        )
    )
    # SKU 兜底：第 4 段为空，组 SKU 前缀多数 DEMO02
    c10_name = "D1-G10-S10--SP-EXACT-F10"
    rows.extend(
        _ads_row_set(
            "C10", c10_name, "G10", "01001", "demo term", "广泛", (200, 4, 2, 4, 1),
            meta=meta, ad_prefix="ADF", sku_prefix="DEMO02",
        )
    )
    # 未识别产品：第 4 段为空，SKU 无前缀
    c11_name = "D1-G11-S11--SP-EXACT-U11"
    rows.extend(
        _ads_row_set(
            "C11", c11_name, "G11", "01101", "unknown term", "精准", (50, 1, 1, 0, 0),
            meta=meta, ad_prefix="ADU", skus=("NOSEPARATOR", "NOSEPARATORB"),
        )
    )
    return [{"title": "广告报表", "rows": rows}]


def ads_standard_upload_sheets() -> List[Dict[str, Any]]:
    """合成标准 SP 上传表结构（用于防误导入识别，不是真实模板）。"""
    headers = [f"列{i + 1}" for i in range(59)]
    headers[0] = "广告活动编号"
    headers[1] = "广告组编号"
    headers[2] = "操作"
    headers[17] = "状态"
    headers[27] = "竞价"
    row = ["C1", "G1", "更新", None, None, None, None, None, None, None, None, None, None, None, None, None, None, "已启用"]
    row.extend([None] * (59 - len(row)))
    row[27] = 0.9
    return [
        {"title": "商品推广活动", "rows": [headers, row]},
        {"title": "SP_COLUMN_IDS", "rows": [["id", "value"], ["A", "campaign_id"]], "hidden": True},
        {"title": "Config", "rows": [["key", "value"]], "hidden": True},
        {"title": "Sheet5", "rows": [["x"]], "hidden": True},
    ]


# ---------------------------------------------------------------------------
# SIF 自然位夹具
# ---------------------------------------------------------------------------
SIF_HEADERS = [
    "日期",
    "关键词",
    "产品",
    "子体/ASIN",
    "自然排名",
    "排名详情",
    "翻译",
    "自然流量占比",
    "总流量占比",
    "周搜索量",
    "周ABA排名",
    "SP排名",
    "SP活动",
    "建议竞价",
    "点击转化率",
    "竞争集中度",
    "额外备注列",
]
SIF_PRODUCT_INDEX = 2
SIF_DEMO_VARIANT = "B0DEMO001"
D = "2027-01-03"


def sif_row(
    day: Optional[str],
    term: Optional[str],
    rank: Any,
    *,
    product: str = "DEMO01",
    variant: str = "",
    detail: Optional[str] = None,
    translation: Optional[str] = "演示翻译",
    organic: Any = 0.12,
    total: Any = 0.2,
    volume: Any = 1200,
    aba: Any = 43000,
    sp_rank: Any = 12,
    sp_campaign: Any = "SP-DEMO",
    bid: Any = 1.1,
    cvr: Any = 0.08,
    competition: Any = "低",
    extra: Any = "补充备注A",
) -> List[Any]:
    if detail is None:
        detail = f"第{rank}名-商品页" if isinstance(rank, int) and rank > 0 else (str(rank) if rank is not None else "")
    return [
        day,
        term,
        product,
        variant,
        rank,
        detail,
        translation,
        organic,
        total,
        volume,
        aba,
        sp_rank,
        sp_campaign,
        bid,
        cvr,
        competition,
        extra,
    ]


SIF_HISTORY_DAYS = ["2026-12-28", "2026-12-29", "2026-12-30", "2027-01-01", "2027-01-02", "2027-01-03"]
SIF_HISTORY_CALENDAR_DAYS = SIF_HISTORY_DAYS
DEMO_POSITIONS = {"2026-12-28": 43, "2026-12-29": 37, "2026-12-30": 32, "2027-01-01": "未收录", "2027-01-02": 24, "2027-01-03": 18}
VAR_A_POSITIONS = {"2026-12-28": 8, "2026-12-29": 7, "2026-12-30": 6, "2027-01-01": "未收录", "2027-01-02": 5, "2027-01-03": 4}
VAR_B_POSITIONS = {"2026-12-28": 15, "2026-12-29": 14, "2026-12-30": 13, "2027-01-01": 13, "2027-01-02": 12, "2027-01-03": 11}
ONLY_POSITIONS = {"2026-12-28": 50, "2026-12-29": 49, "2026-12-30": 48, "2027-01-01": "未收录", "2027-01-02": 47, "2027-01-03": 46}


def sif_history_sheets() -> List[Dict[str, Any]]:
    rows: List[List[Any]] = [list(SIF_HEADERS)]
    for day in SIF_HISTORY_CALENDAR_DAYS:
        demo_rank = DEMO_POSITIONS[day]
        rows.append(
            sif_row(
                day,
                "demo term",
                demo_rank,
                variant=SIF_DEMO_VARIANT,
                detail=(f"第{demo_rank}名" if isinstance(demo_rank, int) else f"来源明示：{demo_rank}"),
            )
        )
        rows.append(sif_row(day, "Variant Term", VAR_A_POSITIONS[day], variant="B0VAR00001", detail=f"子体A-{VAR_A_POSITIONS[day]}"))
        rows.append(sif_row(day, "Variant Term", VAR_B_POSITIONS[day], variant="B0VAR00002", detail=f"子体B-{VAR_B_POSITIONS[day]}"))
        rows.append(sif_row(day, "sif only term", ONLY_POSITIONS[day], variant="B0ONLY0001", detail=f"仅SIF-{ONLY_POSITIONS[day]}"))
    return [
        {"title": "说明", "rows": [["本工作簿为合成测试夹具"], ["工作表 历史数据源 为数据"] ]},
        {"title": "历史数据源", "rows": rows},
    ]


def sif_day_0104_sheets() -> List[Dict[str, Any]]:
    rows = [
        list(SIF_HEADERS),
        sif_row("2027-01-04", "demo term", 17, variant=SIF_DEMO_VARIANT, detail="第17名"),
        sif_row("2027-01-04", "Variant Term", 3, variant="B0VAR00001"),
        sif_row("2027-01-04", "Variant Term", 10, variant="B0VAR00002"),
        sif_row("2027-01-04", "sif only term", 45, variant="B0ONLY0001"),
    ]
    return [{"title": "历史数据源", "rows": rows}]


def sif_fix_0103_sheets() -> List[Dict[str, Any]]:
    """同日修正一词：demo term 18→16，并新增 new sif term；其他词未覆盖应保留。"""
    rows = [
        list(SIF_HEADERS),
        sif_row(D, "demo term", 16, variant=SIF_DEMO_VARIANT, detail="第16名-修正"),
        sif_row(D, "new sif term", 9, variant="B0NEW00001", detail="第9名"),
    ]
    return [{"title": "历史数据源", "rows": rows}]


def sif_partial_0103_sheets() -> List[Dict[str, Any]]:
    rows = [
        list(SIF_HEADERS),
        sif_row(D, "demo term", 19, variant=SIF_DEMO_VARIANT, detail="部分采集第19名"),
        sif_row(D, "partial term", 30, variant="B0PART0001"),
    ]
    return [{"title": "历史数据源", "rows": rows}]


def sif_conflict_empty_sheets() -> List[Dict[str, Any]]:
    """空关键词、同日同键冲突、同键同内容重复、各种排名状态。"""
    rows: List[List[Any]] = [list(SIF_HEADERS)]
    rows.append(sif_row(D, "conflict term", 10, variant="B0C1", detail="第10名"))  # 行2
    rows.append(sif_row(D, None, 5, variant="B0X", detail="空关键词行"))  # 行3 空关键词
    rows.append(sif_row(D, "conflict term", 12, variant="B0C1", detail="第12名"))  # 行4 冲突
    rows.append(sif_row(D, "conflict term", 10, variant="B0C1", detail="第10名"))  # 行5 与行2同内容重复
    rows.append(sif_row(D, "dup term", 7, variant="B0D1", detail="第7名"))  # 行6
    rows.append(sif_row(D, "dup term", 7, variant="B0D1", detail="第7名"))  # 行7 同键同内容
    rows.append(sif_row(D, "blank term", None, variant="", detail=""))  # 行8 blank
    rows.append(sif_row(D, "dash term", "-", variant="", detail=""))  # 行9 dash
    rows.append(sif_row(D, "zero term", 0, variant="", detail=""))  # 行10 zero
    rows.append(sif_row(D, "invalid term", "abc", variant="", detail=""))  # 行11 invalid
    rows.append(sif_row(D, "notindexed term", "未收录", variant="", detail="来源明示未收录"))  # 行12 not_indexed
    return [{"title": "历史数据源", "rows": rows}]


def sif_multi_missing_date_sheets() -> List[Dict[str, Any]]:
    rows = [
        list(SIF_HEADERS),
        sif_row("2026-12-29", "demo term", 5, variant=SIF_DEMO_VARIANT),
        sif_row("2026-12-30", "demo term", 4, variant=SIF_DEMO_VARIANT),
        sif_row(None, "missing date term", 3, variant="B0MISS0001"),  # 行4 缺日期（多日文件）
    ]
    return [{"title": "历史数据源", "rows": rows}]


def sif_nodate_sheets() -> List[Dict[str, Any]]:
    rows = [
        list(SIF_HEADERS),
        sif_row(None, "nodate term", 5, variant="B0NODATE1"),
        sif_row(None, "nodate term", 7, variant="B0NODATE2"),
    ]
    return [{"title": "历史数据源", "rows": rows}]


def sif_raw_custom_sheets() -> List[Dict[str, Any]]:
    """SIF 原始导出风格（非 历史数据源）：表头需人工映射 term/rank 字段。"""
    headers = ["日期", "单词", "产品", "子体/ASIN", "排名x", "排名详情", "翻译"]
    rows = [
        headers,
        ["2027-01-03", "Mapped Term", "DEMO01", "B0MAP00001", 22, "第22名", "映射翻译"],
    ]
    return [{"title": "导出", "rows": rows}]


def sif_history_with_name_change(day: str = "2027-01-03") -> List[Dict[str, Any]]:
    """历史数据源自定义表头（与基准表头指纹不同，用于模板变化提示）。"""
    headers = ["日期", "关键词", "产品", "子体/ASIN", "自然排名", "排名详情"]
    rows = [headers, [day, "demo term", "DEMO01", SIF_DEMO_VARIANT, 30, "第30名"]]
    return [{"title": "历史数据源", "rows": rows}]


SIF_3D_DAYS = ["2027-01-01", "2027-01-02", "2027-01-03"]
SIF_3D_POSITIONS = {
    "demo term": {"2027-01-01": 22, "2027-01-02": 20, "2027-01-03": 18},
    "variant_a": {"2027-01-01": 9, "2027-01-02": 8, "2027-01-03": 7},
    "variant_b": {"2027-01-01": 16, "2027-01-02": 15, "2027-01-03": 14},
    "only": {"2027-01-01": 51, "2027-01-02": 50, "2027-01-03": 49},
}
SIF_4D_DAY = "2027-01-04"
SIF_4D_POSITIONS = {"demo term": 17, "variant_a": 4, "variant_b": 11, "only": 46}


def _sif_3d_day_rows(day: str) -> List[List[Any]]:
    pos = SIF_3D_POSITIONS
    return [
        sif_row(day, "demo term", pos["demo term"][day], variant=SIF_DEMO_VARIANT, detail=f"第{pos['demo term'][day]}名"),
        sif_row(day, "Variant Term", pos["variant_a"][day], variant="B0VAR00001", detail=f"子体A-{pos['variant_a'][day]}"),
        sif_row(day, "Variant Term", pos["variant_b"][day], variant="B0VAR00002", detail=f"子体B-{pos['variant_b'][day]}"),
        sif_row(day, "sif only term", pos["only"][day], variant="B0ONLY0001", detail=f"仅SIF-{pos['only'][day]}"),
    ]


def sif_history_3d_sheets() -> List[Dict[str, Any]]:
    """3 天历史文件（2027-01-01 ~ 01-03），每天含 4 个词/子体。"""
    rows: List[List[Any]] = [list(SIF_HEADERS)]
    for day in SIF_3D_DAYS:
        rows.extend(_sif_3d_day_rows(day))
    return [{"title": "历史数据源", "rows": rows}]


def sif_history_4d_sheets() -> List[Dict[str, Any]]:
    """“同一历史文件追加第 4 天”（文件哈希变化）：
    - 01-01、01-02 与 3 天文件完全一致；
    - 01-03 仅含 demo term 且名次修正 18→16（子体 A/B 与 only 词未覆盖，合并时应保留）；
    - 新增 01-04 全天 4 行（新日期，新增行）。
    """
    rows: List[List[Any]] = [list(SIF_HEADERS)]
    for day in ("2027-01-01", "2027-01-02"):
        rows.extend(_sif_3d_day_rows(day))
    rows.append(sif_row("2027-01-03", "demo term", 16, variant=SIF_DEMO_VARIANT, detail="第16名"))
    rows.append(sif_row(SIF_4D_DAY, "demo term", SIF_4D_POSITIONS["demo term"], variant=SIF_DEMO_VARIANT, detail="第17名"))
    rows.append(sif_row(SIF_4D_DAY, "Variant Term", SIF_4D_POSITIONS["variant_a"], variant="B0VAR00001", detail="子体A-4"))
    rows.append(sif_row(SIF_4D_DAY, "Variant Term", SIF_4D_POSITIONS["variant_b"], variant="B0VAR00002", detail="子体B-11"))
    rows.append(sif_row(SIF_4D_DAY, "sif only term", SIF_4D_POSITIONS["only"], variant="B0ONLY0001", detail="仅SIF-46"))
    return [{"title": "历史数据源", "rows": rows}]


def sif_multi_product_sheets() -> List[Dict[str, Any]]:
    rows = [
        list(SIF_HEADERS),
        sif_row(D, "demo term", 18, product="DEMO01", variant=SIF_DEMO_VARIANT),
        sif_row(D, "demo term", 40, product="DEMO02", variant="B0DEMO02A"),
        sif_row(D, "other term", 20, product="DEMO02", variant="B0DEMO02A"),
    ]
    return [{"title": "历史数据源", "rows": rows}]


__all__ = [
    "ADS_FIELD_INDEX",
    "ADS_HEADERS",
    "C1_NAME",
    "C2_NAME",
    "ADS_WINDOW_7D_NAME",
    "ADS_WINDOW_7D_0104_NAME",
    "ads_row",
    "ads_s1_sheets",
    "ads_s1_xlsx",
    "ads_missing_header_sheets",
    "ads_window_7d_sheets",
    "ads_side_sheets",
    "ads_anomaly_sheets",
    "ads_scope_isolation_sheets",
    "ads_standard_upload_sheets",
    "SIF_HEADERS",
    "SIF_DEMO_VARIANT",
    "sif_row",
    "sif_history_sheets",
    "sif_history_3d_sheets",
    "sif_history_4d_sheets",
    "SIF_3D_DAYS",
    "SIF_4D_DAY",
    "sif_day_0104_sheets",
    "sif_fix_0103_sheets",
    "sif_partial_0103_sheets",
    "sif_conflict_empty_sheets",
    "sif_multi_missing_date_sheets",
    "sif_nodate_sheets",
    "sif_multi_product_sheets",
]
