# -*- coding: utf-8 -*-
"""阶段二（v3.2→v3.3 修订）：HTML 看板生成器。

只读 data/keyword_ledger.db，输出单文件离线 HTML 看板：
  - 数据以 JSON 内联进 <script>，图表库 Chart.js（chartjs.py）同样内联；
  - 双击浏览器即开，无服务器、无网络、无安装；
  - v3.3：周期按报表截止日所在 ISO 周归桶（week_bucket），同桶同锚点取最新一期报表
    （最新胜出）；竞价（bid）全面移除，CPC 一律为聚合后 花费÷点击 的计算值；
  - 四个模块：产品概览(M1) / 关键词追踪(M2) / 自动广告(M3) / 商品定向(M4)。

本模块不 import 主脚本（避免循环依赖），由主脚本调用
generate_dashboard(LEDGER_PATH, OUTPUT_DIR)。
"""

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from chartjs import CHART_JS

AUTO_MATCHES = ("close-match", "loose-match", "substitutes", "complements")
AUTO_LABELS = {
    "close-match": "紧密匹配",
    "loose-match": "宽泛匹配",
    "substitutes": "同类商品",
    "complements": "关联商品",
}
KIND_ORDER = {"keyword": 0, "auto": 1, "asin": 2, "category": 3, "other": 4}
KIND_LABELS = {
    "keyword": "关键词",
    "auto": "自动广告",
    "asin": "ASIN",
    "category": "类目",
    "other": "其他",
}


# ---------------------------------------------------------------------------
# 数据层：分类 + 周桶聚合
# ---------------------------------------------------------------------------
def classify_target(target_type, match_type, target):
    """按词库行归类：keyword / auto / asin / category / other。"""
    if target_type == "关键词":
        return "keyword"
    if match_type in AUTO_MATCHES:
        return "auto"
    t = (target or "").strip().lower()
    if "asin" in t:
        return "asin"
    if "category" in t or "keyword-group" in t:
        return "category"
    return "other"


def _r2(v):
    return None if v is None else round(float(v), 2)


def _row_revenue(spend, roas, acos):
    """单行销售额：优先 roas×花费，其次 acos 反推；都没有记 0。"""
    if spend is None:
        return 0.0
    if roas is not None and roas > 0:
        return float(spend) * float(roas)
    if acos is not None and acos > 0:
        return float(spend) * 100.0 / float(acos)
    return 0.0


def week_bucket_of(d):
    """date → ISO 周桶 '2026-W33'；None → ''。"""
    if d is None:
        return ""
    iso = d.isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def week_bucket_range(bucket_id):
    """周桶 → (周一, 周日)。"""
    y, w = int(bucket_id[:4]), int(bucket_id[6:])
    jan4 = date(y, 1, 4)
    start = jan4 - timedelta(days=jan4.isoweekday() - 1) + timedelta(weeks=w - 1)
    return start, start + timedelta(days=6)


def fetch_payload(conn):
    """读词库 → 看板 JSON 数据（Python dict）。

    主锚点：产品代码 × 目标 × 匹配类型 × 周桶；同桶同锚点存在多期报表时
    取截止日最新一期（最新胜出）；跨活动聚合求和，比率列（CTR/CVR/ACOS/CPC/ROAS）
    按聚合量重算。CPC 恒为 聚合花费 ÷ 聚合点击 的计算值（不直读源表 cpc 列）。
    """
    try:
        cur = conn.execute(
            "SELECT period_end, week_bucket, product_code, target, target_type, match_type, "
            "impressions, clicks, ctr, spend, sales, orders, cvr, acos, cpc, roas "
            "FROM keyword_ledger"
        )
    except sqlite3.OperationalError:
        # 词库不存在/表未建（全新目录）：按空数据处理
        return _empty_payload()

    per_period = {}  # (product, period, kind, target, match) -> acc
    period_bucket = {}  # period -> bucket
    for row in cur:
        period, bucket, product, target, ttype, mtype, im, cl, ctr, sp, sa, od, cvr, acos, cpc, roas = row
        if not period or not target:
            continue
        product = (product or "").strip() or "未识别"
        if not bucket:
            try:
                bucket = week_bucket_of(date.fromisoformat(str(period)[:10]))
            except ValueError:
                continue
        if not bucket:
            continue
        period_bucket[period] = bucket
        kind = classify_target(ttype, mtype, target)
        key = (product, period, kind, target, mtype or "")
        acc = per_period.get(key)
        if acc is None:
            acc = {"im": 0.0, "cl": 0.0, "sp": 0.0, "sa": 0.0, "or": 0.0, "rev": 0.0}
            per_period[key] = acc
        acc["im"] += im or 0
        acc["cl"] += cl or 0
        acc["sp"] += sp or 0
        acc["sa"] += sa or 0
        acc["or"] += od or 0
        acc["rev"] += _row_revenue(sp, roas, acos)

    # 同桶同锚点：最新胜出
    newest = {}  # (product, bucket, kind, target, match) -> (period, acc)
    for (product, period, kind, target, match), acc in per_period.items():
        bucket = period_bucket.get(period)
        if not bucket:
            continue
        k2 = (product, bucket, kind, target, match)
        cur = newest.get(k2)
        if cur is None or period > cur[0]:
            newest[k2] = (period, acc)

    series_by_product = {}
    product_meta = {}
    for (product, bucket, kind, target, match), (_period, acc) in newest.items():
        im, cl, sp = acc["im"], acc["cl"], acc["sp"]
        od, sa, rev = acc["or"], acc["sa"], acc["rev"]
        pt = {
            "d": bucket,
            "im": round(im),
            "cl": round(cl),
            "ctr": _r2(cl * 100.0 / im) if im else None,
            "sp": _r2(sp),
            "sa": round(sa),
            "or": round(od),
            "cvr": _r2(od * 100.0 / cl) if cl else None,
            "acos": _r2(sp * 100.0 / rev) if rev else None,
            "cpc": _r2(sp / cl) if cl else None,
            "roas": _r2(rev / sp) if sp else None,
        }
        series_by_product.setdefault(product, {}).setdefault((kind, target, match), []).append(pt)
        pm = product_meta.setdefault(
            product, {"buckets": set(), "spend": 0.0, "orders": 0.0, "revenue": 0.0}
        )
        pm["buckets"].add(bucket)
        pm["spend"] += sp
        pm["orders"] += od
        pm["revenue"] += rev

    merged = {}
    for product, by_key in series_by_product.items():
        merged[product] = [
            {"k": k[0], "t": k[1], "m": k[2], "pts": sorted(pts, key=lambda p: p["d"])}
            for k, pts in by_key.items()
        ]
        merged[product].sort(key=lambda s: (KIND_ORDER.get(s["k"], 9), s["t"], s["m"]))

    products = []
    for code, pm in product_meta.items():
        products.append({
            "c": code,
            "buckets": sorted(pm["buckets"]),
            "total_spend": round(pm["spend"], 2),
            "total_orders": round(pm["orders"]),
            "total_revenue": round(pm["revenue"], 2),
        })
    products.sort(key=lambda p: p["c"])
    buckets = []
    for b in sorted({b for p in products for b in p["buckets"]}):
        s, e = week_bucket_range(b)
        buckets.append({
            "id": b,
            "week": int(b[6:]),
            "start": s.isoformat(),
            "end": e.isoformat(),
        })
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "data/keyword_ledger.db",
        "buckets": buckets,
        "products": products,
        "series": merged,
    }


def _empty_payload():
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "data/keyword_ledger.db",
        "buckets": [],
        "products": [],
        "series": {},
    }


# ---------------------------------------------------------------------------
# 页面骨架：CSS / JS / HTML 模板
# ---------------------------------------------------------------------------
_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
       background: #f3f5f9; color: #1f2937; font-size: 14px; }
header { position: sticky; top: 0; z-index: 10; background: #fff;
         box-shadow: 0 1px 4px rgba(15,23,42,.08); padding: 12px 20px; }
header h1 { margin: 0 0 8px; font-size: 18px; }
.toprow { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; }
.toprow select { padding: 6px 10px; border: 1px solid #cbd5e1; border-radius: 6px;
                 font-size: 14px; min-width: 160px; background: #fff; }
.meta { color: #64748b; font-size: 12px; }
.tabs { display: flex; gap: 6px; margin-top: 10px; flex-wrap: wrap; }
.tabs button { border: 1px solid #cbd5e1; background: #fff; color: #334155;
               padding: 7px 16px; border-radius: 999px; cursor: pointer; font-size: 13px; }
.tabs button.active { background: #2563eb; border-color: #2563eb; color: #fff; }
main { max-width: 1500px; margin: 18px auto; padding: 0 20px 60px; }
section.panel { display: none; }
section.panel.active { display: block; }
.card { background: #fff; border-radius: 10px; box-shadow: 0 1px 3px rgba(15,23,42,.06);
        padding: 14px 16px; margin-bottom: 14px; }
.card h2 { margin: 0 0 10px; font-size: 15px; }
.grid { display: grid; gap: 12px; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
.stat { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px 12px; }
.stat .label { color: #64748b; font-size: 12px; }
.stat .value { font-size: 20px; font-weight: 600; margin-top: 2px; color: #0f172a; }
.stat .sub { color: #94a3b8; font-size: 11px; margin-top: 2px; }
.chartbox { position: relative; height: 340px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; }
.chip { border: 1px solid #cbd5e1; background: #fff; border-radius: 999px; padding: 4px 12px;
        font-size: 12px; cursor: pointer; color: #475569; user-select: none; }
.chip.on { background: #e0eaff; border-color: #93b4f5; color: #1d4ed8; font-weight: 600; }
.chip.off { opacity: .62; }
.chip:disabled { opacity: .35; cursor: not-allowed; }
.split { display: grid; grid-template-columns: minmax(380px, 11fr) minmax(420px, 9fr); gap: 14px; }
@media (max-width: 900px) { .split { grid-template-columns: 1fr; } }
.search { width: 100%; padding: 7px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; }
.tablewrap { max-height: 470px; overflow: auto; border: 1px solid #e2e8f0; border-radius: 8px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { padding: 6px 8px; text-align: right; border-bottom: 1px solid #eef2f7; white-space: nowrap; }
th { background: #f8fafc; position: sticky; top: 0; color: #475569; font-weight: 600; z-index: 2; }
td.l, th.l { text-align: left; }
td.kw { white-space: normal; min-width: 150px; max-width: 340px; }
tr.row { cursor: pointer; }
tr.row:hover { background: #f1f5f9; }
tr.row.sel { background: #e0eaff; }
tr.zero td { opacity: .55; }
.mtag { display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 999px;
        background: #eef2f7; color: #475569; }
.hint { color: #94a3b8; padding: 22px; text-align: center; }
.dim { color: #94a3b8; }
.badge { display: inline-block; font-size: 11px; padding: 1px 8px; border-radius: 999px; }
.b-kw { background: #e0eaff; color: #1d4ed8; }
.b-auto { background: #dcfce7; color: #15803d; }
.b-asin { background: #fef3c7; color: #b45309; }
.b-cat { background: #fce7f3; color: #be185d; }
.copybtn { border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; cursor: pointer;
           padding: 2px 6px; font-size: 12px; line-height: 1.2; }
.copybtn:hover { background: #eef2f7; }
.copybtn.done { color: #15803d; border-color: #86efac; background: #f0fdf4; }
.listmeta { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.listmeta .cnt { color: #64748b; font-size: 12px; }
footer { text-align: center; color: #94a3b8; font-size: 12px; padding: 12px; }
.empty { max-width: 640px; margin: 60px auto; text-align: center; color: #64748b; }
.empty h2 { font-size: 18px; }
.empty p { line-height: 1.8; }
select.metric { padding: 5px 8px; border: 1px solid #cbd5e1; border-radius: 6px; }
.note { color: #64748b; font-size: 12px; margin: 6px 0; }
"""

_JS = """
"use strict";
const DATA = __DATA__;
const $ = (id) => document.getElementById(id);

/* ---------- 基础工具 ---------- */
const fmt = (n, d) => (n === null || n === undefined || isNaN(n)) ? "—"
    : Number(n).toLocaleString("zh-CN", { minimumFractionDigits: d || 2, maximumFractionDigits: d || 2 });
const pct = (n) => fmt(n, 2) + "%";
const esc = (s) => String(s === null || s === undefined ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
const BUCKET_LABELS = new Map(DATA.buckets.map((b) =>
    [b.id, b.start.slice(5).replace("-", ".") + "~" + b.end.slice(5).replace("-", ".")]));
const BUCKET_TITLES = new Map(DATA.buckets.map((b) =>
    [b.id, "第" + b.week + "周 " + b.start + " ~ " + b.end]));
const bucketLabel = (id) => BUCKET_LABELS.get(id) || (id || "");
const bucketTitle = (id) => BUCKET_TITLES.get(id) || (id || "");
const KIND_LABELS = { keyword: "关键词", auto: "自动广告", asin: "ASIN", category: "类目", other: "其他" };
const AUTO_LABELS = { "close-match": "紧密", "loose-match": "宽泛", "substitutes": "同类", "complements": "互补" };
const MATCH_COLORS = { "精准": "#6366f1", "词组": "#f59e0b", "广泛": "#14b8a6" };
const AUTO_COLORS = { "close-match": "#6366f1", "loose-match": "#f59e0b", "substitutes": "#14b8a6", "complements": "#f43f5e" };

/* 指标元数据：int=整数显示（计数类）；pct=百分比；CPC 由聚合花费÷点击计算（见 Python 端） */
const METRICS = {
  im:   { label: "展示量", color: "#94a3b8", axis: "y",  int: true },
  cl:   { label: "点击量", color: "#38bdf8", axis: "y",  int: true },
  sp:   { label: "花费",   color: "#f43f5e", axis: "y" },
  or:   { label: "订单",   color: "#22c55e", axis: "y1", int: true },
  sa:   { label: "销量",   color: "#a3e635", axis: "y1", int: true },
  ctr:  { label: "CTR",    color: "#a78bfa", axis: "y1", pct: true },
  cvr:  { label: "CVR",    color: "#f472b6", axis: "y1", pct: true },
  acos: { label: "ACOS",   color: "#f97316", axis: "y1", pct: true },
  cpc:  { label: "CPC",    color: "#0ea5e9", axis: "y1" },
};
const METRIC_KEYS = ["im", "cl", "sp", "or", "sa", "ctr", "cvr", "acos", "cpc"];
function fmtVal(metric, v) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  const meta = METRICS[metric] || {};
  if (meta.pct) return fmt(v, 2) + "%";
  if (meta.int) return fmt(v, 0);
  return fmt(v, 2);
}

/* ---------- 状态 ---------- */
const state = {
  product: null,
  m2: { word: null, match: "", mode: "single", metrics: new Set(["sp", "cpc", "acos"]),
        cmpMetric: "cpc", showZero: false },
  m3: { metric: "sp" },
  m4: { kind: "asin", target: null, metric: "sp" },
};

const prodSeries = () => DATA.series[state.product] || [];
const prodInfo = () => DATA.products.find((p) => p.c === state.product) || null;
const prodBuckets = () => { const p = prodInfo(); return p ? p.buckets : []; };
const ptsMap = (s) => { const m = new Map(); for (const p of s.pts) m.set(p.d, p); return m; };
const seriesOf = (k, t, m) => prodSeries().find((s) => s.k === k && s.t === t && (m === undefined || s.m === m));
function cum(s) {
  const a = { cl: 0, sp: 0, or: 0, sa: 0, im: 0, rev: 0 };
  for (const p of s.pts) {
    a.im += p.im || 0; a.cl += p.cl || 0; a.sp += p.sp || 0;
    a.or += p.or || 0; a.sa += p.sa || 0;
    a.rev += (p.acos && p.acos > 0) ? p.sp * 100 / p.acos
        : ((p.roas && p.roas > 0) ? p.sp * p.roas : 0);
  }
  a.cpc = a.cl > 0 ? a.sp / a.cl : null;
  a.acos = a.rev > 0 ? a.sp * 100 / a.rev : null;
  return a;
}

/* ---------- 图表 ---------- */
const chartCache = {};
function lineChart(canvasId, bucketIds, datasets, title) {
  const cv = $(canvasId);
  if (!cv) return;
  if (chartCache[canvasId]) { chartCache[canvasId].destroy(); delete chartCache[canvasId]; }
  const labels = bucketIds.map(bucketLabel);
  const hasY1 = datasets.some((d) => d.yAxisID === "y1");
  chartCache[canvasId] = new Chart(cv, {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "bottom", labels: { usePointStyle: true, boxWidth: 8 } },
        title: { display: !!title, text: title || "", font: { size: 13 } },
        tooltip: { callbacks: {
          title: (items) => {
            const lab = items && items[0] && items[0].label;
            const id = bucketIds.find((b) => bucketLabel(b) === lab);
            return id ? bucketTitle(id) : (lab || "");
          },
          label: (ctx) => ctx.dataset.label + "：" + fmtVal(ctx.dataset.metric, ctx.parsed.y),
        } },
      },
      scales: {
        x: { grid: { display: false }, title: { display: true, text: "周桶（周一~周日）" } },
        y: { beginAtZero: true, title: { display: true, text: "量值（左轴）" } },
        y1: Object.assign({ display: hasY1, position: "right", beginAtZero: true,
          grid: { drawOnChartArea: false }, title: { display: hasY1, text: "比率/计数（右轴）" } }),
      },
    },
  });
}
function ds(label, metric, ptsMap_, bucketIds, extra) {
  const meta = METRICS[metric];
  const data = bucketIds.map((d) => { const p = ptsMap_.get(d); return p ? p[metric] : null; });
  const n = data.filter((v) => v !== null).length;
  return Object.assign({
    label, data, metric,
    borderColor: meta.color, backgroundColor: meta.color,
    pointRadius: n <= 1 ? 4 : 2.5, borderWidth: 2, spanGaps: false,
    yAxisID: meta.axis,
  }, extra || {});
}

function metricChips(containerId, selectedSet, onToggle) {
  const box = $(containerId);
  if (!box) return;
  box.innerHTML = "";
  for (const key of METRIC_KEYS) {
    const chip = document.createElement("span");
    chip.className = "chip" + (selectedSet.has(key) ? " on" : " off");
    chip.textContent = METRICS[key].label;
    chip.onclick = () => { onToggle(key); };
    box.appendChild(chip);
  }
}
function radioChips(containerId, keys, current, onPick) {
  const box = $(containerId);
  if (!box) return;
  box.innerHTML = "";
  for (const key of keys) {
    const chip = document.createElement("span");
    chip.className = "chip" + (current === key ? " on" : "");
    chip.textContent = METRICS[key].label;
    chip.onclick = () => onPick(key);
    box.appendChild(chip);
  }
}

/* ---------- M1 产品概览 ---------- */
function renderM1() {
  const buckets = prodBuckets();
  const sums = new Map();
  let totSp = 0, totOr = 0, totIm = 0, totCl = 0, totRev = 0;
  const histKw = new Set(), histTg = new Set();
  for (const s of prodSeries()) {
    if (s.k === "keyword") histKw.add(s.t + "|" + s.m); else histTg.add(s.t);
    for (const p of s.pts) {
      let acc = sums.get(p.d);
      if (!acc) { acc = { im: 0, cl: 0, sp: 0, or: 0, rev: 0 }; sums.set(p.d, acc); }
      acc.im += p.im || 0; acc.cl += p.cl || 0; acc.sp += p.sp || 0; acc.or += p.or || 0;
      acc.rev += (p.acos && p.acos > 0) ? p.sp * 100 / p.acos
          : ((p.roas && p.roas > 0) ? p.sp * p.roas : 0);
    }
  }
  for (const [, acc] of sums) { totSp += acc.sp; totOr += acc.or; totIm += acc.im; totCl += acc.cl; totRev += acc.rev; }
  const firstB = buckets.length ? bucketTitle(buckets[0]) : "暂无";
  const lastB = buckets.length ? bucketTitle(buckets[buckets.length - 1]) : "暂无";
  const cards = [
    ["总花费", fmt(totSp), "全部期数合计"],
    ["总订单", fmt(totOr, 0), "全部期数合计"],
    ["平均 ACOS", totRev > 0 ? pct(totSp * 100 / totRev) : "—", "总花费 ÷ 总销售额"],
    ["平均 CTR", totIm > 0 ? pct(totCl * 100 / totIm) : "—", "总点击 ÷ 总展示"],
    ["平均 CVR", totCl > 0 ? pct(totOr * 100 / totCl) : "—", "总订单 ÷ 总点击"],
    ["历史关键词数", fmt(histKw.size, 0), "全期去重（词×匹配类型）"],
    ["历史定向数", fmt(histTg.size, 0), "全期去重（自动+ASIN+类目）"],
    ["覆盖期数", fmt(buckets.length, 0), buckets.length ? firstB + " ~ " + lastB : "暂无"],
  ];
  $("m1Cards").innerHTML = cards.map((c) =>
    '<div class="stat"><div class="label">' + esc(c[0]) + '</div><div class="value">' + c[1] +
    '</div><div class="sub">' + esc(c[2]) + "</div></div>").join("");
  if (!buckets.length) { $("m1ChartWrap").style.display = "none"; return; }
  $("m1ChartWrap").style.display = "";
  const spMap = new Map(), orMap = new Map(), acosMap = new Map();
  for (const b of buckets) {
    const acc = sums.get(b) || { sp: 0, or: 0, rev: 0 };
    spMap.set(b, acc.sp); orMap.set(b, acc.or);
    acosMap.set(b, acc.rev > 0 ? acc.sp * 100 / acc.rev : null);
  }
  lineChart("m1Chart", buckets, [
    ds("花费", "sp", spMap, buckets),
    ds("订单", "or", orMap, buckets),
    ds("ACOS", "acos", acosMap, buckets, { borderDash: [6, 4] }),
  ], state.product + " · 花费 / 订单 / ACOS 随周桶走势");
}

/* ---------- M2 关键词追踪 ---------- */
function kwRows() {
  return prodSeries().filter((s) => s.k === "keyword")
    .map((s) => Object.assign({ t: s.t, m: s.m, pts: s.pts }, cum(s)))
    .sort((a, b) => b.sp - a.sp || a.t.localeCompare(b.t));
}
function renderM2() {
  const word = state.m2.word;
  const all = kwRows();
  const visible = all.filter((r) => state.m2.showZero || r.cl > 0);
  const hiddenZero = all.length - visible.length;
  let html = '<div class="listmeta">' +
    '<input id="kwSearch" class="search" style="flex:1;min-width:180px;" placeholder="搜索关键词…">' +
    '<span class="chip' + (state.m2.showZero ? " on" : "") + '" id="m2ZeroChip">显示零点击词（' + hiddenZero + '）</span>' +
    '</div><div class="listmeta"><span class="cnt">共 ' + all.length + " 个关键词 · 累计有点击 " +
    (all.length - hiddenZero) + " 个" + (hiddenZero ? " · 已隐藏零点击 " + hiddenZero + " 个" : "") +
    '</span></div>';
  if (!all.length) { $("m2Body").innerHTML = '<div class="hint">该产品暂无关键词数据。</div>'; return; }
  html += '<div class="tablewrap"><table><thead><tr>' +
    '<th class="l" style="width:34px;">复制</th><th class="l">关键词</th><th class="l">匹配</th>' +
    '<th>累计CPC</th><th>累计点击</th><th>累计花费</th><th>累计订单</th><th>累计ACOS</th></tr></thead><tbody>';
  for (const r of visible) {
    const sel = word === r.t && state.m2.mode === "single" && state.m2.match === r.m ? " sel" : "";
    const z = r.cl <= 0 ? " zero" : "";
    html += '<tr class="row' + sel + z + '" data-w="' + esc(r.t) + '" data-m="' + esc(r.m) + '">' +
      '<td class="l"><button class="copybtn" data-w="' + esc(r.t) + '" title="复制关键词">📋</button></td>' +
      '<td class="l kw">' + esc(r.t) + '</td><td class="l"><span class="mtag">' + esc(r.m) + "</span></td>" +
      "<td>" + fmt(r.cpc) + "</td><td>" + fmt(r.cl, 0) + "</td><td>" + fmt(r.sp) +
      "</td><td>" + fmt(r.or, 0) + "</td><td>" + pct(r.acos) + "</td></tr>";
  }
  html += "</tbody></table></div>";
  $("m2Body").innerHTML = html;
  $("m2ZeroChip").onclick = () => { state.m2.showZero = !state.m2.showZero; renderM2(); };
  $("kwSearch").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    document.querySelectorAll("#m2Body tbody tr").forEach((tr) => {
      tr.style.display = tr.getAttribute("data-w").toLowerCase().indexOf(q) >= 0 ? "" : "none";
    });
  });
  renderM2Chart();
}
function m2Matches() {
  return prodSeries().filter((s) => s.k === "keyword" && s.t === state.m2.word)
    .map((s) => s.m).sort();
}
function renderM2Chart() {
  const word = state.m2.word;
  const box = $("m2ChartWrap");
  if (!word) {
    box.innerHTML = '<div class="hint">点击左侧关键词查看跨期折线（CPC = 累计花费 ÷ 累计点击，按周桶计算）。</div>';
    return;
  }
  const matches = m2Matches();
  let chips = matches.map((m) => '<span class="chip' + (state.m2.mode === "single" && state.m2.match === m ? " on" : "") +
    '" data-m="' + esc(m) + '">' + esc(m) + "</span>").join("");
  if (matches.length >= 2) {
    chips += '<span class="chip' + (state.m2.mode === "compare" ? " on" : "") + '" data-m="__CMP__">对比匹配类型</span>';
  }
  const cmpSel = state.m2.mode === "compare"
    ? '<select id="m2CmpMetric" class="metric">' + METRIC_KEYS.map((k) =>
        '<option value="' + k + '"' + (state.m2.cmpMetric === k ? " selected" : "") + ">" + METRICS[k].label + "</option>").join("") + "</select>"
    : "";
  let inner = '<div class="chips" id="m2MatchChips">' + chips + "</div>" + cmpSel +
    '<div class="chips" id="m2MetricChips"></div><div class="chartbox"><canvas id="m2Chart"></canvas></div>';
  box.innerHTML = inner;
  if (state.m2.mode === "compare") {
    $("m2MetricChips").style.display = "none";
    $("m2CmpMetric").onchange = (e) => { state.m2.cmpMetric = e.target.value; renderM2Chart(); };
    $("m2MatchChips").querySelectorAll(".chip[data-m]").forEach((c) => {
      c.onclick = () => {
        const m = c.getAttribute("data-m");
        if (m === "__CMP__") return;
        state.m2.mode = "single"; state.m2.match = m; renderM2Chart();
      };
    });
  } else {
    $("m2MetricChips").style.display = "";
    metricChips("m2MetricChips", state.m2.metrics, (k) => {
      if (state.m2.metrics.has(k)) { state.m2.metrics.delete(k); if (!state.m2.metrics.size) state.m2.metrics.add(k); }
      else state.m2.metrics.add(k);
      renderM2Chart();
    });
    $("m2MatchChips").querySelectorAll(".chip[data-m]").forEach((c) => {
      c.onclick = () => {
        const m = c.getAttribute("data-m");
        if (m === "__CMP__") { state.m2.mode = "compare"; renderM2Chart(); return; }
        state.m2.mode = "single"; state.m2.match = m; renderM2Chart();
      };
    });
  }
  const buckets = prodBuckets();
  if (!buckets.length) { $("m2Chart").parentElement.innerHTML = '<div class="hint">暂无周期数据。</div>'; return; }
  if (state.m2.mode === "compare") {
    const key = state.m2.cmpMetric;
    const sets = matches.map((m) => {
      const s = seriesOf("keyword", word, m);
      return ds(esc(m), key, ptsMap(s), buckets, { borderColor: MATCH_COLORS[m] || undefined, backgroundColor: MATCH_COLORS[m] || undefined });
    });
    lineChart("m2Chart", buckets, sets, esc(word) + " · " + METRICS[key].label + " 各匹配类型对比");
  } else {
    const s = seriesOf("keyword", word, state.m2.match);
    if (!s) { $("m2Chart").parentElement.innerHTML = '<div class="hint">该词在「' + esc(state.m2.match) + '」匹配下无数据。</div>'; return; }
    const pm = ptsMap(s);
    const sets = [];
    state.m2.metrics.forEach((k) => sets.push(ds(METRICS[k].label, k, pm, buckets)));
    lineChart("m2Chart", buckets, sets, esc(word) + " · " + esc(state.m2.match) + "（指标可点击图例开关）");
  }
}

/* ---------- M3 自动广告 ---------- */
function m3Agg() {
  const types = ["close-match", "loose-match", "substitutes", "complements"];
  const out = {};
  let totalSp = 0;
  for (const tp of types) {
    const acc = new Map();
    let sp = 0, rev = 0;
    for (const s of prodSeries()) {
      if (s.k !== "auto" || s.m !== tp) continue;
      for (const p of s.pts) {
        let a = acc.get(p.d);
        if (!a) { a = { sp: 0, or: 0, cl: 0, rev: 0 }; acc.set(p.d, a); }
        a.sp += p.sp || 0; a.or += p.or || 0; a.cl += p.cl || 0;
        a.rev += (p.acos && p.acos > 0) ? p.sp * 100 / p.acos
            : ((p.roas && p.roas > 0) ? p.sp * p.roas : 0);
      }
    }
    for (const [, a] of acc) { sp += a.sp; rev += a.rev; }
    totalSp += sp;
    out[tp] = { acc, sp, rev, acos: rev > 0 ? sp * 100 / rev : null };
  }
  out.totalSp = totalSp;
  return out;
}
function renderM3() {
  const agg = m3Agg();
  const types = ["close-match", "loose-match", "substitutes", "complements"];
  const cards = types.map((tp) => {
    const a = agg[tp];
    const share = agg.totalSp > 0 ? a.sp * 100 / agg.totalSp : 0;
    return '<div class="stat"><div class="label">' + esc(AUTO_LABELS[tp]) + "（" + esc(tp) + '）</div>' +
      '<div class="value">' + fmt(a.sp) + '</div><div class="sub">花费占比 ' + fmt(share, 1) +
      "% · ACOS " + pct(a.acos) + "</div></div>";
  }).join("");
  $("m3Cards").innerHTML = cards;
  radioChips("m3MetricChips", ["sp", "or", "cl", "acos", "cpc"], state.m3.metric, (k) => { state.m3.metric = k; renderM3(); });
  const buckets = prodBuckets();
  if (!buckets.length) { $("m3ChartWrap").style.display = "none"; return; }
  $("m3ChartWrap").style.display = "";
  const sets = types.map((tp) => {
    const m = new Map();
    agg[tp].acc.forEach((a, d) => { m.set(d, a); });
    return ds(AUTO_LABELS[tp], state.m3.metric, m, buckets, { borderColor: AUTO_COLORS[tp], backgroundColor: AUTO_COLORS[tp] });
  });
  lineChart("m3Chart", buckets, sets, "自动广告四类 · " + METRICS[state.m3.metric].label + " 对比");
}

/* ---------- M4 商品定向 ---------- */
function tgRows(kind) {
  return prodSeries().filter((s) => s.k === kind)
    .map((s) => Object.assign({ t: s.t, m: s.m, pts: s.pts }, cum(s)))
    .sort((a, b) => b.sp - a.sp || a.t.localeCompare(b.t));
}
function asinCode(t) {
  const m = (t || "").match(/B0[A-Z0-9]{8}/i);
  return m ? m[0].toUpperCase() : t;
}
function tgDisplay(t, kind) {
  return kind === "asin" ? asinCode(t) : t;
}
function renderM4() {
  const kinds = ["asin", "category"].filter((k) => prodSeries().some((s) => s.k === k));
  if (prodSeries().some((s) => s.k === "other")) kinds.push("other");
  const sel = state.m4.kind;
  if (kinds.length && kinds.indexOf(sel) < 0) state.m4.kind = kinds[0];
  let chips = "";
  for (const k of kinds) {
    chips += '<span class="chip' + (sel === k ? " on" : "") + '" data-k="' + k + '">' + esc(KIND_LABELS[k]) + "</span>";
  }
  const rows = tgRows(sel);
  const cur = state.m4.target;
  let inner = '<div class="chips" id="m4KindChips">' + chips + "</div>";
  if (!kinds.length) {
    inner += '<div class="hint">该产品暂无商品定向数据。</div>';
    $("m4Body").innerHTML = inner;
    return;
  }
  if (!rows.length) { inner += '<div class="hint">' + esc(KIND_LABELS[sel]) + "暂无数据。</div>"; $("m4Body").innerHTML = inner; return; }
  let table = '<div class="tablewrap"><table><thead><tr><th class="l">定向目标</th><th>累计CPC</th>' +
    '<th>累计点击</th><th>累计花费</th><th>累计订单</th><th>累计ACOS</th></tr></thead><tbody>';
  for (const r of rows) {
    table += '<tr class="row' + (cur === r.t ? " sel" : "") + '" data-t="' + esc(r.t) + '">' +
      '<td class="l kw" title="' + esc(r.t) + '">' + esc(tgDisplay(r.t, sel)) + "</td>" +
      "<td>" + fmt(r.cpc) + "</td><td>" + fmt(r.cl, 0) + "</td><td>" + fmt(r.sp) +
      "</td><td>" + fmt(r.or, 0) + "</td><td>" + pct(r.acos) + "</td></tr>";
  }
  table += "</tbody></table></div>";
  inner += '<div class="note">' + (sel === "category" ? '类目表达式完整显示（如 category="Women\\'s Pajama Sets"）。' : "ASIN 定向目标。") + "</div>" + table +
    '<div class="chips" id="m4MetricChips"></div><div class="chartbox"><canvas id="m4Chart"></canvas></div>';
  $("m4Body").innerHTML = inner;
  $("m4KindChips").querySelectorAll(".chip[data-k]").forEach((c) => {
    c.onclick = () => { state.m4.kind = c.getAttribute("data-k"); state.m4.target = null; renderM4(); };
  });
  radioChips("m4MetricChips", ["sp", "or", "cl", "acos", "cpc", "ctr", "cvr"], state.m4.metric, (k) => { state.m4.metric = k; renderM4(); });
  if (!cur) {
    $("m4Chart").parentElement.innerHTML = '<div class="hint">点击上方定向目标查看跨期折线。</div>';
    return;
  }
  const s = seriesOf(sel, cur);
  if (!s) { $("m4Chart").parentElement.innerHTML = '<div class="hint">该目标暂无数据。</div>'; return; }
  const buckets = prodBuckets();
  lineChart("m4Chart", buckets,
    [ds(METRICS[state.m4.metric].label, state.m4.metric, ptsMap(s), buckets)],
    esc(tgDisplay(cur, sel)) + " · " + METRICS[state.m4.metric].label + " 随周桶变化");
}

/* ---------- 通用渲染 ---------- */
const RENDER = { m1: renderM1, m2: renderM2, m3: renderM3, m4: renderM4 };
function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === tab));
  document.querySelectorAll("section.panel").forEach((p) => p.classList.toggle("active", p.id === tab));
  RENDER[tab]();
}
function switchProduct(code) {
  state.product = code;
  state.m2 = { word: null, match: "", mode: "single", metrics: new Set(["sp", "cpc", "acos"]),
               cmpMetric: "cpc", showZero: false };
  state.m3 = { metric: "sp" };
  state.m4 = { kind: "asin", target: null, metric: "sp" };
  RENDER[state.tab]();
}

/* ---------- 复制（一键复制关键词） ---------- */
function legacyCopy(text, done, fail) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  if (ok) done(); else fail();
}
function copyText(text, done, fail) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, () => legacyCopy(text, done, fail));
  } else {
    legacyCopy(text, done, fail);
  }
}

/* ---------- 初始化 ---------- */
function init() {
  const selBox = $("productSel");
  if (!DATA.products.length) {
    $("app").style.display = "none";
    $("emptyState").style.display = "";
    return;
  }
  let def = DATA.products[0];
  for (const p of DATA.products) if (p.total_spend > def.total_spend) def = p;
  DATA.products.forEach((p) => {
    const o = document.createElement("option");
    o.value = p.c;
    o.textContent = p.c + "（花费 " + fmt(p.total_spend) + "）";
    selBox.appendChild(o);
  });
  selBox.value = def.c;
  selBox.onchange = (e) => switchProduct(e.target.value);
  state.product = def.c;
  const firstB = DATA.buckets.length ? bucketTitle(DATA.buckets[0]) : "";
  const lastB = DATA.buckets.length ? bucketTitle(DATA.buckets[DATA.buckets.length - 1]) : "";
  $("meta").textContent = "生成时间：" + esc(DATA.generated_at) + " ｜ 产品数：" + DATA.products.length +
    " ｜ 数据期数（周桶）：" + DATA.buckets.length + (DATA.buckets.length ? "（" + firstB + " ~ " + lastB + "）" : "");
  document.querySelectorAll(".tabs button").forEach((b) => {
    b.onclick = () => switchTab(b.getAttribute("data-tab"));
  });
  /* 委托监听只绑定一次（容器在重渲染中保持不变，避免重复叠加） */
  $("m2Body").addEventListener("click", (e) => {
    const btn = e.target.closest("button.copybtn");
    if (btn) {
      const w = btn.getAttribute("data-w");
      btn.textContent = "✓";
      btn.classList.add("done");
      copyText(w, () => {}, () => {
        btn.textContent = "✗";
        btn.classList.remove("done");
        console.warn("复制失败：" + w);
      });
      setTimeout(() => { btn.textContent = "📋"; btn.classList.remove("done"); }, 1200);
      return;
    }
    const tr = e.target.closest("tr[data-w]");
    if (!tr) return;
    state.m2.word = tr.getAttribute("data-w");
    state.m2.match = tr.getAttribute("data-m");
    state.m2.mode = "single";
    renderM2();
  });
  $("m4Body").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-t]");
    if (!tr) return;
    state.m4.target = tr.getAttribute("data-t");
    renderM4();
  });
  switchTab("m1");
}
document.addEventListener("DOMContentLoaded", init);
"""

_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>广告复盘看板（关键词资产库）</title>
<style>
__CSS__
</style>
</head>
<body>
<div id="app">
<header>
  <h1>📊 广告复盘看板 <span style="font-size:12px;color:#94a3b8;">关键词资产库 · 跨期追踪（周桶口径）</span></h1>
  <div class="toprow">
    <label>产品：<select id="productSel"></select></label>
    <span class="meta" id="meta"></span>
  </div>
  <nav class="tabs">
    <button data-tab="m1" class="active">① 产品概览</button>
    <button data-tab="m2">② 关键词追踪</button>
    <button data-tab="m3">③ 自动广告</button>
    <button data-tab="m4">④ 商品定向</button>
  </nav>
</header>
<main>
  <section class="panel" id="m1">
    <div class="card"><h2>产品汇总卡片</h2><div class="grid" id="m1Cards"></div></div>
    <div class="card" id="m1ChartWrap"><h2>总览折线</h2><div class="chartbox"><canvas id="m1Chart"></canvas></div></div>
  </section>
  <section class="panel" id="m2">
    <div class="card"><h2>关键词追踪</h2>
      <div class="split">
        <div id="m2Body"></div>
        <div id="m2ChartWrap"></div>
      </div>
    </div>
  </section>
  <section class="panel" id="m3">
    <div class="card"><h2>自动广告四类对比</h2><div class="grid" id="m3Cards"></div></div>
    <div class="card" id="m3ChartWrap"><div class="chips" id="m3MetricChips"></div>
      <div class="chartbox"><canvas id="m3Chart"></canvas></div></div>
  </section>
  <section class="panel" id="m4">
    <div class="card"><h2>商品定向追踪（ASIN / 类目）</h2><div id="m4Body"></div></div>
  </section>
</main>
<footer>数据来源：__DB_SOURCE__ ｜ 生成时间：__GEN_TIME__ ｜ 离线单文件看板 · 双击浏览器打开 ｜ CPC = 聚合花费 ÷ 聚合点击（计算值）</footer>
</div>
<div id="emptyState" class="empty" style="display:none;">
  <h2>词库暂无数据</h2>
  <p>看板读取 data/keyword_ledger.db，目前库中还没有任何期数的数据。<br>
  请先运行标记工具并选择「录入词库」（或加 --save 参数），<br>
  或用 --backfill 回填 backfill/ 文件夹里的历史报表，再重新生成看板（--dashboard）。</p>
</div>
<script>
__CHARTJS__
</script>
<script>
__JS__
</script>
</body>
</html>
"""


def build_html(payload):
    """payload → 完整单文件 HTML 文本。"""
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data_json = data_json.replace("</", "<\\/")  # 防止 </script 提前闭合
    return (
        _TEMPLATE.replace("__CSS__", _CSS)
        .replace("__CHARTJS__", CHART_JS)
        .replace("__JS__", _JS.replace("__DATA__", data_json))
        .replace("__GEN_TIME__", payload["generated_at"])
        .replace("__DB_SOURCE__", payload["source"])
    )


def generate_dashboard(ledger_path, output_dir):
    """读词库生成看板 output/dashboard_YYYYMMDD.html，返回输出路径。
    词库不存在/无表时生成空态看板（不抛错）。"""
    conn = sqlite3.connect(str(ledger_path))
    try:
        payload = fetch_payload(conn)
    finally:
        conn.close()
    html = build_html(payload)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / ("dashboard_%s.html" % datetime.now().strftime("%Y%m%d"))
    out_path.write_text(html, encoding="utf-8")
    return out_path
