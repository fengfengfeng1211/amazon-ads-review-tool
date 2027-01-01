# -*- coding: utf-8 -*-
"""第二阶段：规则配置、版本与试算（Zhichi）。

对外接口：
- ``aoas_ads.rules.service``：规则集 CRUD/发布/effective 选择/试算、旧 config.xlsx 导入导出。
- ``aoas_ads.rules.engine``：规则规范化、校验、条件求值与动作建议（无 HTTP/DB 依赖）。
- ``aoas_ads.rules.constants``：首期动作/实体/指标白名单与别名。
"""

from __future__ import annotations

from . import constants, engine, service

__all__ = ["constants", "engine", "service"]
