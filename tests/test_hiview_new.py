"""HiView New 系列测试：方案 A 归一化 .c 对比、IC 注册、CheckUseCase 与向导状态流转。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from genboardconfig.app.context import Session  # noqa: E402
from genboardconfig.app.service_factory import (  # noqa: E402
    build_check_usecase,
    ic_type_options,
    profile_for_series,
)
from genboardconfig.domain.hiview_new import (  # noqa: E402
    compare_hiview_new_files,
    parse_hiview_new_c,
)
from genboardconfig.domain.models import CheckStatus  # noqa: E402
from genboardconfig.infra.hiview_scaler_tool import (  # noqa: E402
    AutomationResult,
    ControlRect,
    validate_scaler_tool_path,
)
from genboardconfig.infra.settings import load_settings  # noqa: E402
from genboardconfig.ui.hiview_new_wizard import (  # noqa: E402
    HiviewNewSpotlightGuide,
    compute_bubble_rect,
    physical_to_logical_rect,
)
from genboardconfig.ui.style import apply_style  # noqa: E402

SAMPLES_DIR = Path(__file__).resolve().parents[1] / "samples" / "HIVIEW NEW"
SAVE_SAMPLE = SAMPLES_DIR / "Hardware_Software_Interface_24B2N2100F_20260303_save.c"
BOARD_SAMPLE = SAMPLES_DIR / "hv_cal_Pinshare_24B2N2100F.c"


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_style(app)
    return app


def _pump(seconds: float = 0.2) -> None:
    app = QApplication.instance()
    if app is None:
        return
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_ic_types_includes_hiview_new():
    options = dict(ic_type_options())
    assert "hiview_new" in options
    assert options["hiview_new"] == "HiView New"
    settings = load_settings()
    profile = profile_for_series(settings, "hiview_new")
    assert profile is not None
    assert profile.id == "hiview_new"
    assert profile.c_cfg("kind") == "hiview_new_diff"


def test_compare_samples_matches_pinshare_and_detects_gpio_diffs():
    assert SAVE_SAMPLE.exists() and BOARD_SAMPLE.exists()
    reqs, entries, results, c_hash, warnings = compare_hiview_new_files(
        SAVE_SAMPLE, BOARD_SAMPLE
    )
    assert c_hash
    assert reqs and entries

    pinshare_results = [
        r for req, r in zip(reqs, results) if req.sheet == "pinshare"
    ]
    assert len(pinshare_results) > 100
    assert all(r.status == CheckStatus.MATCH for r in pinshare_results)

    gpio_mismatches = {
        req.config_key: (r.expected_value, r.current_value)
        for req, r in zip(reqs, results)
        if req.sheet == "gpio" and r.status == CheckStatus.MISMATCH
    }
    assert "GpioConfig:1" in gpio_mismatches
    assert gpio_mismatches["GpioConfig:1"] == ("dir=0, level=0", "dir=0, level=2")
    assert "GpioConfig:42" in gpio_mismatches
    assert gpio_mismatches["GpioConfig:42"] == ("dir=1, level=0", "dir=1, level=1")
    assert "GpioConfig:87" in gpio_mismatches
    assert len(gpio_mismatches) == 15

    # 头部 @file/@version/@date 和 /* */ vs // 注释差异不应产生误报
    assert not any("@date" in (r.expected_value or "") for r in results)
    assert not any("@version" in (r.expected_value or "") for r in results)
    # Hv_Cal_Gpio_SetPinLevel / SetDirection 强转顺序差异会被有效代码行对比检出
    code_mismatches = [r for req, r in zip(reqs, results) if req.sheet == "code"]
    assert len(code_mismatches) == 2
    assert warnings


def test_compare_ignores_comments_and_handles_missing_entries(tmp_path: Path):
    save_c = tmp_path / "save.c"
    board_c = tmp_path / "board.c"
    save_c.write_text(
        """/**
 * @version 3.0.0.1
 * @date 2026-12-22
 */
const static UINT32 PinshareArray[][4] = {
    {0x110b8818, 20, 21, 0x01},//reg_a
    {0x110b881c, 0, 1, 0x2},//reg_b
};
static const UCHAR8 GpioConfig[][3] =
{
   /* comment */
   {1, 0, 0},
};
""",
        encoding="utf-8",
    )
    board_c.write_text(
        """/**
 * @version 1.0.0.0
 * @date 2025-01-01
 */
const static UINT32 PinshareArray[][4] = {
    {0x110B8818, 20, 21, 0x1}, // reg_a
    {0x110b8820, 4, 5, 0x3},//reg_c
};
static const UCHAR8 GpioConfig[][3] =
{
   // comment
   {1,0,0},
};
""",
        encoding="utf-8",
    )

    reqs, _entries, results, _hash, _warnings = compare_hiview_new_files(save_c, board_c)
    by_key = {req.config_key: r for req, r in zip(reqs, results)}
    assert by_key["PinshareArray:0x110b8818[20:21]"].status == CheckStatus.MATCH
    assert by_key["PinshareArray:0x110b881c[0:1]"].status == CheckStatus.MISSING
    assert by_key["PinshareArray:0x110b881c[0:1]"].missing_source == "code"
    assert by_key["PinshareArray:0x110b8820[4:5]"].status == CheckStatus.MISSING
    assert by_key["PinshareArray:0x110b8820[4:5]"].missing_source == "hsi"
    assert by_key["GpioConfig:1"].status == CheckStatus.MATCH
    assert not any(req.sheet == "code" for req in reqs)


def test_check_usecase_runs_hiview_new_without_excel_or_llm():
    settings = load_settings()
    profile = profile_for_series(settings, "hiview_new")
    uc = build_check_usecase(settings, profile=profile)
    session = Session(excel_path=str(SAVE_SAMPLE), c_path=str(BOARD_SAMPLE))
    res = uc.run(session, use_llm=False)
    assert res.extra["profile"] == "hiview_new"
    assert res.summary.mismatches == 17  # 15 条 GpioConfig + 2 行强转代码差异
    assert res.summary.match > 100
    assert res.llm_calls == 0


def test_validate_scaler_tool_path(tmp_path: Path):
    ok, msg = validate_scaler_tool_path("")
    assert not ok and "路径" in msg
    ok, msg = validate_scaler_tool_path(tmp_path / "missing.exe")
    assert not ok and "找不到" in msg
    fake_exe = tmp_path / "HiView ScalerTool.exe"
    fake_exe.write_bytes(b"MZ")
    ok, msg = validate_scaler_tool_path(fake_exe)
    assert ok and msg == str(fake_exe)


def test_spotlight_geometry_helpers():
    from PySide6.QtCore import QRect

    # DPI-aware 物理像素需要除以 dpr
    logical = physical_to_logical_rect(
        ControlRect(200, 100, 150, 40, "Load", dpi_aware=True), dpr=1.25
    )
    assert logical == QRect(160, 80, 120, 32)

    # Windows 虚拟化坐标（dpi_aware=False）不应再次除以 dpr
    virtualized = physical_to_logical_rect(
        ControlRect(200, 100, 150, 40, "Load", dpi_aware=False), dpr=1.5
    )
    assert virtualized == QRect(200, 100, 150, 40)

    # 多屏原点偏移换算
    mapped = physical_to_logical_rect(
        ControlRect(2160, 150, 150, 45, "Save", dpi_aware=True),
        dpr=1.5,
        screen_geo=QRect(1280, 0, 1280, 720),
    )
    assert mapped == QRect(1440, 100, 100, 30)

    # 200% 缩放：通过宿主窗口相对比例映射（即使 PowerShell 与 Qt DPI 模式不同也能对齐）
    mapped_200 = physical_to_logical_rect(
        ControlRect(
            150, 120, 100, 40, "Load",
            dpi_aware=False,
            win_x=100, win_y=100, win_width=800, win_height=600,
        ),
        dpr=2.0,
        screen_geo=QRect(0, 0, 1920, 1080),
        qt_win_rect=(200, 200, 1600, 1200),
    )
    assert mapped_200 == QRect(150, 120, 100, 40)

    screen = QRect(0, 0, 800, 600)
    bubble_below = compute_bubble_rect(QRect(100, 100, 120, 30), screen)
    assert bubble_below.top() > 130

    bubble_above = compute_bubble_rect(QRect(100, 560, 120, 30), screen)
    assert bubble_above.bottom() < 560
def test_spotlight_guide_flow_launch_locate_connect_save(tmp_path: Path, monkeypatch):
    from PySide6.QtCore import Qt

    _app()
    fake_exe = tmp_path / "HiView ScalerTool.exe"
    fake_exe.write_bytes(b"MZ")
    saved_c = tmp_path / "out_save.c"
    saved_c.write_text("// ok\n", encoding="utf-8")

    settings = load_settings()
    monkeypatch.setattr(settings, "save_local_key", lambda k, v: tmp_path / "settings.local.yaml")

    events: list[str] = []
    ready_files: list[str] = []

    def fake_launch(path):
        events.append(f"launch:{path}")
        return SimpleNamespace(pid=4321), ""

    def fake_locate(pattern, pid, union_all=False):
        events.append(f"locate:{pid}:{union_all}:{pattern}")
        return ControlRect(100, 120, 90, 30, name="MockBtn"), ""
    def fake_connect(pid):
        events.append(f"connect:{pid}")
        return AutomationResult(ok=True, message="已连接并打开 HSI")

    def fake_save(target, pid):
        events.append(f"save:{pid}:{target}")
        return AutomationResult(ok=True, message="已触发 Save")

    guide = HiviewNewSpotlightGuide(
        settings,
        launch_fn=fake_launch,
        connect_fn=fake_connect,
        save_fn=fake_save,
        locate_fn=fake_locate,
    )
    assert guide.overlay.windowFlags() & Qt.WindowTransparentForInput
    assert guide.overlay.windowFlags() & Qt.WindowStaysOnTopHint
    guide.file_ready.connect(ready_files.append)
    guide.exe_edit.setText(str(fake_exe))
    guide.save_edit.setText(str(saved_c))

    # Step 0 -> 1: 启动并高亮 Chip Select
    guide._on_action_clicked()
    assert guide._step == 1
    assert guide._locate_worker is not None and guide._locate_worker.wait(5000)
    _pump(0.1)
    assert guide.overlay.isVisible()
    assert any("chip" in e.lower() for e in events)

    # Step 1 -> 2 -> 3: Connect & HSI，然后高亮芯片封装号
    guide._on_action_clicked()
    assert guide._worker is not None and guide._worker.wait(5000)
    _pump(0.1)
    if guide._locate_worker is not None:
        guide._locate_worker.wait(5000)
        _pump(0.1)
    assert guide._step == 3
    assert "connect:4321" in events
    assert any("QFP" in e and "True" in e for e in events)

    # Step 3 -> 4: 已选封装 -> 高亮 Load
    guide._on_action_clicked()
    if guide._locate_worker is not None:
        guide._locate_worker.wait(5000)
        _pump(0.1)
    assert guide._step == 4
    assert any("load" in e.lower() for e in events)

    # Step 4 -> 5: 自动 Save 并高亮 Save
    guide._on_action_clicked()
    assert guide._worker is not None and guide._worker.wait(5000)
    _pump(0.1)
    if guide._locate_worker is not None:
        guide._locate_worker.wait(5000)
        _pump(0.1)
    assert guide._step == 5
    assert f"save:4321:{saved_c}" in events
    assert guide.btn_finish.isEnabled()

    guide._finish()
    assert ready_files == [str(saved_c)]
    assert not guide.overlay.isVisible()


def test_spotlight_guide_retries_then_hides_when_not_found(tmp_path: Path, monkeypatch):
    _app()
    fake_exe = tmp_path / "HiView ScalerTool.exe"
    fake_exe.write_bytes(b"MZ")
    settings = load_settings()
    monkeypatch.setattr(settings, "save_local_key", lambda k, v: tmp_path / "settings.local.yaml")

    attempts = 0

    def locate_after_retry(pattern, pid):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return None, "窗口尚未就绪"
        return ControlRect(120, 140, 100, 32, name="Chip Select"), ""

    guide = HiviewNewSpotlightGuide(
        settings,
        launch_fn=lambda path: (SimpleNamespace(pid=99), ""),
        connect_fn=lambda pid: AutomationResult(ok=False, message="未找到 Connect"),
        save_fn=lambda target, pid: AutomationResult(ok=False, message="未找到 Save"),
        locate_fn=locate_after_retry,
    )
    guide.exe_edit.setText(str(fake_exe))
    guide._on_action_clicked()
    assert guide._locate_worker is not None and guide._locate_worker.wait(5000)
    _pump(0.1)
    # 首次失败后会自动调度重试，而非直接停留在未高亮状态
    assert guide._locate_timer.isActive()
    assert "正在等待目标控件出现" in guide.status_lbl.text()
    guide._locate_timer.stop()
    guide._run_locate_attempt()
    assert guide._locate_worker is not None and guide._locate_worker.wait(5000)
    _pump(0.1)
    assert attempts == 2
    assert guide.overlay.isVisible()
    guide.close()

    # 不自动重试时直接隐藏并提示手动操作
    guide2 = HiviewNewSpotlightGuide(
        settings,
        launch_fn=lambda path: (SimpleNamespace(pid=99), ""),
        connect_fn=lambda pid: AutomationResult(ok=False, message="未找到 Connect"),
        save_fn=lambda target, pid: AutomationResult(ok=False, message="未找到 Save"),
        locate_fn=lambda pattern, pid: (None, "未找到匹配控件"),
    )
    guide2._step = 1
    guide2._refresh_spotlight(auto_retry=False)
    assert guide2._locate_worker is not None and guide2._locate_worker.wait(5000)
    _pump(0.1)
    assert not guide2.overlay.isVisible()
    assert "未高亮" in guide2.status_lbl.text()
    guide2.close()

def test_parse_hiview_new_c_extracts_sections():
    parsed = parse_hiview_new_c(SAVE_SAMPLE)
    sections = {it.section for it in parsed.items}
    assert {"pinshare", "gpio", "code"} <= sections


def test_run_uia_script_hides_console_window(monkeypatch):
    import subprocess
    import sys

    from genboardconfig.infra import hiview_scaler_tool as mod

    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(stdout='{"ok": true, "message": "ok", "detail": ""}', stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "platform", "win32")
    res = mod._run_uia_script("Write-Output 'ok'")
    assert res.ok
    kw = captured["kwargs"]
    assert isinstance(kw, dict)
    assert kw.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    si = kw.get("startupinfo")
    assert si is not None
    assert si.dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert si.wShowWindow == subprocess.SW_HIDE


def test_locate_control_rect_passes_p0_selectors_to_worker(monkeypatch):
    from genboardconfig.infra import hiview_scaler_tool as mod

    sent: dict[str, object] = {}

    def fake_request(payload, timeout=10.0):
        sent["payload"] = payload
        sent["timeout"] = timeout
        return AutomationResult(
            ok=True,
            message="OK",
            detail='{"x": 100, "y": 200, "width": 80, "height": 30, "name": "Load", "dpi_aware": true, "hwnd": 123}',
        )

    monkeypatch.setattr(mod._WORKER, "request", fake_request)
    rect, err = mod.locate_control_rect(
        r"(?i)^load$",
        pid=4321,
        exact_names=["Load"],
        control_types=["Button"],
        prefer_window_pattern=r"(?i)(visual\s*debug|\bHSI\b)",
    )
    assert err == ""
    assert rect is not None and rect.name == "Load"
    payload = sent["payload"]
    assert payload["op"] == "locate"
    assert payload["pid"] == 4321
    assert payload["exact_names"] == ["Load"]
    assert payload["control_types"] == ["Button"]
    assert payload["prefer_window_pattern"] == r"(?i)(visual\s*debug|\bHSI\b)"


def test_step_configs_enforce_exact_control_types_for_load_and_save():
    from genboardconfig.ui.hiview_new_wizard import STEP_CONFIGS

    load_cfg = STEP_CONFIGS[4]
    save_cfg = STEP_CONFIGS[5]
    assert load_cfg["exact_names"] == ["Load"]
    assert load_cfg["control_types"] == ["Button"]
    assert "visual" in str(load_cfg["prefer_window_pattern"]).lower()
    assert save_cfg["exact_names"] == ["Save"]
    assert save_cfg["control_types"] == ["Button"]
    assert "visual" in str(save_cfg["prefer_window_pattern"]).lower()


def test_normalize_win_path_and_detect_c_ignores_xlsx(tmp_path: Path):
    import os

    from genboardconfig.infra.hiview_scaler_tool import normalize_win_path
    from genboardconfig.ui.hiview_new_wizard import detect_updated_c_file

    if os.name == "nt":
        assert normalize_win_path("D:/foo/bar/out.c") == r"D:\foo\bar\out.c"
    assert normalize_win_path("   ") == ""

    c_old = str(tmp_path / "old.c")
    c_new = str(tmp_path / "new.c")
    xlsx_new = str(tmp_path / "new.xlsx")
    before = {c_old: 10.0}
    after = {c_old: 10.0, xlsx_new: 99.0, c_new: 50.0}
    assert detect_updated_c_file(before, after) == normalize_win_path(c_new)
    assert detect_updated_c_file(before, {c_old: 10.0, xlsx_new: 99.0}) is None


def test_spotlight_guide_save_captures_new_c_and_ignores_xlsx(tmp_path: Path, monkeypatch):
    _app()
    out_dir = tmp_path / "exports"
    out_dir.mkdir()
    target = out_dir / "selected.c"
    actual_c = out_dir / "hv_cal_Pinshare_gen.c"
    companion_xlsx = out_dir / "hv_cal_Pinshare_gen.xlsx"

    settings = load_settings()
    monkeypatch.setattr(settings, "save_local_key", lambda k, v: tmp_path / "settings.local.yaml")

    seen_targets: list[str] = []

    def fake_save(save_target, pid):
        seen_targets.append(save_target)
        actual_c.write_text("const static UINT32 PinshareArray[][4] = {};\n", encoding="utf-8")
        companion_xlsx.write_bytes(b"PK")
        return AutomationResult(ok=True, message="ok")

    guide = HiviewNewSpotlightGuide(
        settings,
        launch_fn=lambda path: (SimpleNamespace(pid=123), ""),
        connect_fn=lambda pid: AutomationResult(ok=True, message="ok"),
        save_fn=fake_save,
        locate_fn=lambda *args, **kwargs: (None, "skip"),
    )
    guide._step = 4
    # 模拟 QFileDialog 返回正斜杠路径
    guide.save_edit.setText(str(target).replace("\\", "/"))
    guide._do_auto_save()
    assert guide._worker is not None and guide._worker.wait(5000)
    _pump(0.15)

    import os
    if os.name == "nt":
        assert "/" not in seen_targets[0]
    assert guide.save_edit.text() == os.path.normpath(str(actual_c))
    assert "已忽略同批生成的 .xlsx" in guide.status_lbl.text()
    assert guide.btn_finish.isEnabled()
    guide.close()


def test_on_hiview_new_file_ready_brings_main_window_to_front(tmp_path: Path, monkeypatch):
    from genboardconfig.ui.main_window import MainWindow

    _app()
    saved_c = tmp_path / "gen_save.c"
    saved_c.write_text("const static UINT32 PinshareArray[][4] = {};\n", encoding="utf-8")

    win = MainWindow()
    try:
        called: list[str] = []
        monkeypatch.setattr(win, "_bring_to_front", lambda: called.append("front"))
        monkeypatch.setattr(win, "_start_check", lambda: called.append("check"))
        win.c_edit.setText("")
        win._on_hiview_new_file_ready(str(saved_c))
        assert win.excel_edit.text() == str(saved_c)
        assert "front" in called
    finally:
        win.close()
