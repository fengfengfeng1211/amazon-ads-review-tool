# -*- coding: utf-8 -*-
"""``python -m aoas_ads`` 启动入口。"""

from __future__ import annotations

import argparse
import sys

from . import APP_NAME, APP_VERSION
from .launcher import run


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m aoas_ads", description=f"{APP_NAME} V{APP_VERSION} 本地工作台")
    parser.add_argument("--data-dir", default=None, help="运行数据目录（默认读取 AOAS_DATA_DIR 或 %%LOCALAPPDATA%%\\AOAS Ads）")
    parser.add_argument("--port", type=int, default=0, help="本地端口，默认 0 表示动态空闲端口（仅绑定 127.0.0.1）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器（测试/自动化使用）")
    parser.add_argument("--version", action="store_true", help="显示版本后退出")
    return parser


def main(argv=None) -> int:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    if args.version:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    return run(args.data_dir, no_browser=args.no_browser, port=args.port)


if __name__ == "__main__":
    raise SystemExit(main())
