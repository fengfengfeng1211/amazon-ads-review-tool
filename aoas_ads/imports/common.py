# -*- coding: utf-8 -*-
"""导入公共工具：校验、ID、金额/数值/百分比/日期解析、警告结构。

所有解析均以中文错误提示为准；文件内容只当数据处理，不执行公式、不访问外部链接。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..adapters import v33

PARSER_VER_ADS = "ads-v4.0.1"
PARSER_VER_SIF = "sif-v4.0.1"
MAPPING_VERSION = "headers-v1"
NORMALIZE_VERSION = "v33-normalize-1"
MONEY_SCALE = 1_000_000

# 文件/解析上限（防 zip bomb；首批合成报表远小于此）
MAX_XLSX_ENTRIES = 1000
MAX_XLSX_UNCOMPRESSED = 250 * 1024 * 1024

UNKNOWN_PRODUCT = "未识别"

_EXCEL_EPOCH = datetime(1899, 12, 30)


class FileValidationError(Exception):
    """文件级校验失败（中文原因）。"""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def new_id(prefix: str) -> str:
    return str(prefix).upper() + uuid.uuid4().hex[:16].upper()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scope_id_for(store: str, market: str, product: str) -> str:
    """稳定文本范围 ID，由 (store, market, product) 决定，不由前端伪造。"""
    digest = sha256_text(f"{store}\x1f{market}\x1f{product}")
    return "S" + digest[:15].upper()


def sanitize_filename(name: str) -> str:
    """仅保留文件名部分，去掉路径分隔符与控制字符。"""
    base = str(name or "").replace("\\", "/").split("/")[-1].strip()
    base = re.sub(r"[\x00-\x1f]", "", base)
    base = base.strip(". ")
    if not base:
        base = "upload.xlsx"
    return base[:120]


def clean_header(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def header_fingerprint(sheet_name: str, headers: Iterable[Any]) -> str:
    cleaned = [clean_header(h) for h in headers if clean_header(h)]
    payload = (sheet_name or "") + "\x1f" + "|".join(cleaned)
    return sha256_text(payload)[:20]


def header_fingerprint_short(sheet_name: str, headers: Iterable[Any]) -> str:
    return header_fingerprint(sheet_name, headers)


def make_issue(code: str, message: str, hint: str = "", **extra: Any) -> Dict[str, Any]:
    item: Dict[str, Any] = {"code": str(code), "message": str(message), "hint": str(hint or "")}
    for key, value in extra.items():
        if value is not None:
            item[key] = value
    return item


# ---------------------------------------------------------------------------
# JSONL staging helpers
# ---------------------------------------------------------------------------
def write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False))
            fh.write("\n")
            count += 1
    return count


def iter_jsonl(path: Path) -> Iterable[Dict[str, Any]]:
    if not path.is_file():
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False)
    last_exc: Optional[BaseException] = None
    for _ in range(20):
        try:
            tmp.replace(path)
            return
        except PermissionError as exc:  # Windows 上目标文件可能短暂被占用
            last_exc = exc
            import time as _time

            _time.sleep(0.02)
    try:
        tmp.unlink()
    except OSError:
        pass
    if last_exc is not None:
        raise last_exc


def read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (ValueError, OSError):
        return default


# ---------------------------------------------------------------------------
# 单元格值转换
# ---------------------------------------------------------------------------
def json_safe(value: Any) -> Any:
    """把单元格值转为可 JSON 序列化的值（日期/时间转 ISO 文本）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)):
        return value
    return str(value)


def as_text(value: Any) -> Optional[str]:
    """文本字段取值：去掉首尾空白；数值转为不带 .0 的文本；空返回 None。"""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text if text != "" else None
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, int):
        return str(value)
    text = str(value).strip()
    return text if text != "" else None


def as_id_text(value: Any) -> Tuple[Optional[str], bool]:
    """ID 字段转文本；返回 (文本, 是否数值型单元格)。数值型可能丢失前导零，由调用方记异常提示。"""
    text = as_text(value)
    numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
    return text, numeric


def parse_number(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """解析数值；返回 (值, 失败原因)。空白/空值返回 (None, None)，不可解析返回 (None, 'invalid')。"""
    if value is None or isinstance(value, bool):
        if value is None:
            return None, None
        return None, "invalid"
    if isinstance(value, (int, float)):
        return float(value), None
    text = str(value).strip()
    if text == "":
        return None, None
    cleaned = text.replace(",", "").replace("，", "")
    cleaned = cleaned.replace("$", "").replace("¥", "").replace("￥", "").replace("€", "").replace("£", "")
    cleaned = cleaned.replace(" ", "")
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1]
    try:
        return float(cleaned), None
    except ValueError:
        return None, "invalid"


def parse_int(value: Any) -> Tuple[Optional[int], Optional[str]]:
    number, reason = parse_number(value)
    if number is None:
        return None, reason
    if float(number).is_integer():
        return int(number), None
    return None, "invalid"


def parse_money_u(value: Any) -> Tuple[Optional[int], Optional[str]]:
    number, reason = parse_number(value)
    if number is None:
        return None, reason
    try:
        return int(round(number * MONEY_SCALE)), None
    except (OverflowError, ValueError):
        return None, "invalid"


def parse_percent(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """解析百分比/占比为小数（0.02=2%）。带 % 的文本除以 100；数值按 Excel 小数口径原样保留。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, "invalid"
    if isinstance(value, (int, float)):
        return float(value), None
    text = str(value).strip()
    if text == "":
        return None, None
    if text.endswith("%") or text.endswith("％"):
        number, reason = parse_number(text[:-1])
        if number is None:
            return None, reason
        return number / 100.0, None
    number, reason = parse_number(text)
    if number is None:
        return None, reason
    return number, None


def parse_date_value(value: Any) -> Optional[date]:
    """解析日期：Excel 日期/序列、常见文本日期（支持 YYYY-MM-DD / YYYY/M/D / YYYY.M.D / YYYYMMDD / 日期时间）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Excel 序列数（合理范围）
        if value <= 0 or value > 2958465:
            return None
        try:
            return (_EXCEL_EPOCH + timedelta(days=float(value))).date()
        except (OverflowError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    # 日期时间文本：取前 10 或前段
    candidate = text
    if "T" in candidate or " " in candidate:
        candidate = re.split(r"[T ]", candidate, maxsplit=1)[0].strip()
    candidate = candidate.replace("年", "-").replace("月", "-").replace("日", "")
    patterns = (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y.%m.%d",
        "%Y%m%d",
        "%Y-%m-%d %H:%M:%S",
    )
    for fmt in patterns:
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    # 支持 2027/1/3 这类非补零
    match = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", candidate)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def iso_day(value: date) -> str:
    return value.isoformat()


def validate_iso_day(text: Any) -> Optional[str]:
    if text is None:
        return None
    value = str(text).strip()
    if len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat()


def days_inclusive(start_iso: str, end_iso: str) -> int:
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    return 1 + (end - start).days


def normalize_term(text: Any) -> str:
    return v33.normalize_keyword(text)


# ---------------------------------------------------------------------------
# XLSX 文件校验与打开
# ---------------------------------------------------------------------------
def validate_xlsx_bytes(data: bytes) -> None:
    """校验 .xlsx 结构：ZIP 合法性、必备成员、大小上限、加密/损坏/伪装识别。"""
    if not data:
        raise FileValidationError("EMPTY_FILE", "上传的文件内容为空。", "请选择有效的 .xlsx 报表文件后重试。")
    buffer = io.BytesIO(data)
    if not zipfile.is_zipfile(buffer):
        # OLE 复合文档常见于加密工作簿或旧版 .xls 改扩展名
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise FileValidationError(
                "FILE_ENCRYPTED_OR_XLS",
                "文件不是标准的 .xlsx 工作簿（可能已加密，或是旧版 .xls 改了扩展名）。",
                "请在 Excel/WPS 中取消加密并另存为 .xlsx 后重新上传。",
            )
        raise FileValidationError(
            "INVALID_XLSX",
            "文件不是有效的 .xlsx 工作簿（可能已损坏或扩展名被修改）。",
            "请用 Excel/WPS 打开确认文件正常，并另存为 .xlsx 后重新上传。",
        )
    buffer.seek(0)
    try:
        with zipfile.ZipFile(buffer) as archive:
            names = archive.namelist()
            infos = archive.infolist()
            if len(infos) > MAX_XLSX_ENTRIES:
                raise FileValidationError(
                    "FILE_TOO_COMPLEX",
                    f"工作簿内部条目过多（{len(infos)}），已拒绝读取。",
                    "请确认这是从广告后台导出的普通报表，而不是异常压缩文件。",
                )
            total_size = sum(info.file_size for info in infos)
            if total_size > MAX_XLSX_UNCOMPRESSED:
                raise FileValidationError(
                    "FILE_TOO_LARGE",
                    "工作簿解压后的体积超过允许上限，已拒绝读取。",
                    "请确认文件是否正确，或分成更小的报表后重试。",
                )
            if "xl/workbook.xml" not in names:
                raise FileValidationError(
                    "INVALID_XLSX",
                    "文件不是有效的 Excel 工作簿（缺少 workbook.xml）。",
                    "请用 Excel/WPS 打开并另存为 .xlsx 后重新上传。",
                )
            # 防止异常压缩包内嵌可执行体/路径穿越（本应用不解压到磁盘，仅作结构检查）
            for name in names:
                if name.startswith("/") or ".." in name.replace("\\", "/").split("/"):
                    raise FileValidationError(
                        "INVALID_XLSX",
                        "工作簿内部包含异常路径，已拒绝读取。",
                        "请从可信来源重新导出该报表。",
                    )
    except FileValidationError:
        raise
    except zipfile.BadZipFile:
        raise FileValidationError(
            "INVALID_XLSX",
            "文件不是有效的 .xlsx 工作簿（已损坏）。",
            "请重新导出或另存为 .xlsx 后重试。",
        )


def open_workbook(data: bytes):
    """校验并打开 xlsx（read_only、data_only），返回 openpyxl Workbook。"""
    validate_xlsx_bytes(data)
    from openpyxl import load_workbook

    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise FileValidationError(
            "INVALID_XLSX",
            "工作簿无法打开（可能已损坏、加密或格式异常）。",
            "请用 Excel/WPS 打开确认后另存为 .xlsx 再重新上传。",
        ) from exc


def sheet_row1(ws) -> List[Any]:
    for row in ws.iter_rows(min_row=1, max_row=1, values_only=True):
        return list(row)
    return []


def workbook_sheets(wb) -> List[Dict[str, Any]]:
    return [{"title": ws.title, "hidden": bool(getattr(ws, "sheet_state", "visible") != "visible")} for ws in wb.worksheets]


__all__ = [
    "PARSER_VER_ADS",
    "PARSER_VER_SIF",
    "MAPPING_VERSION",
    "NORMALIZE_VERSION",
    "MONEY_SCALE",
    "UNKNOWN_PRODUCT",
    "FileValidationError",
    "new_id",
    "sha256_bytes",
    "sha256_text",
    "scope_id_for",
    "sanitize_filename",
    "clean_header",
    "header_fingerprint",
    "make_issue",
    "write_jsonl",
    "iter_jsonl",
    "write_json",
    "read_json",
    "json_safe",
    "as_text",
    "as_id_text",
    "parse_number",
    "parse_int",
    "parse_money_u",
    "parse_percent",
    "parse_date_value",
    "iso_day",
    "validate_iso_day",
    "days_inclusive",
    "normalize_term",
    "validate_xlsx_bytes",
    "open_workbook",
    "sheet_row1",
    "workbook_sheets",
]
