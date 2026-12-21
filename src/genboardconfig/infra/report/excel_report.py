"""核对报告输出：格式化 Excel (.xlsx)。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ...domain.models import CheckResult, CheckStatus, status_label

FONT_NAME = "Microsoft YaHei"

HEADER_BG = "1E3A5F"
SUB_HEADER_BG = "E2E8F0"
ZEBRA_BG = "F8FAFC"
BORDER_COLOR = "CBD5E1"
MUTED_FG = "475569"

# (字体色, 背景色)
LABEL_STYLES: dict[str, tuple[str, str]] = {
    "一致": ("166534", "DCFCE7"),
    "NC跳过": ("0E7490", "ECFEFF"),
    "不一致": ("991B1B", "FEE2E2"),
    "缺失": ("9A3412", "FFEDD5"),
    "Code 缺失信息": ("9A3412", "FFEDD5"),
    "HSI 缺失信息": ("92400E", "FEF3C7"),
    "歧义": ("5B21B6", "EDE9FE"),
    "不适用": ("475569", "F1F5F9"),
    "未解析": ("475569", "E2E8F0"),
}

ATTR_STATUS_STYLES: dict[str, tuple[str, str]] = {
    CheckStatus.MATCH.value: ("166534", "F0FDF4"),
    CheckStatus.MISMATCH.value: ("991B1B", "FEF2F2"),
    CheckStatus.MISSING.value: ("9A3412", "FFF7ED"),
    CheckStatus.AMBIGUOUS.value: ("5B21B6", "F5F3FF"),
    CheckStatus.NOT_APPLICABLE.value: ("64748B", "F8FAFC"),
}

_THIN = Side(style="thin", color=BORDER_COLOR)
_CELL_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def _font(size: float = 10, bold: bool = False, color: str = "0F172A") -> Font:
    return Font(name=FONT_NAME, size=size, bold=bold, color=color)


def _fill(color: str) -> PatternFill:
    return PatternFill(start_color=color, end_color=color, fill_type="solid")


def _display_width(text: str) -> int:
    """估算文本在 Excel 中的显示宽度（中文/全角按 2 计算）。"""
    width = 0
    for ch in text:
        width += 2 if ord(ch) > 0x7F else 1
    return width


def _estimate_row_height(values: Sequence[str], col_widths: Sequence[float], base: int = 20) -> float:
    max_lines = 1
    for value, col_w in zip(values, col_widths):
        if not value:
            continue
        usable = max(8.0, col_w - 2.0)
        lines = 0
        for part in str(value).splitlines() or [""]:
            w = _display_width(part)
            lines += max(1, int((w + usable - 1) // usable))
        if lines > max_lines:
            max_lines = lines
    return max(base, min(140.0, max_lines * 15.0 + 6.0))


def _style_status_cell(cell, label: str, bold: bool = True) -> None:
    fg, bg = LABEL_STYLES.get(label, ("0F172A", "E2E8F0"))
    cell.font = _font(10, bold=bold, color=fg)
    cell.fill = _fill(bg)
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _setup_print(ws) -> None:
    ws.views.sheetView[0].showGridLines = True
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _collect_summary_rows(result: CheckResult) -> list[tuple[str, int]]:
    match_plain = 0
    nc_skip = 0
    mismatch = 0
    code_missing = 0
    hsi_missing = 0
    other_missing = 0
    ambiguous = 0
    na = 0
    for res in result.results:
        if res.display_label == "NC跳过":
            nc_skip += 1
        elif res.status == CheckStatus.MATCH:
            match_plain += 1
        elif res.status == CheckStatus.MISMATCH:
            mismatch += 1
        elif res.status == CheckStatus.MISSING:
            if res.missing_source == "code":
                code_missing += 1
            elif res.missing_source == "hsi":
                hsi_missing += 1
            else:
                other_missing += 1
        elif res.status == CheckStatus.AMBIGUOUS:
            ambiguous += 1
        elif res.status == CheckStatus.NOT_APPLICABLE:
            na += 1
    rows: list[tuple[str, int]] = [
        ("一致", match_plain),
        ("NC跳过", nc_skip),
        ("不一致", mismatch),
        ("Code 缺失信息", code_missing),
        ("HSI 缺失信息", hsi_missing),
    ]
    if other_missing:
        rows.append(("缺失", other_missing))
    rows.extend([("歧义", ambiguous), ("不适用", na)])
    return rows


def _build_summary_sheet(ws, result: CheckResult) -> None:
    ws.title = "汇总"
    _setup_print(ws)

    ws.merge_cells("A1:C1")
    title = ws["A1"]
    title.value = "GPIO / HSI 配置核对报告"
    title.font = _font(14, bold=True, color="FFFFFF")
    title.fill = _fill(HEADER_BG)
    title.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 34

    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta_rows = [
        ("生成时间", now_text),
        ("Excel 文件", Path(result.excel_path).name if result.excel_path else "—"),
        ("板级配置", Path(result.c_path).name if result.c_path else "—"),
        ("核对总行数", len(result.results)),
    ]
    row_idx = 3
    for label, value in meta_rows:
        c_lbl = ws.cell(row=row_idx, column=1, value=label)
        c_lbl.font = _font(10, bold=True, color=MUTED_FG)
        c_lbl.fill = _fill(ZEBRA_BG)
        c_lbl.alignment = Alignment(horizontal="left", vertical="center")
        c_lbl.border = _CELL_BORDER
        ws.merge_cells(start_row=row_idx, start_column=2, end_row=row_idx, end_column=3)
        c_val = ws.cell(row=row_idx, column=2, value=value)
        c_val.font = _font(10, bold=(label == "核对总行数"))
        c_val.alignment = Alignment(horizontal="left", vertical="center")
        c_val.border = _CELL_BORDER
        ws.cell(row=row_idx, column=3).border = _CELL_BORDER
        ws.row_dimensions[row_idx].height = 22
        row_idx += 1

    row_idx += 1
    for col, text in enumerate(("状态分类", "数量", "占比"), start=1):
        c = ws.cell(row=row_idx, column=col, value=text)
        c.font = _font(10, bold=True, color="FFFFFF")
        c.fill = _fill(HEADER_BG)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = _CELL_BORDER
    ws.row_dimensions[row_idx].height = 24
    row_idx += 1

    total = len(result.results)
    for label, count in _collect_summary_rows(result):
        c1 = ws.cell(row=row_idx, column=1, value=label)
        _style_status_cell(c1, label, bold=True)
        c1.border = _CELL_BORDER

        c2 = ws.cell(row=row_idx, column=2, value=count)
        c2.font = _font(10, bold=(count > 0))
        c2.alignment = Alignment(horizontal="center", vertical="center")
        c2.border = _CELL_BORDER

        ratio = (count / total) if total else 0.0
        c3 = ws.cell(row=row_idx, column=3, value=ratio)
        c3.font = _font(10)
        c3.number_format = "0.0%"
        c3.alignment = Alignment(horizontal="center", vertical="center")
        c3.border = _CELL_BORDER
        ws.row_dimensions[row_idx].height = 22
        row_idx += 1

    # 合计行
    c_t1 = ws.cell(row=row_idx, column=1, value="总计")
    c_t1.font = _font(10, bold=True)
    c_t1.fill = _fill(SUB_HEADER_BG)
    c_t1.alignment = Alignment(horizontal="center", vertical="center")
    c_t1.border = _CELL_BORDER
    c_t2 = ws.cell(row=row_idx, column=2, value=total)
    c_t2.font = _font(10, bold=True)
    c_t2.fill = _fill(SUB_HEADER_BG)
    c_t2.alignment = Alignment(horizontal="center", vertical="center")
    c_t2.border = _CELL_BORDER
    c_t3 = ws.cell(row=row_idx, column=3, value=1.0 if total else 0.0)
    c_t3.font = _font(10, bold=True)
    c_t3.fill = _fill(SUB_HEADER_BG)
    c_t3.number_format = "0.0%"
    c_t3.alignment = Alignment(horizontal="center", vertical="center")
    c_t3.border = _CELL_BORDER
    ws.row_dimensions[row_idx].height = 24
    row_idx += 2

    if result.warnings:
        ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=3)
        wh = ws.cell(row=row_idx, column=1, value=f"告警与提示（{len(result.warnings)} 条）")
        wh.font = _font(10, bold=True, color="92400E")
        wh.fill = _fill("FEF3C7")
        wh.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        for col in range(1, 4):
            ws.cell(row=row_idx, column=col).border = _CELL_BORDER
        ws.row_dimensions[row_idx].height = 24
        row_idx += 1
        for warning in result.warnings:
            ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=3)
            wc = ws.cell(row=row_idx, column=1, value=warning)
            wc.font = _font(9, color="78350F")
            wc.fill = _fill("FFFBEB")
            wc.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            for col in range(1, 4):
                ws.cell(row=row_idx, column=col).border = _CELL_BORDER
            ws.row_dimensions[row_idx].height = _estimate_row_height([warning], [82.0], base=22)
            row_idx += 1

    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 48


def _build_detail_sheet(ws, result: CheckResult) -> None:
    ws.title = "核对明细"
    _setup_print(ws)

    reqs = {r.id: r for r in result.requirements}
    profile_mode = any(res.attribute_results for res in result.results)
    attr_labels: list[str] = []

    if profile_mode:
        for res in result.results:
            for attr in res.attribute_results:
                if attr.label and attr.label not in attr_labels:
                    attr_labels.append(attr.label)
        headers = [
            "Sheet",
            "Excel行号",
            "状态",
            "PIN Name (C列)",
            "Schematic Function (F列)",
            "Code GPIO",
            "置信度",
            *attr_labels,
            "说明",
        ]
        status_col = 3
        center_cols = {1, 2, 3, 6, 7}
        min_widths = [10, 10, 16, 24, 24, 14, 9, *([22] * len(attr_labels)), 42]
        max_widths = [16, 12, 18, 34, 30, 18, 10, *([34] * len(attr_labels)), 64]
    else:
        headers = [
            "Sheet",
            "Excel行号",
            "状态",
            "信号/网络",
            "GPIO",
            "期望值",
            "实际值",
            "置信度",
            "说明",
        ]
        status_col = 3
        center_cols = {1, 2, 3, 5, 8}
        min_widths = [10, 10, 14, 24, 10, 16, 16, 9, 42]
        max_widths = [16, 12, 18, 34, 12, 26, 26, 10, 64]

    # 表头
    for col_idx, text in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col_idx, value=text)
        c.font = _font(10, bold=True, color="FFFFFF")
        c.fill = _fill(HEADER_BG)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = _CELL_BORDER
    ws.row_dimensions[1].height = 28

    col_widths: list[float] = [float(w) for w in min_widths]
    row_texts: list[list[str]] = []

    for row_idx, res in enumerate(result.results, start=2):
        req = reqs.get(res.requirement_id)
        label = status_label(res.status, res.missing_source, res.display_label)
        zebra = ZEBRA_BG if row_idx % 2 == 1 else "FFFFFF"

        if profile_mode:
            attr_map = {a.label: a for a in res.attribute_results}
            attr_texts: list[str] = []
            attr_statuses: list[str] = []
            for a_lbl in attr_labels:
                attr = attr_map.get(a_lbl)
                if attr is None:
                    attr_texts.append("-")
                    attr_statuses.append("")
                elif attr.status == CheckStatus.NOT_APPLICABLE:
                    attr_texts.append("不适用")
                    attr_statuses.append(CheckStatus.NOT_APPLICABLE.value)
                else:
                    exp = attr.expected or "—"
                    act = attr.actual or "—"
                    attr_texts.append(f"{exp} → {act}")
                    attr_statuses.append(attr.status.value)
            values = [
                req.sheet if req else "",
                req.row_no if req else "",
                label,
                req.pin_name_raw if req else "",
                (req.net_name or req.config_key) if req else "",
                res.symbol or "-",
                round(res.confidence, 2),
                *attr_texts,
                res.notes,
            ]
        else:
            attr_statuses = []
            values = [
                req.sheet if req else "",
                req.row_no if req else "",
                label,
                (req.pin_name_raw or req.net_name) if req else "",
                req.gpio_num if req and req.gpio_num is not None else "",
                res.expected_value,
                res.current_value,
                round(res.confidence, 2),
                res.notes,
            ]

        for col_idx, val in enumerate(values, start=1):
            c = ws.cell(row=row_idx, column=col_idx, value=val)
            c.border = _CELL_BORDER
            c.fill = _fill(zebra)
            c.font = _font(9.5)
            horiz = "center" if col_idx in center_cols else "left"
            c.alignment = Alignment(horizontal=horiz, vertical="center", wrap_text=True)

            if col_idx == status_col:
                _style_status_cell(c, label, bold=True)
            elif col_idx == (7 if profile_mode else 8):
                c.number_format = "0.00"
            elif profile_mode and 8 <= col_idx < 8 + len(attr_labels):
                st = attr_statuses[col_idx - 8]
                if st in ATTR_STATUS_STYLES:
                    fg, bg = ATTR_STATUS_STYLES[st]
                    c.font = _font(9.5, color=fg)
                    c.fill = _fill(bg)

            text = "" if val is None else str(val)
            col_widths[col_idx - 1] = min(
                max_widths[col_idx - 1],
                max(col_widths[col_idx - 1], _display_width(text) + 3),
            )

        row_texts.append(["" if v is None else str(v) for v in values])

    for col_idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    for row_idx, texts in enumerate(row_texts, start=2):
        ws.row_dimensions[row_idx].height = _estimate_row_height(texts, col_widths, base=21)

    last_col = get_column_letter(len(headers))
    last_row = max(1, len(result.results) + 1)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"


def export_excel(result: CheckResult, target: str | Path) -> Path:
    """将核对结果导出为带样式的 .xlsx 报告。"""
    out = Path(target)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    _build_summary_sheet(wb.active, result)
    _build_detail_sheet(wb.create_sheet("核对明细"), result)
    wb.save(out)
    return out
