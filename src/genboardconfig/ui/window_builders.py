"""主窗口顶部栏与中央工作区控件构造。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDockWidget,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..app.service_factory import ic_type_options, ic_type_rule
from ..domain.models import STATUS_LABELS, CheckStatus
from .compare_view import CompareView
from .delegates import RowBorderDelegate
from .models import ResultTableModel
from .result_filter import ResultFilterProxy
from .widgets import DiffView, SidePanel, StatCards


def build_topbar(win) -> QWidget:
    bar = QFrame()
    bar.setObjectName("topbar")
    outer = QVBoxLayout(bar)
    outer.setContentsMargins(12, 8, 12, 8)
    outer.setSpacing(6)

    files = QHBoxLayout()
    files.setSpacing(8)
    files.addWidget(QLabel("GPIO 表"))
    win.excel_edit = QLineEdit()
    win.excel_edit.setPlaceholderText("选择 Excel GPIO 分配表 (*.xlsx)")
    win.excel_edit.setReadOnly(True)
    files.addWidget(win.excel_edit, 1)
    win.btn_excel = QPushButton("浏览…")
    win.btn_excel.clicked.connect(win._pick_excel)
    files.addWidget(win.btn_excel)

    files.addSpacing(8)
    files.addWidget(QLabel("板级配置"))
    win.c_edit = QLineEdit()
    win.c_edit.setPlaceholderText("选择板级 C 配置文件 (*.c)")
    win.c_edit.setReadOnly(True)
    files.addWidget(win.c_edit, 1)
    win.btn_c = QPushButton("浏览…")
    win.btn_c.clicked.connect(win._pick_c)
    files.addWidget(win.btn_c)
    outer.addLayout(files)

    actions = QHBoxLayout()
    actions.setSpacing(8)
    actions.addWidget(QLabel("IC 类型"))
    win.ic_combo = QComboBox()
    win.ic_combo.setToolTip("选择 IC 类型以套用对应的解析与判定规则；「自动检测」按板级配置文件特征判断")
    win.ic_combo.addItem("自动检测", "auto")
    for key, label in ic_type_options():
        win.ic_combo.addItem(label, key)
        win.ic_combo.setItemData(
            win.ic_combo.count() - 1, ic_type_rule(key), Qt.ToolTipRole
        )
    win.ic_combo.addItem("通用模式", "generic")
    win.ic_combo.currentIndexChanged.connect(win._on_ic_type_changed)
    actions.addWidget(win.ic_combo)

    win.ic_hint = QLabel("")
    actions.addWidget(win.ic_hint, 1)

    win.btn_check = QPushButton("开始核对")
    win.btn_check.setObjectName("primaryBtn")
    win.btn_check.clicked.connect(win._start_check)
    actions.addWidget(win.btn_check)
    win.btn_stop = QPushButton("停止")
    win.btn_stop.clicked.connect(win._stop)
    actions.addWidget(win.btn_stop)

    win.btn_apply = QPushButton("应用修改")
    win.btn_apply.setObjectName("dangerBtn")
    win.btn_apply.clicked.connect(win._apply_changes)
    actions.addWidget(win.btn_apply)

    win.btn_report = QPushButton("导出报告")
    win.btn_report.clicked.connect(win._export_report)
    actions.addWidget(win.btn_report)
    outer.addLayout(actions)
    return bar


def build_center(win) -> QWidget:
    win.tabs = QTabWidget()

    # —— 核对明细 ——
    page = QWidget()
    v = QVBoxLayout(page)
    v.setContentsMargins(6, 6, 6, 6)
    bar = QHBoxLayout()
    bar.addWidget(QLabel("状态"))
    win.status_combo = QComboBox()
    win.status_combo.addItem("全部", "")
    for value, label in STATUS_LABELS.items():
        win.status_combo.addItem(label, value)
    win.status_combo.currentIndexChanged.connect(win._apply_filters)
    bar.addWidget(win.status_combo)

    bar.addWidget(QLabel("搜索"))
    win.search_edit = QLineEdit()
    win.search_edit.setPlaceholderText("管脚 / 功能 / 配置项 / 期望值 …")
    win.search_edit.setClearButtonEnabled(True)
    win.search_edit.textChanged.connect(win._apply_filters)
    bar.addWidget(win.search_edit, 2)
    v.addLayout(bar)

    win.result_model = ResultTableModel(win)
    win.proxy = ResultFilterProxy(win)
    win.proxy.setSourceModel(win.result_model)
    win.table = QTableView()
    win.table.setModel(win.proxy)
    win.table.setSelectionBehavior(QAbstractItemView.SelectRows)
    win.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    win.table.setAlternatingRowColors(True)
    # 选中行用加重边框标示，不用底色覆盖状态列的红/绿配色
    win.table.setItemDelegate(RowBorderDelegate(win.table))
    win.table.verticalHeader().setVisible(False)
    win.table.setContextMenuPolicy(Qt.CustomContextMenu)
    win.table.customContextMenuRequested.connect(win._table_menu)
    win.table.selectionModel().selectionChanged.connect(win._on_selection)
    header = win.table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Interactive)
    header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
    header.setSectionResizeMode(12, QHeaderView.Stretch)
    for col, width in {
        1: 70, 2: 48, 3: 110, 4: 56, 5: 90,
        6: 200, 7: 90, 8: 110, 9: 64, 10: 56, 11: 70,
    }.items():
        win.table.setColumnWidth(col, width)
    v.addWidget(win.table, 1)
    win.tabs.addTab(page, "核对明细")

    # —— 差异预览 ——
    diff_page = QWidget()
    dv = QVBoxLayout(diff_page)
    dv.setContentsMargins(6, 6, 6, 6)
    bar2 = QHBoxLayout()
    bar2.addWidget(QLabel("应用前请人工确认每一条变更；写回后会自动执行结构与语义复检。"))
    bar2.addStretch(1)
    win.btn_copy_diff = QPushButton("复制 Diff")
    win.btn_copy_diff.clicked.connect(win._copy_diff)
    bar2.addWidget(win.btn_copy_diff)
    win.btn_export_patch = QPushButton("导出 patch")
    win.btn_export_patch.clicked.connect(win._export_patch)
    bar2.addWidget(win.btn_export_patch)
    win.btn_export_modified = QPushButton("仅导出修改后文件")
    win.btn_export_modified.setToolTip("生成修改后的新文件，不覆盖原板级配置文件")
    win.btn_export_modified.clicked.connect(win._export_modified_file)
    bar2.addWidget(win.btn_export_modified)
    win.btn_restore_backup = QPushButton("恢复上次备份")
    win.btn_restore_backup.setToolTip("将原配置文件回滚至最近一次写回前的备份")
    win.btn_restore_backup.setEnabled(False)
    win.btn_restore_backup.clicked.connect(win._restore_last_backup)
    bar2.addWidget(win.btn_restore_backup)
    dv.addLayout(bar2)
    win.diff_view = DiffView()
    dv.addWidget(win.diff_view, 1)
    win.tabs.addTab(diff_page, "差异预览")

    # —— Excel 数据 ↔ C 条目 并排对比 ——
    win.compare_view = CompareView()
    win.compare_view.row_selected.connect(win._on_compare_row)
    win.tabs.addTab(win.compare_view, "并排对比")
    win.tabs.currentChanged.connect(win._on_tab_changed)

    # —— 日志 ——
    win.log_view = QTextEdit()
    win.log_view.setReadOnly(True)
    win.log_view.setStyleSheet(
        "QTextEdit{font-family:Consolas,monospace;font-size:12px;background:#0f172a;color:#cbd5e1;border:none;}"
    )
    win.tabs.addTab(win.log_view, "运行日志")
    return win.tabs


def build_left_dock(win) -> None:
    dock = QDockWidget("核对概览", win)
    dock.setObjectName("leftDock")
    dock.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 10, 10, 10)

    win.stat_cards = StatCards()
    win.stat_cards.status_clicked.connect(win._filter_by_status)
    layout.addWidget(win.stat_cards)

    form = QFormLayout()
    win.lbl_total = QLabel("0")
    win.lbl_excel = QLabel("0")
    win.lbl_entries = QLabel("0")
    win.lbl_llm = QLabel("0")
    win.lbl_hash = QLabel("-")
    win.lbl_hash.setWordWrap(True)
    win.lbl_hash.setTextInteractionFlags(Qt.TextSelectableByMouse)
    win.lbl_profile = QLabel("通用模式")
    win.lbl_profile.setWordWrap(True)
    win.lbl_filter = QLabel("-")
    win.lbl_filter.setWordWrap(True)
    form.addRow("总条目", win.lbl_total)
    form.addRow("Excel 行数", win.lbl_excel)
    form.addRow("C 条目数", win.lbl_entries)
    form.addRow("模型调用", win.lbl_llm)
    form.addRow("核对档案", win.lbl_profile)
    form.addRow("行过滤", win.lbl_filter)
    form.addRow("文件指纹", win.lbl_hash)
    layout.addLayout(form)

    layout.addWidget(QLabel("提示 / 警告"))
    win.warn_view = QTextEdit()
    win.warn_view.setReadOnly(True)
    win.warn_view.setMaximumHeight(160)
    win.warn_view.setStyleSheet(
        "QTextEdit{font-size:11px;background:#fffbeb;border:1px solid #fcd34d;"
        "border-radius:6px;color:#78350f;}"
    )
    layout.addWidget(win.warn_view)
    layout.addStretch(1)

    dock.setWidget(widget)
    win.addDockWidget(Qt.LeftDockWidgetArea, dock)
    win.left_dock = dock
    # 默认折叠：主表与详情是主工作区，概览按需从「视图」菜单展开
    dock.setVisible(False)


def build_right_dock(win) -> None:
    dock = QDockWidget("条目详情", win)
    dock.setObjectName("rightDock")
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 10, 10, 10)

    win.detail = SidePanel()
    layout.addWidget(win.detail, 1)

    layout.addWidget(QLabel("人工改判（优先于模型结论）"))
    row = QHBoxLayout()
    for status, label in [
        (CheckStatus.MATCH, "一致"),
        (CheckStatus.MISMATCH, "不一致"),
        (CheckStatus.AMBIGUOUS, "歧义"),
        (CheckStatus.NOT_APPLICABLE, "不适用"),
    ]:
        btn = QPushButton(label)
        btn.clicked.connect(lambda _=False, s=status: win._override_status(s))
        row.addWidget(btn)
    layout.addLayout(row)

    win.override_note = QTextEdit()
    win.override_note.setPlaceholderText("人工备注（可选）")
    win.override_note.setMaximumHeight(70)
    layout.addWidget(win.override_note)
    dock.setWidget(widget)
    win.addDockWidget(Qt.RightDockWidgetArea, dock)
    win.right_dock = dock
