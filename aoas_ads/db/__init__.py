# -*- coding: utf-8 -*-
"""AOAS Ads V4 数据层公共入口。

后续子代理（Caiwei / Zhishu / Zhichi）统一从这里导入连接、迁移、设置与备份函数，
不各自建连接或改迁移脚本；需要补列/补表请向主代理申请后由 Panshi 新增迁移。
"""

from .bootstrap import db_health, initialize_database
from .connection import connect, foreign_key_check, integrity_check, transaction
from .migrations import apply_migrations, current_version, load_migrations
from .settings import all_settings, get_setting, seed_default_settings, set_setting, stored_settings

__all__ = [
    "connect",
    "transaction",
    "integrity_check",
    "foreign_key_check",
    "initialize_database",
    "db_health",
    "apply_migrations",
    "current_version",
    "load_migrations",
    "seed_default_settings",
    "get_setting",
    "set_setting",
    "all_settings",
    "stored_settings",
]
