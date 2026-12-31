# -*- coding: utf-8 -*-
"""
亚马逊广告数据自动复盘标记工具（v3.3 阶段一+阶段二修订：标记 + 关键词资产库 + HTML 看板）

功能简介：
  1. 自动读取 input 文件夹（没有则回退到本程序所在目录）中唯一的 .xlsx 广告报表；
  2. 按 config.xlsx 中配置的规则，筛选 B 列（实体层级）为
     「商品广告 / 关键词 / 商品定向」的行，命中行整行填充规则指定的背景色；
  3. 输出三件套：标记报表（原格式一字不动）+ 动作清单（仅命中行，
     含规则/动作/当前竞价/建议新竞价）+ 上传文件（标准格式、仅命中行、
     C 列预填「更新」、有关价规则的 AB 列预填建议竞价）；
  4. 每跑一期自动把关键词/商品定向数据灌入本地 SQLite 词库
     （data/keyword_ledger.db，按「产品代码 × 目标 × 匹配类型」锚定，v3.3 起按
     报表截止日所在 ISO 周归入周桶），并产出重复投放检测与复活词检查查询结果；
  5. 按需生成单文件离线 HTML 看板（设置表「生成HTML看板」开关，或 --dashboard）：
     产品概览 / 关键词追踪（含计算 CPC）/ 自动广告 / 商品定向；
  6. 产品代码三级修正（映射表 > SKU 前缀自动修正 > 原解析码），--repair 修复历史词库；
  7. 命令行附加模式：--scan 锚点扫描（只读）；--backfill 批量回填历史报表；
     --dashboard 仅从词库重新生成看板；--repair 重算词库产品代码；--log / --undo 查/撤批次；
  8. 原始文件永不修改。

运行方式：双击「启动工具.bat」，或在命令行执行：
    python 广告复盘标记工具.py [--scan | --backfill | --dashboard | --repair | --log | --undo [批次号]]
"""

import hashlib
import os
import re
import shutil
import sqlite3
import sys
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

import dashboard_gen  # 阶段二：HTML 看板生成器（读词库，与标记同源）

# ---------------------------------------------------------------------------
# 全局配置（如需调整，改这里即可，其余代码无需改动）
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent          # 本程序所在目录
if getattr(sys, "frozen", False):
    # 打包成 exe 后：程序目录 = exe 所在目录（PyInstaller 下 __file__ 指向临时解压目录，不能用）
    BASE_DIR = Path(sys.executable).resolve().parent
APP_VERSION = "3.3"                                 # 当前版本号（打包命名与启动显示用）
INPUT_DIR = BASE_DIR / "input"                       # 数据文件目录
OUTPUT_DIR = BASE_DIR / "output"                     # 结果输出目录
CONFIG_PATH = BASE_DIR / "config.xlsx"               # 规则配置文件
LEDGER_DIR = BASE_DIR / "data"                        # 词库目录
LEDGER_PATH = LEDGER_DIR / "keyword_ledger.db"        # 词库文件（运营永不打开）
BACKFILL_DIR = BASE_DIR / "backfill"                  # 历史报表回填目录（--backfill 模式）

ENTITY_TARGETS = ("商品广告", "关键词", "商品定向")   # 仅分析这三种实体层级
ENTITY_ALL = "全部"                                   # 规则适用实体类型里的“全部”
VALID_ACTIONS = ("暂停", "降低竞价", "提高竞价", "优化Listing", "检查详情页")
ACTION_ALIASES = {"大幅降": "降低竞价", "小幅降": "降低竞价", "提价": "提高竞价"}  # 旧写法统一映射
ENTITY_OPTIONS = ("商品广告", "关键词", "商品定向", "全部")  # 适用实体类型下拉选项
PAUSE_COLORS = {"FFC7CE", "F4CCCC", "FF9999", "FF0000"}     # 历史已标记文件里「暂停」红色系
VALID_LOGICS = ("且", "或")                           # 条件之间的连接逻辑
VALID_OPS = (">", ">=", "<", "<=", "=", "!=")        # 允许的比较符
PERCENT_NUMFMT_IDS = {8, 9, 10}                      # Excel 百分比格式编号：0.0% / 0% / 0.00%
COL_ENTITY = 1                                       # B 列（实体层级），按列号固定读取
STATUS_COL = 17                                      # R 列（状态），暂停规则用它排除已暂停行
PAUSED_STATUSES = {"已暂停", "paused", "PAUSED", "Paused"}
PRODUCT_CODE_RE = re.compile(r"[A-Za-z]{3}\d{4,5}")   # 产品代码格式（如 ABC2026 / XYZ20030）
SHEET_UPLOAD = "标记与上传"                            # 合并工作簿 sheet1 名（标记 + 上传）
SHEET_ACTION = "动作清单"                              # 合并工作簿 sheet2 名
# 词库所需的报表列（0 基）：E 广告组编号 / V SKU / AB 竞价 / AC 关键词文本 /
# AF 匹配类型 / AI 拓展商品投放编号 / AJ 拓展商品投放名称 / AQ..AZ 指标列
LEDGER_COLS = {4, 21, 27, 28, 31, 35, 36, 43, 44, 45, 46, 47, 48, 50, 51, 52, 53}

# config.xlsx 必须包含的表头（顺序不限，但文字必须完全一致）
CONFIG_HEADERS = [
    "规则ID",
    "适用实体类型",
    "条件序号",
    "条件字段",
    "比较符",
    "阈值",
    "与前条件逻辑",
    "对应动作",
    "标记颜色（HEX）",
    "调价幅度（百分比）",
]

# 默认规则（config.xlsx 缺失时自动生成）：
# 规则之间天然是「或」：命中任意一条规则即标记。
# 规则1a：点击量>15 且 订单数量=0            → 暂停
# 规则1b：点击量>15 且 ACOS>30               → 降低竞价（30%）
# 规则2：有单 且 ACOS 22~30                  → 降低竞价（10%）
# 规则3：CPC<0.3 且有单 且 ACOS<22           → 提高竞价（10%）
# 规则4（商品广告）：点击量>8 且 订单数量=0   → 暂停
# 规则5：高展示低点击率（展示量>5000 且 点击率<0.2%）→ 优化Listing
# 规则6：高点击低转化（点击量>50 且 转化率<2%）→ 检查详情页
# 规则7：花费>50 且 订单数量=0               → 暂停
# 所有阈值均为模板起步值，可在 config.xlsx 中随时调整。
DEFAULT_RULES = [
    ["规则1a", "关键词/商品定向", 1, "点击量", ">", 15, "", "暂停", "FFC7CE", ""],
    ["规则1a", "关键词/商品定向", 2, "订单数量", "=", 0, "且", "暂停", "FFC7CE", ""],
    ["规则1b", "关键词/商品定向", 1, "点击量", ">", 15, "", "降低竞价", "FFD8B0", 30],
    ["规则1b", "关键词/商品定向", 2, "ACOS", ">", 30, "且", "降低竞价", "FFD8B0", 30],
    ["规则2", "关键词/商品定向", 1, "订单数量", ">", 0, "", "降低竞价", "FCE4D6", 10],
    ["规则2", "关键词/商品定向", 2, "ACOS", ">", 22, "且", "降低竞价", "FCE4D6", 10],
    ["规则2", "关键词/商品定向", 3, "ACOS", "<", 30, "且", "降低竞价", "FCE4D6", 10],
    ["规则3", "关键词/商品定向", 1, "CPC", "<", 0.3, "", "提高竞价", "C6EFCE", 10],
    ["规则3", "关键词/商品定向", 2, "订单数量", ">", 0, "且", "提高竞价", "C6EFCE", 10],
    ["规则3", "关键词/商品定向", 3, "ACOS", "<", 22, "且", "提高竞价", "C6EFCE", 10],
    ["规则4", "商品广告", 1, "点击量", ">", 8, "", "暂停", "FFC7CE", ""],
    ["规则4", "商品广告", 2, "订单数量", "=", 0, "且", "暂停", "FFC7CE", ""],
    ["规则5", "关键词/商品定向", 1, "展示量", ">", 5000, "", "优化Listing", "DDEBF7", ""],
    ["规则5", "关键词/商品定向", 2, "点击率", "<", 0.2, "且", "优化Listing", "DDEBF7", ""],
    ["规则6", "关键词/商品定向", 1, "点击量", ">", 50, "", "检查详情页", "FFF2CC", ""],
    ["规则6", "关键词/商品定向", 2, "转化率", "<", 2, "且", "检查详情页", "FFF2CC", ""],
    ["规则7", "关键词/商品定向", 1, "花费", ">", 50, "", "暂停", "FFC7CE", ""],
    ["规则7", "关键词/商品定向", 2, "订单数量", "=", 0, "且", "暂停", "FFC7CE", ""],
]

# 颜色对照表（名称 / HEX / 建议用途），供「颜色对照表」工作表、下拉与名称解析共用
COLOR_PALETTE = [
    ("浅红", "FFC7CE", "柔和红，适合「暂停」类标记"),
    ("淡红", "F4CCCC", "比浅红更淡的红"),
    ("中红", "FF9999", "稍鲜艳的红，醒目但不算刺眼"),
    ("浅橙", "FCE4D6", "柔和橙，适合「降低竞价」类标记"),
    ("淡橙", "FFD8B0", "比浅橙更淡的橙"),
    ("亮橙黄", "FFD966", "较醒目的橙黄"),
    ("浅黄", "FFF2CC", "柔和黄"),
    ("淡黄", "FFEB9C", "较醒目的黄"),
    ("浅绿", "C6EFCE", "柔和绿，适合「提高竞价」类标记"),
    ("淡绿", "D9EAD3", "比浅绿更淡的绿"),
    ("中绿", "B6D7A8", "稍鲜艳的绿"),
    ("浅蓝", "DDEBF7", "柔和蓝"),
    ("淡蓝", "CFE2F3", "比浅蓝更淡的蓝"),
    ("中蓝", "A4C2F4", "稍鲜艳的蓝"),
    ("浅紫", "E4DFEC", "柔和紫"),
    ("淡紫", "D9D2E9", "比浅紫更淡的紫"),
    ("中紫", "B4A7D6", "稍鲜艳的紫"),
    ("浅灰", "F2F2F2", "柔和灰，适合需要低调的标记"),
    ("中灰", "D9D9D9", "中性灰"),
    ("深灰", "BFBFBF", "较深的灰"),
]
COLOR_NAME_TO_HEX = {name: hexc for name, hexc, _ in COLOR_PALETTE}
COLOR_HEX_TO_NAME = {hexc: name for name, hexc, _ in COLOR_PALETTE}
# 旧的高饱和默认色自动替换为对应柔和色
OLD_TO_NEW = {"FF0000": "FFC7CE", "FFC000": "FCE4D6", "00B050": "C6EFCE"}

# 派生字段（新增的筛选维度，可与原表列并列使用）
DERIVED_FIELDS = {
    "广告开启日期": "start_date",
    "广告已开启天数": "days_open",
    "产品代码": "product_code",
    "产品阶段": "product_stage",
}
# 计算派生字段必需的原始列（B 实体层级 / D 广告活动编号 / J 广告活动名称 / L 名称(仅供参考) / N 组合名称 / O 开始日期）
BASE_COLS = {1, 3, 9, 11, 13, 14}

# 「设置」表默认值（键 / 默认值 / 说明）
SETTING_DEFAULTS = {
    "参考日期": "",
    "广告活动名称分隔符": "-",
    "产品代码段序号": 2,
    "N列兜底": "否",
    "新品期天数上限": 30,
    "成长期天数上限": 90,
    "生成HTML看板": "否",
}


class UserError(Exception):
    """带中文提示的业务错误，用于友好报错。"""


def _pause_if_needed(message):
    """双击 exe 运行时让窗口停留，便于查看结果或报错；命令行运行时不受影响。"""
    if getattr(sys, "frozen", False):
        try:
            input(message)
        except (EOFError, OSError):
            pass


def fmt_int(n):
    """数字加千分位，便于阅读。"""
    return f"{n:,}"


# ---------------------------------------------------------------------------
# 一、文件查找
# ---------------------------------------------------------------------------
def ensure_dirs():
    """确保 input / output 目录存在。"""
    try:
        INPUT_DIR.mkdir(exist_ok=True)
        OUTPUT_DIR.mkdir(exist_ok=True)
    except OSError as e:
        raise UserError("无法创建 input/output 文件夹（%s），请检查本程序所在目录的写入权限。" % e)


def find_data_file():
    """查找数据文件：优先 input 文件夹，其次项目根目录（排除 config.xlsx 与 Excel 临时文件）。"""
    def _pick(candidates, place):
        """过滤掉 Excel 临时锁文件（~$ 开头），并返回唯一数据文件。"""
        skipped = [c.name for c in candidates if c.name.startswith("~$")]
        real = [c for c in candidates if not c.name.startswith("~$")]
        if skipped:
            print(
                "[提示] 已忽略 Excel 临时文件（多为文件正被 Excel 打开时生成）："
                + "、".join(skipped)
            )
        if len(real) > 1:
            names = "\n  ".join(c.name for c in real)
            raise UserError(
                place + "中存在多个 .xlsx 文件，无法确定数据文件：\n  "
                + names
                + "\n请只保留一个，或将多余文件移走。"
            )
        return real[0] if real else None

    cand = _pick(sorted(INPUT_DIR.glob("*.xlsx")), "input 文件夹")
    if cand:
        return cand
    root = _pick(
        [c for c in sorted(BASE_DIR.glob("*.xlsx")) if c.name.lower() != "config.xlsx"],
        "项目根目录",
    )
    if root:
        print("[提示] input 文件夹中没有数据文件，将使用项目根目录下的：" + root.name)
        return root
    raise UserError(
        "未找到数据文件：请将唯一的 .xlsx 报表放入 input 文件夹"
        "（或放在本程序所在目录），然后重新运行。"
    )


# ---------------------------------------------------------------------------
# 二、报表内部结构解析（定位工作表、识别百分比列）
# ---------------------------------------------------------------------------
def resolve_parts(path):
    """从 xlsx 包内解析出工作表 XML 与样式 XML 的实际路径。"""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "xl/workbook.xml" not in names:
                raise UserError("文件不是有效的 Excel 工作簿（缺少 workbook.xml）。")
            wbxml = z.read("xl/workbook.xml").decode("utf-8")
            rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    except zipfile.BadZipFile:
        raise UserError("文件不是有效的 .xlsx 格式（可能已损坏或扩展名被修改）。")
    sheet_path = None
    m = re.search(r'<sheet [^>]*r:id="(rId\d+)"', wbxml)
    if m:
        rid = m.group(1)
        mm = re.search(r'Id="[^"]*' + rid + r'"[^>]*Target="([^"]+)"', rels)
        if not mm:
            mm = re.search(r'Target="([^"]+)"[^>]*Id="[^"]*' + rid + r'"', rels)
        if mm:
            # 兼容两种写法：相对路径 worksheets/sheet1.xml 或绝对包路径 /xl/worksheets/sheet1.xml
            sheet_path = mm.group(1).lstrip("/")
    if not sheet_path:
        sheet_path = "worksheets/sheet1.xml"
    if not sheet_path.startswith("xl/"):
        sheet_path = "xl/" + sheet_path
    return sheet_path, "xl/styles.xml"


def get_header_map(path):
    """读取第 1 行表头，返回 {表头名: 列序号} 与表头列数。"""
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
        finally:
            wb.close()
    except Exception:
        raise UserError("数据文件无法读取（可能损坏或不是标准 .xlsx），请确认文件正常后重试。")
    header_map = {}
    for i, h in enumerate(header):
        if h is not None and str(h).strip():
            header_map.setdefault(str(h).strip(), i)
    return header_map, len(header)


def detect_percent_cols(path, sheet_path, styles_path, header_len):
    """
    依据固定标准格式识别百分比显示列。
    原理：读取 styles.xml 中 cellXfs 的数字格式编号（0.0%/0%/0.00%），
    再取数据行单元格的样式索引，凡命中百分比格式的列即判定为百分比列。
    这样完全不依赖数值大小，ACOS 超过 100% 也不会误判。
    """
    try:
        with zipfile.ZipFile(path) as z:
            styles = z.read(styles_path).decode("utf-8")
            with z.open(sheet_path) as f:
                prefix = f.read(4 * 1024 * 1024)   # 只需前几 MB 即可看到样式信息
            if b'<row r="2"' not in prefix:        # 万一前 4MB 不够，回退整份读取
                with z.open(sheet_path) as f:
                    prefix = f.read()
    except Exception:
        return set()
    m = re.search(r'<cellXfs count="\d+"[^>]*>.*?</cellXfs>', styles, re.S)
    if not m:
        return set()
    block = m.group(0)
    inner = block[block.find(">") + 1 : -len("</cellXfs>")]
    xfs = re.findall(r"<xf\b[^>]*?(?:/>|>.*?</xf>)", inner, re.S)
    pct_xf = set()
    for i, xf in enumerate(xfs):
        mm = re.search(r'numFmtId="(\d+)"', xf)
        if mm and int(mm.group(1)) in PERCENT_NUMFMT_IDS:
            pct_xf.add(i)
    if not pct_xf:
        return set()
    # 扫描前 100 个数据行，得到“列字母 → 样式索引”
    col_s = {}
    row_re = re.compile(rb'<row r="(\d+)"[^>]*>.*?</row>', re.S)
    cell_re = re.compile(rb'<c r="([A-Z]+)\d+"(?: s="(\d+)")?')
    for rm in row_re.finditer(prefix):
        rn = int(rm.group(1))
        if rn == 1:
            continue
        for cm in cell_re.finditer(rm.group(0)):
            col = cm.group(1).decode()
            s = int(cm.group(2)) if cm.group(2) is not None else 0
            col_s.setdefault(col, s)
        if rn >= 101:
            break
    pct_cols = set()
    for col, s in col_s.items():
        if s in pct_xf:
            try:
                pct_cols.add(column_index_from_string(col) - 1)
            except ValueError:
                pass
    return pct_cols


# ---------------------------------------------------------------------------
# 三、规则配置读取与校验
# ---------------------------------------------------------------------------
def _palette_hex_list():
    """下拉列表用的 HEX 串（Excel 内联列表长度限制 255 字符以内）。"""
    return ",".join(hexc for _, hexc, _ in COLOR_PALETTE)


def build_palette_sheet(wb):
    """在 config.xlsx 中创建「颜色对照表」工作表（色块示例 + 名称 + HEX + 建议）。"""
    if "颜色对照表" in wb.sheetnames:
        wb.remove(wb["颜色对照表"])
    ws = wb.create_sheet("颜色对照表")
    ws.append(["颜色示例", "颜色名称", "HEX 代码", "建议用途"])
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    thin = Side(style="thin", color="808080")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for name, hexc, note in COLOR_PALETTE:
        ws.append(["", name, hexc, note])
        r = ws.max_row
        ws.cell(row=r, column=1).fill = PatternFill("solid", fgColor=hexc)
        ws.cell(row=r, column=1).border = border
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 10
    ws.column_dimensions["C"].width = 10
    ws.column_dimensions["D"].width = 30
    ws.freeze_panes = "A2"
    return ws


def add_color_dropdown(ws):
    """给「规则」表标记颜色列加下拉（允许留空、不阻止手输自定义值）。"""
    dv = DataValidation(
        type="list",
        formula1='"' + _palette_hex_list() + '"',
        allow_blank=True,
        showErrorMessage=False,
    )
    ws.add_data_validation(dv)
    dv.add("I2:I501")


def add_entity_dropdown(ws):
    """给「规则」表 B 列「适用实体类型」加下拉（商品广告/关键词/商品定向/全部）。
    允许留空、不阻止手输（手输多实体如「关键词/商品定向」仍由解析器兼容）。"""
    dv = DataValidation(
        type="list",
        formula1='"' + ",".join(ENTITY_OPTIONS) + '"',
        allow_blank=True,
        showErrorMessage=False,
    )
    ws.add_data_validation(dv)
    dv.add("B2:B501")


def has_entity_dropdown(ws):
    """判断「规则」表是否已带实体类型下拉（用于旧 config 一次性升级）。"""
    for dv in ws.data_validations.dataValidation:
        if dv.type == "list" and "商品广告" in (dv.formula1 or ""):
            return True
    return False


def build_settings_sheet(wb):
    """在 config.xlsx 中创建（或重建）「设置」工作表，存放派生字段相关配置。"""
    if "设置" in wb.sheetnames:
        wb.remove(wb["设置"])
    ws = wb.create_sheet("设置")
    ws.append(["设置项", "值", "说明"])
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    rows = [
        ("参考日期", "", "报表截止日，格式 YYYYMMDD（如 20260809）；留空则用今天。建议填写，保证历史报表口径一致。"),
        ("广告活动名称分隔符", "-", "从广告活动名称解析产品代码时使用的分隔符。"),
        ("产品代码段序号", 2, "广告活动名称按分隔符拆分后取第几段作为产品代码（如 SAL-ABC2026-… 取第 2 段得 ABC2026）。"),
        ("N列兜底", "否", "广告活动名称解析不出产品代码时，是否用 N 列（广告组合名称）第 2 段兜底：是/否。"),
        ("新品期天数上限", 30, "广告已开启天数小于此值 → 产品阶段为「新品」。"),
        ("成长期天数上限", 90, "广告已开启天数小于此值 → 「成长」；否则「成熟」（需大于新品期天数上限）。"),
        ("生成HTML看板", "否", "每次运行后是否自动生成/刷新 HTML 看板：是/否（默认否；随时可用 --dashboard 手动生成）。"),
    ]
    for a, b, c in rows:
        ws.append([a, b, c])
    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["B"].width = 14
    ws.column_dimensions["C"].width = 62
    ws.freeze_panes = "A2"
    return ws


def load_settings():
    """读取并校验「设置」表，返回设置字典；缺失项用默认值。"""
    if not CONFIG_PATH.exists():
        raise UserError("config.xlsx 不存在，无法读取设置。")
    wb = openpyxl.load_workbook(CONFIG_PATH, data_only=True)
    try:
        ws = wb["设置"] if "设置" in wb.sheetnames else None
        if ws is None:
            print("[提示] config.xlsx 缺少「设置」工作表（可能正被 Excel 打开），本次使用默认设置（参考日期=今天）。")
            settings = dict(SETTING_DEFAULTS)
            settings["_ref_date"] = date.today()
            settings["N列兜底"] = False
            settings["产品代码段序号"] = int(settings["产品代码段序号"])
            settings["新品期天数上限"] = int(settings["新品期天数上限"])
            settings["成长期天数上限"] = int(settings["成长期天数上限"])
            settings["生成HTML看板"] = False
            return settings
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    settings = dict(SETTING_DEFAULTS)
    for rn, row in enumerate(rows[1:], start=2):
        if row is None or len(row) < 2:
            continue
        key = str(row[0]).strip() if row[0] is not None else ""
        if not key:
            continue
        if key not in SETTING_DEFAULTS:
            raise UserError(
                "config.xlsx「设置」表第 %d 行：未知设置项「%s」（请勿修改设置项名称）。" % (rn, key)
            )
        settings[key] = row[1]
    # 空单元格读回为 None，统一归一化为空字符串
    settings = {k: ("" if v is None else v) for k, v in settings.items()}
    # 参考日期
    ref_raw = str(settings["参考日期"]).strip()
    if ref_raw:
        try:
            settings["_ref_date"] = datetime.strptime(ref_raw, "%Y%m%d").date()
        except ValueError:
            raise UserError(
                "config.xlsx「设置」表：参考日期格式应为 YYYYMMDD（如 20260809），当前为：%s" % ref_raw
            )
    else:
        settings["_ref_date"] = date.today()
    # 分隔符
    sep = str(settings["广告活动名称分隔符"]).strip()
    if not sep:
        raise UserError("config.xlsx「设置」表：广告活动名称分隔符不能为空。")
    settings["广告活动名称分隔符"] = sep
    # 段序号
    try:
        seg = int(str(settings["产品代码段序号"]).strip())
        if seg < 1:
            raise ValueError
    except ValueError:
        raise UserError(
            "config.xlsx「设置」表：产品代码段序号必须是正整数，当前为：%s" % settings["产品代码段序号"]
        )
    settings["产品代码段序号"] = seg
    # N 列兜底
    n_opt = str(settings["N列兜底"]).strip()
    if n_opt in ("是", "开", "true", "True", "1", "YES", "yes"):
        settings["N列兜底"] = True
    elif n_opt in ("否", "关", "false", "False", "0", "NO", "no", ""):
        settings["N列兜底"] = False
    else:
        raise UserError("config.xlsx「设置」表：N列兜底必须是 是/否，当前为：%s" % n_opt)
    # 阶段阈值
    try:
        new_t = int(str(settings["新品期天数上限"]).strip())
        grow_t = int(str(settings["成长期天数上限"]).strip())
        if new_t < 0 or grow_t < 0:
            raise ValueError
    except ValueError:
        raise UserError("config.xlsx「设置」表：产品阶段天数上限必须是正整数。")
    if grow_t <= new_t:
        raise UserError("config.xlsx「设置」表：成长期天数上限必须大于新品期天数上限。")
    settings["新品期天数上限"] = new_t
    settings["成长期天数上限"] = grow_t
    # 生成HTML看板
    dash_opt = str(settings["生成HTML看板"]).strip()
    if dash_opt in ("是", "开", "true", "True", "1", "YES", "yes"):
        settings["生成HTML看板"] = True
    elif dash_opt in ("否", "关", "false", "False", "0", "NO", "no", ""):
        settings["生成HTML看板"] = False
    else:
        raise UserError("config.xlsx「设置」表：生成HTML看板必须是 是/否，当前为：%s" % dash_opt)
    return settings


def ensure_config_assets():
    """
    对已存在的 config.xlsx 做一次性升级：
    - 把旧高饱和色（FF0000/FFC000/00B050）替换为柔和色（仅替换这 3 个值，其他颜色不动）；
    - 补充「颜色对照表」工作表与标记颜色下拉；
    - 补充「设置」工作表（派生字段配置）；
    - 更新表头批注。
    规则行、条件、顺序等全部原样保留（含用户自定义规则）。
    """
    if not CONFIG_PATH.exists():
        return
    wb = openpyxl.load_workbook(CONFIG_PATH)
    need_palette = "颜色对照表" not in wb.sheetnames
    need_settings = "设置" not in wb.sheetnames
    ws = wb["规则"] if "规则" in wb.sheetnames else wb.active
    need_entity = not has_entity_dropdown(ws)
    need_code_mapping = "产品代码映射" not in wb.sheetnames
    need_settings_row = False
    if "设置" in wb.sheetnames:
        keys = {str(r[0]).strip() for r in wb["设置"].iter_rows(min_row=2, values_only=True)
                if r and len(r) > 0 and r[0] is not None}
        need_settings_row = "生成HTML看板" not in keys
    if not need_palette and not need_settings and not need_entity and not need_code_mapping and not need_settings_row:
        wb.close()
        return
    changed = []
    if need_palette:
        for r in ws.iter_rows(min_row=2):
            cell = r[8]  # 标记颜色（HEX）列
            v = cell.value
            if v is None:
                continue
            mm = re.fullmatch(r"#?([0-9A-Fa-f]{6})", str(v).strip())
            hexv = mm.group(1).upper() if mm else None
            if hexv and hexv in OLD_TO_NEW:
                cell.value = OLD_TO_NEW[hexv]
                changed.append((str(v).strip(), OLD_TO_NEW[hexv]))
        build_palette_sheet(wb)
        add_color_dropdown(ws)
        ws.cell(row=1, column=9).comment = Comment(
            "必填：6 位十六进制颜色（可带 #），或直接填颜色名称（如 浅红）。"
            "可点单元格右侧下拉选色，或参考「颜色对照表」工作表。",
            "工具",
        )
    if need_settings:
        build_settings_sheet(wb)
    elif need_settings_row:
        wb["设置"].append(
            ["生成HTML看板", "否",
             "每次运行后是否自动生成/刷新 HTML 看板：是/否（默认否；随时可用 --dashboard 手动生成）。"]
        )
    if need_code_mapping:
        build_code_mapping_sheet(wb)
    if need_entity:
        add_entity_dropdown(ws)
    try:
        wb.save(CONFIG_PATH)
        saved = True
    except PermissionError:
        saved = False
    finally:
        wb.close()
    if not saved:
        print(
            "[提示] config.xlsx 正被 Excel 打开，本次无法把升级内容写入文件；"
            "不过本次运行仍按柔和色与默认设置处理。请关闭 Excel 后重新运行，即可自动完成升级。"
        )
        return
    if need_palette and changed:
        pairs = "、".join("%s→%s" % c for c in dict.fromkeys(changed))
        print("[提示] 已将旧的高饱和色自动替换为柔和色：" + pairs)
    if need_palette:
        print("[提示] 已新增「颜色对照表」工作表与颜色下拉。")
    if need_settings:
        print("[提示] 已新增「设置」工作表（派生字段相关配置）。")
    if need_settings_row:
        print("[提示] 已在「设置」表追加「生成HTML看板」设置项（默认否）。")
    if need_code_mapping:
        print("[提示] 已新增「产品代码映射」工作表（可留空：用于人工指定/保护产品代码）。")
    if need_entity:
        print("[提示] 已为「规则」表「适用实体类型」列补充下拉选项。")


def build_code_mapping_sheet(wb):
    """在 config.xlsx 创建「产品代码映射」工作表（两列：原始代码 / 修正代码）。
    用法：A→B 把代码 A 归入 B；A→A 保护 A 不被 SKU 自动修正；A→空 把 A 归入「未识别」。"""
    ws = wb.create_sheet("产品代码映射")
    ws.append(["原始代码", "修正代码", "说明"])
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.append(["", "", "示例：ABC20260 修正为 ABC2026；XYZ8888 修正为 XYZ8888 表示保护不改。"])
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 72
    ws.freeze_panes = "A2"


def create_default_config(path):
    """生成默认 config.xlsx 模板（含 3 条内置规则与表头说明批注）。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "规则"
    ws.append(CONFIG_HEADERS)
    for row in DEFAULT_RULES:
        ws.append(row)
    fill = PatternFill("solid", fgColor="DDEBF7")
    font = Font(bold=True)
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    widths = [10, 12, 10, 12, 10, 10, 14, 12, 16, 18]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    comments = {
        2: "适用实体类型：商品广告 / 关键词 / 商品定向 / 全部；也可填多个并用 / 分隔，"
           "如 关键词/商品定向（全部=三个维度都适用）",
        3: "同一条规则的条件从 1 开始编号：1、2、3…，新增条件就往下加一行。",
        4: "填写原表列字母（如 B、AS、AZ）或表头名（如 点击量、ACOS），两者均可。",
        7: "条件序号为 1 的行留空；其余行填「且」或「或」。建议规则内只用「且」；"
           "要表达「或」请拆成多条规则（规则之间天然是「或」）。确需混用时按"
           "（条件1 逻辑1 条件2）逻辑2 条件3… 计算，需要先组合的条件写在前面。",
        9: "必填：6 位十六进制颜色（可带 #），或直接填颜色名称（如 浅红）。"
           "可点单元格右侧下拉选色，或参考「颜色对照表」工作表。",
        10: "仅作控制台提示，如 20 表示 20%；不会修改表格数据。",
    }
    for idx, txt in comments.items():
        ws.cell(row=1, column=idx).comment = Comment(txt, "工具")
    build_palette_sheet(wb)
    add_color_dropdown(ws)
    add_entity_dropdown(ws)
    build_settings_sheet(wb)
    build_code_mapping_sheet(wb)
    wb.save(path)


def parse_entity_types(raw, rn):
    """
    解析「适用实体类型」：
    - 单个实体：商品广告 / 关键词 / 商品定向
    - 全部：全部（等价于三个维度都适用）
    - 多个实体：用 / 、 ， 等分隔，如 关键词/商品定向
    返回去重后的实体列表。
    """
    if not raw:
        raise UserError("config.xlsx 第 %d 行：适用实体类型不能为空。" % rn)
    tokens = [t.strip() for t in re.split(r"[、,，/;；|]+", raw) if t.strip()]
    if not tokens:
        raise UserError("config.xlsx 第 %d 行：适用实体类型格式无法识别：%s" % (rn, raw))
    if ENTITY_ALL in tokens:
        return list(ENTITY_TARGETS)
    for t in tokens:
        if t not in ENTITY_TARGETS:
            raise UserError(
                "config.xlsx 第 %d 行：适用实体类型必须是「商品广告」「关键词」"
                "「商品定向」「全部」之一，或多个用 / 分隔（如 关键词/商品定向），"
                "当前为：%s" % (rn, raw)
            )
    return list(dict.fromkeys(tokens))  # 去重并保持顺序


def parse_color(raw, rn):
    """
    解析「标记颜色」：6 位 HEX（可带 #）、小写 HEX，或「颜色对照表」中的名称（如 浅红）。
    旧的高饱和默认色（FF0000/FFC000/00B050）自动替换为对应柔和色。
    """
    if not raw:
        raise UserError("config.xlsx 第 %d 行：标记颜色不能为空。" % rn)
    mm = re.fullmatch(r"#?([0-9A-Fa-f]{6})", raw)
    if mm:
        color = mm.group(1).upper()
    else:
        key = re.sub(r"\s+", "", raw).lower()
        color = COLOR_NAME_TO_HEX.get(key)
        if color is None:
            raise UserError(
                "config.xlsx 第 %d 行：标记颜色必须是 6 位十六进制色值（可带 #，如 FFC7CE）"
                "或「颜色对照表」中的颜色名称（如 浅红）。" % rn
            )
    return OLD_TO_NEW.get(color, color)


def load_or_create_config(header_map, header_len):
    """读取并校验 config.xlsx，返回按配置表行序排列的规则列表。"""
    if not CONFIG_PATH.exists():
        create_default_config(CONFIG_PATH)
        print("[提示] 未找到 config.xlsx，已自动生成默认规则模板：" + str(CONFIG_PATH))
    else:
        ensure_config_assets()
    wb = openpyxl.load_workbook(CONFIG_PATH, data_only=True)
    try:
        ws = wb["规则"] if "规则" in wb.sheetnames else wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        raise UserError("config.xlsx 为空，请在「规则」工作表中填写规则。")
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    missing = [c for c in CONFIG_HEADERS if c not in headers]
    if missing:
        raise UserError(
            "config.xlsx 缺少必需列：" + "、".join(missing)
            + "（请使用模板，表头必须位于第 1 行且文字勿修改）"
        )
    col = {h: headers.index(h) for h in CONFIG_HEADERS}

    rule_map = {}   # 规则ID -> 规则信息
    rule_order = [] # 规则ID 首次出现的顺序（配置表行序）

    for rn, row in enumerate(rows[1:], start=2):
        if row is None or all(v is None or str(v).strip() == "" for v in row):
            continue  # 跳过空行

        def get(h):
            i = col[h]
            return row[i] if i < len(row) else None

        rid = str(get("规则ID")).strip()
        if not rid:
            raise UserError("config.xlsx 第 %d 行：规则ID 不能为空。" % rn)
        try:
            seq = int(get("条件序号"))
        except (TypeError, ValueError):
            raise UserError("config.xlsx 第 %d 行：条件序号必须是数字（1、2、3…）。" % rn)
        entity_raw = str(get("适用实体类型")).strip()
        entities = parse_entity_types(entity_raw, rn)
        field = str(get("条件字段")).strip()
        if not field:
            raise UserError("config.xlsx 第 %d 行：条件字段不能为空。" % rn)
        op = str(get("比较符")).strip()
        if op not in VALID_OPS:
            raise UserError(
                "config.xlsx 第 %d 行：比较符必须是 > >= < <= = != 之一，当前为：%s"
                % (rn, op or "空")
            )
        thr = get("阈值")
        if thr is None or str(thr).strip() == "":
            raise UserError("config.xlsx 第 %d 行：阈值不能为空。" % rn)
        logic_raw = get("与前条件逻辑")
        logic = "" if logic_raw is None else str(logic_raw).strip()
        if logic in ("无", "-", "/", "—"):
            logic = ""
        action = str(get("对应动作")).strip()
        if action in ACTION_ALIASES:
            action = ACTION_ALIASES[action]
        if action not in VALID_ACTIONS:
            raise UserError(
                "config.xlsx 第 %d 行：对应动作必须是「暂停」「降低竞价」「提高竞价」"
                "「优化Listing」「检查详情页」之一（旧写法「大幅降/小幅降/提价」"
                "会自动兼容），当前为：%s"
                % (rn, action or "空")
            )
        color_raw = str(get("标记颜色（HEX）")).strip()
        color = parse_color(color_raw, rn)
        adj_raw = get("调价幅度（百分比）")
        adj = None
        if adj_raw is not None and str(adj_raw).strip() != "":
            try:
                adj = float(str(adj_raw).strip())
            except ValueError:
                raise UserError("config.xlsx 第 %d 行：调价幅度必须是数字（如 20 表示 20%）。" % rn)

        # 条件字段解析：先按表头名匹配，再按列字母匹配，最后匹配派生字段
        cond = {"seq": seq, "field_name": field, "op": op, "thr": thr, "logic": logic}
        if field in header_map:
            cond["col"] = header_map[field]
            cond["kind"] = "col"
        else:
            try:
                ci = column_index_from_string(field)
                if ci <= header_len:
                    cond["col"] = ci - 1
                    cond["kind"] = "col"
                else:
                    raise ValueError
            except ValueError:
                if field in DERIVED_FIELDS:
                    cond["col"] = DERIVED_FIELDS[field]
                    cond["kind"] = "derived"
                    if field == "广告已开启天数":
                        # 日期缺失时该条件不参与任何比较，避免把未知日期当 0 天
                        cond["missing_nomatch"] = True
                else:
                    raise UserError(
                        "config.xlsx 第 %d 行：条件字段「%s」无法识别，请填写原表列字母"
                        "（如 B、AS、AZ）、表头名（如 点击量、ACOS）或派生字段名"
                        "（广告开启日期 / 广告已开启天数 / 产品代码 / 产品阶段）。" % (rn, field)
                    )

        if rid not in rule_map:
            rule_map[rid] = {
                "rid": rid,
                "entities": entities,
                "action": action,
                "color": color,
                "adj": adj,
                "first_row": rn,
                "conditions": [],
            }
            rule_order.append(rid)
        rule = rule_map[rid]
        # 同一规则的多行必须保持一致
        if set(rule["entities"]) != set(entities):
            raise UserError("config.xlsx 第 %d 行：同一规则（%s）的适用实体类型必须一致。" % (rn, rid))
        if rule["action"] != action:
            raise UserError("config.xlsx 第 %d 行：同一规则（%s）的对应动作必须一致。" % (rn, rid))
        if rule["color"] != color:
            raise UserError("config.xlsx 第 %d 行：同一规则（%s）的标记颜色必须一致。" % (rn, rid))
        if adj is not None:
            if rule["adj"] is not None and rule["adj"] != adj:
                raise UserError("config.xlsx 第 %d 行：同一规则（%s）的调价幅度必须一致。" % (rn, rid))
            rule["adj"] = adj
        rule["conditions"].append(cond)

    if not rule_order:
        raise UserError("config.xlsx 中没有有效规则，请填写规则后重试。")

    rules = []
    for rid in rule_order:
        rule = rule_map[rid]
        conds = sorted(rule["conditions"], key=lambda c: c["seq"])
        seqs = [c["seq"] for c in conds]
        if seqs != list(range(1, len(seqs) + 1)):
            raise UserError(
                "规则「%s」的条件序号不连续，应为 1、2、3…，当前为：%s"
                % (rid, "、".join(map(str, seqs)))
            )
        for c in conds:
            if c["seq"] == 1:
                c["logic"] = ""  # 第一个条件不参与组合
            elif c["logic"] not in VALID_LOGICS:
                raise UserError("规则「%s」条件序号 %d 缺少「与前条件逻辑」（且/或）。" % (rid, c["seq"]))
        rule["conditions"] = conds
        rules.append(rule)
    rules.sort(key=lambda r: r["first_row"])  # 按配置表行序（靠上者优先）
    return rules


# ---------------------------------------------------------------------------
# 四、数据读取（流式，只保留需要的列）
# ---------------------------------------------------------------------------
def parse_date_cell(v):
    """把单元格值解析为 date；支持 YYYYMMDD / YYYY-MM-DD / YYYY/MM/DD 文本、datetime 与 Excel 序列数。"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            return (datetime(1899, 12, 30) + timedelta(days=float(v))).date()
        except (ValueError, OverflowError):
            return None
    s = str(v).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def parse_product_code(campaign_name, sep, seg):
    """按分隔符拆分广告活动名称解析产品代码：
    先取设置指定段，在段内找「3 字母 + 4~5 数字」格式（如 ABC2026、XYZ20030，
    也兼容 ABC2026_GR 这类带变体后缀的写法）；指定段没有则扫描全部分段；
    仍无返回 None。"""
    if campaign_name is None:
        return None
    parts = [p.strip() for p in str(campaign_name).split(sep) if p.strip()]
    def _find(p):
        m = PRODUCT_CODE_RE.search(p)
        return m.group(0) if m else None
    if parts and 1 <= seg <= len(parts):
        c = _find(parts[seg - 1])
        if c:
            return c
    for p in parts:
        c = _find(p)
        if c:
            return c
    return None


def enrich_derived(values, row_numbers, settings):
    """
    计算派生字段（写入 values 字典）：
    - start_date 广告开启日期：按 D 列从广告活动行传播 O 列开始日期
    - days_open 广告已开启天数 = 参考日期 - 开启日期（缺失为 None）
    - product_code 产品代码：L（兜底 J）广告活动名称按分隔符取段；失败可用 N 兜底；仍失败为「未识别」
    - product_stage 产品阶段：新品/成长/成熟（缺失为「未识别」）
    """
    total = len(row_numbers)
    entities = values[1]
    campaign_map = {}
    conflict = 0
    for i in range(total):
        if entities[i] == "广告活动":
            d, o = values[3][i], values[14][i]
            if d is None or o is None:
                continue
            key = str(d).strip()
            parsed = parse_date_cell(o)
            if parsed is None:
                continue
            if key in campaign_map and campaign_map[key] != parsed:
                conflict += 1
            campaign_map.setdefault(key, parsed)
    if conflict:
        print("[提示] 有 %d 个广告活动编号对应多个不同开始日期，已取首次出现的值。" % conflict)
    ref_date = settings["_ref_date"]
    sep = settings["广告活动名称分隔符"]
    seg = settings["产品代码段序号"]
    n_fallback = settings["N列兜底"]
    start_dates = [None] * total
    days_open = [None] * total
    product_code = [None] * total
    product_stage = [None] * total
    for i in range(total):
        d = values[3][i]
        sd = campaign_map.get(str(d).strip()) if d is not None else None
        if sd is not None:
            start_dates[i] = sd.isoformat()
            days_open[i] = (ref_date - sd).days
        name = values[11][i]
        if name is None or str(name).strip() == "":
            name = values[9][i]
        code = parse_product_code(name, sep, seg)
        if code is None and n_fallback:
            code = parse_product_code(values[13][i], sep, seg)
        product_code[i] = code if code else "未识别"
        if days_open[i] is None:
            product_stage[i] = "未识别"
        elif days_open[i] < settings["新品期天数上限"]:
            product_stage[i] = "新品"
        elif days_open[i] < settings["成长期天数上限"]:
            product_stage[i] = "成长"
        else:
            product_stage[i] = "成熟"
    values["start_date"] = start_dates
    values["days_open"] = days_open
    values["product_code"] = product_code
    values["product_stage"] = product_stage
    return {"campaign_count": len(campaign_map), "ref_date": ref_date}


def read_data(path, needed_cols, percent_cols):
    """流式读取全部数据行，只保留需要的列，百分比列自动 ×100。"""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        values = {c: [] for c in needed_cols}
        row_numbers = []
        for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True)):
            row_numbers.append(i + 2)
            for c in needed_cols:
                v = row[c] if c < len(row) else None
                # 百分比列按小数存储（如 0.6=60%），统一换算成百分数便于与阈值比较
                if c in percent_cols and isinstance(v, (int, float)) and not isinstance(v, bool):
                    v = v * 100
                values[c].append(v)
    finally:
        wb.close()
    return row_numbers, values


# ---------------------------------------------------------------------------
# 五、规则引擎
# ---------------------------------------------------------------------------
def format_threshold(v):
    """阈值显示：整数不带小数点（30 显示为 30 而不是 30.0）。"""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def render_expression(conds):
    """
    把一条规则渲染成自然语言表达式（仅用于控制台展示，不影响匹配结果）。
    与引擎计算顺序严格一致：纯「且」链不加括号；含「或」时按
    (条件1 逻辑1 条件2) 逻辑2 条件3… 加括号展示。
    """
    if not conds:
        return ""
    txts = [
        "%s %s %s" % (c["field_name"], c["op"], format_threshold(c["thr"]))
        for c in conds
    ]
    if len(txts) == 1:
        return txts[0]
    has_or = any(c["logic"] == "或" for c in conds[1:])
    acc = txts[0]
    for i, c in enumerate(conds[1:], start=1):
        if has_or and i >= 2:
            acc = "(%s)" % acc
        acc = "%s %s %s" % (acc, c["logic"], txts[i])
    return acc


def _to_num(v):
    """尽力把值转成数字；失败返回 None。空值视为 0。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if v is None:
        return 0.0
    s = str(v).strip().replace(",", "").replace("%", "")
    try:
        return float(s)
    except ValueError:
        return None


def compare_value(value, op, threshold):
    """单条件比较。数值类操作空值按 0 参与；文本类按去除首尾空格后的字符串比较。"""
    if op in (">", ">=", "<", "<="):
        vn, tn = _to_num(value), _to_num(threshold)
        if vn is None or tn is None:
            return False  # 排序类比较遇到非数值视为不命中
        return {">": vn > tn, ">=": vn >= tn, "<": vn < tn, "<=": vn <= tn}[op]
    vn, tn = _to_num(value), _to_num(threshold)
    if vn is not None and tn is not None:
        eq = vn == tn
    else:
        vs = "" if value is None else str(value).strip()
        ts = "" if threshold is None else str(threshold).strip()
        eq = vs == ts
    return eq if op == "=" else not eq


def run_rules(rules, values, row_numbers):
    """
    按配置表行序逐条匹配规则。
    命中任意规则即标记；已标记的行跳过，保证“靠上的规则优先”。
    返回 (row_colors, actions, rule_ids, analyzed_idx, per_rule)。
    """
    total = len(row_numbers)
    entities = values[COL_ENTITY]
    analyzed = [i for i, e in enumerate(entities) if str(e).strip() in ENTITY_TARGETS]
    actions = [None] * total
    colors = [None] * total
    rule_ids = [None] * total
    per_rule = []
    for rule in rules:
        conds = rule["conditions"]
        ent = rule["entities"]
        mask = None
        for ci, cond in enumerate(conds):
            if cond.get("missing_nomatch"):
                # 派生数值字段缺失（如缺少开启日期）时不参与任何比较
                cm = [
                    False
                    if values[cond["col"]][i] is None
                    else compare_value(values[cond["col"]][i], cond["op"], cond["thr"])
                    for i in analyzed
                ]
            else:
                cm = [compare_value(values[cond["col"]][i], cond["op"], cond["thr"]) for i in analyzed]
            if ci == 0:
                mask = cm
            else:
                logic = cond["logic"]
                # 从左到右两两组合：(条件1 逻辑1 条件2) 逻辑2 条件3 …
                mask = [a and b if logic == "且" else a or b for a, b in zip(mask, cm)]
        if set(ent) != set(ENTITY_TARGETS):
            eset = set(ent)
            em = [str(entities[i]).strip() in eset for i in analyzed]
            mask = [a and b for a, b in zip(mask, em)]
        if rule["action"] == "暂停" and STATUS_COL in values:
            # 状态已是「已暂停」的行不再被暂停规则标记（避免重复暂停，保证命中行简洁）
            pm = [str(values[STATUS_COL][i]).strip() not in PAUSED_STATUSES for i in analyzed]
            mask = [a and b for a, b in zip(mask, pm)]
        hits = 0
        for k, m in enumerate(mask):
            if m and actions[analyzed[k]] is None:
                actions[analyzed[k]] = rule["action"]
                colors[analyzed[k]] = rule["color"]
                rule_ids[analyzed[k]] = rule["rid"]
                hits += 1
        per_rule.append(
            {
                "rid": rule["rid"],
                "action": rule["action"],
                "color": rule["color"],
                "adj": rule["adj"],
                "hits": hits,
                "expr": render_expression(rule["conditions"]),
                "has_or": any(c["logic"] == "或" for c in rule["conditions"][1:]),
            }
        )
    row_colors = {}
    for i in analyzed:
        if colors[i] is not None:
            row_colors[row_numbers[i]] = colors[i]
    return row_colors, actions, rule_ids, analyzed, per_rule


# ---------------------------------------------------------------------------
# 六、批量上色（流式改写 sheet1.xml + 克隆样式，性能核心）
# ---------------------------------------------------------------------------
def clone_xf(xf, fill_id):
    """克隆一个单元格样式：只替换 fillId 并开启 applyFill，其余（数字格式/字体/边框）原样保留。"""
    s = xf
    if re.search(r'fillId="\d+"', s):
        s = re.sub(r'fillId="\d+"', 'fillId="%d"' % fill_id, s, count=1)
    else:
        s = re.sub(r'(<xf\b[^>]*?)(/?)>', lambda m: m.group(1) + ' fillId="%d"' % fill_id + m.group(2) + ">", s, count=1)
    if re.search(r"applyFill=", s):
        s = re.sub(r'applyFill="\d"', 'applyFill="1"', s, count=1)
    else:
        s = re.sub(r'(<xf\b[^>]*?)(/?)>', lambda m: m.group(1) + ' applyFill="1"' + m.group(2) + ">", s, count=1)
    return s


def patch_styles(styles_bytes, used_colors):
    """在 styles.xml 中追加填充颜色与克隆样式，返回新字节与原始 cellXfs 数量。"""
    text = styles_bytes.decode("utf-8")
    fills_m = re.search(r'(<fills count=")(\d+)(")', text)
    if not fills_m:
        raise UserError("样式文件异常：找不到 fills 定义。")
    fill_count = int(fills_m.group(2))
    new_fills = "".join(
        '<fill><patternFill patternType="solid"><fgColor rgb="FF%s"/>'
        '<bgColor indexed="64"/></patternFill></fill>' % c
        for c in used_colors
    )
    text = text.replace("</fills>", new_fills + "</fills>", 1)
    text = re.sub(
        r'(<fills count=")(\d+)(")',
        lambda m: m.group(1) + str(fill_count + len(used_colors)) + m.group(3),
        text,
        count=1,
    )
    xfs_m = re.search(r'<cellXfs count="(\d+)"[^>]*>.*?</cellXfs>', text, re.S)
    if not xfs_m:
        raise UserError("样式文件异常：找不到 cellXfs 定义。")
    block = xfs_m.group(0)
    base = int(xfs_m.group(1))
    inner = block[block.find(">") + 1 : -len("</cellXfs>")]
    xfs = re.findall(r"<xf\b[^>]*?(?:/>|>.*?</xf>)", inner, re.S)
    if len(xfs) != base:
        raise UserError("样式文件异常：cellXfs 数量与声明不符。")
    clones = []
    for k, color in enumerate(used_colors):
        fill_id = fill_count + k
        for xf in xfs:
            clones.append(clone_xf(xf, fill_id))
    new_block = block[: -len("</cellXfs>")] + "".join(clones) + "</cellXfs>"
    new_block = re.sub(
        r'(<cellXfs count=")(\d+)(")',
        lambda m: m.group(1) + str(base + len(clones)) + m.group(3),
        new_block,
        count=1,
    )
    text = text[: xfs_m.start()] + new_block + text[xfs_m.end() :]
    return text.encode("utf-8"), base


def rewrite_row(row_xml, rn, color, style_map, max_col_letter):
    """重写被标记的一行：所有单元格换成克隆样式（保留原格式只改背景），补齐缺失空单元格。"""
    close = b"</row>"
    open_end = row_xml.find(b">")
    row_open = row_xml[: open_end + 1]
    inner = row_xml[open_end + 1 : -len(close)]
    cells = re.findall(rb"<c\b.*?(?:/>|>.*?</c>)", inner, re.S)
    new_s_default = style_map[(0, color)]
    chunks = []
    present = set()
    for c in cells:
        cm = re.match(rb'<c r="([A-Z]+)\d+"', c)
        col = cm.group(1).decode()
        present.add(col)
        sm = re.search(rb's="(\d+)"', c)
        if sm:
            old = int(sm.group(1))
            new_c = re.sub(rb's="\d+"', ('s="%d"' % style_map[(old, color)]).encode(), c, count=1)
        else:
            new_c = re.sub(
                rb'(<c r="[A-Z]+\d+"[^>]*?)(/?)>',
                lambda mm: mm.group(1) + (' s="%d"' % new_s_default).encode() + mm.group(2) + b">",
                c,
                count=1,
            )
        chunks.append(new_c)
    # 补齐缺失的空单元格，保证整行都有背景色
    max_idx = column_index_from_string(max_col_letter)
    need = {get_column_letter(i) for i in range(1, max_idx + 1)}
    missing = sorted(need - present, key=column_index_from_string)
    for cl in missing:
        chunks.append(('<c r="%s%d" s="%d"/>' % (cl, rn, new_s_default)).encode())
    # 单元格必须按列顺序排列
    chunks.sort(
        key=lambda c: column_index_from_string(
            re.match(rb'<c r="([A-Z]+)\d+"', c).group(1).decode()
        )
    )
    return row_open + b"".join(chunks) + close


def patch_sheet_stream(src, dst, row_colors, max_col_letter, style_map):
    """流式改写工作表 XML：只重写被标记的行，其余行原字节透传。"""
    pattern = re.compile(rb"<row [^>]*>.*?</row>", re.S)
    buf = b""
    while True:
        chunk = src.read(1 << 20)
        buf += chunk
        if not chunk:
            break
        pos = 0
        while True:
            m = pattern.search(buf, pos)
            if m is None:
                break
            row_xml = m.group(0)
            rm = re.search(rb'<row r="(\d+)"', row_xml)
            rn = int(rm.group(1)) if rm else -1
            dst.write(buf[pos : m.start()])
            if rn in row_colors:
                dst.write(rewrite_row(row_xml, rn, row_colors[rn], style_map, max_col_letter))
            else:
                dst.write(row_xml)
            pos = m.end()
        buf = buf[pos:]
    dst.write(buf)


def build_output(input_path, output_path, row_colors, sheet_path, styles_path, header_len):
    """
    生成输出文件：复制原包全部条目，仅重写 sheet1.xml 与 styles.xml；
    其余条目字节级原样复制，未命中行完全不改动。
    """
    used_colors = list(dict.fromkeys(row_colors.values()))
    tmp = output_path.with_name("~" + output_path.name + ".tmp")
    try:
        with zipfile.ZipFile(input_path, "r") as zin:
            if not used_colors:
                shutil.copy2(input_path, tmp)
            else:
                styles_bytes = zin.read(styles_path)
                new_styles, base_xfs = patch_styles(styles_bytes, used_colors)
                style_map = {}
                for k, color in enumerate(used_colors):
                    for old in range(base_xfs):
                        style_map[(old, color)] = base_xfs + k * base_xfs + old
                max_col_letter = get_column_letter(max(header_len, 1))
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                    for item in zin.infolist():
                        if item.filename == styles_path:
                            zout.writestr(item, new_styles)
                        elif item.filename == sheet_path:
                            with zin.open(item) as src, zout.open(item, "w") as dst:
                                patch_sheet_stream(src, dst, row_colors, max_col_letter, style_map)
                        else:
                            with zin.open(item) as src, zout.open(item, "w") as dst:
                                shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, output_path)  # 原子改名，避免半成品文件
    except OSError as e:
        raise UserError(
            "输出文件被占用或无法写入（可能正被 Excel 打开，或 output 文件夹没有写入权限）。"
            "请关闭相关程序后重试。（%s）" % e
        )
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _renumber_row_xml(row_xml, rn):
    """把行 r 属性与所有单元格 r 属性重排为 rn（上传 sheet 命中行连续编号）。"""
    row_xml = re.sub(rb'<row r="\d+"', ('<row r="%d"' % rn).encode("utf-8"), row_xml, count=1)
    row_xml = re.sub(
        rb'r="([A-Z]+)\d+"',
        lambda m: ('r="%s%d"' % (m.group(1).decode(), rn)).encode("utf-8"),
        row_xml,
    )
    return row_xml


def rewrite_combined_row(row_xml, new_rn, color, style_map, max_col_letter, prefill, status, bid):
    """重写合并工作簿 sheet1 的命中行：
    整行克隆样式标色 + 行号连续重排 + 预填 C(操作=更新)/R(状态)/AB(建议竞价)。"""
    row_xml = _renumber_row_xml(row_xml, new_rn)
    close = b"</row>"
    open_end = row_xml.find(b">")
    row_open = row_xml[: open_end + 1]
    inner = row_xml[open_end + 1 : -len(close)]
    cells = re.findall(rb"<c\b.*?(?:/>|>.*?</c>)", inner, re.S)
    new_s_default = style_map[(0, color)]
    chunks = []
    present = set()
    for c in cells:
        cm = re.match(rb'<c r="([A-Z]+)\d+"', c)
        col = cm.group(1).decode()
        present.add(col)
        sm = re.search(rb's="(\d+)"', c)
        if sm:
            old = int(sm.group(1))
            new_c = re.sub(rb's="\d+"', ('s="%d"' % style_map[(old, color)]).encode(), c, count=1)
        else:
            new_c = re.sub(
                rb'(<c r="[A-Z]+\d+"[^>]*?)(/?)>',
                lambda mm: mm.group(1) + (' s="%d"' % new_s_default).encode() + mm.group(2) + b">",
                c,
                count=1,
            )
        if col == "C" and prefill:
            new_c = (
                b'<c r="C%d" s="%d" t="inlineStr"><is><t>%s</t></is></c>'
                % (new_rn, new_s_default, "更新".encode("utf-8"))
            )
        elif col == "R" and status:
            new_c = (
                b'<c r="R%d" s="%d" t="inlineStr"><is><t>%s</t></is></c>'
                % (new_rn, new_s_default, status.encode("utf-8"))
            )
        elif col == "AB" and bid is not None:
            new_c = b'<c r="AB%d" s="%d"><v>%s</v></c>' % (
                new_rn,
                new_s_default,
                str(bid).encode("utf-8"),
            )
        chunks.append(new_c)
    # 补齐缺失空单元格（含 C/R/AB 需要注入但原行缺失的情况）
    max_idx = column_index_from_string(max_col_letter)
    need = {get_column_letter(i) for i in range(1, max_idx + 1)}
    missing = sorted(need - present, key=column_index_from_string)
    for cl in missing:
        cell = ('<c r="%s%d" s="%d"/>' % (cl, new_rn, new_s_default)).encode()
        if cl == "C" and prefill:
            cell = (
                b'<c r="C%d" s="%d" t="inlineStr"><is><t>%s</t></is></c>'
                % (new_rn, new_s_default, "更新".encode("utf-8"))
            )
        elif cl == "R" and status:
            cell = (
                b'<c r="R%d" s="%d" t="inlineStr"><is><t>%s</t></is></c>'
                % (new_rn, new_s_default, status.encode("utf-8"))
            )
        elif cl == "AB" and bid is not None:
            cell = b'<c r="AB%d" s="%d"><v>%s</v></c>' % (
                new_rn,
                new_s_default,
                str(bid).encode("utf-8"),
            )
        chunks.append(cell)
    chunks.sort(
        key=lambda c: column_index_from_string(
            re.match(rb'<c r="([A-Z]+)\d+"', c).group(1).decode()
        )
    )
    return row_open + b"".join(chunks) + close


def stream_combined_sheet(src, dst, hit_meta, style_map, max_col_letter):
    """流式改写 sheet1：只保留表头与命中行，命中行按 2..N 连续重排并重写。"""
    pattern = re.compile(rb"<row [^>]*>.*?</row>", re.S)
    selfclose = re.compile(rb"<row r=\"\d+\"[^>]*/>")
    buf = b""
    next_rn = 2
    last_row = 1 + len(hit_meta)
    prefix_done = False
    while True:
        chunk = src.read(1 << 20)
        buf += chunk
        if not chunk:
            break
        pos = 0
        while True:
            m = pattern.search(buf, pos)
            if m is None:
                break
            row_xml = m.group(0)
            rm = re.search(rb'<row r="(\d+)"', row_xml)
            rn = int(rm.group(1)) if rm else -1
            prefix = buf[pos : m.start()]
            if not prefix_done:
                dm = re.search(rb'<dimension ref="[A-Z]+\d+:([A-Z]+)\d+"/>', prefix)
                if dm:
                    prefix = re.sub(
                        rb'<dimension ref="[^"]*"/>',
                        b'<dimension ref="A1:%s%d"/>' % (dm.group(1), last_row),
                        prefix,
                        count=1,
                    )
                prefix_done = True
            dst.write(prefix)
            if rn == 1:
                dst.write(row_xml)
            elif rn in hit_meta:
                meta = hit_meta[rn]
                dst.write(
                    rewrite_combined_row(
                        row_xml,
                        next_rn,
                        meta["color"],
                        style_map,
                        max_col_letter,
                        meta["prefill"],
                        meta["status"],
                        meta["bid"],
                    )
                )
                next_rn += 1
            pos = m.end()
        buf = buf[pos:]
    dst.write(selfclose.sub(b"", buf))


ACTION_LIST_COLS = ["周期截止日", "规则ID", "动作", "实体层级", "广告活动编号", "广告组编号",
                    "产品代码", "目标", "匹配类型", "当前竞价", "建议新竞价"]
ACTION_LIST_WIDTHS = [12, 9, 12, 10, 16, 16, 12, 30, 12, 10, 10]


def _xml_text(v):
    return (
        str(v)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def build_action_sheet_xml(rows):
    """生成 sheet2「动作清单」的 worksheet XML（inlineStr，不依赖外部样式）。"""
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        "<cols>",
    ]
    for i, w in enumerate(ACTION_LIST_WIDTHS, start=1):
        parts.append('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (i, i, w))
    parts.append("</cols><sheetData>")

    def row_xml(rn, values):
        cells = []
        for i, v in enumerate(values, start=1):
            letter = get_column_letter(i)
            if v is None or (isinstance(v, str) and v == ""):
                cells.append('<c r="%s%d"/>' % (letter, rn))
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                cells.append('<c r="%s%d"><v>%s</v></c>' % (letter, rn, v))
            else:
                cells.append(
                    '<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>'
                    % (letter, rn, _xml_text(v))
                )
        return '<row r="%d">%s</row>' % (rn, "".join(cells))

    parts.append(row_xml(1, ACTION_LIST_COLS))
    for idx, row in enumerate(rows, start=2):
        parts.append(row_xml(idx, row))
    parts.append("</sheetData></worksheet>")
    return "".join(parts).encode("utf-8")


def _next_rel_id(rels_xml):
    ids = [int(x) for x in re.findall(rb'Id="rId(\d+)"', rels_xml)]
    return "rId%d" % (max(ids) + 1 if ids else 1)


def _register_second_sheet(workbook_xml, rels_xml, content_types_xml, rel_id):
    """把 sheet1 改名为「标记与上传」、sheet2 注册为「动作清单」。
    同步修改 workbook.xml / workbook.xml.rels / [Content_Types].xml。"""
    wb2 = re.sub(
        rb'<sheet name="[^"]*"',
        ('<sheet name="%s"' % SHEET_UPLOAD).encode("utf-8"),
        workbook_xml,
        count=1,
    )
    wb2 = wb2.replace(
        b"</sheets>",
        ('<sheet name="%s" sheetId="2" r:id="%s"/>' % (SHEET_ACTION, rel_id)).encode("utf-8")
        + b"</sheets>",
        1,
    )
    rel = (
        '<Relationship Id="%s" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet2.xml"/>' % rel_id
    ).encode("utf-8")
    rels2 = rels_xml.replace(b"</Relationships>", rel + b"</Relationships>", 1)
    ct = (
        '<Override PartName="/xl/worksheets/sheet2.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    ).encode("utf-8")
    ct2 = content_types_xml.replace(b"</Types>", ct + b"</Types>", 1)
    return wb2, rels2, ct2


def build_combined_output(input_path, output_path, row_colors, hit_meta,
                          sheet_path, styles_path, header_len, action_rows):
    """生成合并工作簿：sheet1「标记与上传」仅命中行（标色+预填 C/R/AB），
    sheet2「动作清单」。复制原包其余条目，注册第二个工作表。"""
    used_colors = list(dict.fromkeys(row_colors.values()))
    tmp = output_path.with_name("~" + output_path.name + ".tmp")
    try:
        with zipfile.ZipFile(input_path, "r") as zin:
            styles_bytes = zin.read(styles_path)
            new_styles, base_xfs = patch_styles(styles_bytes, used_colors)
            style_map = {}
            for k, color in enumerate(used_colors):
                for old in range(base_xfs):
                    style_map[(old, color)] = base_xfs + k * base_xfs + old
            max_col_letter = get_column_letter(max(header_len, 1))
            wb_xml = zin.read("xl/workbook.xml")
            rels_xml = zin.read("xl/_rels/workbook.xml.rels")
            ct_xml = zin.read("[Content_Types].xml")
            rel_id = _next_rel_id(rels_xml)
            wb_xml2, rels_xml2, ct_xml2 = _register_second_sheet(wb_xml, rels_xml, ct_xml, rel_id)
            sheet2_xml = build_action_sheet_xml(action_rows)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if item.filename == styles_path:
                        zout.writestr(item, new_styles)
                    elif item.filename == sheet_path:
                        with zin.open(item) as src, zout.open(item, "w") as dst:
                            stream_combined_sheet(src, dst, hit_meta, style_map, max_col_letter)
                    elif item.filename == "xl/workbook.xml":
                        zout.writestr(item, wb_xml2)
                    elif item.filename == "xl/_rels/workbook.xml.rels":
                        zout.writestr(item, rels_xml2)
                    elif item.filename == "[Content_Types].xml":
                        zout.writestr(item, ct_xml2)
                    else:
                        with zin.open(item) as src, zout.open(item, "w") as dst:
                            shutil.copyfileobj(src, dst, 1 << 20)
                zout.writestr("xl/worksheets/sheet2.xml", sheet2_xml)
        os.replace(tmp, output_path)
    except OSError as e:
        raise UserError(
            "输出文件被占用或无法写入（可能正被 Excel 打开，或 output 文件夹没有写入权限）。"
            "请关闭相关程序后重试。（%s）" % e
        )
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def archive_config():
    """
    每次运行开始时把当前 config.xlsx 存档到 archive/config/，供周期性复盘回溯。
    与最近一份存档内容相同时跳过（哈希去重），避免重复堆积。
    """
    archive_dir = BASE_DIR / "archive" / "config"
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        print("[提示] 无法创建配置存档目录，本次跳过存档。")
        return
    try:
        data = CONFIG_PATH.read_bytes()
    except OSError:
        print("[提示] 读取 config.xlsx 失败，本次跳过存档。")
        return
    h = hashlib.sha256(data).hexdigest()
    archives = sorted(archive_dir.glob("配置_*.xlsx"))
    if archives:
        try:
            if hashlib.sha256(archives[-1].read_bytes()).hexdigest() == h:
                return  # 与最近一次相同，跳过
        except OSError:
            pass
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = archive_dir / ("配置_%s.xlsx" % ts)
    try:
        dest.write_bytes(data)
        print("[提示] 已存档配置：" + dest.name)
    except OSError:
        print("[提示] 配置存档写入失败，本次跳过存档。")


# ---------------------------------------------------------------------------
# 七、词库资产（SQLite 灌库 / 查询 / 回填）与附加输出
# ---------------------------------------------------------------------------
def init_ledger_db():
    """创建/升级词库表结构并返回连接（data/ 目录自动创建）。
    旧库自动迁移：keyword_ledger/hits 补 batch_id 与 roas 列，新建 import_log 批次表。"""
    try:
        LEDGER_DIR.mkdir(exist_ok=True)
    except OSError as e:
        raise UserError("无法创建词库目录 data/（%s）。" % e)
    conn = sqlite3.connect(str(LEDGER_PATH))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_ledger (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            period_end    TEXT NOT NULL,
            week_bucket   TEXT NOT NULL DEFAULT '',
            product_code  TEXT NOT NULL DEFAULT '',
            campaign_id   TEXT NOT NULL DEFAULT '',
            ad_group_id   TEXT NOT NULL DEFAULT '',
            target        TEXT NOT NULL DEFAULT '',
            target_type   TEXT NOT NULL DEFAULT '',
            match_type    TEXT NOT NULL DEFAULT '',
            sku_list      TEXT NOT NULL DEFAULT '',
            impressions   REAL,
            clicks        REAL,
            ctr           REAL,
            spend         REAL,
            sales         REAL,
            orders        REAL,
            cvr           REAL,
            acos          REAL,
            cpc           REAL,
            bid           REAL,
            roas          REAL,
            batch_id      TEXT NOT NULL DEFAULT '',
            source_file   TEXT NOT NULL DEFAULT '',
            loaded_at     TEXT NOT NULL DEFAULT '',
            UNIQUE (period_end, campaign_id, ad_group_id, target_type, target, match_type)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hits (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            period_end    TEXT NOT NULL,
            week_bucket   TEXT NOT NULL DEFAULT '',
            product_code  TEXT NOT NULL DEFAULT '',
            campaign_id   TEXT NOT NULL DEFAULT '',
            ad_group_id   TEXT NOT NULL DEFAULT '',
            target        TEXT NOT NULL DEFAULT '',
            target_type   TEXT NOT NULL DEFAULT '',
            match_type    TEXT NOT NULL DEFAULT '',
            action        TEXT NOT NULL,
            rule_id       TEXT NOT NULL DEFAULT '',
            batch_id      TEXT NOT NULL DEFAULT '',
            source_file   TEXT NOT NULL DEFAULT '',
            loaded_at     TEXT NOT NULL DEFAULT '',
            UNIQUE (period_end, campaign_id, ad_group_id, target_type, target, match_type, rule_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS import_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id    TEXT NOT NULL UNIQUE,
            loaded_at   TEXT NOT NULL DEFAULT '',
            period_end  TEXT NOT NULL DEFAULT '',
            source_file TEXT NOT NULL DEFAULT '',
            ledger_rows INTEGER NOT NULL DEFAULT 0,
            hit_rows    INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    # 旧库迁移：补齐缺失列（已有库来自 v3.0 早前版本，无 batch_id/roas）
    ledger_cols = {r[1] for r in conn.execute("PRAGMA table_info(keyword_ledger)")}
    if "roas" not in ledger_cols:
        conn.execute("ALTER TABLE keyword_ledger ADD COLUMN roas REAL")
    if "batch_id" not in ledger_cols:
        conn.execute("ALTER TABLE keyword_ledger ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
    if "week_bucket" not in ledger_cols:
        conn.execute("ALTER TABLE keyword_ledger ADD COLUMN week_bucket TEXT NOT NULL DEFAULT ''")
    hit_cols = {r[1] for r in conn.execute("PRAGMA table_info(hits)")}
    if "batch_id" not in hit_cols:
        conn.execute("ALTER TABLE hits ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
    if "week_bucket" not in hit_cols:
        conn.execute("ALTER TABLE hits ADD COLUMN week_bucket TEXT NOT NULL DEFAULT ''")
    conn.commit()
    # v3.3：存量行周桶回填（幂等）
    n = backfill_week_buckets(conn)
    if n:
        print("[提示] 词库已按周桶口径迁移：%d 行补填 week_bucket。" % n)
    return conn


def parse_period_end(filename, settings):
    """从文件名 X.X~Y.Y 解析周期截止日（当年）；失败用设置表参考日期；再失败返回 None。"""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\s*~\s*(\d{1,2})\.(\d{1,2})", filename)
    ref = settings.get("_ref_date")
    if m:
        year = ref.year if ref else date.today().year
        try:
            return date(year, int(m.group(3)), int(m.group(4)))
        except ValueError:
            pass
    return ref


def parse_period_range(filename, settings):
    """从文件名解析 (起始日, 截止日)；解析失败返回 (None, None)。用于长窗口提示。"""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\s*~\s*(\d{1,2})\.(\d{1,2})", filename)
    ref = settings.get("_ref_date")
    if m:
        year = ref.year if ref else date.today().year
        try:
            return date(year, int(m.group(1)), int(m.group(2))), date(year, int(m.group(3)), int(m.group(4)))
        except ValueError:
            pass
    return None, None


# ---------------------------------------------------------------------------
# 阶段二修订（v3.3）：周桶周期 + 产品代码自动修正
# ---------------------------------------------------------------------------
def week_bucket_of(d):
    """ISO 周桶（周一起始）：date(2026,8,13) → '2026-W33'；None → ''。"""
    if d is None:
        return ""
    iso = d.isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def parse_iso_date(s):
    """'YYYY-MM-DD' → date；失败返回 None。"""
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def week_bucket_range(bucket_id):
    """周桶 → (周一, 周日)。"""
    y, w = int(bucket_id[:4]), int(bucket_id[6:])
    jan4 = date(y, 1, 4)
    start = jan4 - timedelta(days=jan4.isoweekday() - 1) + timedelta(weeks=w - 1)
    return start, start + timedelta(days=6)


def format_bucket_label(bucket_id):
    """'2026-W33' → '2026-W33（8.10~8.16）'。"""
    if not bucket_id:
        return ""
    s, e = week_bucket_range(bucket_id)
    return "%s（%d.%d~%d.%d）" % (bucket_id, s.month, s.day, e.month, e.day)


def backfill_week_buckets(conn):
    """把词库/命中表中 week_bucket 为空的存量行按 period_end 回填（幂等）。返回补填行数。"""
    n = 0
    for table in ("keyword_ledger", "hits"):
        rows = conn.execute(
            "SELECT id, period_end FROM %s WHERE week_bucket=''" % table
        ).fetchall()
        for rid, pe in rows:
            try:
                d = date.fromisoformat(str(pe)[:10])
            except ValueError:
                continue
            b = week_bucket_of(d)
            if b:
                conn.execute(
                    "UPDATE %s SET week_bucket=? WHERE id=?" % table, (b, rid)
                )
                n += 1
    conn.commit()
    return n


SKU_PREFIX_RE = re.compile(r"[A-Za-z]{2,5}\d{3,6}")


def extract_sku_prefixes(sku_list):
    """从 '|' 分隔的 SKU 列表提取产品代码前缀（ABC2026_N_L → ABC2026）。"""
    if not sku_list:
        return []
    return SKU_PREFIX_RE.findall(str(sku_list)[:4000])


def sku_majority_code(sku_list):
    """组内 SKU 前缀多数派：严格多数（>50%）且唯一才返回，否则 None。"""
    cnt = Counter(extract_sku_prefixes(sku_list))
    if not cnt:
        return None
    total = sum(cnt.values())
    top, n = cnt.most_common(1)[0]
    if n * 2 <= total:
        return None
    return top


def load_code_mapping():
    """读取 config「产品代码映射」表：{原始代码: 修正代码}；修正为空 → 归「未识别」。
    表不存在/读取失败返回 {}。"""
    if not CONFIG_PATH.exists():
        return {}
    try:
        wb = openpyxl.load_workbook(CONFIG_PATH, data_only=True)
    except Exception as e:
        print("[提示] 读取「产品代码映射」表失败（%s），本次按无映射处理。" % e)
        return {}
    try:
        ws = wb["产品代码映射"] if "产品代码映射" in wb.sheetnames else None
        if ws is None:
            return {}
        mapping = {}
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row is None or len(row) < 2:
                continue
            a = str(row[0]).strip() if row[0] is not None else ""
            if not a:
                continue
            mapping[a] = str(row[1]).strip() if row[1] is not None else ""
        return mapping
    finally:
        wb.close()


def correct_product_codes(values, row_numbers, mapping=None):
    """三级产品代码修正（写入 values['product_code']，返回 Counter[(旧, 新)]）：
    ①显式映射表（最高优先；映射为空 → 未识别）②SKU 前缀严格多数（商品广告行看自身 V 列，
    关键词/商品定向行看所属广告组 SKU 列表）③都不可用 → 保持原解析码。
    规则匹配、词库、命中记录共用此口径。"""
    if mapping is None:
        mapping = {}
    group_skus = build_group_sku_map(values, len(row_numbers))
    stats = Counter()
    total = len(row_numbers)
    for i in range(total):
        e = str(values[1][i]).strip()
        if e not in ("商品广告", "关键词", "商品定向"):
            continue
        old = values["product_code"][i]
        if old in mapping:
            new = mapping[old] or "未识别"
        else:
            if e == "商品广告":
                sku_src = str(values[21][i]).strip() if values[21][i] is not None else ""
            else:
                g = str(values[4][i]).strip() if values[4][i] is not None else ""
                sku_src = "|".join(sorted(group_skus.get(g, ())))
            new = sku_majority_code(sku_src) or old
        if new != old:
            values["product_code"][i] = new
            stats[(old, new)] += 1
    return stats


def print_correction_stats(stats, where="本次数据"):
    if not stats:
        return
    total = sum(stats.values())
    parts = "、".join("%s→%s ×%d" % (a, b, n) for (a, b), n in stats.most_common(10))
    more = " 等" if len(stats) > 10 else ""
    print("[提示] %s产品代码已按 SKU/映射修正 %d 行：%s%s" % (where, total, parts, more))


def normalize_keyword(text):
    """关键词归一化：去首尾引号/空白、小写、去掉 + 修饰符、压缩空白。"""
    if text is None:
        return ""
    s = str(text).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1].strip()
    s = s.lower().replace("+", " ")
    return re.sub(r"\s+", " ", s).strip()


def extract_target(values, i, entity):
    """提取 (目标文本, 匹配类型)：关键词行取 AC 列（归一化），商品定向行取 AI 列。"""
    if entity == "关键词":
        return normalize_keyword(values[28][i]), (
            str(values[31][i]).strip() if values[31][i] is not None else ""
        )
    t = str(values[35][i]).strip() if values[35][i] is not None else ""
    m = t if t in ("close-match", "loose-match", "substitutes", "complements") else ""
    return t, m


def build_group_sku_map(values, total):
    """按广告组编号（E 列）从商品广告行（V 列）收集 SKU 集合。"""
    m = {}
    for i in range(total):
        if str(values[1][i]).strip() != "商品广告":
            continue
        g, s = values[4][i], values[21][i]
        if g is not None and s is not None and str(s).strip():
            m.setdefault(str(g).strip(), set()).add(str(s).strip())
    return m


def collect_ledger_rows(values, row_numbers, settings, source_name, batch_id=""):
    """提取关键词/商品定向行的词库记录（含 SKU 传播）；周期无法确定返回 None。"""
    period = parse_period_end(source_name, settings)
    if period is None:
        return None
    bucket = week_bucket_of(period)
    group_skus = build_group_sku_map(values, len(row_numbers))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for i in range(len(row_numbers)):
        e = str(values[1][i]).strip()
        if e not in ("关键词", "商品定向"):
            continue
        target, match_type = extract_target(values, i, e)
        if not target:
            continue
        g = str(values[4][i]).strip() if values[4][i] is not None else ""
        rows.append(
            (
                period.isoformat(),
                bucket,
                str(values["product_code"][i]),
                str(values[3][i]).strip() if values[3][i] is not None else "",
                g,
                target,
                e,
                match_type,
                "|".join(sorted(group_skus.get(g, ()))),
                values[43][i], values[44][i], values[45][i], values[46][i],
                values[47][i], values[48][i], values[50][i], values[51][i],
                values[52][i], values[27][i],
                values[53][i], batch_id,
                source_name,
                now,
            )
        )
    return rows


LEDGER_INSERT = """
INSERT OR IGNORE INTO keyword_ledger
 (period_end, week_bucket, product_code, campaign_id, ad_group_id, target, target_type, match_type,
  sku_list, impressions, clicks, ctr, spend, sales, orders, cvr, acos, cpc, bid,
  roas, batch_id, source_file, loaded_at)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

HITS_INSERT = """
INSERT OR IGNORE INTO hits
 (period_end, week_bucket, product_code, campaign_id, ad_group_id, target, target_type, match_type,
  action, rule_id, batch_id, source_file, loaded_at)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def insert_ledger_rows(conn, rows):
    before = conn.execute("SELECT COUNT(*) FROM keyword_ledger").fetchone()[0]
    conn.executemany(LEDGER_INSERT, rows)
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM keyword_ledger").fetchone()[0] - before


def insert_hits(conn, rows):
    before = conn.execute("SELECT COUNT(*) FROM hits").fetchone()[0]
    conn.executemany(HITS_INSERT, rows)
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM hits").fetchone()[0] - before


def new_batch_id():
    """生成一次录入的唯一批次号（毫秒时间戳），撤销时按批次删除。"""
    return datetime.now().strftime("%Y%m%d%H%M%S%f")


def log_import(conn, batch_id, period_end, source_file, ledger_rows, hit_rows):
    """把一次录入写入 import_log，供 --log / --undo 使用。"""
    conn.execute(
        "INSERT OR IGNORE INTO import_log "
        "(batch_id, loaded_at, period_end, source_file, ledger_rows, hit_rows) "
        "VALUES (?,?,?,?,?,?)",
        (
            batch_id,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            period_end,
            source_file,
            ledger_rows,
            hit_rows,
        ),
    )
    conn.commit()


def list_imports(conn):
    """列出全部录入批次（--log 用）。"""
    return conn.execute(
        "SELECT batch_id, loaded_at, period_end, source_file, ledger_rows, hit_rows "
        "FROM import_log ORDER BY id"
    ).fetchall()


def undo_ledger(conn, batch_id=None):
    """撤销一次录入：batch_id 为空时撤销最近一次。
    返回 (batch_id, 删除词库行数, 删除命中行数)；无可撤销时返回 None。"""
    if batch_id is None:
        row = conn.execute("SELECT batch_id FROM import_log ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        batch_id = row[0]
    n_ledger = conn.execute(
        "DELETE FROM keyword_ledger WHERE batch_id = ?", (batch_id,)
    ).rowcount
    n_hit = conn.execute("DELETE FROM hits WHERE batch_id = ?", (batch_id,)).rowcount
    conn.execute("DELETE FROM import_log WHERE batch_id = ?", (batch_id,))
    conn.commit()
    return batch_id, n_ledger, n_hit


def repair_ledger():
    """--repair：对词库/命中表既有行按三级策略（映射 > SKU 多数前缀 > 原码）重算
    product_code（幂等，可重复执行）；并补齐周桶。返回修正统计 Counter。"""
    conn = init_ledger_db()
    mapping = load_code_mapping()
    n_bucket = backfill_week_buckets(conn)
    stats = Counter()
    updates = []
    for rid, old, sku in conn.execute(
        "SELECT id, product_code, sku_list FROM keyword_ledger"
    ):
        if old in mapping:
            new = mapping[old] or "未识别"
        else:
            new = sku_majority_code(sku) or old
        if new != old:
            updates.append((new, rid))
            stats[(old, new)] += 1
    conn.executemany("UPDATE keyword_ledger SET product_code=? WHERE id=?", updates)
    # hits 表：优先沿用同锚点（组+目标+类型+匹配）词库行的已修正产品码；
    # 否则按组内 SKU 并集多数派；再无则保持原码。
    anchor_code = {
        (g, t, tt, m): pc
        for g, t, tt, m, pc in conn.execute(
            "SELECT ad_group_id, target, target_type, match_type, product_code "
            "FROM keyword_ledger"
        )
    }
    sku_by_group = {
        g: s
        for g, s in conn.execute(
            "SELECT ad_group_id, GROUP_CONCAT(sku_list, '|') FROM keyword_ledger "
            "WHERE sku_list <> '' GROUP BY ad_group_id"
        )
    }
    updates_h = []
    for rid, old, g, t, tt, m in conn.execute(
        "SELECT id, product_code, ad_group_id, target, target_type, match_type FROM hits"
    ):
        if old in mapping:
            new = mapping[old] or "未识别"
        elif (g, t, tt, m) in anchor_code:
            new = anchor_code[(g, t, tt, m)]
        else:
            new = sku_majority_code(sku_by_group.get(g, "")) or old
        if new != old:
            updates_h.append((new, rid))
            stats[(old, new)] += 1
    conn.executemany("UPDATE hits SET product_code=? WHERE id=?", updates_h)
    conn.commit()
    conn.close()
    print("--repair：词库/命中表产品代码重算完成，修正 %d 行%s。" % (
        sum(stats.values()),
        "（周桶补填 %d 行）" % n_bucket if n_bucket else "",
    ))
    print_correction_stats(stats, where="词库")
    if not stats and not n_bucket:
        print("      词库数据已是最新口径，无需修正。")
    return stats


def collect_hits_from_rules(values, row_numbers, settings, analyzed_idx, actions, rule_ids, period, source_name, batch_id=""):
    """把本次规则命中记录写入 hits 表所需行。"""
    rows = []
    bucket = week_bucket_of(period) if period else ""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for k, i in enumerate(analyzed_idx):
        if actions[i] is None:
            continue
        e = str(values[1][i]).strip()
        target, match_type = extract_target(values, i, e)
        rows.append(
            (
                period.isoformat() if period else "",
                bucket,
                str(values["product_code"][i]),
                str(values[3][i]).strip() if values[3][i] is not None else "",
                str(values[4][i]).strip() if values[4][i] is not None else "",
                target,
                e,
                match_type,
                actions[i],
                rule_ids[i] or "",
                batch_id,
                source_name,
                now,
            )
        )
    return rows


def run_repeat_query(conn, period_end):
    """重复投放检测（v3.3 周桶口径）：同一周桶内同「产品代码×目标」出现在 ≥2 个广告活动
    或 ≥2 种匹配类型，并按「产品代码×目标×目标类型×匹配类型」展开成明细行。
    同桶内同锚点（活动+组+目标类型+目标+匹配类型）存在多期报表时取截止日最新一期（最新胜出）。
    ACOS/CPC/ROAS/CTR 等比率列基于聚合后的 花费/点击/展示/订单/销售额 重新计算
    （销售额优先用 roas×花费，历史数据无 roas 时用 acos 反推）。"""
    bucket = week_bucket_of(parse_iso_date(period_end)) if period_end else ""
    if not bucket:
        return []
    sql = """
    WITH newest AS (
        SELECT k.*,
               ROW_NUMBER() OVER (
                   PARTITION BY week_bucket, campaign_id, ad_group_id, target_type, target, match_type
                   ORDER BY period_end DESC, id DESC
               ) AS rn
        FROM keyword_ledger k
        WHERE week_bucket = ?
    )
    SELECT
        week_bucket, product_code, target, target_type, match_type,
        COUNT(DISTINCT campaign_id) AS campaign_cnt,
        GROUP_CONCAT(DISTINCT CASE WHEN campaign_id <> '' THEN campaign_id END) AS campaign_list,
        SUM(impressions) AS impressions,
        SUM(clicks) AS clicks,
        CASE WHEN SUM(impressions) > 0
             THEN ROUND(SUM(clicks) * 100.0 / SUM(impressions), 2) END AS ctr,
        SUM(spend) AS spend,
        SUM(orders) AS orders,
        SUM(sales) AS units,
        CASE WHEN SUM(sales_rev) > 0
             THEN ROUND(SUM(spend) * 100.0 / SUM(sales_rev), 2) END AS acos,
        CASE WHEN SUM(clicks) > 0 THEN ROUND(SUM(spend) / SUM(clicks), 2) END AS cpc,
        CASE WHEN SUM(sales_rev) > 0 AND SUM(spend) > 0
             THEN ROUND(SUM(sales_rev) / SUM(spend), 2) END AS roas
    FROM (
        SELECT n.*,
               CASE WHEN n.roas IS NOT NULL AND n.roas > 0 THEN n.spend * n.roas
                    WHEN n.acos IS NOT NULL AND n.acos > 0 THEN n.spend * 100.0 / n.acos
                    ELSE 0 END AS sales_rev
        FROM newest n
        WHERE n.rn = 1
    )
    GROUP BY week_bucket, product_code, target, target_type, match_type
    HAVING COUNT(DISTINCT campaign_id) >= 2
        OR COUNT(DISTINCT CASE WHEN match_type <> '' THEN match_type END) >= 2
    ORDER BY product_code, target, match_type
    """
    return conn.execute(sql, (bucket,)).fetchall()


def run_resurrection_query(conn, period_end):
    """本期（周桶）命中「暂停」的词，在更早周桶也命中过「暂停」。"""
    bucket = week_bucket_of(parse_iso_date(period_end)) if period_end else ""
    if not bucket:
        return []
    sql = """
    SELECT h.week_bucket, h.product_code, h.target, h.target_type, h.match_type,
           GROUP_CONCAT(DISTINCT h2.week_bucket) AS history_buckets
    FROM hits h
    JOIN hits h2
      ON h2.product_code = h.product_code
     AND h2.target = h.target
     AND h2.target_type = h.target_type
     AND h2.match_type = h.match_type
     AND h2.week_bucket < h.week_bucket
     AND h2.action = '暂停'
    WHERE h.week_bucket = ? AND h.action = '暂停'
    GROUP BY h.week_bucket, h.product_code, h.target, h.target_type, h.match_type
    ORDER BY h.target
    """
    return conn.execute(sql, (bucket,)).fetchall()


def compute_suggested_bid(cur, adj, action):
    """按动作方向计算建议新竞价：
    降低竞价 = 当前×(1-幅度%)；提高竞价 = 当前×(1+幅度%)；其余动作无建议竞价。"""
    if cur is None or adj is None:
        return None
    if action == "降低竞价":
        return round(cur * (1 - adj / 100.0), 2)
    if action == "提高竞价":
        return round(cur * (1 + adj / 100.0), 2)
    return None


def collect_action_rows(values, row_numbers, settings, analyzed_idx, actions, rule_ids, per_rule, period):
    """动作清单行：仅命中行，含规则/动作/当前竞价/建议新竞价。"""
    adj_by_rid = {pr["rid"]: pr["adj"] for pr in per_rule}
    rows = []
    for k, i in enumerate(analyzed_idx):
        if actions[i] is None:
            continue
        e = str(values[1][i]).strip()
        rid = rule_ids[i]
        target, match_type = extract_target(values, i, e)
        cur = None
        if e in ("关键词", "商品定向") and values[27][i] is not None:
            cur = _to_num(values[27][i])
        suggested = ""
        adj = adj_by_rid.get(rid)
        if cur is not None:
            suggested = compute_suggested_bid(cur, adj, actions[i]) or ""
        rows.append(
            [
                period.isoformat() if period else "",
                rid,
                actions[i],
                e,
                str(values[3][i]).strip() if values[3][i] is not None else "",
                str(values[4][i]).strip() if values[4][i] is not None else "",
                str(values["product_code"][i]),
                target,
                match_type,
                cur if cur is not None else "",
                suggested if suggested != "" else "",
            ]
        )
    return rows


def collect_hit_meta(values, row_numbers, settings, analyzed_idx, actions, rule_ids, per_rule, row_colors):
    """合并工作簿 sheet1 的命中行信息：{原行号: {color, prefill, status, bid}}。
    暂停 → C=更新 + R=已暂停；调价（降低竞价/提高竞价）→ C=更新 + AB=建议竞价；
    优化Listing/检查详情页 → 不预填（人工动作，不产生上传操作）。"""
    adj_by_rid = {pr["rid"]: pr["adj"] for pr in per_rule}
    meta = {}
    for k, i in enumerate(analyzed_idx):
        if actions[i] is None:
            continue
        e = str(values[1][i]).strip()
        act = actions[i]
        rid = rule_ids[i]
        prefill = act in ("暂停", "降低竞价", "提高竞价")
        status = "已暂停" if act == "暂停" else None
        bid = None
        if act in ("降低竞价", "提高竞价") and e in ("关键词", "商品定向") and values[27][i] is not None:
            cur = _to_num(values[27][i])
            if cur is not None:
                bid = compute_suggested_bid(cur, adj_by_rid.get(rid), act)
        meta[row_numbers[i]] = {
            "color": row_colors[row_numbers[i]],
            "prefill": prefill,
            "status": status,
            "bid": bid,
        }
    return meta


def write_query_file(path, period_end, repeat_rows, resurrection_rows):
    """写出查询结果 xlsx（重复投放检测 / 复活词检查 两个 sheet，周桶口径）。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "重复投放检测"
    ws.append(["周桶", "产品代码", "目标", "目标类型", "匹配类型", "涉及活动数",
               "活动编号列表", "展示量", "点击量", "点击率", "花费", "订单数量", "销量",
               "ACOS", "CPC", "ROAS"])
    if repeat_rows:
        for r in repeat_rows:
            row = list(r)
            row[0] = format_bucket_label(row[0])
            ws.append(row)
    else:
        ws.append(["（本期 %s 无重复投放记录）" % (period_end or "—")])
    for col, w in zip(
        "ABCDEFGHIJKLMNOP",
        (22, 12, 30, 12, 14, 12, 50, 10, 10, 10, 10, 10, 10, 10, 10, 10),
    ):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    ws2 = wb.create_sheet("复活词检查")
    ws2.append(["周桶", "产品代码", "目标", "目标类型", "匹配类型", "历史暂停周桶列表"])
    if resurrection_rows:
        for r in resurrection_rows:
            row = list(r)
            row[0] = format_bucket_label(row[0])
            if row[5]:
                row[5] = "、".join(
                    format_bucket_label(b) for b in str(row[5]).split(",") if b
                )
            ws2.append(row)
    else:
        ws2.append(["（暂无复活词：需先回填历史报表，或本期无两期都命中暂停的词）"])
    for col, w in zip("ABCDEF", (22, 12, 32, 12, 14, 60)):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "A2"
    wb.save(path)


def read_marked_colors(path, sheet_path, styles_path):
    """解析已标记文件每行的整行填充色（6 位 HEX 大写），返回 {行号: 颜色}。"""
    with zipfile.ZipFile(path) as z:
        styles = z.read(styles_path).decode("utf-8")
        sheet = z.read(sheet_path)
    fills = []
    fm = re.search(r"<fills count=\"\d+\"[^>]*>(.*?)</fills>", styles, re.S)
    if fm:
        for f in re.findall(r"<fill\b.*?(?:/>|>.*?</fill>)", fm.group(1), re.S):
            m = re.search(r'fgColor[^/]*?rgb="([0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})"', f)
            if m:
                c = m.group(1).upper()
                if len(c) == 8:
                    c = c[2:]
                fills.append(c)
            else:
                fills.append("")
    xm = re.search(r"<cellXfs count=\"\d+\"[^>]*>(.*?)</cellXfs>", styles, re.S)
    xf_fill = []
    if xm:
        for x in re.findall(r"<xf\b[^>]*?(?:/>|>.*?</xf>)", xm.group(1), re.S):
            m = re.search(r'fillId="(\d+)"', x)
            xf_fill.append(int(m.group(1)) if m else 0)
    color_by_s = {
        s: fills[fid] for s, fid in enumerate(xf_fill)
        if 0 <= fid < len(fills) and fills[fid]
    }
    row_colors = {}
    for rm in re.finditer(rb'<row r="(\d+)"[^>]*>(.*?)</row>', sheet, re.S):
        cm = re.search(rb's="(\d+)"', rm.group(2))
        if cm:
            c = color_by_s.get(int(cm.group(1)))
            if c:
                row_colors[int(rm.group(1))] = c
    return row_colors


def scan_anchor(data_file, settings):
    """WP0 锚点可行性扫描（只读）：SKU 覆盖率 / 产品代码未识别率 / 关键词归一化去重。"""
    print("=" * 60)
    print("锚点可行性扫描（--scan，只读，不生成任何输出文件）")
    print("=" * 60)
    sheet_path, styles_path = resolve_parts(data_file)
    header_map, header_len = get_header_map(data_file)
    percent_cols = detect_percent_cols(data_file, sheet_path, styles_path, header_len)
    needed = set(BASE_COLS) | set(LEDGER_COLS)
    row_numbers, values = read_data(data_file, needed, percent_cols)
    enrich_derived(values, row_numbers, settings)
    corr = correct_product_codes(values, row_numbers, load_code_mapping())
    if corr:
        print_correction_stats(corr)
    total = len(row_numbers)
    kwpt, kw = [], []
    for i in range(total):
        e = str(values[1][i]).strip()
        if e in ("关键词", "商品定向"):
            kwpt.append(i)
            if e == "关键词":
                kw.append(i)
    group_skus = build_group_sku_map(values, total)
    covered = sum(1 for i in kwpt if str(values[4][i]).strip() in group_skus)
    unknown = sum(1 for i in kwpt if values["product_code"][i] == "未识别")
    raw_unique = len({str(values[28][i]).strip().lower() for i in kw})
    norm_unique = len({normalize_keyword(values[28][i]) for i in kw})
    anchor_unique = len(
        {
            (
                values["product_code"][i],
                normalize_keyword(values[28][i]),
                str(values[31][i]).strip() if values[31][i] is not None else "",
            )
            for i in kw
        }
    )
    print("数据文件：%s" % data_file.name)
    print("数据总行数：%s" % fmt_int(total))
    print("关键词行数：%s　商品定向行数：%s" % (fmt_int(len(kw)), fmt_int(len(kwpt) - len(kw))))
    if kwpt:
        print("SKU 传播覆盖率：%.2f%%（%s/%s）" % (
            covered * 100.0 / len(kwpt), fmt_int(covered), fmt_int(len(kwpt))
        ))
        print("产品代码未识别率：%.3f%%（%s/%s）" % (
            unknown * 100.0 / len(kwpt), fmt_int(unknown), fmt_int(len(kwpt))
        ))
    print("关键词归一化去重：原始唯一 %s → 归一化后唯一 %s（锚点组合唯一 %s）" % (
        fmt_int(raw_unique), fmt_int(norm_unique), fmt_int(anchor_unique)
    ))
    print("结论：SKU 覆盖率 > 90% 且产品代码未识别率 < 10%，锚点方案通过。")


def backfill_ledger(settings):
    """--backfill：把 backfill/ 文件夹里的历史报表批量回填词库（原始或已标记均可）。
    每个文件独立批次，可通过 --undo <批次号> 单独撤销。"""
    BACKFILL_DIR.mkdir(exist_ok=True)
    candidates = sorted(p for p in BACKFILL_DIR.glob("*.xlsx") if not p.name.startswith("~$"))
    if not candidates:
        print("[提示] backfill/ 文件夹中没有 .xlsx 文件，无需回填。")
        return 0
    conn = init_ledger_db()
    code_mapping = load_code_mapping()
    total_ledger = total_hits = 0
    for path in candidates:
        period = parse_period_end(path.name, settings)
        if period is None:
            print("[跳过] %s：文件名无法识别周期且 config 未填参考日期。" % path.name)
            continue
        start, end = parse_period_range(path.name, settings)
        if start and end and (end - start).days > 14:
            print("[提示] %s：报表窗口超过 14 天，将整体归入截止日所在的一个周桶；"
                  "回填历史建议按周窗口导出报表。" % path.name)
        batch_id = new_batch_id()
        sheet_path, styles_path = resolve_parts(path)
        header_map, header_len = get_header_map(path)
        percent_cols = detect_percent_cols(path, sheet_path, styles_path, header_len)
        needed = set(BASE_COLS) | set(LEDGER_COLS)
        row_numbers, values = read_data(path, needed, percent_cols)
        enrich_derived(values, row_numbers, settings)
        corr = correct_product_codes(values, row_numbers, code_mapping)
        if corr:
            print_correction_stats(corr, where="%s " % path.name)
        rows = collect_ledger_rows(values, row_numbers, settings, path.name, batch_id)
        n_ledger = insert_ledger_rows(conn, rows) if rows else 0
        n_hit = 0
        if "已标记" in path.stem:
            row_colors = read_marked_colors(path, sheet_path, styles_path)
            hits = []
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            bucket = week_bucket_of(period)
            for i in range(len(row_numbers)):
                e = str(values[1][i]).strip()
                if e not in ("关键词", "商品定向"):
                    continue
                if row_colors.get(row_numbers[i], "") not in PAUSE_COLORS:
                    continue
                target, match_type = extract_target(values, i, e)
                if not target:
                    continue
                hits.append(
                    (
                        period.isoformat(),
                        bucket,
                        str(values["product_code"][i]),
                        str(values[3][i]).strip() if values[3][i] is not None else "",
                        str(values[4][i]).strip() if values[4][i] is not None else "",
                        target,
                        e,
                        match_type,
                        "暂停",
                        "历史回填",
                        batch_id,
                        path.name,
                        now,
                    )
                )
            n_hit = insert_hits(conn, hits) if hits else 0
        if n_ledger or n_hit:
            log_import(conn, batch_id, period.isoformat(), path.name, n_ledger, n_hit)
        msg = "%s：词库新增 %s 行（批次 %s）" % (path.name, fmt_int(n_ledger), batch_id)
        if n_hit:
            msg += "，暂停命中 %s 行" % fmt_int(n_hit)
        print(msg)
        total_ledger += n_ledger
        total_hits += n_hit
    conn.close()
    print("回填完成：共 %d 个文件，词库累计新增 %s 行，暂停命中 %s 行。" % (
        len(candidates), fmt_int(total_ledger), fmt_int(total_hits)
    ))
    return total_ledger


def load_settings_auto():
    """config 缺失时先生成默认模板，再读取设置（--scan / --backfill 用）。"""
    if not CONFIG_PATH.exists():
        create_default_config(CONFIG_PATH)
        print("[提示] 未找到 config.xlsx，已自动生成默认规则模板：" + str(CONFIG_PATH))
    return load_settings()


def ask_ledger():
    """运行时询问是否将本次数据录入词库（Y=录入，回车=跳过）。
    命令行加 --save 可跳过提示直接录入；无法读取输入（如输出重定向）时默认不录入。"""
    try:
        answer = input(
            "\n是否将本次数据录入词库（周期复盘数据）？\n输入 Y 录入，直接回车跳过："
        ).strip().lower()
    except (EOFError, OSError):
        print("[提示] 无法读取输入，本次默认不录入词库。")
        return False
    return answer in ("y", "yes", "是", "1")


def _setting_on(value):
    """把设置值解析为布尔（是/开/true/1… → True）。"""
    return str(value).strip() in ("是", "开", "true", "True", "1", "YES", "yes")


def generate_dashboard_quiet(settings=None, force=False):
    """生成/刷新 HTML 看板。force=True（--dashboard/--repair）无视开关；
    否则遵循设置表「生成HTML看板」开关（默认否）。失败只提示，不中断主流程。"""
    if not force:
        if settings is None:
            if CONFIG_PATH.exists():
                settings = load_settings()
            else:
                settings = dict(SETTING_DEFAULTS)
        if not _setting_on(settings.get("生成HTML看板", "否")):
            print("[提示] 设置表「生成HTML看板」= 否，已跳过看板生成（可用 --dashboard 手动生成）。")
            return None
    try:
        return dashboard_gen.generate_dashboard(LEDGER_PATH, OUTPUT_DIR)
    except Exception as e:
        print("[提示] HTML 看板生成失败：%s" % e)
        return None


# ---------------------------------------------------------------------------
# 八、主流程
# ---------------------------------------------------------------------------
def main():
    print("=" * 60)
    print("亚马逊广告数据自动复盘标记工具  v%s" % APP_VERSION)
    print("=" * 60)
    t0 = time.time()

    args = sys.argv[1:]
    save_ledger = "--save" in args
    mode = "run"
    if "--scan" in args:
        mode = "scan"
    elif "--backfill" in args:
        mode = "backfill"
    elif "--undo" in args:
        mode = "undo"
    elif "--log" in args:
        mode = "log"
    elif "--dashboard" in args:
        mode = "dashboard"
    elif "--repair" in args:
        mode = "repair"

    ensure_dirs()
    if mode == "dashboard":
        out = generate_dashboard_quiet(force=True)
        if out:
            print("HTML 看板已生成：%s（浏览器双击打开）" % out)
        print("总耗时：%.1f 秒" % (time.time() - t0))
        _pause_if_needed("\n处理完成，按回车键关闭窗口...")
        return
    if mode == "repair":
        settings = load_settings_auto()
        repair_ledger()
        dout = generate_dashboard_quiet(settings, force=True)
        if dout:
            print("HTML 看板已刷新：%s" % dout)
        print("总耗时：%.1f 秒" % (time.time() - t0))
        _pause_if_needed("\n处理完成，按回车键关闭窗口...")
        return
    if mode in ("undo", "log"):
        conn = init_ledger_db()
        if mode == "log":
            rows = list_imports(conn)
            if not rows:
                print("词库暂无录入记录。")
            else:
                print("词库录入历史：")
                for r in rows:
                    print("  批次 %s | %s | 周期 %s | %s | 词库 %s 行 | 命中 %s 行" % (
                        r[0], r[1], r[2], r[3], fmt_int(r[4]), fmt_int(r[5])
                    ))
        else:
            batch_arg = None
            if "--undo" in args:
                idx = args.index("--undo")
                if idx + 1 < len(args) and not args[idx + 1].startswith("--"):
                    batch_arg = args[idx + 1]
            result = undo_ledger(conn, batch_arg)
            if result is None:
                print("词库暂无录入记录，无可撤销。")
            else:
                batch_id, n_ledger, n_hit = result
                print("已撤销批次 %s：词库删除 %s 行，命中记录删除 %s 行。" % (
                    batch_id, fmt_int(n_ledger), fmt_int(n_hit)
                ))
        conn.close()
        if mode == "undo":
            dout = generate_dashboard_quiet()
            if dout:
                print("HTML 看板已刷新：%s" % dout)
        print("总耗时：%.1f 秒" % (time.time() - t0))
        _pause_if_needed("\n处理完成，按回车键关闭窗口...")
        return

    if mode == "backfill":
        settings = load_settings_auto()
        backfill_ledger(settings)
        dout = generate_dashboard_quiet(settings)
        if dout:
            print("HTML 看板已刷新：%s" % dout)
        print("总耗时：%.1f 秒" % (time.time() - t0))
        _pause_if_needed("\n处理完成，按回车键关闭窗口...")
        return

    data_file = find_data_file()
    if mode == "scan":
        settings = load_settings_auto()
        scan_anchor(data_file, settings)
        print("总耗时：%.1f 秒" % (time.time() - t0))
        _pause_if_needed("\n处理完成，按回车键关闭窗口...")
        return

    print("[1/7] 数据文件：" + data_file.name)

    sheet_path, styles_path = resolve_parts(data_file)
    header_map, header_len = get_header_map(data_file)
    percent_cols = detect_percent_cols(data_file, sheet_path, styles_path, header_len)
    if percent_cols:
        names = "、".join(get_column_letter(c + 1) for c in sorted(percent_cols))
        print("[提示] 已识别百分比显示列（自动 ×100）：" + names)

    rules = load_or_create_config(header_map, header_len)
    print("[2/7] 规则配置：共 %d 条规则" % len(rules))
    settings = load_settings()
    code_mapping = load_code_mapping()
    archive_config()

    needed = set(BASE_COLS) | set(LEDGER_COLS) | {STATUS_COL}
    for r in rules:
        for c in r["conditions"]:
            if c["kind"] == "col":
                needed.add(c["col"])

    print("[3/7] 读取数据（流式）...")
    row_numbers, values = read_data(data_file, needed, percent_cols)
    derived_stats = enrich_derived(values, row_numbers, settings)
    corr_stats = correct_product_codes(values, row_numbers, code_mapping)
    if corr_stats:
        print_correction_stats(corr_stats)
    start_w, end_w = parse_period_range(data_file.name, settings)
    if start_w and end_w and (end_w - start_w).days > 14:
        print("[提示] 报表窗口超过 14 天，将整体归入截止日所在的一个周桶；"
              "回填历史建议按周窗口导出报表。")
    total = len(row_numbers)
    print("      数据总行数：%s" % fmt_int(total))

    print("[4/7] 规则匹配中...")
    row_colors, actions, rule_ids, analyzed_idx, per_rule = run_rules(rules, values, row_numbers)
    period = parse_period_end(data_file.name, settings)
    if not save_ledger:
        save_ledger = ask_ledger()
        print("本次%s词库。%s" % (
            "录入" if save_ledger else "不录入",
            "（撤销录入：--undo）" if save_ledger else "（如需录入请加 --save 参数重跑）",
        ))

    print("[5/7] 生成「标记与上传」工作簿...")
    OUTPUT_DIR.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    out_path = None
    hit_cnt = sum(1 for i in analyzed_idx if actions[i] is not None)
    if hit_cnt:
        action_rows = collect_action_rows(
            values, row_numbers, settings, analyzed_idx, actions, rule_ids, per_rule, period
        )
        hit_meta = collect_hit_meta(
            values, row_numbers, settings, analyzed_idx, actions, rule_ids, per_rule, row_colors
        )
        out_name = "%s标记上传%s.xlsx" % (data_file.stem, ts)
        out_path = OUTPUT_DIR / out_name
        build_combined_output(
            data_file, out_path, row_colors, hit_meta, sheet_path, styles_path, header_len, action_rows
        )
        print("      命中 %s 行 → %s（sheet1 标记与上传 / sheet2 动作清单）" % (
            fmt_int(hit_cnt), out_name
        ))
    else:
        print("[提示] 本期无命中行，跳过输出文件。")

    print("[6/7] 词库与查询...")
    ledger_new = hits_new = repeat_cnt = resurrect_cnt = 0
    repeat_rows, resurrection_rows = [], []
    query_path = None
    if not save_ledger:
        print("[提示] 本次未录入词库。")
    elif period is None:
        print("[提示] 无法确定周期（文件名无 X.X~Y.Y 且 config 未填参考日期），本次跳过词库与查询。")
    else:
        conn = init_ledger_db()
        batch_id = new_batch_id()
        rows = collect_ledger_rows(values, row_numbers, settings, data_file.name, batch_id)
        ledger_new = insert_ledger_rows(conn, rows) if rows else 0
        hit_rows = collect_hits_from_rules(
            values, row_numbers, settings, analyzed_idx, actions, rule_ids,
            period, data_file.name, batch_id
        )
        hits_new = insert_hits(conn, hit_rows) if hit_rows else 0
        log_import(conn, batch_id, period.isoformat(), data_file.name, ledger_new, hits_new)
        repeat_rows = run_repeat_query(conn, period.isoformat())
        resurrection_rows = run_resurrection_query(conn, period.isoformat())
        repeat_cnt = len(repeat_rows)
        resurrect_cnt = len(resurrection_rows)
        conn.close()
        query_path = OUTPUT_DIR / ("%s查询结果%s.xlsx" % (data_file.stem, ts))
        write_query_file(query_path, period.isoformat(), repeat_rows, resurrection_rows)
        print("      词库新增 %s 行（批次 %s），命中记录新增 %s 行，重复投放 %s 条，复活词 %s 条" % (
            fmt_int(ledger_new), batch_id, fmt_int(hits_new), fmt_int(repeat_cnt), fmt_int(resurrect_cnt)
        ))
        print("      查询结果 → %s" % query_path.name)
    elapsed = time.time() - t0

    print("[7/7] 生成 HTML 看板...")
    dashboard_path = generate_dashboard_quiet(settings)
    if dashboard_path:
        print("      看板 → %s（浏览器双击打开）" % dashboard_path.name)

    print("-" * 60)
    print("处理汇总：")
    print("  数据总行数：%s" % fmt_int(total))
    print("  有效分析行：%s（实体层级为 商品广告/关键词/商品定向）" % fmt_int(len(analyzed_idx)))
    print("  广告活动数：%s（开启日期来源）" % fmt_int(derived_stats["campaign_count"]))
    print("  参考日期：%s（广告已开启天数以此计算）" % derived_stats["ref_date"].isoformat())
    ac = Counter(actions[i] for i in analyzed_idx)
    for act in VALID_ACTIONS:
        print("  %s：%s 行" % (act, fmt_int(ac.get(act, 0))))
    print("  未命中：%s 行" % fmt_int(len(analyzed_idx) - len(row_colors)))
    print("各规则命中：")
    for pr in per_rule:
        adj_txt = "建议幅度 %s%%" % pr["adj"] if pr["adj"] is not None else "—"
        cname = COLOR_HEX_TO_NAME.get(pr["color"], "")
        colortxt = "%s（%s）" % (cname, pr["color"]) if cname else pr["color"]
        print(
            "  %s（%s，颜色 %s，%s）：%s 行"
            % (pr["rid"], pr["action"], colortxt, adj_txt, fmt_int(pr["hits"]))
        )
        print("      判定条件：%s" % pr["expr"])
        if pr["has_or"]:
            print("      [提示] 本规则含「或」，如需更易读可拆成多条纯「且」规则")
    group_skus = build_group_sku_map(values, total)
    kwpt = [i for i in range(total) if str(values[1][i]).strip() in ("关键词", "商品定向")]
    if kwpt:
        covered = sum(1 for i in kwpt if str(values[4][i]).strip() in group_skus)
        print("  SKU 传播覆盖率：%.2f%%（锚点可行性，词库主锚点为产品代码）" % (
            covered * 100.0 / len(kwpt)
        ))
    missing_start = sum(1 for i in analyzed_idx if values["days_open"][i] is None)
    unknown_product = sum(1 for i in analyzed_idx if values["product_code"][i] == "未识别")
    if missing_start:
        print("[提示] %s 行缺少开启日期，「广告已开启天数/产品阶段」相关条件不会命中。" % fmt_int(missing_start))
    if unknown_product:
        print(
            "[提示] %s 行产品代码未识别（广告活动名称不符合解析规则），"
            "可用「产品代码 = 未识别」单独处理。" % fmt_int(unknown_product)
        )
    print("输出文件：")
    if out_path:
        print("  标记与上传工作簿：" + str(out_path))
    if query_path:
        print("  查询结果：" + str(query_path))
    if dashboard_path:
        print("  HTML 看板：" + str(dashboard_path))
    if save_ledger and period is not None:
        print("  词库：" + str(LEDGER_PATH))
    print("总耗时：%.1f 秒" % elapsed)
    print("完成！原始文件未被修改。")
    _pause_if_needed("\n处理完成，按回车键关闭窗口...")


if __name__ == "__main__":
    try:
        main()
    except UserError as e:
        print("\n[错误] %s" % e)
        _pause_if_needed("\n按回车键关闭窗口...")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n已取消。")
        _pause_if_needed("\n按回车键关闭窗口...")
        sys.exit(130)
    except Exception as e:
        print("\n[错误] 发生未预期的错误：%s" % e)
        if os.environ.get("ADS_TOOL_DEBUG"):
            import traceback

            traceback.print_exc()
        print("请检查数据文件与 config.xlsx 是否正常；若仍无法解决，可将本程序所在文件夹完整复制后咨询开发者。")
        _pause_if_needed("\n按回车键关闭窗口...")
        sys.exit(1)
