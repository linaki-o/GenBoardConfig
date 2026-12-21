"""ESWIN 端到端：HSI Excel × PINFUNC 头文件，只核对不写回。

python tools/smoke_eswin.py [样例目录] [--no-llm] [--mock]
    默认 参考PIN脚/ESWIN；--no-llm 只跑确定性规则；--mock 强制离线 Mock 后端（不发网络请求）
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from genboardconfig.app.apply_usecase import ApplyUseCase  # noqa: E402
from genboardconfig.app.context import Session  # noqa: E402
from genboardconfig.app.service_factory import (  # noqa: E402
    build_check_usecase,
    detect_series,
    profile_for_series,
)
from genboardconfig.infra.settings import load_settings  # noqa: E402


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    use_llm = "--no-llm" not in sys.argv
    sample = ROOT / (args[0] if args else "参考PIN脚/ESWIN")
    excels = list(sample.glob("*.xlsx")) + list(sample.glob("*.XLSX"))
    headers = list(sample.glob("*.h"))
    if not excels or not headers:
        print(f"未找到 {sample} 下的 Excel / 头文件")
        return 1
    excel, cfile = excels[0], headers[0]

    settings = load_settings()
    if "--mock" in sys.argv:
        settings.set("llm.provider", "mock")
    series = detect_series(cfile)
    profile = profile_for_series(settings, series)
    print(f"Excel：{excel.name}")
    print(f"配置：{cfile.name}")
    print(f"自动识别系列：{series.upper()}  档案：{profile.id if profile else None}")
    print("=" * 100)

    uc = build_check_usecase(settings, profile)
    session = Session(excel_path=str(excel), c_path=str(cfile))
    result = uc.run(session, progress=lambda m, p: None, use_llm=use_llm)

    print(f"HSI 行数 {result.summary.excel_rows}   引脚区块 {result.summary.c_entries}")
    print(f"状态分布 {result.summary.counts}")
    print(f"模型调用 {result.llm_calls} 次")
    print("-" * 100)
    reqs = {r.id: r for r in result.requirements}
    entries = {e.id: e for e in result.entries}
    for res in result.results:
        entry = entries.get(res.matched_entry_ids[0]) if res.matched_entry_ids else None
        req = reqs.get(res.requirement_id)
        name = entry.function if entry else res.requirement_id
        row = f"HSI 第 {req.row_no} 行" if req and req.row_no else "HSI 无对应行"
        print(f"  {name:<22} {res.status.value:<14} {row:<14} {res.notes[:90]}")

    print("-" * 100)
    for warn in result.warnings:
        print(f"  ! {warn}")

    edits, skipped = ApplyUseCase().build_edits(session)
    print("-" * 100)
    print(f"可自动写回的修改：{len(edits)} 处（ESWIN 档案只报告不写回）")
    if edits:
        print("  预期为 0 处，请检查引擎是否误生成变更")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
