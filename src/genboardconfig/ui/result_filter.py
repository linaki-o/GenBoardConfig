"""主窗口结果过滤代理与条目详情 HTML 渲染。"""

from __future__ import annotations

import html

from PySide6.QtCore import QSortFilterProxyModel

from ..domain.models import STATUS_LABELS, MatchResult, status_label


class _DetailRow:
    """详情面板所需的最小行结构。"""

    __slots__ = ("result", "req")

    def __init__(self, result, req):
        self.result = result
        self.req = req


class ResultFilterProxy(QSortFilterProxyModel):
    """按状态 + 关键字过滤核对结果。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.status = ""
        self.keyword = ""

    def set_filters(self, status: str = "", keyword: str = "") -> None:
        self.status = status
        self.keyword = keyword.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent) -> bool:  # noqa: N802
        model = self.sourceModel()
        if model is None:
            return True
        row = model.rows()[source_row]
        result: MatchResult = row.result
        if self.status and result.status.value != self.status:
            return False
        if self.keyword:
            haystack = " ".join(
                str(x)
                for x in [
                    result.expected_value,
                    result.current_value,
                    result.notes,
                    result.symbol,
                    " ".join(result.signals),
                    row.req.pin_name_raw if row.req else "",
                    row.req.net_name if row.req else "",
                    row.req.function_name if row.req else "",
                    row.req.config_key if row.req else "",
                    row.req.sheet if row.req else "",
                ]
            ).lower()
            if self.keyword not in haystack:
                return False
        return True


def build_detail_html(row, mono) -> str:
    """构建右侧「条目详情」面板 HTML（统一使用 status_label 展示 NC跳过/缺失来源）。"""
    res: MatchResult = row.result
    req = row.req
    lines: list[str] = []
    if req is not None:
        lines.append(
            f"<b>Excel</b> {req.sheet} 第 {req.row_no} 行<br>"
            f"网络名：{mono(req.net_name or req.config_key or '-')}<br>"
            f"引脚：{mono(req.pin_name_raw or '-')}<br>"
            f"宏组：{mono(res.symbol or '-')}<br>"
        )
    label = status_label(res.status, res.missing_source, res.display_label)
    lines.append(
        f"状态：<b>{html.escape(label)}</b>"
        f"（来源：{res.source.value}，置信度 {res.confidence:.2f}）<br>"
    )
    if res.notes:
        lines.append(f"说明：{html.escape(res.notes)}<br>")
    if res.attribute_results:
        lines.append("<br><b>逐属性核对</b><table width='100%' cellspacing='0' cellpadding='2'>")
        lines.append(
            "<tr style='background:#e2e8f0'><th>属性</th><th>期望</th>"
            "<th>实际</th><th>结论</th><th>来源</th></tr>"
        )
        source_label = {"llm": "模型", "human": "人工", "deterministic": "规则"}
        for attr in res.attribute_results:
            color = {
                "mismatch": "#dc2626",
                "ambiguous": "#ca8a04",
                "missing": "#ea580c",
                "match": "#16a34a",
            }.get(attr.status.value, "#0f172a")
            extra = ""
            if attr.llm_confidence:
                extra = (
                    f"<div style='color:#7c3aed;font-size:11px'>"
                    f"模型判定：{'等效' if attr.llm_equivalent else '不等效'}"
                    f"（置信度 {attr.llm_confidence:.2f}）"
                    f"{('　' + html.escape(attr.llm_reason)) if attr.llm_reason else ''}</div>"
                )
            note = (
                f"<div style='color:#64748b;font-size:11px'>{html.escape(attr.notes)}</div>"
                if attr.notes
                else ""
            )
            lines.append(
                f"<tr><td>{html.escape(attr.label)}</td><td>{mono(attr.expected or '-')}</td>"
                f"<td>{mono(attr.actual or '-')}</td>"
                f"<td style='color:{color}'>{html.escape(STATUS_LABELS.get(attr.status.value, attr.status.value))}</td>"
                f"<td>{html.escape(source_label.get(attr.source.value, attr.source.value))}</td></tr>"
                f"<tr><td colspan='5'>{extra}{note}</td></tr>"
            )
        lines.append("</table>")
    elif res.evidence:
        lines.append("<b>依据</b><br>")
        for e in res.evidence:
            lines.append(f"<div class='snippet'>L{e.line} {html.escape(e.snippet)}</div>")
    change = res.proposed_change
    if change.type.value != "none":
        lines.append(
            f"<br><b>建议修改</b> [{html.escape(change.type.value)}] {html.escape(change.reason)}"
        )
    return "".join(lines)
