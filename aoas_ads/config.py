# -*- coding: utf-8 -*-
"""应用配置与默认设置。

- 数据目录可通过参数或环境变量 ``AOAS_DATA_DIR`` 隔离（测试必须注入）。
- 默认业务阈值/分段按 `.aoas-dev/contracts/06-main-decisions.md` 固定为默认值，
  业务代码应通过 ``aoas_ads.db.settings`` 读取，不各自硬编码。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import APP_NAME, APP_VERSION
from . import paths

DATA_DIR_ENV = paths.DATA_DIR_ENV
MODE_ENV = "AOAS_MODE"
ALLOWED_MODES = ("production", "demo", "test")

# 默认设置（键名与值供导入/查询/规则/前端通过 GET 设置接口共享）。
DEFAULT_SETTINGS: Dict[str, Any] = {
    # 通用：参考日期留空表示由业务/界面选择；币种与时区不擅自猜测。
    "general.reference_day": None,
    "general.currency": "",
    "general.timezone": "",
    # 产品代码解析：新命名默认分隔符 '-'、第 4 段产品料号（契约 02 §2）。
    "product_code.separator": "-",
    "product_code.segment_index": 4,
    "product_code.sku_fallback": True,
    "product_code.sku_prefix_legacy_regex_fallback": True,
    "product_code.legacy_mapping_enabled": False,
    "product_code.n_column_fallback": False,
    # 产品阶段阈值（仅保留设置项；不在首期规则指标白名单内）。
    "product_phase.new_max_days": 30,
    "product_phase.growth_max_days": 90,
    # 价值分层默认分段（契约 06 §2，主代理决策）：
    # 自然排名 <=5=4, 6-15=3, 16-48=2, >48=1
    "value_tier.rank_bands": [
        {"max_position": 5, "coef": 4},
        {"max_position": 15, "coef": 3},
        {"max_position": 48, "coef": 2},
        {"max_position": None, "coef": 1},
    ],
    # 周 ABA <=10000=4, 10001-200000=3, 200001-500000=2, >500000=1
    "value_tier.aba_bands": [
        {"max_rank": 10000, "coef": 4},
        {"max_rank": 200000, "coef": 3},
        {"max_rank": 500000, "coef": 2},
        {"max_rank": None, "coef": 1},
    ],
    # 合计 >=5 高价值, 3-4 中价值, <=2 低价值（5 归高，2 归低）
    "value_tier.total_bands": [
        {"min": 5, "max": None, "label": "高"},
        {"min": 3, "max": 4, "label": "中"},
        {"min": 0, "max": 2, "label": "低"},
    ],
    # 主表默认仅展示周 ABA <= 1,000,000
    "value_tier.aba_main_max": 1_000_000,
    # 广告默认窗口（单日）
    "window.default_days": 1,
    # 唤起默认看板对比设置：null 表示未选择
    "overview.compare_day": None,
    # 首期规则开关占位：首批 rules_enabled=false，第二阶段再开放
    "rules.enabled": False,
}

DEFAULT_TIMEZONE = ""


def now_iso() -> str:
    """当前时间（带本地时区 ISO8601，秒级）。测试使用可注入时钟覆盖。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class AppConfig:
    """一次运行的应用配置。"""

    data_dir: Path
    app_version: str = APP_VERSION
    mode: str = "production"
    max_body_bytes: int = 256 * 1024 * 1024

    @classmethod
    def from_env(
        cls,
        data_dir: Optional[object] = None,
        *,
        mode: Optional[str] = None,
        app_version: str = APP_VERSION,
    ) -> "AppConfig":
        resolved = paths.resolve_data_dir(data_dir)
        resolved_mode = (mode or os.environ.get(MODE_ENV, "") or "production").strip().lower()
        if resolved_mode not in ALLOWED_MODES:
            resolved_mode = "production"
        return cls(data_dir=resolved, app_version=app_version, mode=resolved_mode)

    # ---- 受管路径 ----
    @property
    def db_dir(self) -> Path:
        return self.data_dir / "db"

    @property
    def db_path(self) -> Path:
        return paths.db_path(self.data_dir)

    @property
    def sources_dir(self) -> Path:
        return paths.sources_dir(self.data_dir)

    @property
    def exports_dir(self) -> Path:
        return paths.exports_dir(self.data_dir)

    @property
    def backups_dir(self) -> Path:
        return paths.backups_dir(self.data_dir)

    @property
    def logs_dir(self) -> Path:
        return paths.logs_dir(self.data_dir)

    @property
    def tmp_dir(self) -> Path:
        return paths.tmp_dir(self.data_dir)

    @property
    def instance_file(self) -> Path:
        return paths.instance_file(self.data_dir)

    def ensure_dirs(self) -> Path:
        return paths.ensure_layout(self.data_dir)


@dataclass
class Clock:
    """可注入时钟：默认返回带时区 ISO 时间；测试可替换 ``provider``。"""

    provider: Callable[[], str] = now_iso

    def __call__(self) -> str:
        return self.provider()

    def now(self) -> str:
        return self.provider()


__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "AppConfig",
    "Clock",
    "DATA_DIR_ENV",
    "DEFAULT_SETTINGS",
    "MODE_ENV",
    "ALLOWED_MODES",
    "now_iso",
]
