"""Excel 表结构映射确认与手动调整对话框。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from openpyxl.utils import get_column_letter
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..domain.excel_schema import (
    ExcelSchema,
    SchemaResolution,
    SeriesContract,
    SheetPreview,
)
from ..domain.profiles import Profile
from ..infra.excel.reader import expand_merged_rows
from ..infra.excel.schema_resolver import (
    _find_unknown_values,
    count_matching_rows,
    preview_sheet_at_header,
    summarize_workbook,
)

SOURCE_LABELS = {
    "llm": "大模型推断",
    "template": "已保存模板",
    "builtin": "内置规则",
    "heuristic": "规则初猜",
    "manual": "手动配置",
}

NA_SENTINEL = "__NA__"


class ExcelSchemaDialog(QDialog):
    """展示并编辑当前 Excel 的 Sheet、表头行、列映射、行过滤与非标取值归一化。"""
    def __init__(
        self,
        excel_path: str,
        resolution: SchemaResolution,
        contract: SeriesContract,
        profile: Profile | None,
        re_infer_fn: Callable[[], SchemaResolution] | None = None,
        initial_template_name: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(f"Excel 表结构映射确认（{contract.series.upper()}）")
        self.resize(880, 680)

        self._excel_path = excel_path
        self._resolution = resolution
        self._contract = contract
        self._profile = profile
        self._re_infer_fn = re_infer_fn
        self._initial_template_name = initial_template_name
        self._summary = resolution.workbook_summary or summarize_workbook(excel_path)
        self._current_preview: SheetPreview | None = None
        self._reloading = False

        self._col_combos: dict[int, QComboBox] = {}
        self._filter_checks: list[QCheckBox] = []
        self._vmap_rows: list[tuple[str, str, QComboBox]] = []
        self._sheet_rows_cache: dict[str, list[tuple]] = {}

        self._build_ui()
        self._load_resolution(resolution)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # 顶部来源与触发说明
        banner = QFrame()
        banner.setFrameShape(QFrame.StyledPanel)
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(10, 8, 10, 8)
        self.lbl_source = QLabel()
        self.lbl_source.setStyleSheet("font-weight: 600;")
        b_lay.addWidget(self.lbl_source)
        self.lbl_reason = QLabel()
        self.lbl_reason.setWordWrap(True)
        b_lay.addWidget(self.lbl_reason, 1)
        self.btn_reinfer = QPushButton("重新用 LLM 识别")
        self.btn_reinfer.setVisible(self._re_infer_fn is not None)
        self.btn_reinfer.clicked.connect(self._on_reinfer)
        b_lay.addWidget(self.btn_reinfer)
        root.addWidget(banner)

        # Sheet + 表头行选择
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("目标 Sheet"))
        self.sheet_combo = QComboBox()
        for s in self._summary.sheets:
            self.sheet_combo.addItem(s.name, s.name)
        self.sheet_combo.currentIndexChanged.connect(self._on_sheet_or_header_changed)
        top_row.addWidget(self.sheet_combo, 1)

        top_row.addSpacing(12)
        top_row.addWidget(QLabel("表头行号"))
        self.header_spin = QSpinBox()
        self.header_spin.setRange(1, 50)
        self.header_spin.valueChanged.connect(self._on_sheet_or_header_changed)
        top_row.addWidget(self.header_spin)
        top_row.addStretch(1)
        root.addLayout(top_row)

        # 列映射表
        root.addWidget(QLabel("列映射（Excel 原列 → 系统语义字段）"))
        self.col_table = QTableWidget(0, 4)
        self.col_table.setHorizontalHeaderLabels(["列", "原始表头", "样例值（前 3 条）", "映射字段"])
        self.col_table.verticalHeader().setVisible(False)
        hdr = self.col_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Interactive)
        self.col_table.setColumnWidth(1, 180)
        self.col_table.setColumnWidth(3, 220)
        root.addWidget(self.col_table, 3)

        # 行过滤区
        flt_row = QHBoxLayout()
        flt_row.addWidget(QLabel("行过滤列"))
        self.filter_field_combo = QComboBox()
        self.filter_field_combo.addItem("（不过滤，全部行参与）", "")
        for fld in sorted(self._contract.allowed_fields):
            label = self._contract.field_labels.get(fld, fld)
            self.filter_field_combo.addItem(f"{fld} — {label}", fld)
        self.filter_field_combo.currentIndexChanged.connect(self._rebuild_filter_values)
        flt_row.addWidget(self.filter_field_combo, 1)
        root.addLayout(flt_row)

        self.filter_box = QWidget()
        self.filter_grid = QGridLayout(self.filter_box)
        self.filter_grid.setContentsMargins(4, 2, 4, 2)
        root.addWidget(self.filter_box)

        # 非标取值映射表
        root.addWidget(QLabel("非标取值归一化（仅展示未知或已自定义的取值）"))
        self.vmap_table = QTableWidget(0, 3)
        self.vmap_table.setHorizontalHeaderLabels(["属性", "Excel 原始取值", "目标规范值"])
        self.vmap_table.verticalHeader().setVisible(False)
        vh = self.vmap_table.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        vh.setSectionResizeMode(1, QHeaderView.Stretch)
        vh.setSectionResizeMode(2, QHeaderView.Interactive)
        self.vmap_table.setColumnWidth(2, 200)
        root.addWidget(self.vmap_table, 2)

        # 底部预览 + 模板保存
        foot = QHBoxLayout()
        self.lbl_count = QLabel("预计参与核对：0 / 0 行")
        self.lbl_count.setStyleSheet("font-weight: 600;")
        foot.addWidget(self.lbl_count)
        foot.addStretch(1)
        self.chk_save = QCheckBox("记住此表结构模板（下次同类表自动套用）")
        self.chk_save.setChecked(self._resolution.needs_confirmation)
        foot.addWidget(self.chk_save)
        self.tpl_name_edit = QLineEdit()
        self.tpl_name_edit.setPlaceholderText("模板名称（可选）")
        self.tpl_name_edit.setFixedWidth(180)
        self.tpl_name_edit.setText(self._initial_template_name or Path(self._excel_path).stem[:32])
        foot.addWidget(self.tpl_name_edit)
        root.addLayout(foot)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确认并应用")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # ------------------------------------------------------------------
    def _load_resolution(self, resolution: SchemaResolution) -> None:
        self._reloading = True
        try:
            schema = resolution.schema
            src_label = SOURCE_LABELS.get(schema.source, schema.source)
            self.lbl_source.setText(f"[{src_label}]")
            self.lbl_reason.setText(resolution.reason or schema.notes or "")

            idx = self.sheet_combo.findData(schema.sheet_name)
            if idx >= 0:
                self.sheet_combo.setCurrentIndex(idx)
            self.header_spin.setValue(max(1, schema.header_row))

            sheet_name = self.sheet_combo.currentData() or schema.sheet_name
            self._current_preview = preview_sheet_at_header(
                self._excel_path, sheet_name, self.header_spin.value()
            )
            self._populate_columns(schema.columns)

            f_idx = self.filter_field_combo.findData(schema.filter_field)
            self.filter_field_combo.setCurrentIndex(f_idx if f_idx >= 0 else 0)
            self._rebuild_filter_values(initial_checked=schema.filter_values)
            self._populate_value_map(schema, resolution.unknown_values)
        finally:
            self._reloading = False
        self._refresh_row_count()

    def _on_sheet_or_header_changed(self) -> None:
        if self._reloading:
            return
        sheet_name = self.sheet_combo.currentData() or ""
        if not sheet_name:
            return
        self._current_preview = preview_sheet_at_header(
            self._excel_path, sheet_name, self.header_spin.value()
        )
        self._populate_columns({})
        self._rebuild_filter_values()
        self._refresh_unknown_values()
        self._refresh_row_count()

    def _populate_columns(self, mapping: dict[int, str]) -> None:
        self.col_table.setRowCount(0)
        self._col_combos.clear()
        if self._current_preview is None:
            return
        allowed = sorted(self._contract.allowed_fields)
        for col in self._current_preview.columns:
            row = self.col_table.rowCount()
            self.col_table.insertRow(row)
            self.col_table.setItem(row, 0, QTableWidgetItem(get_column_letter(col.index + 1)))
            self.col_table.setItem(row, 1, QTableWidgetItem(col.header))
            self.col_table.setItem(row, 2, QTableWidgetItem(" / ".join(col.samples[:3])))

            combo = QComboBox()
            combo.addItem("（忽略）", "")
            for fld in allowed:
                label = self._contract.field_labels.get(fld, fld)
                combo.addItem(f"{fld} ({label})", fld)
            bound = mapping.get(col.index, "")
            pos = combo.findData(bound)
            combo.setCurrentIndex(pos if pos >= 0 else 0)
            combo.currentIndexChanged.connect(self._on_column_mapping_changed)
            self.col_table.setCellWidget(row, 3, combo)
            self._col_combos[col.index] = combo

    def _on_column_mapping_changed(self) -> None:
        if self._reloading:
            return
        sender = self.sender()
        if isinstance(sender, QComboBox):
            chosen = sender.currentData() or ""
            if chosen:
                self._reloading = True
                try:
                    for cb in self._col_combos.values():
                        if cb is not sender and cb.currentData() == chosen:
                            cb.setCurrentIndex(0)
                finally:
                    self._reloading = False
        self._rebuild_filter_values()
        self._refresh_unknown_values()
        self._refresh_row_count()

    def _rebuild_filter_values(self, initial_checked: list[str] | None = None) -> None:
        while self.filter_grid.count():
            item = self.filter_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._filter_checks.clear()

        flt_field = self.filter_field_combo.currentData() or ""
        if not flt_field or self._current_preview is None:
            return
        col_idx = next(
            (idx for idx, cb in self._col_combos.items() if cb.currentData() == flt_field),
            None,
        )
        if col_idx is None:
            return
        col_sum = next((c for c in self._current_preview.columns if c.index == col_idx), None)
        if col_sum is None:
            return

        checked_upper = (
            {str(v).strip().upper() for v in initial_checked}
            if initial_checked is not None
            else set()
        )
        # 结合 value_map，兼容 filter_values 里存规范值而表格里是原值的情况
        raw_vmap: dict[str, str] = {}
        for attr_key in (flt_field, "direction" if flt_field in ("gpio_type", "chip_section") else ""):
            if attr_key:
                for k, v in (self._resolution.schema.value_map.get(attr_key) or {}).items():
                    raw_vmap[k.strip().lower()] = v.strip().upper()

        values = list(col_sum.unique_values)
        covered_canon = {
            raw_vmap.get(v.strip().lower(), v.strip().upper()) for v in values
        }
        for v in initial_checked or []:
            if v and v not in values and v.strip().upper() not in covered_canon:
                values.append(v)

        for i, val in enumerate(values[:24]):
            chk = QCheckBox(val)
            val_upper = val.strip().upper()
            mapped_upper = raw_vmap.get(val.strip().lower(), val_upper)
            is_checked = (
                (val_upper in checked_upper or mapped_upper in checked_upper)
                if checked_upper
                else True
            )
            chk.setChecked(is_checked)
            chk.stateChanged.connect(self._on_filter_changed)
            self.filter_grid.addWidget(chk, i // 6, i % 6)
            self._filter_checks.append(chk)

    def _on_filter_changed(self) -> None:
        if self._reloading:
            return
        self._refresh_unknown_values()
        self._refresh_row_count()

    def _get_sheet_rows(self, sheet_name: str) -> list[tuple]:
        if sheet_name not in self._sheet_rows_cache:
            from openpyxl import load_workbook

            wb = load_workbook(self._excel_path, data_only=True, read_only=False)
            try:
                if sheet_name in wb.sheetnames:
                    self._sheet_rows_cache[sheet_name] = expand_merged_rows(wb[sheet_name])
                else:
                    self._sheet_rows_cache[sheet_name] = []
            finally:
                wb.close()
        return self._sheet_rows_cache[sheet_name]

    def _refresh_unknown_values(self) -> None:
        """Sheet / 表头 / 列映射 / 过滤变动后重新扫描非标取值并保留已有选择。"""
        current = self.result_schema()
        rows = self._get_sheet_rows(current.sheet_name)
        unknown = _find_unknown_values(rows, current, self._profile, self._contract)
        self._populate_value_map(current, unknown)

    def _populate_value_map(
        self, schema: ExcelSchema, unknown_values: dict[str, list[str]]
    ) -> None:
        self.vmap_table.setRowCount(0)
        self._vmap_rows.clear()
        na_upper = {v.upper() for v in schema.na_values}

        entries: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for attr_name, mapping in (schema.value_map or {}).items():
            for raw_val, target_val in mapping.items():
                key = (attr_name, raw_val.lower())
                if key not in seen:
                    seen.add(key)
                    entries.append((attr_name, raw_val, target_val))
        for attr_name, vals in (unknown_values or {}).items():
            for raw_val in vals:
                key = (attr_name, raw_val.lower())
                if key not in seen:
                    seen.add(key)
                    default_target = NA_SENTINEL if raw_val.upper() in na_upper else ""
                    entries.append((attr_name, raw_val, default_target))

        for attr_name, raw_val, target_val in entries:
            row = self.vmap_table.rowCount()
            self.vmap_table.insertRow(row)
            self.vmap_table.setItem(row, 0, QTableWidgetItem(attr_name))
            self.vmap_table.setItem(row, 1, QTableWidgetItem(raw_val))

            combo = QComboBox()
            combo.addItem("（保持原值）", "")
            for canon in self._contract.canonical_values.get(attr_name, []):
                combo.addItem(canon, canon)
            combo.addItem("忽略 (NA)", NA_SENTINEL)
            pos = combo.findData(target_val)
            combo.setCurrentIndex(pos if pos >= 0 else 0)
            self.vmap_table.setCellWidget(row, 2, combo)
            self._vmap_rows.append((attr_name, raw_val, combo))

    def _on_reinfer(self) -> None:
        if self._re_infer_fn is None:
            return
        from PySide6.QtWidgets import QMessageBox

        self.btn_reinfer.setEnabled(False)
        try:
            new_res = self._re_infer_fn()
            if new_res is None:
                QMessageBox.warning(self, "大模型识别失败", "大模型未返回有效的表结构映射。")
                return
            self._resolution = new_res
            self._load_resolution(new_res)
            if new_res.schema.source != "llm":
                QMessageBox.warning(
                    self,
                    "大模型识别未成功",
                    new_res.reason or "大模型未能识别出有效表结构，已回退为规则初猜。",
                )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "大模型识别出错", f"调用大模型识别表结构时发生异常：\n{exc}")
        finally:
            self.btn_reinfer.setEnabled(True)

    def _refresh_row_count(self) -> None:
        if self._reloading:
            return
        try:
            matched, total = count_matching_rows(
                self._excel_path, self.result_schema(), self._profile
            )
            self.lbl_count.setText(f"预计参与核对：{matched} / {total} 行")
        except Exception as exc:  # noqa: BLE001
            self.lbl_count.setText(f"预计参与核对：计算失败（{exc}）")

    # ------------------------------------------------------------------
    def result_schema(self) -> ExcelSchema:
        """从当前表单控件组装 ExcelSchema。"""
        sheet_name = self.sheet_combo.currentData() or self._resolution.schema.sheet_name
        header_row = self.header_spin.value()
        columns = {
            idx: cb.currentData()
            for idx, cb in self._col_combos.items()
            if cb.currentData()
        }
        col_headers: dict[int, str] = {}
        if self._current_preview is not None:
            col_headers = {c.index: c.header for c in self._current_preview.columns}

        filter_field = self.filter_field_combo.currentData() or ""
        filter_values = [chk.text() for chk in self._filter_checks if chk.isChecked()]

        value_map: dict[str, dict[str, str]] = {}
        managed_raw_upper = {raw_val.upper() for _, raw_val, _ in self._vmap_rows}
        na_values: list[str] = [
            v for v in self._resolution.schema.na_values if v.upper() not in managed_raw_upper
        ]
        na_seen = {v.upper() for v in na_values}
        for attr_name, raw_val, combo in self._vmap_rows:
            target = combo.currentData() or ""
            if target == NA_SENTINEL:
                if raw_val.upper() not in na_seen:
                    na_seen.add(raw_val.upper())
                    na_values.append(raw_val)
            elif target:
                value_map.setdefault(attr_name, {})[raw_val] = target
        return ExcelSchema(
            series=self._contract.series,
            sheet_name=sheet_name,
            header_row=header_row,
            columns=columns,
            column_headers=col_headers,
            filter_field=filter_field,
            filter_values=filter_values,
            value_map=value_map,
            na_values=na_values,
            source="manual",
            template_id=self._resolution.schema.template_id,
            confidence=1.0,
            notes="用户已确认的表结构映射",
        )

    def should_save_template(self) -> bool:
        return self.chk_save.isChecked()

    def template_name(self) -> str:
        return self.tpl_name_edit.text().strip()
