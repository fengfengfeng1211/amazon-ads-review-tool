# -*- coding: utf-8 -*-
"""重点词与人工标签（契约 01 §2.5、契约 03 §7）。

- 人工标签独立保存，不覆盖自动在投状态。
- 按 ``(scope_id, term, tag)`` upsert；停用 = ``enabled=0`` 保留历史。
- 支持界面维护、Excel/CSV 名单导入与当前清单导出。
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import uuid
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..api.errors import ApiError
from ..db.connection import transaction
from ..imports.common import normalize_term
from . import common

DEFAULT_TAG = "重点"
TAGS = ("重点",)

# 导入 Excel/CSV 表头别名（大小写不敏感）
_KEYWORD_HEADERS = {"关键词", "keyword", "term", "关键词文本", "投放词", "词"}
_NOTE_HEADERS = {"备注", "note", "说明"}
_ENABLED_HEADERS = {"启停", "enabled", "启用", "状态", "是否启用"}
_SINCE_HEADERS = {"生效开始", "since_day", "开始日期", "生效起", "生效日期"}
_UNTIL_HEADERS = {"生效结束", "until_day", "结束日期", "生效止", "截止日期"}

_TRUE_VALUES = {"true", "1", "yes", "y", "是", "启用", "已启用", "enabled", "开"}
_FALSE_VALUES = {"false", "0", "no", "n", "否", "停用", "已暂停", "暂停", "disabled", "关"}


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def _entry(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "scope_id": row["scope_id"],
        "term": row["term"],
        "label": row.get("label") or row["term"],
        "tag": row["tag"],
        "enabled": bool(row.get("enabled")),
        "note": row.get("note") or "",
        "since_day": row.get("since_day"),
        "until_day": row.get("until_day"),
    }


def list_tracked(conn: sqlite3.Connection, scope_id: str, include_disabled: bool = True) -> Dict[str, Any]:
    common.require_scope(conn, scope_id)
    sql = "SELECT * FROM tracked WHERE scope_id = ?"
    if not include_disabled:
        sql += " AND enabled = 1"
    sql += " ORDER BY term COLLATE NOCASE, tag"
    rows = common.to_dict_rows(conn.execute(sql, (scope_id,)).fetchall())
    items = [_entry(r) for r in rows]
    return {"items": items, "total": len(items)}


def tracked_object_for_term(conn: sqlite3.Connection, scope_id: str, term: str) -> Dict[str, Any]:
    """单个关键词的重点词状态对象（多个标签合并展示，优先「重点」标签）。"""
    rows = common.to_dict_rows(
        conn.execute(
            "SELECT * FROM tracked WHERE scope_id = ? AND term = ? "
            "ORDER BY CASE WHEN tag = ? THEN 0 ELSE 1 END, tag",
            (scope_id, term, DEFAULT_TAG),
        ).fetchall()
    )
    if not rows:
        return {
            "is_tracked": False,
            "tags": [],
            "enabled": False,
            "note": "",
            "since_day": None,
            "until_day": None,
        }
    primary = rows[0]
    return {
        "is_tracked": True,
        "tags": [r["tag"] for r in rows],
        "enabled": any(bool(r.get("enabled")) for r in rows),
        "note": primary.get("note") or "",
        "since_day": primary.get("since_day"),
        "until_day": primary.get("until_day"),
    }


def tracked_terms(conn: sqlite3.Connection, scope_id: str, *, enabled_only: bool = True) -> List[str]:
    sql = "SELECT DISTINCT term FROM tracked WHERE scope_id = ?"
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY term COLLATE NOCASE"
    return [r["term"] for r in conn.execute(sql, (scope_id,)).fetchall()]


def _events(conn: sqlite3.Connection, *, scope_id: str, at: str, kind: str, term: str, detail: Dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO event (id, scope_id, at, kind, term, evidence_snap, detail_json) VALUES (?, ?, ?, ?, ?, NULL, ?)",
        ("E" + uuid.uuid4().hex[:20], scope_id, at, kind, term, json.dumps(detail, ensure_ascii=False)),
    )


# ---------------------------------------------------------------------------
# 写入（PUT）
# ---------------------------------------------------------------------------


def _coerce_enabled(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text == "":
        return default
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ApiError(
        422,
        "INVALID_ENABLED",
        "启用状态无法识别。",
        "请使用 true/false（或 是/否、启用/停用）。",
        field="enabled",
        value=str(value),
    )


def _optional_day(value: Any, *, field: str) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    return common.validate_day(str(value).strip(), name=field)


def upsert_tracked(ctx, body: Dict[str, Any]) -> Dict[str, Any]:
    """PUT /api/v1/tracked：按 (scope_id, term, tag) upsert，返回更新后的条目。"""
    if not isinstance(body, dict):
        raise ApiError(400, "BAD_REQUEST", "请求体必须是 JSON 对象。", "请提交 {...} 形式的 JSON。")
    scope_id = body.get("scope_id")
    raw_term = body.get("term")
    if raw_term is None or str(raw_term).strip() == "":
        raise ApiError(400, "TERM_REQUIRED", "缺少关键词 term。", "请提供要维护的关键词。", field="term")
    raw_text = str(raw_term).strip()
    term = normalize_term(raw_text)
    if not term:
        raise ApiError(422, "INVALID_TERM", "关键词归一化后为空。", "请填写有效的关键词文本。", field="term", value=raw_text)
    tag = str(body.get("tag") or DEFAULT_TAG).strip() or DEFAULT_TAG
    if len(tag) > 40:
        raise ApiError(400, "BAD_REQUEST", "标签过长。", "请使用不超过 40 字符的标签。", field="tag")
    enabled = _coerce_enabled(body.get("enabled"), default=True)
    since_day = _optional_day(body.get("since_day"), field="since_day")
    until_day = _optional_day(body.get("until_day"), field="until_day")
    if since_day and until_day and since_day > until_day:
        raise ApiError(422, "INVALID_DATE_RANGE", "生效开始日期不能晚于结束日期。", "请检查 since_day 与 until_day。")
    note = body.get("note")
    note_text = "" if note is None else str(note)
    if len(note_text) > 500:
        raise ApiError(400, "BAD_REQUEST", "备注过长。", "请使用不超过 500 字符的备注。", field="note")
    now = ctx.clock()

    conn = ctx.open_db()
    try:
        common.require_scope(conn, scope_id)
        scope_id_s = str(scope_id)
        with transaction(conn):
            existing = conn.execute(
                "SELECT * FROM tracked WHERE scope_id = ? AND term = ? AND tag = ?",
                (scope_id_s, term, tag),
            ).fetchone()
            label_value = body.get("label")
            if label_value is None or str(label_value).strip() == "":
                label = (existing["label"] if existing is not None and existing["label"] else raw_text)
            else:
                label = str(label_value).strip()
            conn.execute(
                "INSERT INTO tracked (scope_id, term, tag, label, enabled, note, since_day, until_day, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scope_id, term, tag) DO UPDATE SET label = excluded.label, enabled = excluded.enabled, "
                "note = excluded.note, since_day = excluded.since_day, until_day = excluded.until_day, updated_at = excluded.updated_at",
                (scope_id_s, term, tag, label, 1 if enabled else 0, note_text, since_day, until_day, now),
            )
            _events(
                conn,
                scope_id=scope_id_s,
                at=now,
                kind="tracked_upsert",
                term=term,
                detail={"tag": tag, "enabled": enabled, "note": note_text, "since_day": since_day, "until_day": until_day},
            )
            row = conn.execute(
                "SELECT * FROM tracked WHERE scope_id = ? AND term = ? AND tag = ?",
                (scope_id_s, term, tag),
            ).fetchone()
        return _entry(dict(row))
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 名单导入
# ---------------------------------------------------------------------------


def _norm_header(cell: Any) -> str:
    return str(cell or "").strip().lower()


def _read_rows(filename: str, data: bytes) -> List[List[Any]]:
    name = (filename or "").strip()
    lower = name.lower()
    if not data:
        raise ApiError(400, "EMPTY_FILE", "上传的文件内容为空。", "请选择有效的名单文件后重试。")
    if lower.endswith(".xlsx") or lower.endswith(".xlsm"):
        try:
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            ws = wb.active
            rows = [list(row) for row in ws.iter_rows(values_only=True)]
            wb.close()
            return rows
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ApiError(400, "BAD_FILE", "名单工作簿无法读取。", "请确认文件为有效的 .xlsx 名单。") from exc
    if lower.endswith(".csv") or lower.endswith(".txt"):
        text = None
        for encoding in ("utf-8-sig", "utf-8", "gbk"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ApiError(400, "BAD_FILE", "名单文件无法按文本解码。", "请保存为 UTF-8 或 GBK 编码的 CSV。")
        reader = csv.reader(io.StringIO(text))
        return [row for row in reader]
    raise ApiError(
        400,
        "UNSUPPORTED_FILE",
        "名单文件格式不支持。",
        "请上传 .xlsx、.csv 或 .txt 格式的重点词名单。",
        field="file",
        value=name,
    )


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def _parse_row_day(value: Any, *, field: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    text = _cell_text(value)
    if not text:
        return None, None
    try:
        return common.validate_day(text, name=field), None
    except ApiError as exc:
        return None, {"field": field, "message": exc.message, "hint": exc.hint, "value": text}


def import_tracked(ctx, *, scope_id: Optional[str], filename: str, data: bytes, tag: Optional[str] = None) -> Dict[str, Any]:
    """POST /api/v1/tracked/import：解析名单后逐行 upsert，返回摘要。"""
    tag_value = str(tag or DEFAULT_TAG).strip() or DEFAULT_TAG
    rows = _read_rows(filename, data)
    # 去掉完全空行并记录 skipped，保留原始行号（1 基）
    indexed: List[Tuple[int, List[Any]]] = []
    empty_rows = 0
    for idx, row in enumerate(rows, start=1):
        if any(_cell_text(cell) != "" for cell in row):
            indexed.append((idx, list(row)))
        else:
            empty_rows += 1

    header_indexes: Dict[str, int] = {}
    data_start = 0
    if indexed:
        first_row_no, first = indexed[0]
        lowered = [_norm_header(c) for c in first]
        for pos, cell in enumerate(lowered):
            if not cell:
                continue
            if cell in _KEYWORD_HEADERS and "keyword" not in header_indexes:
                header_indexes["keyword"] = pos
            elif cell in _NOTE_HEADERS and "note" not in header_indexes:
                header_indexes["note"] = pos
            elif cell in _ENABLED_HEADERS and "enabled" not in header_indexes:
                header_indexes["enabled"] = pos
            elif cell in _SINCE_HEADERS and "since_day" not in header_indexes:
                header_indexes["since_day"] = pos
            elif cell in _UNTIL_HEADERS and "until_day" not in header_indexes:
                header_indexes["until_day"] = pos

    if indexed and "keyword" in header_indexes:
        data_start = 1
    else:
        header_indexes = {"keyword": 0}
        data_start = 0

    def cell(row: List[Any], key: str) -> Any:
        pos = header_indexes.get(key)
        if pos is None or pos >= len(row):
            return None
        return row[pos]

    summary: Dict[str, Any] = {"added": 0, "updated": 0, "unchanged": 0, "skipped": empty_rows, "errors": [], "total": 0}
    now = ctx.clock()
    conn = ctx.open_db()
    try:
        common.require_scope(conn, scope_id)
        scope_id_s = str(scope_id)
        data_rows = indexed[data_start:]
        summary["total"] = len(data_rows) + empty_rows
        with transaction(conn):
            for row_no, row in data_rows:
                raw_keyword = _cell_text(cell(row, "keyword"))
                if not raw_keyword:
                    summary["errors"].append(
                        {
                            "row": row_no,
                            "field": "关键词",
                            "message": "关键词不能为空。",
                            "hint": "请在该行填写关键词，或删除该行后重新导入。",
                        }
                    )
                    continue
                term = normalize_term(raw_keyword)
                if not term:
                    summary["errors"].append(
                        {
                            "row": row_no,
                            "field": "关键词",
                            "message": "关键词归一化后为空。",
                            "hint": "请检查关键词文本。",
                        }
                    )
                    continue
                enabled_value = cell(row, "enabled")
                try:
                    enabled = _coerce_enabled(enabled_value, default=True)
                except ApiError as exc:
                    summary["errors"].append(
                        {"row": row_no, "field": "启停", "message": exc.message, "hint": exc.hint}
                    )
                    continue
                since_day, since_err = _parse_row_day(cell(row, "since_day"), field="生效开始")
                if since_err:
                    since_err = {"row": row_no, **since_err}
                    summary["errors"].append(since_err)
                    continue
                until_day, until_err = _parse_row_day(cell(row, "until_day"), field="生效结束")
                if until_err:
                    until_err = {"row": row_no, **until_err}
                    summary["errors"].append(until_err)
                    continue
                if since_day and until_day and since_day > until_day:
                    summary["errors"].append(
                        {
                            "row": row_no,
                            "field": "生效期",
                            "message": "生效开始日期晚于结束日期。",
                            "hint": "请检查生效日期列。",
                        }
                    )
                    continue
                note_text = _cell_text(cell(row, "note"))[:500]
                existing = conn.execute(
                    "SELECT * FROM tracked WHERE scope_id = ? AND term = ? AND tag = ?",
                    (scope_id_s, term, tag_value),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        "INSERT INTO tracked (scope_id, term, tag, label, enabled, note, since_day, until_day, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (scope_id_s, term, tag_value, raw_keyword, 1 if enabled else 0, note_text, since_day, until_day, now),
                    )
                    _events(
                        conn,
                        scope_id=scope_id_s,
                        at=now,
                        kind="tracked_import",
                        term=term,
                        detail={"action": "added", "tag": tag_value, "row": row_no},
                    )
                    summary["added"] += 1
                    continue
                current = {
                    "enabled": bool(existing["enabled"]),
                    "note": existing["note"] or "",
                    "since_day": existing["since_day"],
                    "until_day": existing["until_day"],
                }
                desired = {
                    "enabled": enabled,
                    "note": note_text if note_text else current["note"],
                    "since_day": since_day,
                    "until_day": until_day,
                }
                if all(current[k] == desired[k] for k in current):
                    summary["unchanged"] += 1
                    continue
                conn.execute(
                    "UPDATE tracked SET enabled = ?, note = ?, since_day = ?, until_day = ?, updated_at = ? "
                    "WHERE scope_id = ? AND term = ? AND tag = ?",
                    (
                        1 if desired["enabled"] else 0,
                        desired["note"],
                        desired["since_day"],
                        desired["until_day"],
                        now,
                        scope_id_s,
                        term,
                        tag_value,
                    ),
                )
                _events(
                    conn,
                    scope_id=scope_id_s,
                    at=now,
                    kind="tracked_import",
                    term=term,
                    detail={"action": "updated", "tag": tag_value, "row": row_no},
                )
                summary["updated"] += 1
        return summary
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

_EXPORT_HEADERS = ["关键词", "展示标签", "标签", "启用", "备注", "生效开始", "生效结束"]


def export_tracked(ctx, *, scope_id: Optional[str], fmt: Optional[str]) -> Tuple[str, str, bytes]:
    """GET /api/v1/tracked/export：返回 (filename, content_type, bytes)。"""
    format_name = (fmt or "csv").strip().lower()
    if format_name not in ("csv", "xlsx"):
        raise ApiError(400, "BAD_REQUEST", "format 只能是 csv 或 xlsx。", "请检查 format 参数。", field="format", value=str(fmt))
    conn = ctx.open_db(read_only=True)
    try:
        scope = common.require_scope(conn, scope_id)
        rows = common.to_dict_rows(
            conn.execute("SELECT * FROM tracked WHERE scope_id = ? ORDER BY term COLLATE NOCASE, tag", (scope["id"],)).fetchall()
        )
    finally:
        conn.close()
    records: List[List[Any]] = [_EXPORT_HEADERS]
    for row in rows:
        records.append(
            [
                row["term"],
                row.get("label") or row["term"],
                row["tag"],
                "是" if row.get("enabled") else "否",
                row.get("note") or "",
                row.get("since_day") or "",
                row.get("until_day") or "",
            ]
        )
    base_name = f"tracked_{scope['product'] or scope['id']}"
    if format_name == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerows(records)
        content = ("\ufeff" + buffer.getvalue()).encode("utf-8")
        return f"{base_name}.csv", "text/csv; charset=utf-8", content
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "重点词"
    for record in records:
        ws.append(record)
    out = io.BytesIO()
    wb.save(out)
    return (
        f"{base_name}.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        out.getvalue(),
    )


__all__ = [
    "DEFAULT_TAG",
    "TAGS",
    "list_tracked",
    "tracked_object_for_term",
    "tracked_terms",
    "upsert_tracked",
    "import_tracked",
    "export_tracked",
]
