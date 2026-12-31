# -*- coding: utf-8 -*-
"""把 dashboard_assets/chart.umd.min.js 内嵌为 Python 常量模块 chartjs.py。
运行一次：python tests/_make_chartjs_module.py
"""
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SRC = BASE / "dashboard_assets" / "chart.umd.min.js"
DST = BASE / "chartjs.py"

js = SRC.read_text(encoding="utf-8")
assert "</script" not in js, "JS 内容含 </script，不能直接内联"
assert '"""' not in js, "JS 内容含三引号，不能直接内联"
assert len(js) > 50000, "JS 体积异常，疑似下载失败"

DST.write_text(
    "# -*- coding: utf-8 -*-\n"
    "# 自动生成，勿手改：Chart.js v4.4.9 UMD（离线内联用），来源 dashboard_assets/chart.umd.min.js\n"
    "# 版权：Chart.js contributors，MIT License（https://github.com/chartjs/Chart.js）\n"
    "# 注意：必须是 raw string，避免 JS 里的 \\n / \\\\ 等转义被 Python 二次解释。\n"
    'CHART_JS = r"""' + js + '"""\n',
    encoding="utf-8",
)
print("written:", DST, len(js), "bytes")
