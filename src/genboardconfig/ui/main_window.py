"""主窗口：文件选择 → 核对 → 审阅 → 应用。"""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QSplitter,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..app.apply_usecase import ApplyOutcome, ApplyUseCase
from ..app.check_usecase import CheckUseCase
from ..app.context import Session
from ..app.report_usecase import ReportUseCase
from ..app.service_factory import (
    build_apply_usecase,
    build_check_usecase,
    build_schema_resolver,
    detect_series,
    ic_type_label,
    ic_type_options,
    ic_type_rule,
    profile_for_series,
    series_notice,
)
from ..domain.excel_schema import ExcelSchema, SchemaResolution, series_contract
from ..domain.models import (
    STATUS_LABELS,
    ChangeType,
    CheckStatus,
    MatchResult,
    Source,
)
from ..infra.settings import Settings, load_settings
from .models import ResultTableModel, entries_model, excel_model
from .compare_view import CompareView
from .delegates import RowBorderDelegate
from .widgets import DiffView, SidePanel, StatCards
from .schema_dialog import ExcelSchemaDialog
from .workers import Worker

EXCEL_FILTER = "Excel 文件 (*.xlsx *.xlsm);;所有文件 (*.*)"
C_FILTER = "板级配置文件 (*.c *.h *.xml);;C 源文件 (*.c *.h);;XML 文件 (*.xml);;所有文件 (*.*)"

# 黄金比例 φ ≈ 1.618，中部主表与右侧「条目详情」按此比例分配宽度
GOLDEN_RATIO = (1 + 5**0.5) / 2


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


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GenBoardConfig · GPIO 配置核对工具")
        self.resize(1560, 940)

        self.settings: Settings = load_settings()
        self.session = Session()
        self.profile = None
        self._series: str = ""
        self._series_notice: str = ""
        self._manual_schema: ExcelSchema | None = None
        self.check_usecase: CheckUseCase = build_check_usecase(self.settings)
        self.apply_usecase: ApplyUseCase = build_apply_usecase()
        self.report_usecase = ReportUseCase()
        self.worker: Worker | None = None
        self.preview: ApplyOutcome | None = None
        self._last_backup_path: str = ""
        # 侧栏可见性偏好：左侧「核对概览」默认折叠，右侧「条目详情」默认展开
        self._left_dock_visible = False
        self._right_dock_visible = True
        self._ratio_timer: QTimer | None = None

        self._build_ui()
        self._build_actions()
        self._sync_ic_combo()
        self._detect_profile()
        self._update_actions()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(10, 8, 10, 6)
        layout.setSpacing(8)

        layout.addWidget(self._build_topbar())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_center())
        splitter.setStretchFactor(0, 1)
        layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        self._build_left_dock()
        self._build_right_dock()
        self._build_statusbar()

    def _build_topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("topbar")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)

        files = QHBoxLayout()
        files.setSpacing(8)
        files.addWidget(QLabel("GPIO 表"))
        self.excel_edit = QLineEdit()
        self.excel_edit.setPlaceholderText("选择 Excel GPIO 分配表 (*.xlsx)")
        self.excel_edit.setReadOnly(True)
        files.addWidget(self.excel_edit, 1)
        self.btn_excel = QPushButton("浏览…")
        self.btn_excel.clicked.connect(self._pick_excel)
        files.addWidget(self.btn_excel)

        files.addSpacing(8)
        files.addWidget(QLabel("板级配置"))
        self.c_edit = QLineEdit()
        self.c_edit.setPlaceholderText("选择板级 C 配置文件 (*.c)")
        self.c_edit.setReadOnly(True)
        files.addWidget(self.c_edit, 1)
        self.btn_c = QPushButton("浏览…")
        self.btn_c.clicked.connect(self._pick_c)
        files.addWidget(self.btn_c)
        outer.addLayout(files)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(QLabel("IC 类型"))
        self.ic_combo = QComboBox()
        self.ic_combo.setToolTip("选择 IC 类型以套用对应的解析与判定规则；「自动检测」按板级配置文件特征判断")
        self.ic_combo.addItem("自动检测", "auto")
        for key, label in ic_type_options():
            self.ic_combo.addItem(label, key)
            self.ic_combo.setItemData(
                self.ic_combo.count() - 1, ic_type_rule(key), Qt.ToolTipRole
            )
        self.ic_combo.addItem("通用模式", "generic")
        self.ic_combo.currentIndexChanged.connect(self._on_ic_type_changed)
        actions.addWidget(self.ic_combo)

        self.ic_hint = QLabel("")
        actions.addWidget(self.ic_hint, 1)

        self.btn_check = QPushButton("开始核对")
        self.btn_check.setObjectName("primaryBtn")
        self.btn_check.clicked.connect(self._start_check)
        actions.addWidget(self.btn_check)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.clicked.connect(self._stop)
        actions.addWidget(self.btn_stop)

        self.btn_apply = QPushButton("应用修改")
        self.btn_apply.setObjectName("dangerBtn")
        self.btn_apply.clicked.connect(self._apply_changes)
        actions.addWidget(self.btn_apply)

        self.btn_report = QPushButton("导出报告")
        self.btn_report.clicked.connect(self._export_report)
        actions.addWidget(self.btn_report)
        outer.addLayout(actions)
        return bar

    def _build_center(self) -> QWidget:
        self.tabs = QTabWidget()

        # —— 核对明细 ——
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("状态"))
        self.status_combo = QComboBox()
        self.status_combo.addItem("全部", "")
        for value, label in STATUS_LABELS.items():
            self.status_combo.addItem(label, value)
        self.status_combo.currentIndexChanged.connect(self._apply_filters)
        bar.addWidget(self.status_combo)

        bar.addWidget(QLabel("搜索"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("管脚 / 功能 / 配置项 / 期望值 …")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filters)
        bar.addWidget(self.search_edit, 2)
        v.addLayout(bar)

        self.result_model = ResultTableModel(self)
        self.proxy = ResultFilterProxy(self)
        self.proxy.setSourceModel(self.result_model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        # 选中行用加重边框标示，不用底色覆盖状态列的红/绿配色
        self.table.setItemDelegate(RowBorderDelegate(self.table))
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table.selectionModel().selectionChanged.connect(self._on_selection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(12, QHeaderView.Stretch)
        for col, width in {
            1: 70, 2: 48, 3: 110, 4: 56, 5: 90,
            6: 200, 7: 90, 8: 110, 9: 64, 10: 56, 11: 70,
        }.items():
            self.table.setColumnWidth(col, width)
        v.addWidget(self.table, 1)
        self.tabs.addTab(page, "核对明细")

        # —— 差异预览 ——
        diff_page = QWidget()
        dv = QVBoxLayout(diff_page)
        dv.setContentsMargins(6, 6, 6, 6)
        bar2 = QHBoxLayout()
        bar2.addWidget(QLabel("应用前请人工确认每一条变更；写回后会自动执行结构与语义复检。"))
        bar2.addStretch(1)
        self.btn_copy_diff = QPushButton("复制 Diff")
        self.btn_copy_diff.clicked.connect(self._copy_diff)
        bar2.addWidget(self.btn_copy_diff)
        self.btn_export_patch = QPushButton("导出 patch")
        self.btn_export_patch.clicked.connect(self._export_patch)
        bar2.addWidget(self.btn_export_patch)
        self.btn_export_modified = QPushButton("仅导出修改后文件")
        self.btn_export_modified.setToolTip("生成修改后的新文件，不覆盖原板级配置文件")
        self.btn_export_modified.clicked.connect(self._export_modified_file)
        bar2.addWidget(self.btn_export_modified)
        self.btn_restore_backup = QPushButton("恢复上次备份")
        self.btn_restore_backup.setToolTip("将原配置文件回滚至最近一次写回前的备份")
        self.btn_restore_backup.setEnabled(False)
        self.btn_restore_backup.clicked.connect(self._restore_last_backup)
        bar2.addWidget(self.btn_restore_backup)
        dv.addLayout(bar2)
        self.diff_view = DiffView()
        dv.addWidget(self.diff_view, 1)
        self.tabs.addTab(diff_page, "差异预览")

        # —— Excel 数据 ↔ C 条目 并排对比 ——
        self.compare_view = CompareView()
        self.compare_view.row_selected.connect(self._on_compare_row)
        self.tabs.addTab(self.compare_view, "并排对比")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # —— 日志 ——
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet(
            "QTextEdit{font-family:Consolas,monospace;font-size:12px;background:#0f172a;color:#cbd5e1;border:none;}"
        )
        self.tabs.addTab(self.log_view, "运行日志")
        return self.tabs

    def _build_left_dock(self) -> None:
        dock = QDockWidget("核对概览", self)
        dock.setObjectName("leftDock")
        dock.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)

        self.stat_cards = StatCards()
        self.stat_cards.status_clicked.connect(self._filter_by_status)
        layout.addWidget(self.stat_cards)

        form = QFormLayout()
        self.lbl_total = QLabel("0")
        self.lbl_excel = QLabel("0")
        self.lbl_entries = QLabel("0")
        self.lbl_llm = QLabel("0")
        self.lbl_hash = QLabel("-")
        self.lbl_hash.setWordWrap(True)
        self.lbl_hash.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_profile = QLabel("通用模式")
        self.lbl_profile.setWordWrap(True)
        self.lbl_filter = QLabel("-")
        self.lbl_filter.setWordWrap(True)
        form.addRow("总条目", self.lbl_total)
        form.addRow("Excel 行数", self.lbl_excel)
        form.addRow("C 条目数", self.lbl_entries)
        form.addRow("模型调用", self.lbl_llm)
        form.addRow("核对档案", self.lbl_profile)
        form.addRow("行过滤", self.lbl_filter)
        form.addRow("文件指纹", self.lbl_hash)
        layout.addLayout(form)

        layout.addWidget(QLabel("提示 / 警告"))
        self.warn_view = QTextEdit()
        self.warn_view.setReadOnly(True)
        self.warn_view.setMaximumHeight(160)
        self.warn_view.setStyleSheet(
            "QTextEdit{font-size:11px;background:#fffbeb;border:1px solid #fcd34d;"
            "border-radius:6px;color:#78350f;}"
        )
        layout.addWidget(self.warn_view)
        layout.addStretch(1)

        dock.setWidget(widget)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.left_dock = dock
        # 默认折叠：主表与详情是主工作区，概览按需从「视图」菜单展开
        dock.setVisible(False)

    def _build_right_dock(self) -> None:
        dock = QDockWidget("条目详情", self)
        dock.setObjectName("rightDock")
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)

        self.detail = SidePanel()
        layout.addWidget(self.detail, 1)

        layout.addWidget(QLabel("人工改判（优先于模型结论）"))
        row = QHBoxLayout()
        for status, label in [
            (CheckStatus.MATCH, "一致"),
            (CheckStatus.MISMATCH, "不一致"),
            (CheckStatus.AMBIGUOUS, "歧义"),
            (CheckStatus.NOT_APPLICABLE, "不适用"),
        ]:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _=False, s=status: self._override_status(s))
            row.addWidget(btn)
        layout.addLayout(row)

        self.override_note = QTextEdit()
        self.override_note.setPlaceholderText("人工备注（可选）")
        self.override_note.setMaximumHeight(70)
        layout.addWidget(self.override_note)
        dock.setWidget(widget)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.right_dock = dock

    def _build_statusbar(self) -> None:
        self.status_label = QLabel("就绪")
        self.statusBar().addWidget(self.status_label, 1)
        self.progress = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumWidth(260)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.progress_bar)

    def _build_actions(self) -> None:
        act_settings = QAction("设置", self)
        act_settings.setShortcut(QKeySequence("Ctrl+,"))
        act_settings.triggered.connect(self._open_settings)
        self.addAction(act_settings)
        self.act_schema = QAction("表结构映射", self)
        self.act_schema.setShortcut(QKeySequence("Ctrl+M"))
        self.act_schema.setToolTip("查看或手动调整 Excel Sheet、列映射、行过滤与非标取值")
        self.act_schema.triggered.connect(self._open_schema_dialog)
        self.addAction(self.act_schema)
        act_check = QAction("开始核对", self)
        act_check.setShortcut(QKeySequence("Ctrl+R"))
        act_check.triggered.connect(self._start_check)
        self.addAction(act_check)
        act_report = QAction("导出报告", self)
        act_report.setShortcut(QKeySequence("Ctrl+E"))
        act_report.triggered.connect(self._export_report)
        self.addAction(act_report)

        menu = self.menuBar().addMenu("文件")
        menu.addAction(act_check)
        menu.addAction(act_report)

        # 表结构映射放在上方标题栏（菜单栏）
        schema_menu = self.menuBar().addMenu("表结构映射")
        schema_menu.addAction(self.act_schema)

        # 设置放在最上方的导航栏里
        settings_menu = self.menuBar().addMenu("设置")
        settings_menu.addAction(act_settings)

        view_menu = self.menuBar().addMenu("视图")
        self.act_left_dock = QAction("核对概览", self)
        self.act_left_dock.setCheckable(True)
        self.act_left_dock.setChecked(self._left_dock_visible)
        self.act_left_dock.toggled.connect(self._on_left_dock_toggled)
        view_menu.addAction(self.act_left_dock)

        self.act_right_dock = QAction("条目详情", self)
        self.act_right_dock.setCheckable(True)
        self.act_right_dock.setChecked(self._right_dock_visible)
        self.act_right_dock.toggled.connect(self._on_right_dock_toggled)
        view_menu.addAction(self.act_right_dock)

    # ------------------------------------------------------------------
    # 面板布局
    # ------------------------------------------------------------------
    def _on_left_dock_toggled(self, visible: bool) -> None:
        self._left_dock_visible = visible
        self._apply_dock_visibility()
        self._schedule_pane_ratio()

    def _on_right_dock_toggled(self, visible: bool) -> None:
        self._right_dock_visible = visible
        self._apply_dock_visibility()
        self._schedule_pane_ratio()

    def _apply_dock_visibility(self) -> None:
        """按偏好显示侧栏；「并排对比」标签页需要整幅宽度，暂时隐藏两侧。"""
        comparing = self.tabs.currentIndex() == self.tabs.indexOf(self.compare_view)
        if hasattr(self, "left_dock"):
            self.left_dock.setVisible(self._left_dock_visible and not comparing)
        if hasattr(self, "right_dock"):
            self.right_dock.setVisible(self._right_dock_visible and not comparing)

    def _schedule_pane_ratio(self) -> None:
        """推迟到事件循环空闲时重算比例，避免在 resize 过程中反复触发布局。"""
        if self._ratio_timer is None:
            self._ratio_timer = QTimer(self)
            self._ratio_timer.setSingleShot(True)
            self._ratio_timer.timeout.connect(self._apply_pane_ratio)
        self._ratio_timer.start(0)

    def _apply_pane_ratio(self) -> None:
        """中部主表 : 右侧「条目详情」按黄金比例 φ ≈ 1.618 分配宽度。"""
        center = self.centralWidget()
        if center is None or not hasattr(self, "right_dock"):
            return
        if not self.right_dock.isVisible():
            return
        total = center.width() + self.right_dock.width()
        if total <= 0:
            return
        target = int(round(total / (1 + GOLDEN_RATIO)))
        # 两侧各自的最小宽度不能被破坏
        min_right = self.right_dock.minimumSizeHint().width()
        min_center = center.minimumSizeHint().width()
        target = max(target, min_right)
        if total - target < min_center:
            target = total - min_center
        target = max(target, min_right)
        if abs(self.right_dock.width() - target) <= 1:
            return
        self.resizeDocks([self.right_dock], [target], Qt.Horizontal)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._schedule_pane_ratio()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._schedule_pane_ratio()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.worker is not None:
            from .settings_dialog import _detach_worker

            _detach_worker(self.worker)
            self.worker = None
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------
    def _on_excel_changed(self) -> None:
        """切换 Excel 文件时清空旧的手动表结构映射。"""
        self._manual_schema = None

    def _pick_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 GPIO 分配表", "", EXCEL_FILTER)
        if path:
            self.excel_edit.setText(path)
            self._on_excel_changed()
            self._detect_profile()
            self._update_actions()

    def _sync_ic_combo(self) -> None:
        """把设置里的 IC 类型同步到下拉框（不触发保存）。"""
        key = (self.settings.get("check.series", "auto") or "auto").lower()
        index = self.ic_combo.findData(key)
        self.ic_combo.blockSignals(True)
        self.ic_combo.setCurrentIndex(index if index >= 0 else 0)
        self.ic_combo.blockSignals(False)

    def _on_ic_type_changed(self) -> None:
        """手动选择 IC 类型：立即换用对应规则，并记住选择。"""
        key = self.ic_combo.currentData() or "auto"
        self.settings.set("check.series", key)
        try:
            self.settings.save_local_key("check.series", key)
        except OSError as exc:
            self._log(f"IC 类型未能写入设置文件：{exc}")
        self._detect_profile()
        self._update_actions()

    def _detect_profile(self) -> None:
        """按 IC 类型（手动选择 / 板级配置特征）装配核对档案与规则。"""
        selected = (self.ic_combo.currentData() or "auto").lower()
        c_path = self.c_edit.text()
        detected = detect_series(c_path) if c_path else ""
        if selected != "auto":
            series, source = selected, "手动选择"
            if detected and detected != series:
                self._log(
                    f"提示：当前选择为 {series.upper()}，"
                    f"但板级配置文件特征判定为 {detected.upper()}，已按手动选择执行"
                )
        elif c_path:
            series, source = detected, "自动识别"
        else:
            series, source = "ntk", "默认（尚未选择板级配置）"
        if series != self._series:
            self._series = series
            self._manual_schema = None

        self._series_notice = series_notice(series)
        label = ic_type_label(series) or ("通用" if series == "generic" else series.upper())

        profile = profile_for_series(self.settings, series)
        if profile is None:
            self.profile = None
            self.check_usecase = build_check_usecase(self.settings)
            rule = "通用规则（一行一配置项）"
            if self._series_notice:
                self.lbl_profile.setText(f"{label}（未接入专用规则 · 通用模式）")
                self.lbl_profile.setToolTip(self._series_notice)
                self._set_ic_hint("尚未接入专用规则，暂按通用规则（一行一配置项）核对", warning=True)
            else:
                self.lbl_profile.setText("通用模式")
                self.lbl_profile.setToolTip("未匹配到档案，按「一行一配置项」通用规则核对")
                self._set_ic_hint(rule)
        else:
            self.profile = profile
            self.check_usecase = build_check_usecase(self.settings, profile)
            rule = ic_type_rule(series)
            self.lbl_profile.setText(profile.name)
            self.lbl_profile.setToolTip(
                f"档案 id：{profile.id}；IC 类型：{label}\n"
                f"规则：{rule}\n"
                f"规则文件：config/profiles/{profile.id}.yaml"
            )
            self._set_ic_hint(f"规则：{rule}（档案 {profile.id}）")
        self._log(f"IC 类型：{label}（{source}）；规则：{rule}")
        if self._series_notice:
            self._log(self._series_notice)

    def _set_ic_hint(self, text: str, warning: bool = False) -> None:
        """IC 类型选择器旁的一行说明：当前生效的规则（占位类型用醒目色）。"""
        self.ic_hint.setText(text)
        self.ic_hint.setToolTip(self._series_notice or text)
        self.ic_hint.setStyleSheet(
            "color:#b45309;font-size:12px;" if warning else "color:#64748b;font-size:12px;"
        )

    def _pick_c(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择板级配置文件", "", C_FILTER)
        if path:
            self.c_edit.setText(path)
            self._detect_profile()
            self._update_actions()

    def _update_actions(self) -> None:
        ready = bool(self.excel_edit.text()) and bool(self.c_edit.text())
        if hasattr(self, "act_schema"):
            self.act_schema.setEnabled(ready and (self.worker is None))
        self.btn_check.setEnabled(ready and (self.worker is None))
        self.btn_stop.setEnabled(self.worker is not None)
        self.ic_combo.setEnabled(self.worker is None)
        has_result = bool(self.session.check_result.results)
        self.btn_apply.setEnabled(has_result and self.worker is None)
        self.btn_report.setEnabled(has_result)
        if hasattr(self, "btn_export_modified"):
            self.btn_export_modified.setEnabled(has_result and self.worker is None)
        if hasattr(self, "btn_restore_backup"):
            self.btn_restore_backup.setEnabled(
                bool(self._last_backup_path) and Path(self._last_backup_path).exists() and self.worker is None
            )
    def _log(self, text: str) -> None:
        self.log_view.append(text)
        self.log_view.verticalScrollBar().setValue(
            self.log_view.verticalScrollBar().maximum()
        )

    def _open_schema_dialog(self) -> None:
        """手动打开表结构映射弹窗查看或调整。"""
        excel_path = self.excel_edit.text()
        c_path = self.c_edit.text()
        if not excel_path or not c_path:
            QMessageBox.information(self, "提示", "请先选择 GPIO Excel 表和板级 C 配置文件。")
            return
        try:
            resolver = build_schema_resolver(self.settings, self.check_usecase.orchestrator)
            resolution = resolver.resolve(
                excel_path,
                self.profile,
                manual_schema=self._manual_schema,
                use_llm=False,
            )
            use_llm = bool(self.settings.get("check.use_llm", True))
            re_infer = (
                (lambda: resolver.resolve(excel_path, self.profile, use_llm=True, force_llm=True))
                if use_llm
                else None
            )
            initial_tpl_name = ""
            if resolution.schema.template_id:
                tpl = resolver.template_store.get(resolution.schema.template_id)
                if tpl is not None:
                    initial_tpl_name = tpl.name
            dlg = ExcelSchemaDialog(
                excel_path,
                resolution,
                series_contract(self.profile),
                self.profile,
                re_infer_fn=re_infer,
                initial_template_name=initial_tpl_name,
                parent=self,
            )
            if dlg.exec() == ExcelSchemaDialog.Accepted:
                schema = dlg.result_schema()
                if dlg.should_save_template():
                    saved = resolver.template_store.save(schema, name=dlg.template_name())
                    self._log(f"已保存表结构模板：{saved.name}")
                self._manual_schema = schema
                self._log(f"已更新表结构映射：Sheet={schema.sheet_name} 表头第 {schema.header_row} 行")
        except Exception as exc:  # noqa: BLE001
            self._log(f"表结构映射出错：{exc}")
            QMessageBox.critical(self, "表结构映射出错", f"打开或保存表结构映射时发生错误：\n{exc}")

    def _start_check(self) -> None:
        if self.worker is not None:
            return
        excel_path = self.excel_edit.text()
        c_path = self.c_edit.text()
        self.session = Session(
            excel_path=excel_path,
            c_path=c_path,
            workdir_override=str(self.settings.get("output.workdir", "") or ""),
        )
        if self._series_notice:
            self.session.warnings.append(self._series_notice)
        self.preview = None
        self.result_model.set_result(None)
        self.diff_view.set_diff("")
        self.stat_cards.set_counts({})
        self.tabs.setCurrentIndex(0)
        self._log(f"=== 开始核对 === Excel={excel_path} C={c_path}")

        use_llm = bool(self.settings.get("check.use_llm", True))
        provider = self.check_usecase.orchestrator.provider if self.check_usecase.orchestrator else None
        self._log(f"模型后端：{provider.name if provider else '无'}；启用大模型核对：{use_llm}")

        resolver = build_schema_resolver(self.settings, self.check_usecase.orchestrator)

        def phase1(progress):
            progress("识别 Excel 表结构 ...", 0.03)
            # 严格遵循四级优先级：手动配置 > 本地模板缓存 > 内置规则快路径 > LLM 推断
            return resolver.resolve(
                excel_path,
                self.profile,
                manual_schema=self._manual_schema,
                use_llm=use_llm,
            )

        phase1_worker = Worker(phase1, self)
        self.worker = phase1_worker
        phase1_worker.progress.connect(self._on_progress)
        phase1_worker.log.connect(self._log)
        phase1_worker.completed.connect(
            lambda res: self._on_schema_resolved(res, resolver, use_llm)
        )
        phase1_worker.failed.connect(self._on_failed)
        phase1_worker.finished.connect(lambda w=phase1_worker: self._on_worker_finished(w))
        self._update_actions()
        phase1_worker.start()

    def _on_schema_resolved(
        self, resolution: SchemaResolution | None, resolver, use_llm: bool
    ) -> None:
        if resolution is None:
            self._log("核对已取消")
            return
        try:
            schema = resolution.schema
            if resolution.needs_confirmation:
                self._log(f"触发新表结构确认：{resolution.reason}")
                if use_llm and schema.source != "llm" and "失败" in (resolution.reason or ""):
                    QMessageBox.warning(
                        self,
                        "大模型表结构识别提示",
                        f"{resolution.reason}\n\n请在接下来的窗口中手动核对或调整映射。",
                    )
                excel_path = self.session.excel_path
                re_infer = (
                    (lambda: resolver.resolve(excel_path, self.profile, use_llm=True, force_llm=True))
                    if use_llm
                    else None
                )
                initial_tpl_name = ""
                if resolution.schema.template_id:
                    tpl = resolver.template_store.get(resolution.schema.template_id)
                    if tpl is not None:
                        initial_tpl_name = tpl.name
                dlg = ExcelSchemaDialog(
                    excel_path,
                    resolution,
                    series_contract(self.profile),
                    self.profile,
                    re_infer_fn=re_infer,
                    initial_template_name=initial_tpl_name,
                    parent=self,
                )
                if dlg.exec() != ExcelSchemaDialog.Accepted:
                    self._log("用户取消了表结构确认，中止核对")
                    return
                schema = dlg.result_schema()
                if dlg.should_save_template():
                    saved = resolver.template_store.save(schema, name=dlg.template_name())
                    self._log(f"已保存表结构模板：{saved.name}")
                self._manual_schema = schema

            # 启动阶段 2：实际核对
            self.worker = None
            self._run_check_phase2(schema, use_llm)
        except Exception as exc:  # noqa: BLE001
            self.worker = None
            self._update_actions()
            self._log(f"表结构确认/启动核对出错：{exc}")
            QMessageBox.critical(self, "核对失败", f"表结构确认或启动核对时发生错误：\n{exc}")

    def _run_check_phase2(self, schema: ExcelSchema, use_llm: bool) -> None:
        def task(progress):
            return self.check_usecase.run(
                self.session, progress=progress, use_llm=use_llm, schema=schema
            )

        phase2_worker = Worker(task, self)
        self.worker = phase2_worker
        phase2_worker.progress.connect(self._on_progress)
        phase2_worker.log.connect(self._log)
        phase2_worker.completed.connect(self._on_check_done)
        phase2_worker.failed.connect(self._on_failed)
        phase2_worker.finished.connect(lambda w=phase2_worker: self._on_worker_finished(w))
        self._update_actions()
        phase2_worker.start()
    def _stop(self) -> None:
        if self.worker is not None:
            self.worker.cancel()
            self._log("正在停止…")

    def _on_progress(self, message: str, percent: float) -> None:
        self.status_label.setText(message)
        self.progress_bar.setValue(int(percent * 100))

    def _on_check_done(self, result) -> None:
        if result is None:
            self.status_label.setText("已取消")
            return
        self.result_model.set_result(result)
        self._apply_column_widths()
        self.stat_cards.set_counts(result.summary.counts)
        self.lbl_total.setText(str(result.summary.total))
        self.lbl_excel.setText(str(result.summary.excel_rows))
        self.lbl_entries.setText(str(result.summary.c_entries))
        self.lbl_llm.setText(
            f"{result.llm_calls} 次 / {result.llm_tokens} tokens"
            + (f" / 失败 {result.llm_errors}" if result.llm_errors else "")
        )
        self.lbl_llm.setStyleSheet(
            "color:#dc2626;font-weight:600;" if result.llm_errors else "color:#0f172a;"
        )
        self.lbl_hash.setText(result.c_file_hash[:16] or "-")
        stats = result.extra.get("filter_stats") or {}
        if stats:
            used = stats.get("used_field") or stats.get("field", "")
            values = stats.get("used_values") or stats.get("values", [])
            text = f"{used} ∈ {values}\n参与 {stats.get('kept', 0)} 行 / 跳过 {stats.get('skipped', 0)} 行"
            if stats.get("fallback"):
                text = f"（回退）{text}"
            self.lbl_filter.setText(text)
            self.lbl_filter.setStyleSheet(
                "color:#b45309;" if stats.get("kept", 0) == 0 else "color:#0f172a;"
            )
        else:
            self.lbl_filter.setText("（未启用行过滤）")
            self.lbl_filter.setStyleSheet("color:#0f172a;")
        self.warn_view.setPlainText("\n".join(result.warnings) or "无")
        # 模型交互日志写入「运行日志」，失败原因同时进入警告区
        for event in result.llm_events:
            self._log(f"[模型] {event}")
        model_errors = [e for e in result.llm_events if e.startswith("✗")]
        if model_errors:
            self.warn_view.setPlainText(
                "\n".join(result.warnings + model_errors) or "\n".join(model_errors)
            )
            self.status_label.setText("模型未给出结论，残余项需人工确认（原因见运行日志）")
        else:
            self.status_label.setText("核对完成")
        self.compare_view.set_result(result)
        self._apply_filters()
        # 核对完成后立即生成变更 Diff 预览，便于应用前人工审阅（UC-03 / FR-06.2）
        self._refresh_diff_preview()
        self._log(
            f"核对完成：一致 {result.summary.match}，不一致 {result.summary.mismatches}，"
            f"缺失 {result.summary.missing}，歧义 {result.summary.ambiguous}"
        )

    def _refresh_diff_preview(self) -> None:
        if not self.session.check_result.results or self.session.c_parse is None:
            self.preview = None
            self.diff_view.set_diff("")
            return
        preview = self.apply_usecase.preview(self.session)
        self.preview = preview
        header = (
            f"预览变更：+{preview.added} / -{preview.removed} 行（共 {len(preview.edits)} 处修改，尚未落盘）"
            if preview.diff
            else preview.message
        )
        self.diff_view.set_diff(preview.diff, header)

    def _on_failed(self, message: str) -> None:
        self._log(f"错误：{message}")
        self.status_label.setText("出错")
        QMessageBox.critical(self, "核对失败", message)

    def _on_worker_finished(self, worker: Worker | None = None) -> None:
        if worker is not None and worker is not self.worker:
            worker.deleteLater()
            return
        old = self.worker
        self.worker = None
        if old is not None:
            old.deleteLater()
        self.progress_bar.setValue(0)
        self._update_actions()

    # —— 过滤 ——
    def _apply_filters(self) -> None:
        self.proxy.set_filters(
            self.status_combo.currentData() or "",
            self.search_edit.text(),
        )

    def _filter_by_status(self, status: str) -> None:
        current = self.status_combo.currentData() or ""
        if current == status:
            self.status_combo.setCurrentIndex(0)
            self.stat_cards.clear_selection()
        else:
            idx = self.status_combo.findData(status)
            if idx >= 0:
                self.status_combo.setCurrentIndex(idx)

    def _on_compare_row(self, row: int) -> None:
        """并排对比视图选中某行 → 右侧详情同步显示。"""
        results = self.session.check_result.results
        if not (0 <= row < len(results)):
            return
        reqs = {r.id: r for r in self.session.check_result.requirements}
        res = results[row]
        self._show_detail(_DetailRow(res, reqs.get(res.requirement_id)))

    def _on_selection(self) -> None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return
        src_index = self.proxy.mapToSource(indexes[0])
        row = self.result_model.row_at(src_index)
        if row is None:
            return
        self._show_detail(row)

    def _on_tab_changed(self, index: int) -> None:
        """切到「并排对比」时自动隐藏两侧面板，把整幅宽度让给左右表格。"""
        self._apply_dock_visibility()
        self._schedule_pane_ratio()

    def _apply_column_widths(self) -> None:
        """按当前模式设置列宽。"""
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        if self.result_model.profile_mode:
            header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
            header.setSectionResizeMode(self.result_model.columnCount() - 1, QHeaderView.Stretch)
            for col, width in {1: 150, 2: 120, 3: 170}.items():
                self.table.setColumnWidth(col, width)
            for col in range(4, self.result_model.columnCount() - 1):
                self.table.setColumnWidth(col, 150)
        else:
            header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
            header.setSectionResizeMode(12, QHeaderView.Stretch)
            for col, width in {
                1: 70, 2: 48, 3: 110, 4: 56, 5: 90,
                6: 200, 7: 90, 8: 110, 9: 64, 10: 56, 11: 70,
            }.items():
                self.table.setColumnWidth(col, width)

    def _show_detail(self, row) -> None:
        res: MatchResult = row.result
        req = row.req
        lines = []
        if req is not None:
            lines.append(
                f"<b>Excel</b> {req.sheet} 第 {req.row_no} 行<br>"
                f"网络名：{self.detail.mono(req.net_name or req.config_key or '-')}<br>"
                f"引脚：{self.detail.mono(req.pin_name_raw or '-')}<br>"
                f"宏组：{self.detail.mono(res.symbol or '-')}<br>"
            )
        lines.append(
            f"状态：<b>{STATUS_LABELS.get(res.status.value, res.status.value)}</b>"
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
                    f"<tr><td>{html.escape(attr.label)}</td><td>{self.detail.mono(attr.expected or '-')}</td>"
                    f"<td>{self.detail.mono(attr.actual or '-')}</td>"
                    f"<td style='color:{color}'>{html.escape(STATUS_LABELS.get(attr.status.value, attr.status.value))}</td>"
                    f"<td>{html.escape(source_label.get(attr.source.value, attr.source.value))}</td></tr>"
                    f"<tr><td colspan='5'>{extra}{note}</td></tr>"
                )
            lines.append("</table>")
        elif res.evidence:
            lines.append("<b>依据</b><br>")
            for e in res.evidence:
                lines.append(
                    f"<div class='snippet'>L{e.line} {html.escape(e.snippet)}</div>"
                )
        change = res.proposed_change
        if change.type.value != "none":
            lines.append(
                f"<br><b>建议修改</b> [{html.escape(change.type.value)}] {html.escape(change.reason)}"
            )
        self.detail.show_result("".join(lines))

    def _table_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu

        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return
        src_index = self.proxy.mapToSource(indexes[0])
        row = self.result_model.row_at(src_index)
        if row is None:
            return
        menu = QMenu(self)
        for status, label in [
            (CheckStatus.MATCH, "标记为一致"),
            (CheckStatus.MISMATCH, "标记为不一致"),
            (CheckStatus.AMBIGUOUS, "标记为歧义"),
            (CheckStatus.NOT_APPLICABLE, "标记为不适用"),
        ]:
            action = menu.addAction(label)
            action.triggered.connect(lambda _=False, s=status: self._override_status(s))
        menu.addSeparator()
        action = menu.addAction("复制当前行")
        action.triggered.connect(self._copy_row)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _override_status(self, status: CheckStatus) -> None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            QMessageBox.information(self, "提示", "请先选中一行")
            return
        note = self.override_note.toPlainText().strip()
        entries_by_id = self.session.entries_by_id()
        last_row = None
        changed_ids: list[str] = []
        for proxy_idx in indexes:
            src_index = self.proxy.mapToSource(proxy_idx)
            row = self.result_model.row_at(src_index)
            if row is None:
                continue
            res = row.result
            res.status = status
            res.source = Source.HUMAN
            res.confidence = 1.0
            if note:
                res.notes = note
            if status == CheckStatus.MISMATCH and not res.attribute_results:
                entry = entries_by_id.get(
                    res.matched_entry_ids[0] if res.matched_entry_ids else ""
                )
                if entry is not None:
                    res.current_value = entry.value_raw
                    res.proposed_change.type = (
                        ChangeType.SET_MACRO
                        if entry.kind.value in {"macro", "macro_func", "rtk_block"}
                        else ChangeType.SET_PORT_BIT
                        if entry.kind.value == "port_bit"
                        else ChangeType.SET_STRUCT_FIELD
                        if entry.kind.value == "struct_field"
                        else ChangeType.SET_ARRAY_ITEM
                        if entry.kind.value == "array_item"
                        else ChangeType.NONE
                    )
                    res.proposed_change.target = entry.id
                    res.proposed_change.old_value = entry.value_raw
                    res.proposed_change.new_value = res.expected_value
                    res.proposed_change.reason = "人工判定为不一致"
            self.result_model.update_row(src_index.row())
            changed_ids.append(res.requirement_id)
            last_row = row

        counts = self._recount()
        summary = self.session.check_result.summary
        summary.counts = counts
        summary.match = counts.get(CheckStatus.MATCH.value, 0)
        summary.mismatches = counts.get(CheckStatus.MISMATCH.value, 0)
        summary.missing = counts.get(CheckStatus.MISSING.value, 0)
        summary.ambiguous = counts.get(CheckStatus.AMBIGUOUS.value, 0)
        summary.not_applicable = counts.get(CheckStatus.NOT_APPLICABLE.value, 0)
        summary.unresolved = counts.get(CheckStatus.UNRESOLVED.value, 0)

        self.stat_cards.set_counts(counts)
        self.compare_view.set_result(self.session.check_result)
        self._refresh_diff_preview()
        if last_row is not None:
            self._show_detail(last_row)
        self.override_note.clear()
        self._log(f"人工改判：{'、'.join(changed_ids)} → {status.value}")

    def _recount(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.result_model.rows():
            counts[row.result.status.value] = counts.get(row.result.status.value, 0) + 1
        return counts

    def _copy_row(self) -> None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return
        src_index = self.proxy.mapToSource(indexes[0])
        row = self.result_model.row_at(src_index)
        if row is None:
            return
        text = "\t".join(
            [
                row.result.status.value,
                row.req.pin_name_raw if row.req else "",
                row.req.config_key if row.req else "",
                row.result.expected_value,
                row.result.current_value,
                row.result.notes,
            ]
        )
        QApplication.clipboard().setText(text)

    # —— 修改 ——
    def _mismatch_results(self) -> list[MatchResult]:
        """待修改的行：结论为「不一致」的行默认都要修改。"""
        return [
            res
            for res in self.session.check_result.results
            if res.status == CheckStatus.MISMATCH.value
        ]

    def _apply_changes(self) -> None:
        if not self.session.check_result.results:
            return
        targets = self._mismatch_results()
        if not targets:
            QMessageBox.information(self, "提示", "没有结论为「不一致」的行，无需修改")
            return
        confirm = QMessageBox.question(
            self,
            "确认写回",
            f"即将把 {len(targets)} 处「不一致」的行写回：\n{self.session.c_path}\n\n"
            "写回前会自动备份，写回后执行结构与语义复检，失败将自动回滚。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return

        def task(progress):
            progress("写回中 ...", 0.2)
            outcome = self.apply_usecase.apply(
                self.session,
                overwrite=True,
                run_semantic=bool(self.settings.get("validate.run_semantic_recheck", True)),
                use_gcc=bool(self.settings.get("validate.use_gcc", False)),
                gcc_path=str(self.settings.get("validate.gcc_path", "gcc") or "gcc"),
            )
            progress("完成", 1.0)
            return outcome

        apply_worker = Worker(task, self)
        self.worker = apply_worker
        apply_worker.progress.connect(self._on_progress)
        apply_worker.log.connect(self._log)
        apply_worker.completed.connect(self._on_apply_done)
        apply_worker.failed.connect(self._on_failed)
        apply_worker.finished.connect(lambda w=apply_worker: self._on_worker_finished(w))
        self._update_actions()
        apply_worker.start()

    def _export_modified_file(self) -> None:
        """仅导出修改后的板级配置文件而不覆盖原文件（FR-07.6）。"""
        if not self.session.check_result.results or self.session.c_parse is None:
            return
        src = Path(self.session.c_path)
        default_out = src.with_name(f"{src.stem}.genboard{src.suffix or '.c'}")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出修改后的配置文件", str(default_out), C_FILTER
        )
        if not path:
            return
        outcome = self.apply_usecase.apply(
            self.session,
            overwrite=False,
            run_semantic=bool(self.settings.get("validate.run_semantic_recheck", True)),
            use_gcc=bool(self.settings.get("validate.use_gcc", False)),
            gcc_path=str(self.settings.get("validate.gcc_path", "gcc") or "gcc"),
            export_path=path,
        )
        self._log(outcome.message)
        if outcome.applied:
            QMessageBox.information(self, "导出完成", outcome.message)
        else:
            QMessageBox.warning(self, "导出未完成", outcome.message)

    def _restore_last_backup(self) -> None:
        """一键恢复最近一次写回前的备份文件（UC-04）。"""
        from ..infra.diff.patcher import restore_file

        if not self._last_backup_path or not Path(self._last_backup_path).exists():
            QMessageBox.information(self, "提示", "暂无可恢复的备份文件")
            return
        target = Path(self.session.c_path)
        confirm = QMessageBox.question(
            self,
            "确认恢复备份",
            f"即将从备份恢复：\n{self._last_backup_path}\n→ {target}\n\n是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        restore_file(self._last_backup_path, target)
        if self.session.parser is not None:
            try:
                self.session.c_parse = self.session.parser.parse(target)
                self.session.check_result.c_file_hash = self.session.c_parse.file_hash
            except Exception:  # noqa: BLE001
                pass
        self._log(f"已恢复备份：{self._last_backup_path} → {target}")
        QMessageBox.information(self, "恢复完成", f"已从备份恢复：\n{target}")

    def _on_apply_done(self, outcome) -> None:
        if not isinstance(outcome, ApplyOutcome):
            return
        self.preview = outcome
        self._log(outcome.message)
        if outcome.backup_path:
            self._last_backup_path = outcome.backup_path
            self._log(f"备份文件：{outcome.backup_path}")
        if outcome.skipped:
            self._log("以下条目无法自动修改：\n  " + "\n  ".join(outcome.skipped))
        if outcome.semantic:
            for item in outcome.semantic.fixed:
                self._log(f"  已修复：{item}")
            for item in outcome.semantic.remaining:
                self._log(f"  未消除：{item}")
            for item in outcome.semantic.introduced:
                self._log(f"  新增差异：{item}")
        self.diff_view.set_diff(outcome.diff, outcome.message)
        self.tabs.setCurrentIndex(1)
        self._update_actions()
        if outcome.rolled_back or not outcome.applied:
            QMessageBox.warning(self, "未应用", outcome.message)
        else:
            QMessageBox.information(self, "完成", outcome.message)
        self.status_label.setText(outcome.message)

    def _copy_diff(self) -> None:
        if self.preview and self.preview.diff:
            QApplication.clipboard().setText(self.preview.diff)
            self._log("Diff 已复制到剪贴板")

    def _export_patch(self) -> None:
        if not (self.preview and self.preview.diff):
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 patch", str(Path(self.session.c_path).with_suffix(".patch")), "Patch (*.patch)"
        )
        if path:
            out = self.report_usecase.export_patch(self.session, self.preview.diff, path)
            self._log(f"已导出：{out}")

    def _export_report(self) -> None:
        if not self.session.check_result.results:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出核对报告",
            str(self.session.workdir / "report.xlsx"),
            "Excel 报告 (*.xlsx);;HTML 报告 (*.html);;CSV 报告 (*.csv)",
        )
        if not path:
            return
        chosen = Path(path)
        suffix = chosen.suffix.lower()
        diff = self.preview.diff if self.preview else ""
        outputs: list[Path] = []
        if suffix == ".xlsx":
            outputs.append(self.report_usecase.export_xlsx(self.session, chosen))
            outputs.append(
                self.report_usecase.export_html(self.session, diff, chosen.with_suffix(".html"))
            )
        elif suffix == ".csv":
            outputs.append(self.report_usecase.export_csv(self.session, chosen))
        else:
            outputs.append(self.report_usecase.export_html(self.session, diff, chosen))
            outputs.append(self.report_usecase.export_csv(self.session, chosen.with_suffix(".csv")))
            outputs.append(self.report_usecase.export_xlsx(self.session, chosen.with_suffix(".xlsx")))
        msg = " / ".join(str(p) for p in outputs)
        self._log(f"报告已导出：{msg}")
        QMessageBox.information(self, "导出完成", "\n".join(str(p) for p in outputs))

    def _open_settings(self) -> None:
        from .settings_dialog import SettingsDialog

        # 重新从磁盘加载，避免用启动时的旧副本覆盖用户手动改过的配置
        self.settings = load_settings()
        dlg = SettingsDialog(self.settings, self, self.profile)
        if dlg.exec():
            self.settings = dlg.settings
            self._sync_ic_combo()
            self._detect_profile()
            self._log("设置已保存")

def main() -> int:
    import sys

    from .style import apply_style

    app = QApplication(sys.argv)
    app.setApplicationName("GenBoardConfig")
    apply_style(app)
    window = MainWindow()
    window.show()
    return app.exec()
