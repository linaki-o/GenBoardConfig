"""IC 类型选择：前端可选 6 种 IC，各自套用对应规则；未接入的走通用规则并提醒。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genboardconfig.app.service_factory import (  # noqa: E402
    IC_TYPES,
    ic_type_options,
    ic_type_rule,
    profile_for_series,
    series_notice,
)
from genboardconfig.infra.settings import load_settings  # noqa: E402

PLACEHOLDERS = ("mtk", "asl")


def test_ic_type_options_cover_all_vendors():
    assert [key for key, _ in ic_type_options()] == [
        "rtk",
        "mtk",
        "ntk",
        "asl",
        "hiview",
        "hiview_new",
        "eswin",
    ]


def test_supported_ic_types_use_their_own_profile():
    settings = load_settings()
    assert profile_for_series(settings, "ntk").id == "ntk"
    assert profile_for_series(settings, "rtk").id == "rtk"
    assert profile_for_series(settings, "hiview").id == "hiview"
    assert profile_for_series(settings, "hiview_new").id == "hiview_new"
    assert profile_for_series(settings, "eswin").id == "eswin"
    for series in ("ntk", "rtk", "hiview", "hiview_new", "eswin"):
        assert series_notice(series) == ""
        assert "尚未接入" not in ic_type_rule(series)


def test_placeholder_ic_types_fall_back_to_generic_with_notice():
    settings = load_settings()
    for series in PLACEHOLDERS:
        assert profile_for_series(settings, series) is None
        notice = series_notice(series)
        assert IC_TYPES[series].label in notice
        assert "尚未接入专用规则" in notice


def test_auto_and_generic_have_no_profile_and_no_notice():
    settings = load_settings()
    for series in ("auto", "generic", ""):
        assert profile_for_series(settings, series) is None
        assert series_notice(series) == ""


def test_main_window_ic_selector_switches_rules():
    from PySide6.QtWidgets import QApplication

    from genboardconfig.ui.main_window import MainWindow
    from genboardconfig.ui.style import apply_style

    app = QApplication.instance() or QApplication([])
    apply_style(app)
    win = MainWindow()
    try:
        keys = [win.ic_combo.itemData(i) for i in range(win.ic_combo.count())]
        assert keys == ["auto", "rtk", "mtk", "ntk", "asl", "hiview", "hiview_new", "eswin", "generic"]

        saved: list[str] = []
        win.settings.save_local_key = lambda path, value: saved.append(path)

        win.ic_combo.setCurrentIndex(win.ic_combo.findData("mtk"))
        assert win.profile is None
        assert "未接入专用规则" in win.lbl_profile.text()
        assert "MTK" in win._series_notice

        win.ic_combo.setCurrentIndex(win.ic_combo.findData("eswin"))
        assert win.profile is not None and win.profile.id == "eswin"
        assert win.settings.get("check.series") == "eswin"
        assert "check.series" in saved
    finally:
        win.close()
