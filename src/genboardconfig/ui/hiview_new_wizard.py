"""HiView New 屏幕高亮框 / 指示气泡引导（方案 2：Overlay Spotlight）。

设计特点：
- **SpotlightOverlay**：全屏透明、鼠标穿透（``Qt.WindowTransparentForInput``）、置顶
  的叠加层；当 UIA 定位到 HiView ScalerTool 中目标控件的 ``BoundingRectangle`` 后，
  在目标控件四周绘制红色/蓝色呼吸高亮框（含 DPI 缩放换算），并在旁边画出指示气泡，
  不影响用户直接点击下方的原控件。
- **HiviewNewSpotlightGuide**：紧凑型置顶控制条，负责：
  1. 维护步骤状态（启动 → Chip Select → Connect/打开 HSI → 选择封装并 Load → Save）；
  2. 每到一个需要人工操作的步骤，后台异步调用 ``locate_control_rect`` 定位目标控件并
     刷新高亮框；定位失败时自动隐藏高亮框并在控制条内给出清晰文字提示；
  3. 保留「重新定位」、「直接选 .c」与手动继续能力，避免版本差异或无硬件时卡死。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..infra.hiview_scaler_tool import (
    DEFAULT_SCALER_TOOL_PATH,
    AutomationResult,
    ControlRect,
    auto_click_hsi_save,
    auto_connect_and_open_hsi,
    launch_scaler_tool,
    locate_control_rect,
    normalize_win_path,
    validate_scaler_tool_path,
)
from .workers import Worker

STEP_CONFIGS: list[dict[str, object]] = [
    {
        "title": "第 1/6 步 · 启动 HiView ScalerTool",
        "hint": "确认 HiView ScalerTool.exe 路径后点击「启动工具」。",
        "pattern": "",
        "bubble": "",
        "union_all": False,
    },
    {
        "title": "第 2/6 步 · 选择 Chip Type",
        "hint": "请在高亮的 Chip Select 区域选择目标芯片类型。",
        "pattern": r"(?i)chip\s*select",
        "exact_names": ["Chip Select"],
        "control_types": ["MenuItem", "Button"],
        "bubble": "请在这里选择要比较的 Chip Type",
        "union_all": False,
    },
    {
        "title": "第 3/6 步 · 自动 Connect 并打开 HSI",
        "hint": "正在尝试自动 Connect → Tool → Visual Debugging → HSI；如未定位成功请手动打开 HSI。",
        "pattern": r"(?i)^connect$",
        "exact_names": ["Connect"],
        "control_types": ["Button"],
        "bubble": "若未自动点击，请手动点击 Connect",
        "union_all": False,
    },
    {
        "title": "第 4/6 步 · 选择芯片封装号",
        "hint": "请在 HSI 标签下方高亮的封装号栏中点击对应的芯片封装号（如 QFP128 / QFP88_2H / QFP88_1A1H / QFP68）。",
        "pattern": r"(?i)^(QFP\d+\w*|BGA\d+\w*|LQFP\d+\w*|QFN\d+\w*)$",
        "control_types": ["TabItem", "RadioButton", "Button", "Text", "ListItem"],
        "prefer_window_pattern": r"(?i)(visual\s*debug|\bHSI\b)",
        "bubble": "在 HSI 下方选择对应的芯片封装号",
        "union_all": True,
    },
    {
        "title": "第 5/6 步 · Load GPIO 表",
        "hint": "封装号选好后，点击高亮的 Load 按钮导入 GPIO 表（*.xlsx）。",
        "pattern": r"(?i)^load$",
        "exact_names": ["Load"],
        "control_types": ["Button"],
        "prefer_window_pattern": r"(?i)(visual\s*debug|\bHSI\b)",
        "bubble": "点击 Load 导入 GPIO 表",
        "union_all": False,
    },
    {
        "title": "第 6/6 步 · Save 导出 .c 并开始对比",
        "hint": "点击高亮的 Save 按钮导出 .c 文件（或点重试自动 Save），确认路径后点击「开始对比」。",
        "pattern": r"(?i)^save$",
        "exact_names": ["Save"],
        "control_types": ["Button"],
        "prefer_window_pattern": r"(?i)(visual\s*debug|\bHSI\b)",
        "bubble": "在这里 Save 导出 .c 文件",
        "union_all": False,
    },
]
_AUTO_LOCATE_MAX_RETRIES = 6
_AUTO_LOCATE_RETRY_MS = 800


def _screen_physical_rect(screen) -> QRect:
    """估算屏幕在物理像素坐标系下的范围（用于匹配 UIA 坐标所在的显示器）。"""
    geo = screen.geometry()
    dpr = float(screen.devicePixelRatio()) or 1.0
    return QRect(
        round(geo.x() * dpr),
        round(geo.y() * dpr),
        max(1, round(geo.width() * dpr)),
        max(1, round(geo.height() * dpr)),
    )


def pick_target_screen(rect: ControlRect, screens: list | None = None):
    """根据控件坐标选择目标显示器（多屏/不同缩放比下准确匹配）。"""
    if screens is None:
        screens = QApplication.screens()
    if not screens:
        return QApplication.primaryScreen()
    cx = rect.x + rect.width // 2
    cy = rect.y + rect.height // 2
    for s in screens:
        bounds = _screen_physical_rect(s) if rect.dpi_aware else s.geometry()
        if bounds.contains(cx, cy):
            return s
    return QApplication.primaryScreen() or screens[0]


def _get_win32_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """在 Qt 当前进程坐标系下查询 ``hwnd`` 的窗口矩形 ``(x, y, w, h)``。"""
    import sys

    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    except Exception:  # noqa: BLE001
        return None



def map_control_via_window_rect(
    rect: ControlRect,
    qt_win_rect: tuple[int, int, int, int] | None,
) -> QRect | None:
    """通过「控件相对宿主窗口的比例」把 UIA 矩形映射到 Qt 进程坐标系。

    仅在 UIA 与当前进程 DPI 模式不一致时作为兜底使用；两者都是 Per-Monitor
    DPI Aware 时应直接使用物理像素 ÷ dpr，避免 UIA 客户区矩形与 Win32 外框矩形
    不一致（标题栏/阴影差异）引入偏移。
    """
    if (
        qt_win_rect is None
        or rect.win_x is None
        or rect.win_y is None
        or not rect.win_width
        or not rect.win_height
        or rect.win_width <= 0
        or rect.win_height <= 0
    ):
        return None
    qx, qy, qw, qh = qt_win_rect
    if qw <= 0 or qh <= 0:
        return None
    sx = qw / rect.win_width
    sy = qh / rect.win_height
    return QRect(
        qx + round((rect.x - rect.win_x) * sx),
        qy + round((rect.y - rect.win_y) * sy),
        max(1, round(rect.width * sx)),
        max(1, round(rect.height * sy)),
    )


def _phys_to_logical(
    x: float,
    y: float,
    w: float,
    h: float,
    dpr: float,
    screen_geo: QRect | None = None,
) -> QRect:
    scale = dpr if dpr and dpr > 0 else 1.0
    if screen_geo is not None:
        phys_origin_x = screen_geo.x() * scale
        phys_origin_y = screen_geo.y() * scale
        return QRect(
            screen_geo.x() + round((x - phys_origin_x) / scale),
            screen_geo.y() + round((y - phys_origin_y) / scale),
            max(1, round(w / scale)),
            max(1, round(h / scale)),
        )
    return QRect(
        round(x / scale),
        round(y / scale),
        max(1, round(w / scale)),
        max(1, round(h / scale)),
    )


def physical_to_logical_rect(
    rect: ControlRect,
    dpr: float,
    screen_geo: QRect | None = None,
    qt_win_rect: tuple[int, int, int, int] | None = None,
) -> QRect:
    """将 Windows UIA 矩形换算为 Qt 逻辑像素矩形（适配任意缩放比例）。

    - ``rect.dpi_aware=True``（PowerShell 已启用 Per-Monitor Aware V2）：
      直接按目标显示器 ``dpr`` 与原点偏移换算物理像素 → 逻辑像素，避免
      UIA ``BoundingRectangle``（客户区）与 ``GetWindowRect``（含标题栏/阴影）
      混用造成的位置偏移。
    - ``rect.dpi_aware=False``（UIA 坐标被虚拟化）：
      若提供了 ``qt_win_rect``（Qt 进程物理像素），按宿主窗口比例映射到物理像素后再 ÷ ``dpr``；
      否则直接返回虚拟化逻辑坐标。
    """
    if rect.dpi_aware:
        return _phys_to_logical(rect.x, rect.y, rect.width, rect.height, dpr, screen_geo)

    mapped = map_control_via_window_rect(rect, qt_win_rect)
    if mapped is not None:
        return _phys_to_logical(
            mapped.x(), mapped.y(), mapped.width(), mapped.height(), dpr, screen_geo
        )
    return QRect(rect.x, rect.y, max(1, rect.width), max(1, rect.height))


def compute_bubble_rect(target: QRect, screen_bounds: QRect, width: int = 240, height: int = 44) -> QRect:
    """根据目标控件位置计算不超出屏幕的指示气泡矩形。"""
    gap = 10
    # 优先放在目标下方
    x = min(max(target.left(), screen_bounds.left() + 8), max(screen_bounds.left() + 8, screen_bounds.right() - width - 8))
    y = target.bottom() + gap
    if y + height > screen_bounds.bottom() - 8:
        # 下方放不下则放在上方
        y = max(screen_bounds.top() + 8, target.top() - height - gap)
    return QRect(x, y, width, height)


class SpotlightOverlay(QWidget):
    """全屏透明、鼠标穿透的高亮框与指示气泡叠加层。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            parent,
            Qt.Window
            | Qt.WindowStaysOnTopHint
            | Qt.FramelessWindowHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self._target_rect: QRect | None = None
        self._bubble_text: str = ""
        self._pulse_phase: float = 0.0
        self._pulse_dir: float = 1.0
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._tick_pulse)

    def show_spotlight(self, rect: QRect, bubble_text: str, screen=None) -> None:
        target_screen = screen or QApplication.primaryScreen()
        geo = target_screen.geometry() if target_screen is not None else QRect(0, 0, 1920, 1080)
        self.setGeometry(geo)
        self._target_rect = rect.translated(-geo.topLeft())
        self._bubble_text = bubble_text
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def clear_spotlight(self) -> None:
        self._timer.stop()
        self._target_rect = None
        self._bubble_text = ""
        self.hide()

    def _tick_pulse(self) -> None:
        self._pulse_phase += 0.14 * self._pulse_dir
        if self._pulse_phase >= 1.0:
            self._pulse_phase = 1.0
            self._pulse_dir = -1.0
        elif self._pulse_phase <= 0.0:
            self._pulse_phase = 0.0
            self._pulse_dir = 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._target_rect is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        pad = 4 + int(self._pulse_phase * 4)
        outer = self._target_rect.adjusted(-pad, -pad, pad, pad)
        alpha = int(170 + 85 * self._pulse_phase)

        # 外圈呼吸边框
        glow_pen = QPen(QColor(239, 68, 68, int(alpha * 0.45)), 6)
        painter.setPen(glow_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(outer), 8, 8)

        # 主高亮框
        core_pen = QPen(QColor(220, 38, 38, alpha), 3)
        painter.setPen(core_pen)
        painter.drawRoundedRect(QRectF(self._target_rect.adjusted(-2, -2, 2, 2)), 6, 6)

        # 指示气泡
        if self._bubble_text:
            bubble = compute_bubble_rect(outer, self.rect())
            painter.setPen(QPen(QColor(185, 28, 28, 230), 1.5))
            painter.setBrush(QColor(255, 255, 255, 245))
            painter.drawRoundedRect(QRectF(bubble), 8, 8)

            font = QFont()
            font.setPointSize(9)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(153, 27, 27))
            painter.drawText(bubble.adjusted(10, 4, -10, -4), Qt.AlignVCenter | Qt.TextWordWrap, self._bubble_text)


def _snapshot_files(directory: Path, suffix: str) -> dict[str, float]:
    """记录目录下指定后缀文件的修改时间戳。"""
    snap: dict[str, float] = {}
    if not directory.exists() or not directory.is_dir():
        return snap
    target_suffix = suffix.lower()
    try:
        for entry in directory.iterdir():
            if entry.is_file() and entry.suffix.lower() == target_suffix:
                try:
                    snap[normalize_win_path(entry.resolve())] = entry.stat().st_mtime
                except OSError:
                    continue
    except OSError:
        return snap
    return snap


def detect_updated_c_file(
    before: dict[str, float], after: dict[str, float]
) -> str | None:
    """比较两次 ``*.c`` 快照，返回最新生成或更新的 ``.c`` 文件路径（自动忽略其他后缀）。"""
    changed: list[tuple[float, str]] = []
    for path, mtime in after.items():
        if not path.lower().endswith(".c"):
            continue
        prev = before.get(path)
        if prev is None or mtime > prev + 1e-6:
            changed.append((mtime, path))
    if not changed:
        return None
    changed.sort(key=lambda pair: pair[0], reverse=True)
    return normalize_win_path(changed[0][1])


class HiviewNewSpotlightGuide(QWidget):
    """HiView New 方案 2 引导控制条：配合 ``SpotlightOverlay`` 高亮目标控件。"""

    file_ready = Signal(str)
    closed = Signal()

    def __init__(
        self,
        settings: Settings,
        parent: QWidget | None = None,
        *,
        launch_fn=launch_scaler_tool,
        connect_fn=auto_connect_and_open_hsi,
        save_fn=auto_click_hsi_save,
        locate_fn=locate_control_rect,
    ):
        super().__init__(
            parent,
            Qt.Window | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.FramelessWindowHint,
        )
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.settings = settings
        self._launch_fn = launch_fn
        self._connect_fn = connect_fn
        self._save_fn = save_fn
        self._locate_fn = locate_fn
        self._proc = None
        self._worker: Worker | None = None
        self._locate_worker: Worker | None = None
        self._locate_timer = QTimer(self)
        self._locate_timer.setSingleShot(True)
        self._locate_timer.timeout.connect(self._run_locate_attempt)
        self._locate_retries_left: int = 0
        self._locate_step: int = -1
        self._step = 0
        self._drag_offset = None
        self.saved_c_path: str = ""
        self._save_watch_dir: Path | None = None
        self._save_c_before: dict[str, float] = {}
        self._save_xlsx_before: dict[str, float] = {}
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_save_dir_changed)
        self.overlay = SpotlightOverlay()
        self.setMaximumWidth(470)
        self._build_ui()
        self._apply_styles()
        self._update_step_ui()
        self._position_bottom_right()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        card = QFrame()
        card.setObjectName("spotCard")
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(12, 8, 12, 10)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        badge = QLabel("高亮引导")
        badge.setObjectName("spotBadge")
        header.addWidget(badge)
        self.step_lbl = QLabel("")
        self.step_lbl.setObjectName("spotStep")
        header.addWidget(self.step_lbl, 1)

        btn_close = QPushButton("×")
        btn_close.setObjectName("spotIconBtn")
        btn_close.setFixedSize(22, 22)
        btn_close.clicked.connect(self.close)
        header.addWidget(btn_close)
        root.addLayout(header)

        self.hint_lbl = QLabel("")
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setObjectName("spotHint")
        root.addWidget(self.hint_lbl)

        saved_exe = normalize_win_path(
            self.settings.get("hiview_new.scaler_tool_path", "") or DEFAULT_SCALER_TOOL_PATH
        )
        self.exe_row_widget = QWidget()
        exe_row = QHBoxLayout(self.exe_row_widget)
        exe_row.setContentsMargins(0, 0, 0, 0)
        exe_row.setSpacing(4)
        self.exe_edit = QLineEdit(saved_exe)
        self.exe_edit.setPlaceholderText(DEFAULT_SCALER_TOOL_PATH)
        btn_exe = QPushButton("浏览…")
        btn_exe.clicked.connect(self._pick_exe)
        exe_row.addWidget(self.exe_edit, 1)
        exe_row.addWidget(btn_exe)
        root.addWidget(self.exe_row_widget)

        last_save = normalize_win_path(
            self.settings.get("hiview_new.last_save_c_path", "") or ""
        )
        self.save_row_widget = QWidget()
        save_row = QHBoxLayout(self.save_row_widget)
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(4)
        self.save_edit = QLineEdit(last_save)
        self.save_edit.setPlaceholderText("导出 .c 目标路径（如 xxx_save.c）")
        btn_save = QPushButton("选路径…")
        btn_save.clicked.connect(self._pick_save_c)
        save_row.addWidget(self.save_edit, 1)
        save_row.addWidget(btn_save)
        root.addWidget(self.save_row_widget)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setObjectName("spotStatus")
        root.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_existing = QPushButton("直接选 .c")
        self.btn_existing.clicked.connect(self._use_existing_c)
        btn_row.addWidget(self.btn_existing)

        self.btn_relocate = QPushButton("重新高亮")
        self.btn_relocate.setToolTip("重新通过 UIA 定位当前步骤的目标控件并刷新高亮框")
        self.btn_relocate.clicked.connect(self._refresh_spotlight)
        btn_row.addWidget(self.btn_relocate)

        btn_row.addStretch(1)

        self.btn_action = QPushButton("启动工具")
        self.btn_action.setObjectName("spotPrimaryBtn")
        self.btn_action.clicked.connect(self._on_action_clicked)
        btn_row.addWidget(self.btn_action)

        self.btn_finish = QPushButton("开始对比")
        self.btn_finish.setObjectName("spotSuccessBtn")
        self.btn_finish.setVisible(False)
        self.btn_finish.clicked.connect(self._finish)
        btn_row.addWidget(self.btn_finish)
        root.addLayout(btn_row)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            #spotCard {
                background: #ffffff;
                border: 1px solid #fecaca;
                border-radius: 10px;
            }
            #spotBadge {
                background: #fef2f2;
                color: #b91c1c;
                font-weight: bold;
                font-size: 11px;
                padding: 2px 7px;
                border-radius: 4px;
            }
            #spotStep {
                color: #0f172a;
                font-weight: bold;
                font-size: 12px;
            }
            #spotHint {
                color: #334155;
                font-size: 12px;
            }
            #spotStatus {
                color: #64748b;
                font-size: 11px;
            }
            #spotIconBtn {
                background: transparent;
                border: none;
                color: #64748b;
                font-size: 13px;
            }
            #spotIconBtn:hover {
                background: #f1f5f9;
                color: #0f172a;
            }
            #spotPrimaryBtn {
                background: #dc2626;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 5px 12px;
                font-weight: bold;
            }
            #spotPrimaryBtn:disabled {
                background: #fca5a5;
            }
            #spotSuccessBtn {
                background: #16a34a;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 5px 12px;
                font-weight: bold;
            }
            """
        )

    def _position_bottom_right(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        self.move(max(geo.left(), geo.right() - self.width() - 20), max(geo.top(), geo.bottom() - self.height() - 24))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._locate_timer.stop()
        self._stop_save_watching()
        self.overlay.clear_spotlight()
        self.overlay.close()
        for attr in ("_worker", "_locate_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                from .settings_dialog import _detach_worker

                _detach_worker(w)
                setattr(self, attr, None)
        self.closed.emit()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    def _set_status(self, text: str, ok: bool = False) -> None:
        self.status_lbl.setText(text)
        color = "#15803d" if ok else "#64748b"
        self.status_lbl.setStyleSheet(f"color:{color};font-size:11px;")

    def _save_setting(self, key: str, value: str) -> None:
        self.settings.set(key, value)
        try:
            self.settings.save_local_key(key, value)
        except OSError as exc:
            self._set_status(f"未能保存配置 {key}：{exc}")

    def _start_save_watching(self, directory: Path | None) -> None:
        self._stop_save_watching()
        if directory is None or not directory.exists() or not directory.is_dir():
            return
        self._save_watch_dir = directory
        self._save_c_before = _snapshot_files(directory, ".c")
        self._save_xlsx_before = _snapshot_files(directory, ".xlsx")
        self._watcher.addPath(normalize_win_path(directory))

    def _stop_save_watching(self) -> None:
        dirs = self._watcher.directories()
        if dirs:
            self._watcher.removePaths(dirs)
        self._save_watch_dir = None

    def _check_new_saved_c(self) -> tuple[str | None, bool]:
        """检查监听目录中是否新生成/更新了 ``.c``（及是否伴生了 ``.xlsx``）。"""
        if self._save_watch_dir is None or not self._save_watch_dir.exists():
            return None, False
        after_c = _snapshot_files(self._save_watch_dir, ".c")
        found_c = detect_updated_c_file(self._save_c_before, after_c)
        after_xlsx = _snapshot_files(self._save_watch_dir, ".xlsx")
        has_new_xlsx = any(
            p not in self._save_xlsx_before or m > self._save_xlsx_before[p] + 1e-6
            for p, m in after_xlsx.items()
        )
        if found_c:
            self._save_c_before = after_c
            self._save_xlsx_before = after_xlsx
        return found_c, has_new_xlsx

    def _on_save_dir_changed(self, _path: str) -> None:
        found_c, has_new_xlsx = self._check_new_saved_c()
        if not found_c:
            return
        self._captured_c_during_save = True
        self.save_edit.setText(found_c)
        self._save_setting("hiview_new.last_save_c_path", found_c)
        extra = "（已忽略同批生成的 .xlsx）" if has_new_xlsx else ""
        self._set_status(f"已捕获导出 .c：{Path(found_c).name}{extra}", ok=True)
        self.btn_finish.setVisible(True)
        self.btn_finish.setEnabled(True)

    def _pick_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 HiView ScalerTool.exe",
            self.exe_edit.text().strip() or "",
            "可执行文件 (*.exe);;所有文件 (*)",
        )
        if path:
            self.exe_edit.setText(normalize_win_path(path))

    def _pick_save_c(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "选择 Save 输出的 .c 文件路径",
            self.save_edit.text().strip() or "",
            "C 文件 (*.c);;所有文件 (*)",
        )
        if path:
            norm = normalize_win_path(path)
            self.save_edit.setText(norm)
            self._start_save_watching(Path(norm).parent)
            if Path(norm).exists():
                self.btn_finish.setVisible(True)
                self.btn_finish.setEnabled(True)

    def _use_existing_c(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择已由 HiView ScalerTool Save 出的 .c 文件",
            self.save_edit.text().strip() or "",
            "C 文件 (*.c);;所有文件 (*)",
        )
        if not path:
            return
        norm = normalize_win_path(path)
        self.save_edit.setText(norm)
        self._save_setting("hiview_new.last_save_c_path", norm)
        self.saved_c_path = norm
        self.file_ready.emit(norm)
        self.close()
    def _refresh_spotlight(self, *, auto_retry: bool = True) -> None:
        self._locate_timer.stop()
        cfg = STEP_CONFIGS[self._step]
        if not cfg["pattern"]:
            self.overlay.clear_spotlight()
            return
        self._locate_step = self._step
        self._locate_retries_left = _AUTO_LOCATE_MAX_RETRIES if auto_retry else 0
        self._run_locate_attempt()

    def _run_locate_attempt(self) -> None:
        if self._locate_step != self._step:
            return
        cfg = STEP_CONFIGS[self._step]
        pattern = cfg["pattern"]
        if not pattern:
            self.overlay.clear_spotlight()
            return
        if self._locate_worker is not None and self._locate_worker.isRunning():
            if self._locate_retries_left > 0:
                self._locate_timer.start(_AUTO_LOCATE_RETRY_MS)
            return
        pid = self._proc.pid if self._proc is not None else None
        bubble = str(cfg["bubble"])
        union_all = bool(cfg.get("union_all"))
        exact_names = cfg.get("exact_names") or None
        control_types = cfg.get("control_types") or None
        prefer_window_pattern = str(cfg.get("prefer_window_pattern") or "")
        step_at_start = self._step

        def _task(_progress):
            try:
                return self._locate_fn(
                    pattern,
                    pid,
                    union_all=union_all,
                    exact_names=exact_names,
                    control_types=control_types,
                    prefer_window_pattern=prefer_window_pattern,
                )
            except TypeError:
                if union_all:
                    try:
                        return self._locate_fn(pattern, pid, union_all=True)
                    except TypeError:
                        pass
                return self._locate_fn(pattern, pid)
        self._locate_worker = Worker(_task, parent=self)
        self._locate_worker.completed.connect(
            lambda res, b=bubble, s=step_at_start: self._on_located(res, b, s)
        )
        self._locate_worker.failed.connect(self._on_locate_failed)
        self._locate_worker.start()

    def _on_located(self, result, bubble_text: str, step_at_start: int | None = None) -> None:
        self._locate_worker = None
        if step_at_start is not None and step_at_start != self._step:
            if STEP_CONFIGS[self._step]["pattern"]:
                self._run_locate_attempt()
            return
        rect, err = result if isinstance(result, tuple) else (None, "未定位到控件")
        if rect is None:
            self.overlay.clear_spotlight()
            if self._locate_retries_left > 0:
                self._locate_retries_left -= 1
                self._set_status(
                    f"正在等待目标控件出现（剩余重试 {self._locate_retries_left + 1} 次）：{err}"
                )
                self._locate_timer.start(_AUTO_LOCATE_RETRY_MS)
                return
            self._set_status(f"未高亮目标控件：{err}（可手动操作或点「重新高亮」）")
            return
        self._locate_retries_left = 0
        screen = pick_target_screen(rect)
        dpr = float(screen.devicePixelRatio()) if screen is not None else 1.0
        screen_geo = screen.geometry() if screen is not None else None
        qt_win_rect = None if rect.dpi_aware else _get_win32_window_rect(rect.hwnd)
        logical = physical_to_logical_rect(
            rect, dpr, screen_geo=screen_geo, qt_win_rect=qt_win_rect
        )
        self.overlay.show_spotlight(logical, bubble_text, screen=screen)
        mode = "物理" if rect.dpi_aware else ("比例映射" if qt_win_rect is not None else "虚拟化")
        self._set_status(
            f"已高亮控件：{rect.name or '目标控件'}（{mode}，缩放 {dpr:g}x）",
            ok=True,
        )

    def _on_locate_failed(self, err: str) -> None:
        self._locate_worker = None
        self.overlay.clear_spotlight()
        if self._locate_retries_left > 0:
            self._locate_retries_left -= 1
            self._set_status(f"定位异常，正在重试：{err}")
            self._locate_timer.start(_AUTO_LOCATE_RETRY_MS)
            return
        self._set_status(f"定位控件异常：{err}")

    def _update_step_ui(self) -> None:
        cfg = STEP_CONFIGS[self._step]
        self.step_lbl.setText(cfg["title"])
        self.hint_lbl.setText(cfg["hint"])
        self.exe_row_widget.setVisible(self._step == 0)
        self.save_row_widget.setVisible(self._step >= 4)
        self.btn_relocate.setVisible(bool(cfg["pattern"]))

        if self._step == 0:
            self.btn_action.setText("启动工具")
            self.btn_action.setEnabled(True)
            self.btn_finish.setVisible(False)
        elif self._step == 1:
            self.btn_action.setText("已选好 → 打开 HSI")
            self.btn_action.setEnabled(True)
            self.btn_finish.setVisible(False)
        elif self._step == 2:
            self.btn_action.setText("我已打开 HSI，继续")
            self.btn_action.setEnabled(self._worker is None)
            self.btn_finish.setVisible(False)
        elif self._step == 3:
            self.btn_action.setText("已选封装 → 去 Load")
            self.btn_action.setEnabled(True)
            self.btn_finish.setVisible(False)
        elif self._step == 4:
            self.btn_action.setText("已 Load → 自动 Save")
            self.btn_action.setEnabled(True)
            self.btn_finish.setVisible(False)
        else:
            self.btn_action.setText("重试自动 Save")
            self.btn_action.setEnabled(self._worker is None)
            target = self.save_edit.text().strip()
            self.btn_finish.setVisible(True)
            self.btn_finish.setEnabled(bool(target) and Path(target).exists())
        self.adjustSize()

    def _on_action_clicked(self) -> None:
        if self._step == 0:
            self._do_launch()
        elif self._step == 1:
            self._do_connect_and_open_hsi()
        elif self._step == 2:
            self._step = 3
            self._update_step_ui()
            self._refresh_spotlight()
        elif self._step == 3:
            self._step = 4
            self._update_step_ui()
            self._refresh_spotlight()
        else:
            self._do_auto_save()

    def _do_launch(self) -> None:
        exe_path = self.exe_edit.text().strip()
        ok, msg = validate_scaler_tool_path(exe_path)
        if not ok:
            QMessageBox.warning(self, "路径无效", msg)
            return
        self._save_setting("hiview_new.scaler_tool_path", msg)
        proc, err = self._launch_fn(msg)
        if err:
            QMessageBox.critical(self, "启动失败", err)
            self._set_status(err)
            return
        self._proc = proc
        self._set_status(f"已启动：{Path(msg).name}，正在定位 Chip Select …", ok=True)
        self._step = 1
        self._update_step_ui()
        self._refresh_spotlight()

    def _do_connect_and_open_hsi(self) -> None:
        self.overlay.clear_spotlight()
        pid = self._proc.pid if self._proc is not None else None
        self._step = 2
        self._set_status("正在尝试自动 Connect → Visual Debugging → HSI …")
        self._update_step_ui()

        def _task(_progress):
            return self._connect_fn(pid)

        self._worker = Worker(_task, parent=self)
        self._worker.completed.connect(self._on_connect_done)
        self._worker.failed.connect(self._on_worker_failed)
        self.btn_action.setEnabled(False)
        self._worker.start()

    def _on_connect_done(self, result: AutomationResult | None) -> None:
        self._worker = None
        if result is not None and result.ok:
            self._set_status(result.message, ok=True)
            self._step = 3
            self._update_step_ui()
            self._refresh_spotlight()
        else:
            msg = result.message if result is not None else "操作已取消"
            self._set_status(f"需手动配合：{msg}")
            self._update_step_ui()
            self._refresh_spotlight()

    def _do_auto_save(self) -> None:
        self.overlay.clear_spotlight()
        target = normalize_win_path(self.save_edit.text())
        if not target:
            self._pick_save_c()
            target = normalize_win_path(self.save_edit.text())
            if not target:
                self._set_status("请先指定导出 .c 目标路径（或手动 Save 后用「直接选 .c」）。")
                return
        self.save_edit.setText(target)
        self._captured_c_during_save = False
        self._start_save_watching(Path(target).parent)
        pid = self._proc.pid if self._proc is not None else None
        self._step = 5
        self._set_status(f"正在尝试自动 Save 到：{Path(target).name} …")
        self._update_step_ui()

        def _task(_progress):
            return self._save_fn(target, pid)

        self._worker = Worker(_task, parent=self)
        self._worker.completed.connect(self._on_save_done)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

    def _on_save_done(self, result: AutomationResult | None) -> None:
        self._worker = None
        found_c, has_new_xlsx = self._check_new_saved_c()
        if found_c:
            self._captured_c_during_save = True
            self.save_edit.setText(found_c)
            self._save_setting("hiview_new.last_save_c_path", found_c)
            extra = "（已忽略同批生成的 .xlsx）" if has_new_xlsx else ""
            self._set_status(f"已捕获导出 .c：{Path(found_c).name}{extra}", ok=True)
            self._update_step_ui()
            return
        if getattr(self, "_captured_c_during_save", False):
            self._update_step_ui()
            return
        if result is not None and result.ok:
            self._set_status(result.message, ok=True)
        else:
            msg = result.message if result is not None else "操作已取消"
            self._set_status(f"需手动配合：{msg}")
        self._update_step_ui()
        self._refresh_spotlight()

    def _on_worker_failed(self, err: str) -> None:
        self._worker = None
        self._set_status(f"自动化异常：{err}，请手动完成本步骤。")
        self._update_step_ui()

    def _finish(self) -> None:
        path = normalize_win_path(self.save_edit.text())
        if not path or not Path(path).exists():
            QMessageBox.warning(self, "文件不存在", f"尚未找到导出的 .c 文件：\n{path}")
            return
        self.save_edit.setText(path)
        self._save_setting("hiview_new.last_save_c_path", path)
        self.saved_c_path = path
        self.file_ready.emit(path)
        self.close()
