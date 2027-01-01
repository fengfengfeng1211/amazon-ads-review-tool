# -*- coding: utf-8 -*-
"""V3.3 解析能力兼容适配层（只读调用旧模块，不修改旧文件）。

旧版 ``广告复盘标记工具.py`` 的函数（``normalize_keyword``、``parse_date_cell``、
``parse_product_code``、``extract_sku_prefixes`` 等）经此延迟加载复用，避免复制一套
略有差异的计算规则。加载旧模块只读取其定义，不执行 main()，不写入旧 input/output/
data 目录。

V4 与 V3.3 口径差异（按契约 02/06）在此显式补充，不改旧函数：
- 产品代码默认段位 = 4（旧默认 2 仅在用户显式启用旧配置时使用）。
- SKU 前缀优先取首个 ``_``/``-`` 之前的段；取不到再回退 V3.3 正则。
- 日期解析不沿用旧版“套当年”做法，由 ``aoas_ads.imports.common`` 处理。
"""

from __future__ import annotations

import importlib.util
import re
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any, List, Optional

_LOCK = threading.Lock()
_LEGACY: Optional[Any] = None

# 契约 02 §2：SKU 无分隔符时的回退正则（沿用旧 V3.3 正则语义，范围按契约固定）。
_SKU_FALLBACK_RE = re.compile(r"[A-Za-z]{2,5}\d{3,6}")


def legacy_module():
    """延迟加载旧 V3.3 模块（仅定义，不执行 main）。"""
    global _LEGACY
    if _LEGACY is not None:
        return _LEGACY
    with _LOCK:
        if _LEGACY is not None:
            return _LEGACY
        repo_root = Path(__file__).resolve().parents[3]
        legacy_path = repo_root / "广告复盘标记工具.py"
        if not legacy_path.is_file():
            raise RuntimeError("未找到旧版 广告复盘标记工具.py，无法加载 V3.3 兼容解析函数。")
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        spec = importlib.util.spec_from_file_location("_aoas_legacy_v33_compat", legacy_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("无法加载旧版 广告复盘标记工具.py。")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _LEGACY = module
        return _LEGACY


def normalize_keyword(text: Any) -> str:
    """关键词归一化：直接复用 V3.3 normalize_keyword（去首尾引号/空白、小写、+→空格、压缩空白）。"""
    return legacy_module().normalize_keyword(text)


def parse_date_cell(value: Any):
    """基础日期单元格解析（Excel 日期/序列/常见文本）；V4 额外格式由 common.parse_date_value 扩展。"""
    return legacy_module().parse_date_cell(value)


def legacy_parse_product_code(campaign_name: Any, separator: str, segment: int) -> Optional[str]:
    """旧 V3.3 产品代码解析（仅在用户显式启用旧配置时使用）。"""
    return legacy_module().parse_product_code(campaign_name, separator, segment)


def legacy_extract_sku_prefixes(sku_source: Any) -> List[str]:
    """旧 V3.3 正则提取 SKU 产品代码候选。"""
    return list(legacy_module().extract_sku_prefixes(sku_source))


def sku_prefix_candidates(sku_source: Any) -> List[str]:
    """V4 SKU 前缀候选（契约 02 §2）：
    优先取每个 SKU 首个 ``_`` 或 ``-`` 之前的段；无分隔符时回退 V3.3 正则。
    """
    if not sku_source:
        return []
    candidates: List[str] = []
    for part in str(sku_source).split("|"):
        token = part.strip()
        if not token:
            continue
        positions = [i for i in (token.find("_"), token.find("-")) if i > 0]
        if positions:
            prefix = token[: min(positions)].strip()
            if prefix and prefix != token:
                candidates.append(prefix)
                continue
        for match in _SKU_FALLBACK_RE.findall(token):
            candidates.append(match)
    return candidates


def sku_majority_code(sku_source: Any) -> Optional[str]:
    """SKU 前缀严格多数派：出现次数 > 总数 50% 且唯一才返回。"""
    counter = Counter(sku_prefix_candidates(sku_source))
    if not counter:
        return None
    total = sum(counter.values())
    top, count = counter.most_common(1)[0]
    if count * 2 <= total:
        return None
    return top


__all__ = [
    "legacy_module",
    "normalize_keyword",
    "parse_date_cell",
    "legacy_parse_product_code",
    "legacy_extract_sku_prefixes",
    "sku_prefix_candidates",
    "sku_majority_code",
]
