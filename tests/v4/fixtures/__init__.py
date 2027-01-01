# -*- coding: utf-8 -*-
"""tests/v4/fixtures · 合成样本生成器底座（Panshi）。

只生成临时/内存合成文件，不依赖、不复制任何真实业务文件。
- 通用底座：``write_xlsx`` / ``xlsx_bytes`` / ``write_csv`` / ``sha256_*`` / DEMO 范围常量。
- Caiwei 在该目录扩展广告报表与 SIF 合成夹具；Zhangchi 后续扩展规则/导出夹具。
"""

from .generator import (
    DEMO_SCOPE,
    FIXED_NOW,
    sha256_bytes,
    sha256_file,
    write_csv,
    write_xlsx,
    xlsx_bytes,
)

__all__ = [
    "DEMO_SCOPE",
    "FIXED_NOW",
    "sha256_bytes",
    "sha256_file",
    "write_csv",
    "write_xlsx",
    "xlsx_bytes",
]
