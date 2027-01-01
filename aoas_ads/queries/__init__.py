# -*- coding: utf-8 -*-
"""只读看板查询与接口服务（Zhishu / T3）。

模块划分：
- ``metrics``：指标口径（先汇总分子分母再算比率；缺失/分母为零返回空值+原因）。
- ``inservice``：每日在投状态判定（仅依据单日广告报表关键词行）。
- ``ranks``：自然位追踪（任意两期对比、7 天统计、产品级/子体口径、价值分层）。
- ``keywords``：关键词 360 列表与关键词详情。
- ``overview``：总览/日报与范围列表（scopes）。
- ``tracked``：重点词维护、名单导入与导出。
"""

from __future__ import annotations

__all__ = ["metrics", "inservice", "ranks", "keywords", "overview", "tracked"]
