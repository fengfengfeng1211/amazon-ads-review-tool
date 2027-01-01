# -*- coding: utf-8 -*-
"""合成样本生成器底座。

基础设定（契约 05 §2）：店铺 DEMO、站点 US、产品 DEMO01、币种 USD、tz Asia/Shanghai、归因 7d；
所有 ID 为文本并保留前导零。XLSX 在运行时生成到临时目录或内存（bytes），不入库、不提交。
"""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple, Union

DEMO_SCOPE: Dict[str, str] = {
    "store": "DEMO",
    "market": "US",
    "product": "DEMO01",
    "currency": "USD",
    "tz": "Asia/Shanghai",
    "attribution": "7d",
}
FIXED_NOW = "2027-01-03T12:00:00+08:00"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Union[str, Path]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_sheets(sheets: Sequence[Any]) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for item in sheets:
        if isinstance(item, dict):
            title = str(item.get("title", "Sheet"))
            rows = list(item.get("rows", []))
            hidden = bool(item.get("hidden", False))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            title = str(item[0])
            rows = list(item[1])
            hidden = bool(item[2]) if len(item) >= 3 else False
        else:
            raise TypeError("sheets 项应为 {'title','rows','hidden'} 或 (title, rows[, hidden])")
        normalized.append({"title": title, "rows": rows, "hidden": hidden})
    if not normalized:
        raise ValueError("至少需要一个工作表")
    return normalized


def xlsx_bytes(sheets: Sequence[Any], *, creator: str = "AOAS V4 synthetic fixtures") -> bytes:
    """把 sheets 渲染为内存中的 .xlsx 字节（合成数据）。"""
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = creator
    wb.properties.title = "AOAS V4 synthetic fixture"
    for spec in _normalize_sheets(sheets):
        ws = wb.create_sheet(title=spec["title"])
        for row in spec["rows"]:
            values = list(row) if isinstance(row, (list, tuple)) else [row]
            ws.append(values)
        if spec["hidden"]:
            ws.sheet_state = "hidden"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def write_xlsx(path: Union[str, Path], sheets: Sequence[Any], *, creator: str = "AOAS V4 synthetic fixtures") -> Path:
    """生成合成 .xlsx 文件到指定路径（通常为临时目录）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(xlsx_bytes(sheets, creator=creator))
    return target


def write_csv(path: Union[str, Path], rows: Iterable[Iterable[Any]], *, encoding: str = "utf-8-sig") -> Path:
    """生成合成 CSV 文件（默认带 BOM 方便 Excel 打开）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh)
        for row in rows:
            writer.writerow(list(row))
    return target


__all__ = [
    "DEMO_SCOPE",
    "FIXED_NOW",
    "sha256_bytes",
    "sha256_file",
    "xlsx_bytes",
    "write_xlsx",
    "write_csv",
]
