# -*- coding: utf-8 -*-
"""API 路由模块注册约定。

Panshi 拥有：health.py（GET /api/v1/health）、system.py（POST /api/v1/shutdown、
POST/GET /api/v1/backups）。

后续归属：
- Caiwei（T2）：imports.py、batches.py（含 jobs 查询接口）
- Zhishu（T3）：dashboard.py、tracked.py（含 overview/keywords/ranks/scopes）
- Zhichi（第二阶段）：rules.py、reviews.py、exports.py

约定：模块暴露 ``register(router)``，路由函数签名 ``(ctx, req, **path_params)``，
返回 dict/list 自动转 JSON，或返回 ``aoas_ads.api.app.Response``。
``app.py`` 的 ROUTE_MODULES 会自动发现存在的模块；未创建的模块自动跳过。
"""
