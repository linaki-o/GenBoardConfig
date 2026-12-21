"""HIVIEW 端到端：Excel(HSI) × XML 引脚配置，核对 + 报告导出。

python tools/smoke_hiview.py [样例目录名]      # 默认 samples/HIVIEW

说明：HIVIEW 目前只做核对与报告，**不支持自动写回 XML** —— 差异需人工在
XML 中修改后重新核对。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from genboardconfig.app.report_usecase import ReportUseCase  # noqa: E402
from genboardconfig.app.context import Session  # noqa: E402
from genboardconfig.app.service_factory import (  # noqa: E402
    build_check_usecase,
    detect_series,
    profile_for_series,
)
from genboardconfig.infra.settings import load_settings  # noqa: E402


def main() -> int:
    sample = sys.argv[1] if len(sys.argv) > 1 else "HIVIEW"
    folder = ROOT / "samples" / sample
    excels = list(folder.glob("*.xlsx")) + list(folder.glob("*.XLSX"))
    headers = list(folder.glob("*.xml"))
    if not excels or not headers:
        print(f"未找到 {sample} 样例")
        return 1
    excel_src, c_src = excels[0], headers[0]

    tmp = Path(tempfile.mkdtemp(prefix="gbc_hiview_"))
    excel = tmp / excel_src.name
    cfile = tmp / c_src.name
    shutil.copy2(excel_src, excel)
    shutil.copy2(c_src, cfile)

    settings = load_settings()
    series = detect_series(cfile)
    profile = profile_for_series(settings, series)
    print(f"Excel：{excel_src.name}")
    print(f"配置：{c_src.name}")
    print(f"自动识别系列：{series.upper()}  档案：{profile.id if profile else None}")
    print("=" * 100)

    uc = build_check_usecase(settings, profile)
    session = Session(excel_path=str(excel), c_path=str(cfile))
    result = uc.run(session, progress=lambda m, p: None, use_llm=False)

    print(f"Excel 行数 {result.summary.excel_rows}   状态分布 {result.summary.counts}")
    print(f"XML 条目数 {result.summary.c_entries}")
    reqs = {r.id: r for r in result.requirements}
    print("-" * 100)
    for res in result.results:
        if res.status.value == "not_applicable":
            continue
        print(f"  {res.symbol:<12} {res.status.value:<12} {res.notes[:90]}")
        for attr in res.attribute_results:
            print(
                f"      {attr.label:<16} 期望={attr.expected:<16} 实际={attr.actual:<16}"
                f" → {attr.status.value}"
            )

    print("-" * 100)
    report_uc = ReportUseCase()
    html = report_uc.export_html(session, target=tmp / "report.html")
    csv = report_uc.export_csv(session, target=tmp / "report.csv")
    print(f"报告：{html.name} {html.stat().st_size} 字节 / {csv.name} {csv.stat().st_size} 字节")

    print("-" * 100)
    print("说明：HIVIEW 暂不支持自动写回 XML，差异需人工修改后重新核对。")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
