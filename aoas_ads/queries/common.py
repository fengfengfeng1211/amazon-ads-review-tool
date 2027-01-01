# -*- coding: utf-8 -*-
"""查询服务公共工具：参数解析、范围/快照选择、分页排序、重点词查找。

只依赖数据层 ``conn`` 与统一错误对象 ``ApiError``，不依赖 HTTP 服务实现。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..api.errors import ApiError

# ---------------------------------------------------------------------------
# 日期
# ---------------------------------------------------------------------------


def validate_day(value: Any, *, name: str = "day", required: bool = False) -> Optional[str]:
    """校验业务日 YYYY-MM-DD；空值返回 None（required 时报 400）。"""
    if value is None or str(value).strip() == "":
        if required:
            raise ApiError(400, "INVALID_DAY", f"缺少 {name} 参数。", f"请提供 {name}=YYYY-MM-DD。", field=name)
        return None
    text = str(value).strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ApiError(
            400,
            "INVALID_DAY",
            f"{name} 不是有效的业务日期（应为 YYYY-MM-DD）。",
            f"请检查 {name} 参数，例如 2027-01-03。",
            field=name,
            value=text,
        )
    if parsed.isoformat() != text:
        raise ApiError(
            400,
            "INVALID_DAY",
            f"{name} 日期格式应为 YYYY-MM-DD。",
            f"请检查 {name} 参数，例如 2027-01-03。",
            field=name,
            value=text,
        )
    return text


def add_days(day: str, delta: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()


def calendar_window(end_day: str, days: int) -> List[str]:
    """返回含首尾的连续自然日列表（升序），长度 days。"""
    return [add_days(end_day, -(days - 1) + i) for i in range(days)]


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def parse_int(
    value: Any,
    *,
    name: str,
    default: Optional[int] = None,
    min_value: Optional[int] = None,
    max_value: Optional[int] = None,
) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip()
    try:
        number = int(text)
    except ValueError:
        raise ApiError(
            400,
            "BAD_REQUEST",
            f"参数 {name} 必须是整数。",
            f"请检查 {name} 的取值。",
            field=name,
            value=text,
        )
    if min_value is not None and number < min_value:
        raise ApiError(
            400,
            "BAD_REQUEST",
            f"参数 {name} 不能小于 {min_value}。",
            f"请检查 {name} 的取值。",
            field=name,
            value=text,
        )
    if max_value is not None and number > max_value:
        raise ApiError(
            400,
            "BAD_REQUEST",
            f"参数 {name} 不能大于 {max_value}。",
            f"请检查 {name} 的取值。",
            field=name,
            value=text,
        )
    return number


def parse_bool(value: Any, *, name: str) -> Optional[bool]:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "是"):
        return True
    if text in ("false", "0", "no", "否"):
        return False
    raise ApiError(
        400,
        "BAD_REQUEST",
        f"参数 {name} 只能是 true 或 false。",
        f"请检查 {name} 的取值。",
        field=name,
        value=str(value),
    )


def parse_enum(value: Any, *, name: str, allowed: Sequence[str], default: Optional[str] = None) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip()
    if text not in allowed:
        raise ApiError(
            400,
            "BAD_REQUEST",
            f"参数 {name} 的取值不在允许范围内。",
            f"允许值：{'、'.join(allowed)}。",
            field=name,
            value=text,
        )
    return text


def parse_pagination(page: Any, page_size: Any, *, default_page_size: int = 100, max_page_size: int = 500) -> Tuple[int, int]:
    page_no = parse_int(page, name="page", default=1, min_value=1) or 1
    size = parse_int(page_size, name="page_size", default=default_page_size, min_value=1, max_value=max_page_size)
    return page_no, int(size or default_page_size)


def sort_rows(
    rows: List[Any],
    *,
    sort: Optional[str],
    order: Optional[str],
    sorters: Mapping[str, Callable[[Any], Any]],
    default_sort: str,
    default_order: str = "asc",
    tiebreak: Callable[[Any], Any],
) -> Tuple[List[Any], str, str]:
    """按指定字段排序；空值始终排最后；追加稳定第二排序键（tiebreak）。"""
    key = (sort or "").strip() or default_sort
    if key not in sorters:
        raise ApiError(
            400,
            "INVALID_SORT",
            "不支持的排序字段。",
            f"允许值：{'、'.join(sorted(sorters))}。",
            field="sort",
            value=str(key),
        )
    direction = (order or "").strip().lower() or default_order
    if direction not in ("asc", "desc"):
        raise ApiError(400, "INVALID_ORDER", "order 只能是 asc 或 desc。", "请检查 order 参数。", field="order", value=direction)
    value_of = sorters[key]
    # 先按稳定第二排序键升序，再按目标字段稳定排序；空值置后。
    ordered = sorted(rows, key=tiebreak)
    non_null = [row for row in ordered if value_of(row) is not None]
    nulls = [row for row in ordered if value_of(row) is None]
    non_null.sort(key=value_of, reverse=(direction == "desc"))
    return non_null + nulls, key, direction


def paginate(rows: List[Any], page: int, page_size: int) -> List[Any]:
    start = (page - 1) * page_size
    return rows[start : start + page_size]


# ---------------------------------------------------------------------------
# 范围与快照
# ---------------------------------------------------------------------------


def require_scope(conn: sqlite3.Connection, scope_id: Any) -> Dict[str, Any]:
    if scope_id is None or str(scope_id).strip() == "":
        raise ApiError(400, "SCOPE_REQUIRED", "缺少 scope_id 参数。", "请先选择产品范围。", field="scope_id")
    sid = str(scope_id).strip()
    row = conn.execute("SELECT * FROM scope WHERE id = ?", (sid,)).fetchone()
    if row is None:
        raise ApiError(
            404,
            "SCOPE_NOT_FOUND",
            "未找到指定的产品范围。",
            "请刷新范围列表后重新选择产品。",
            field="scope_id",
            value=sid,
        )
    return dict(row)


def to_dict_rows(rows: Iterable[Any]) -> List[Dict[str, Any]]:
    return [dict(row) for row in rows]


def _pick_preferred(rows: List[Dict[str, Any]], *, prefer_non_unknown_attribution: bool = False) -> Optional[Dict[str, Any]]:
    if not rows:
        return None
    def key(row: Dict[str, Any]):
        coverage_rank = 0 if (row.get("coverage") or "full") == "full" else 1
        attribution_rank = 0
        if prefer_non_unknown_attribution:
            attribution_rank = 1 if (row.get("attribution") or "unknown") == "unknown" else 0
        return (attribution_rank, coverage_rank, row.get("coverage") or "", -(int(row.get("revision") or 0)), row.get("id") or "")

    return sorted(rows, key=key)[0]


def pick_ads_window_snapshot(conn: sqlite3.Connection, scope_id: str, end_day: str, days: int) -> Optional[Dict[str, Any]]:
    """取生效广告快照：同 end_day、days、start_day（由 days 推导）。优先 full covered / 非 unknown attribution。"""
    start_day = add_days(end_day, -(int(days) - 1))
    rows = to_dict_rows(
        conn.execute(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1 AND start_day = ? AND end_day = ? AND days = ?",
            (scope_id, start_day, end_day, int(days)),
        ).fetchall()
    )
    return _pick_preferred(rows, prefer_non_unknown_attribution=True)


def pick_sif_snapshot(conn: sqlite3.Connection, scope_id: str, day: str) -> Optional[Dict[str, Any]]:
    rows = to_dict_rows(
        conn.execute(
            "SELECT * FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 AND start_day = ? AND end_day = ? AND days = 1",
            (scope_id, day, day),
        ).fetchall()
    )
    return _pick_preferred(rows)


def sif_snapshots_by_day(conn: sqlite3.Connection, scope_id: str, days: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if not days:
        return {}
    unique_days = list(dict.fromkeys(days))
    placeholders = ",".join("?" for _ in unique_days)
    rows = to_dict_rows(
        conn.execute(
            f"SELECT * FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 AND start_day IN ({placeholders}) AND days = 1",
            [scope_id, *unique_days],
        ).fetchall()
    )
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["start_day"], []).append(row)
    result: Dict[str, Dict[str, Any]] = {}
    for day, items in grouped.items():
        picked = _pick_preferred(items)
        if picked is not None:
            result[day] = picked
    return result


def ads_single_snapshots_by_day(conn: sqlite3.Connection, scope_id: str, days: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if not days:
        return {}
    unique_days = list(dict.fromkeys(days))
    placeholders = ",".join("?" for _ in unique_days)
    rows = to_dict_rows(
        conn.execute(
            f"SELECT * FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1 AND days = 1 AND start_day IN ({placeholders}) AND start_day = end_day",
            [scope_id, *unique_days],
        ).fetchall()
    )
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["start_day"], []).append(row)
    return {day: picked for day, items in grouped.items() if (picked := _pick_preferred(items, prefer_non_unknown_attribution=True)) is not None}


def latest_ads_day(conn: sqlite3.Connection, scope_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT MAX(end_day) AS d FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1",
        (scope_id,),
    ).fetchone()
    return row["d"] if row is not None and row["d"] else None


def latest_sif_day(conn: sqlite3.Connection, scope_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT MAX(start_day) AS d FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1",
        (scope_id,),
    ).fetchone()
    return row["d"] if row is not None and row["d"] else None


def previous_sif_day(conn: sqlite3.Connection, scope_id: str, day: str) -> Optional[str]:
    row = conn.execute(
        "SELECT MAX(start_day) AS d FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1 AND start_day < ?",
        (scope_id, day),
    ).fetchone()
    return row["d"] if row is not None and row["d"] else None


def latest_data_day(conn: sqlite3.Connection, scope_id: str) -> Optional[str]:
    ads = latest_ads_day(conn, scope_id)
    sif = latest_sif_day(conn, scope_id)
    candidates = [d for d in (ads, sif) if d]
    return max(candidates) if candidates else None


def list_active_ads_windows(conn: sqlite3.Connection, scope_id: str) -> List[Dict[str, Any]]:
    rows = to_dict_rows(
        conn.execute(
            "SELECT DISTINCT start_day, end_day, days FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1 ORDER BY end_day, start_day, days",
            (scope_id,),
        ).fetchall()
    )
    return [{"start_day": r["start_day"], "end_day": r["end_day"], "days": int(r["days"])} for r in rows]


def list_active_days(conn: sqlite3.Connection, scope_id: str) -> List[str]:
    days = set()
    for row in conn.execute(
        "SELECT DISTINCT end_day AS d FROM snapshot WHERE scope_id = ? AND series = 'ads' AND active = 1",
        (scope_id,),
    ).fetchall():
        if row["d"]:
            days.add(row["d"])
    for row in conn.execute(
        "SELECT DISTINCT start_day AS d FROM snapshot WHERE scope_id = ? AND series = 'sif' AND active = 1",
        (scope_id,),
    ).fetchall():
        if row["d"]:
            days.add(row["d"])
    return sorted(days)


def snapshot_batch_imported_at(conn: sqlite3.Connection, snapshot: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not snapshot:
        return None
    row = conn.execute("SELECT imported_at FROM batch WHERE id = ?", (snapshot.get("batch_id"),)).fetchone()
    return row["imported_at"] if row is not None else None


__all__ = [
    "validate_day",
    "add_days",
    "calendar_window",
    "parse_int",
    "parse_bool",
    "parse_enum",
    "parse_pagination",
    "sort_rows",
    "paginate",
    "require_scope",
    "to_dict_rows",
    "pick_ads_window_snapshot",
    "pick_sif_snapshot",
    "sif_snapshots_by_day",
    "ads_single_snapshots_by_day",
    "latest_ads_day",
    "latest_sif_day",
    "previous_sif_day",
    "latest_data_day",
    "list_active_ads_windows",
    "list_active_days",
    "snapshot_batch_imported_at",
]
