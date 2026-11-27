"""Offscreen Qt tests for ExcelSchemaDialog and MainWindow schema integration."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from genboardconfig.domain.excel_schema import (
    ExcelSchema,
    SchemaResolution,
    series_contract,
)
from genboardconfig.domain.profiles import Profile
from genboardconfig.infra.excel.schema_resolver import summarize_workbook
from genboardconfig.ui.main_window import MainWindow
from genboardconfig.ui.schema_dialog import ExcelSchemaDialog

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _app():
    return QApplication.instance() or QApplication([])


def test_schema_dialog_builds_schema_with_na_and_value_map(tmp_path):
    _app()
    wb = Workbook()
    ws = wb.active
    ws.title = "GPIO_List"
    ws.append(["信号名", "方向", "驱动"])
    ws.append(["HDMI_HPD", "OUT", "O/D"])
    ws.append(["NC_PIN", "OUT", "UNUSED"])
    xlsx = tmp_path / "dlg.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    contract = series_contract(rtk)
    schema = ExcelSchema(
        series="rtk",
        sheet_name="GPIO_List",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "方向", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["OUT"],
        value_map={"io_type": {"O/D": "GPO_OD"}},
        na_values=["UNUSED"],
        source="llm",
    )
    resolution = SchemaResolution(
        schema=schema,
        needs_confirmation=True,
        reason="发现未知取值",
        unknown_values={"io_type": ["O/D", "UNUSED"]},
        workbook_summary=summarize_workbook(xlsx),
    )
    dlg = ExcelSchemaDialog(str(xlsx), resolution, contract, rtk)
    out = dlg.result_schema()
    assert out.sheet_name == "GPIO_List"
    assert out.columns == {0: "net_name", 1: "gpio_type", 2: "io_type"}
    assert out.value_map["io_type"]["O/D"] == "GPO_OD"
    assert "UNUSED" in out.na_values
    assert dlg.should_save_template() is True
    dlg.close()


def test_main_window_clears_manual_schema_on_file_or_series_change():
    _app()
    win = MainWindow()
    assert hasattr(win, "act_schema")
    assert not hasattr(win, "btn_schema")
    win._manual_schema = ExcelSchema(
        series="rtk", sheet_name="S1", header_row=1, source="manual"
    )
    win.excel_edit.setText("a.xlsx")
    win._on_excel_changed()
    assert win._manual_schema is None
    win.close()


def test_schema_dialog_can_unmark_na_value_and_deduplicate_columns(tmp_path):
    _app()
    wb = Workbook()
    ws = wb.active
    ws.title = "GPIO_List"
    ws.append(["信号名", "方向", "驱动"])
    ws.append(["HDMI_HPD", "Output", "TBD"])
    xlsx = tmp_path / "dlg2.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    contract = series_contract(rtk)
    schema = ExcelSchema(
        series="rtk",
        sheet_name="GPIO_List",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "方向", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["OUT"],
        value_map={"gpio_type": {"Output": "OUT"}},
        na_values=["TBD"],
        source="template",
    )
    resolution = SchemaResolution(
        schema=schema,
        needs_confirmation=True,
        reason="drift",
        unknown_values={"io_type": ["TBD"]},
        workbook_summary=summarize_workbook(xlsx),
    )
    dlg = ExcelSchemaDialog(
        str(xlsx), resolution, contract, rtk, initial_template_name="客户A模板"
    )
    assert dlg.template_name() == "客户A模板"
    # filter checkbox should match "Output" via value_map -> "OUT"
    checked_texts = [chk.text() for chk in dlg._filter_checks if chk.isChecked()]
    assert "Output" in checked_texts
    # unmark TBD from NA -> GPO_OD
    for attr_name, raw_val, combo in dlg._vmap_rows:
        if attr_name == "io_type" and raw_val == "TBD":
            pos = combo.findData("GPO_OD")
            combo.setCurrentIndex(pos)
    out = dlg.result_schema()
    assert "TBD" not in out.na_values
    assert out.value_map["io_type"]["TBD"] == "GPO_OD"
    dlg.close()


def test_main_window_worker_finished_ignores_stale_phase1_worker():
    _app()
    from genboardconfig.ui.workers import Worker

    win = MainWindow()
    w1 = Worker(lambda p: None, win)
    w2 = Worker(lambda p: None, win)
    win.worker = w2
    win._on_worker_finished(w1)
    assert win.worker is w2
    win._on_worker_finished(w2)
    assert win.worker is None
    win.close()
