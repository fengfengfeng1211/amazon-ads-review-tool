# -*- coding: utf-8 -*-
"""PyInstaller 打包入口脚本（V4 onedir 无控制台版本，T9/M6）。

仅给 ``AOAS_Ads_V4.spec`` 使用；源码运行仍用 ``python -m aoas_ads`` 或
``启动AOAS工作台.bat``。``aoas_ads.__main__`` 使用包内相对导入，打包时由本脚本
以顶层模块方式加载包后再调用入口。
"""

from __future__ import annotations

from aoas_ads.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
