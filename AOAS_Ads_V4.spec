# -*- mode: python ; coding: utf-8 -*-
# AOAS Ads V4 PyInstaller spec（第三阶段 M6/T9）
# 目标：无控制台 onedir，输出 dist/AOAS Ads/AOAS Ads.exe。
# 说明：静态资源（aoas_ads/static，含本地 chart.umd.min.js）、SQLite 迁移 SQL、
# 需求/运行说明与 openpyxl 数据文件随包分发；不打包任何业务数据/旧库/开发报告。
# 构建方式：python scripts/build_v4.py 或 build_v4.bat（需已安装 PyInstaller >= 6.0）。

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = globals().get("SPECPATH") or os.path.abspath(".")

datas = [
    (os.path.join(ROOT, "aoas_ads", "static"), os.path.join("aoas_ads", "static")),
    (os.path.join(ROOT, "aoas_ads", "db", "migrations"), os.path.join("aoas_ads", "db", "migrations")),
    (os.path.join(ROOT, "requirements-v4-run.txt"), "."),
    (os.path.join(ROOT, "requirements-v4-dev.txt"), "."),
    (os.path.join(ROOT, "packaging", "快速开始-V4.txt"), "."),
]
# 第三方运行依赖（openpyxl / et_xmlfile）的包数据/许可证随包分发
for package in ("openpyxl", "et_xmlfile"):
    try:
        datas += collect_data_files(package)
    except Exception:  # noqa: BLE001 - 依赖缺失时由构建脚本提前报错
        pass

hiddenimports = []
for package in ("aoas_ads", "openpyxl"):
    try:
        hiddenimports += collect_submodules(package)
    except Exception:  # noqa: BLE001
        pass
hiddenimports += ["et_xmlfile"]

a = Analysis(
    [os.path.join(ROOT, "run_aoas_v4.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AOAS Ads",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=os.path.join(ROOT, "packaging", "AOAS_Ads_V4_version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="AOAS Ads",
)
