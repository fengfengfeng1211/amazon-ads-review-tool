# -*- coding: utf-8 -*-
"""AOAS Ads V4 Windows 打包脚本（PyInstaller onedir，无控制台，M6/T9）。

用法：
    python scripts/build_v4.py --check-only   # 只检查打包前置文件与 PyInstaller 是否可用
    python scripts/build_v4.py                # 执行打包（需要本机已安装 PyInstaller >= 6.0）

约束：
- 不在脚本内联网安装 PyInstaller；缺失时给出中文提示并以退出码 2 结束。
- 不把任何真实业务数据、旧库、.aoas-dev 报告或缓存打入发行包（spec 仅收集源码/静态资源/迁移 SQL）。
- 构建后只在 dist/AOAS Ads/ 生成产物与说明；不自动提交/推送。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "AOAS_Ads_V4.spec"
ENTRY_PATH = ROOT / "run_aoas_v4.py"
REQUIRED_FILES = [
    SPEC_PATH,
    ENTRY_PATH,
    ROOT / "aoas_ads" / "static" / "index.html",
    ROOT / "aoas_ads" / "static" / "app.js",
    ROOT / "aoas_ads" / "static" / "chart.umd.min.js",
    ROOT / "aoas_ads" / "db" / "migrations" / "0001_initial.sql",
    ROOT / "packaging" / "AOAS_Ads_V4_version_info.txt",
    ROOT / "packaging" / "快速开始-V4.txt",
    ROOT / "requirements-v4-run.txt",
]
APP_VERSION = "4.0.0"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_environment() -> Dict[str, Any]:
    missing = [str(p.relative_to(ROOT)) for p in REQUIRED_FILES if not p.is_file()]
    pyinstaller_version: Optional[str] = None
    pyinstaller_spec = importlib.util.find_spec("PyInstaller")
    if pyinstaller_spec is not None:
        try:
            import PyInstaller

            pyinstaller_version = getattr(PyInstaller, "__version__", "unknown")
        except Exception as exc:  # noqa: BLE001
            pyinstaller_version = f"error: {exc}"
    openpyxl_version: Optional[str] = None
    if importlib.util.find_spec("openpyxl") is not None:
        try:
            import openpyxl

            openpyxl_version = getattr(openpyxl, "__version__", "unknown")
        except Exception as exc:  # noqa: BLE001
            openpyxl_version = f"error: {exc}"
    return {
        "python": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 9),
        "missing_files": missing,
        "pyinstaller_available": pyinstaller_spec is not None and not str(pyinstaller_version or "").startswith("error:"),
        "pyinstaller_version": pyinstaller_version,
        "openpyxl_version": openpyxl_version,
        "spec": str(SPEC_PATH),
        "entry": str(ENTRY_PATH),
    }


def _print_check(info: Dict[str, Any]) -> None:
    print("AOAS Ads V4 打包环境检查：")
    print(f"  Python：{info['python']}（{'满足 >=3.9' if info['python_ok'] else '版本过低'}）")
    print(f"  openpyxl：{info['openpyxl_version'] or '未安装'}")
    if info["pyinstaller_available"]:
        print(f"  PyInstaller：{info['pyinstaller_version']}（可用）")
    else:
        print("  PyInstaller：未安装（不可构建；本脚本不会联网自动安装）")
        print("  如需打包：在有网络的构建环境执行 pip install -r requirements-v4-dev.txt 或安装本地 wheel 后重试。")
    if info["missing_files"]:
        print("  缺少打包必需文件：" + "、".join(info["missing_files"]))
    else:
        print("  打包必需文件齐全：spec / 入口 / 静态资源 / 迁移 SQL / 版本信息 / 快速开始 / 运行依赖清单")
    print(f"  spec：{info['spec']}")


def build(clean_output: bool = True) -> Dict[str, Any]:
    info = check_environment()
    if not info["python_ok"]:
        print("构建失败：需要 Python 3.9+。")
        return {"ok": False, "exit_code": 2, "reason": "python_too_old"}
    if info["missing_files"]:
        print("构建失败：缺少打包必需文件：" + "、".join(info["missing_files"]))
        return {"ok": False, "exit_code": 2, "reason": "missing_files"}
    if not info["pyinstaller_available"]:
        print("构建失败：当前环境未安装 PyInstaller（>=6.0）。")
        print("本脚本不会联网安装依赖。请在构建环境安装 PyInstaller 后重试：pip install -r requirements-v4-dev.txt")
        return {"ok": False, "exit_code": 2, "reason": "pyinstaller_missing"}
    if not info["openpyxl_version"] or str(info["openpyxl_version"]).startswith("error:"):
        print("构建失败：当前环境缺少 openpyxl 运行依赖（读取/导出 Excel 必需）。")
        return {"ok": False, "exit_code": 2, "reason": "openpyxl_missing"}

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm"]
    if clean_output:
        cmd.append("--clean")
    cmd.append(str(SPEC_PATH))
    print("执行打包：", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        print(f"构建失败：PyInstaller 退出码 {proc.returncode}。")
        return {"ok": False, "exit_code": proc.returncode, "reason": "pyinstaller_failed"}

    dist_dir = ROOT / "dist" / "AOAS Ads"
    exe_path = dist_dir / "AOAS Ads.exe"
    if not exe_path.is_file():
        print(f"构建失败：未找到预期产物 {exe_path}。")
        return {"ok": False, "exit_code": 3, "reason": "output_missing"}

    # 发行包辅助文件：快速开始、双击入口（指向 exe）、校验清单
    quick_start = ROOT / "packaging" / "快速开始-V4.txt"
    if quick_start.is_file():
        shutil.copy2(quick_start, dist_dir / "快速开始-V4.txt")
    launcher = (
        "@echo off\r\nchcp 65001 >nul\r\ncd /d \"%~dp0\"\r\n"
        "start \"\" \"AOAS Ads.exe\"\r\n"
    )
    (dist_dir / "启动AOAS工作台.bat").write_bytes(launcher.encode("utf-8"))
    exe_sha = _sha256_file(exe_path)
    exe_size = exe_path.stat().st_size
    sums = [f"{exe_sha}  AOAS Ads.exe"]
    for extra_name in ("快速开始-V4.txt", "启动AOAS工作台.bat"):
        extra = dist_dir / extra_name
        if extra.is_file():
            sums.append(f"{_sha256_file(extra)}  {extra_name}")
    (dist_dir / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    result = {
        "ok": True,
        "exit_code": 0,
        "version": APP_VERSION,
        "dist_dir": str(dist_dir),
        "exe_path": str(exe_path),
        "exe_size_bytes": exe_size,
        "exe_sha256": exe_sha,
        "pyinstaller_version": info["pyinstaller_version"],
        "python": info["python"],
        "note": "构建成功但尚未自动完成实机双击/中文路径/只读目录/浏览器唤起验证，请按快速开始人工验证。",
    }
    print("构建完成：")
    print(f"  产物目录：{result['dist_dir']}")
    print(f"  可执行文件：{result['exe_path']}")
    print(f"  版本：{result['version']}")
    print(f"  大小：{exe_size} 字节（{exe_size / (1024 * 1024):.1f} MB）")
    print(f"  SHA256：{exe_sha}")
    print(f"  说明：{result['note']}")
    (ROOT / "dist" / "build_v4_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AOAS Ads V4 PyInstaller 打包脚本")
    parser.add_argument("--check-only", action="store_true", help="只检查环境与打包前置文件，不执行构建")
    parser.add_argument("--no-clean", action="store_true", help="构建时不传 --clean")
    args = parser.parse_args(argv)
    info = check_environment()
    if args.check_only:
        _print_check(info)
        return 0
    result = build(clean_output=not args.no_clean)
    return int(result.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())
