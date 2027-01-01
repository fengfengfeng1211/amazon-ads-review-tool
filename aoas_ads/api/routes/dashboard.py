# -*- coding: utf-8 -*-
"""看板只读查询接口（Zhishu / T3）：scopes、overview、keywords、keywords/detail、ranks。

所有查询使用只读连接（``ctx.open_db(read_only=True)``），不阻塞导入写入。
路由由 ``aoas_ads.api.app`` 按名称自动挂载，不修改 app.py。
"""

from __future__ import annotations

from ...queries import keywords as keywords_service
from ...queries import overview as overview_service
from ...queries import ranks as ranks_service


def _params(req):
    return {key: (values[-1] if values else "") for key, values in req.query.items()}


def register(router):
    @router.get("/api/v1/scopes")
    def scopes(ctx, req):
        conn = ctx.open_db(read_only=True)
        try:
            return overview_service.list_scopes(conn)
        finally:
            conn.close()

    @router.get("/api/v1/overview")
    def overview(ctx, req):
        p = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return overview_service.query_overview(
                conn,
                scope_id=p.get("scope_id"),
                day=p.get("day"),
                window_days=p.get("window_days"),
                compare_day=p.get("compare_day"),
                compare_window_days=p.get("compare_window_days"),
            )
        finally:
            conn.close()

    @router.get("/api/v1/keywords")
    def keywords(ctx, req):
        p = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return keywords_service.query_keywords(
                conn,
                scope_id=p.get("scope_id"),
                day=p.get("day"),
                window_days=p.get("window_days"),
                compare_day=p.get("compare_day"),
                entity=p.get("entity"),
                q=p.get("q"),
                match_type=p.get("match_type"),
                tracked=p.get("tracked"),
                inservice=p.get("inservice"),
                rank_change=p.get("rank_change"),
                sort=p.get("sort"),
                order=p.get("order"),
                page=p.get("page"),
                page_size=p.get("page_size"),
            )
        finally:
            conn.close()

    @router.get("/api/v1/keywords/detail")
    def keyword_detail(ctx, req):
        p = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return keywords_service.query_keyword_detail(
                conn,
                scope_id=p.get("scope_id"),
                term=p.get("term"),
                day=p.get("day"),
                window_days=p.get("window_days"),
                view=p.get("view"),
                variant=p.get("variant"),
                compare_day=p.get("compare_day"),
            )
        finally:
            conn.close()

    @router.get("/api/v1/ranks")
    def ranks(ctx, req):
        p = _params(req)
        conn = ctx.open_db(read_only=True)
        try:
            return ranks_service.query_ranks(
                conn,
                scope_id=p.get("scope_id"),
                day=p.get("day"),
                compare_day=p.get("compare_day"),
                view=p.get("view"),
                variant=p.get("variant"),
                q=p.get("q"),
                tracked=p.get("tracked"),
                inservice=p.get("inservice"),
                rank_change=p.get("rank_change"),
                aba_max=p.get("aba_max"),
                value_tier=p.get("value_tier"),
                sort=p.get("sort"),
                order=p.get("order"),
                page=p.get("page"),
                page_size=p.get("page_size"),
            )
        finally:
            conn.close()
