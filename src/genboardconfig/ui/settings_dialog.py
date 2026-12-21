"""设置对话框：模型、阈值、批量、密钥。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..app.service_factory import (
    SECRET_KEY_NAME,
    ic_type_options,
    ic_type_rule,
    resolve_api_key,
    secret_store,
)
from ..infra.llm.provider.credential import clean_credential
from ..infra.settings import Settings
from .workers import Worker


# 保留关闭对话框时仍在收尾的后台线程引用，待 finished 后自动释放，避免 QThread 析构崩溃
_DETACHED_WORKERS: set[Worker] = set()


def _detach_worker(worker: Worker | None) -> None:
    if worker is None:
        return
    try:
        worker.completed.disconnect()
    except (TypeError, RuntimeError):
        pass
    try:
        worker.failed.disconnect()
    except (TypeError, RuntimeError):
        pass
    worker.cancel()
    if worker.isRunning():
        worker.setParent(None)
        _DETACHED_WORKERS.add(worker)

        def _cleanup(w: Worker = worker) -> None:
            _DETACHED_WORKERS.discard(w)
            w.deleteLater()

        worker.finished.connect(_cleanup)
    else:
        worker.deleteLater()


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None, profile=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumWidth(520)
        self.settings = settings
        self.profile = profile

        root = QVBoxLayout(self)

        # 内容超出屏幕时改为滚动，「保存」按钮留在滚动区外，始终可见
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        proj_box = QGroupBox("项目")
        pform = QFormLayout(proj_box)
        self.series_combo = QComboBox()
        self.series_combo.addItem("自动检测（按板级配置文件特征）", "auto")
        for key, label in ic_type_options():
            self.series_combo.addItem(f"{label}（{ic_type_rule(key)}）", key)
        self.series_combo.addItem("通用模式（一行一配置项）", "generic")
        sidx = self.series_combo.findData(settings.get("check.series", "auto"))
        self.series_combo.setCurrentIndex(max(0, sidx))
        pform.addRow("IC 类型", self.series_combo)
        pnote = QLabel(
            "NTK：核对 PORT_X_DEFAULT_OUT/DIR/PP 端口位表；"
            "RTK：核对 #define <宏> (<宏>_<功能>) 引脚复用；"
            "ESWIN：用注释网络名定位 HSI 行，核对 PIN_CFG_<n> 生效的 GPIO 记号；"
            "HiView：核对 <PinIndex> 结构的 XML 引脚配置；"
            "MTK / ASL：尚未接入专用规则，暂按通用规则核对。"
        )
        pnote.setWordWrap(True)
        pnote.setStyleSheet("color:#64748b;font-size:11px;")
        pform.addRow("", pnote)
        content_layout.addWidget(proj_box)

        if profile is not None:
            content_layout.addWidget(self._build_filter_box(profile))

        llm_box = QGroupBox("大模型")
        form = QFormLayout(llm_box)
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("离线 Mock（无需密钥，用于演示/回归）", "mock")
        self.provider_combo.addItem("OpenAI 兼容（OpenAI / DeepSeek / 通义 / 自建网关）", "openai_compatible")
        self.provider_combo.addItem("Anthropic（预留）", "anthropic")
        idx = self.provider_combo.findData(settings.get("llm.provider", "mock"))
        self.provider_combo.setCurrentIndex(max(0, idx))
        form.addRow("后端", self.provider_combo)

        self.base_url = QLineEdit(settings.get("llm.base_url", ""))
        form.addRow("Base URL", self.base_url)
        url_hint = QLabel(
            "OpenCode Go：https://opencode.ai/inference/go/openai/v1"
            "（自动附带 x-opencode-session）；按量付费：https://opencode.ai/inference/openai/v1"
        )
        url_hint.setWordWrap(True)
        url_hint.setStyleSheet("color:#64748b;font-size:11px;")
        form.addRow("", url_hint)
        model_row = QHBoxLayout()
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        self.model.setEditText(str(settings.get("llm.model", "") or ""))
        self.model.lineEdit().setPlaceholderText("如 gpt-4o-mini / kimi-k3，可下拉选择或手填")
        model_row.addWidget(self.model, 1)
        self.btn_models = QPushButton("获取模型")
        self.btn_models.clicked.connect(self._load_models)
        model_row.addWidget(self.btn_models)
        form.addRow("模型", model_row)
        self.model_status = QLabel("")
        self.model_status.setWordWrap(True)
        self.model_status.setStyleSheet("color:#64748b;font-size:11px;")
        form.addRow("", self.model_status)

        self.api_key = QLineEdit(clean_credential(secret_store(settings).get(SECRET_KEY_NAME)))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("留空则使用设置文件中的 llm.api_key")
        form.addRow("API Key", self.api_key)

        key_row = QHBoxLayout()
        store = secret_store(settings)
        dpapi_key = clean_credential(store.get(SECRET_KEY_NAME))
        yaml_key = clean_credential(settings.get("llm.api_key") or "")
        if dpapi_key:
            source_text = "系统凭据库（DPAPI）—— 优先级高于配置文件"
        elif yaml_key:
            source_text = "配置文件 llm.api_key"
        else:
            source_text = "未配置（请在上方填写）"
        src_label = QLabel(f"当前来源：{source_text}")
        src_label.setStyleSheet("color:#64748b;font-size:11px;")
        key_row.addWidget(src_label, 1)
        self.btn_test = QPushButton("测试连接")
        self.btn_test.clicked.connect(self._test_connection)
        key_row.addWidget(self.btn_test)
        form.addRow("", key_row)

        self.temperature = QLineEdit(str(settings.get("llm.temperature", 0.0)))
        form.addRow("temperature", self.temperature)
        self.batch = QSpinBox()
        self.batch.setRange(1, 200)
        self.batch.setValue(int(settings.get("llm.max_batch_size", 20)))
        form.addRow("每批条数", self.batch)
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 600)
        self.timeout.setSuffix(" 秒")
        self.timeout.setValue(int(settings.get("llm.timeout_seconds", 180)))
        form.addRow("请求超时", self.timeout)
        self.review_batch = QSpinBox()
        self.review_batch.setRange(1, 20)
        self.review_batch.setValue(int(settings.get("llm.review_batch_size", 3)))
        form.addRow("功能名判定每批条数", self.review_batch)
        self.retries = QSpinBox()
        self.retries.setRange(0, 10)
        self.retries.setValue(int(settings.get("llm.max_retries", 3)))
        form.addRow("重试次数", self.retries)
        self.structured = QCheckBox("请求端 JSON Schema 约束输出")
        self.structured.setChecked(bool(settings.get("llm.use_structured_output", True)))
        form.addRow("", self.structured)
        self.llm_threshold = QSpinBox()
        self.llm_threshold.setRange(0, 100)
        self.llm_threshold.setValue(
            int(float(settings.get("check.llm_confidence_threshold", 0.7)) * 100)
        )
        self.llm_threshold.setSuffix(" %")
        form.addRow("模型采纳阈值", self.llm_threshold)
        threshold_hint = QLabel("模型结论置信度低于该值时不采纳，仍标记为需人工确认")
        threshold_hint.setStyleSheet("color:#64748b;font-size:11px;")
        form.addRow("", threshold_hint)
        content_layout.addWidget(llm_box)

        check_box = QGroupBox("核对策略")
        cform = QFormLayout(check_box)
        self.threshold = QLineEdit(str(settings.get("check.confidence_threshold", 0.8)))
        cform.addRow("置信度阈值", self.threshold)
        self.use_llm = QCheckBox("启用大模型核对（关闭则仅用规则判定）")
        self.use_llm.setChecked(bool(settings.get("check.use_llm", True)))
        cform.addRow("", self.use_llm)
        self.mask = QCheckBox("送往云端前脱敏敏感信息")
        self.mask.setChecked(bool(settings.get("privacy.mask_sensitive", True)))
        cform.addRow("", self.mask)
        content_layout.addWidget(check_box)

        note = QLabel(
            "提示：API Key 通过 Windows DPAPI 加密后保存在 config/secrets.bin，"
            "不会写入 YAML、日志或报告。设置将写入 config/settings.local.yaml。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#64748b;font-size:11px;")
        content_layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            self.setMaximumHeight(int(screen.availableGeometry().height() * 0.9))
        # 屏幕放得下就整屏展开，放不下才滚动
        wanted = content.sizeHint().height() + buttons.sizeHint().height() + 24
        self.resize(self.minimumWidth() + 60, min(wanted, self.maximumHeight()))

        # 首次显示时再拉模型列表（仅非 Mock 后端），避免仅构造对话框就发网络请求或遗留后台线程
        self._model_worker: Worker | None = None
        self._test_worker: Worker | None = None
        self._initial_models_loaded = False
        self.base_url.editingFinished.connect(self._load_models)
        self.api_key.editingFinished.connect(self._load_models)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._initial_models_loaded:
            self._initial_models_loaded = True
            if self.provider_combo.currentData() not in {"mock", "anthropic"}:
                self._load_models()

    def _on_provider_changed(self) -> None:
        prov = self.provider_combo.currentData()
        if prov == "anthropic":
            self.model_status.setText("提示：Anthropic 后端尚在预留中，运行时将退回离线 Mock，请优先选 OpenAI 兼容")
        elif prov != "mock":
            self._load_models()
        else:
            self.model_status.setText("当前为离线 Mock 后端，无需拉取云端模型列表")

    def _cleanup_workers(self) -> None:
        _detach_worker(self._model_worker)
        self._model_worker = None
        _detach_worker(self._test_worker)
        self._test_worker = None

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cleanup_workers()
        super().closeEvent(event)

    def done(self, result: int) -> None:  # noqa: D102
        self._cleanup_workers()
        super().done(result)

    def _build_filter_box(self, profile) -> QGroupBox:
        """行过滤设置：只核对指定列取指定值的行。"""
        box = QGroupBox(f"行过滤（档案：{profile.name}）")
        form = QFormLayout(box)

        self.filter_combo = QComboBox()
        self.filter_combo.addItem("（不过滤，全部行）", "")
        for field_name in profile.columns:
            self.filter_combo.addItem(field_name, field_name)
        idx = self.filter_combo.findData(profile.filter_field)
        self.filter_combo.setCurrentIndex(max(0, idx))
        form.addRow("过滤列", self.filter_combo)

        self.filter_values = QLineEdit(", ".join(profile.filter_values))
        self.filter_values.setPlaceholderText("如 IN, OUT")
        form.addRow("取值", self.filter_values)

        hint = QLabel(
            "仅核对「过滤列」取值命中「取值」的行；修改后保存到 "
            "config/settings.local.yaml，不影响档案文件本身。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#64748b;font-size:11px;")
        form.addRow("", hint)
        return box

    def _load_models(self) -> None:
        """后台拉取模型列表，填充到「模型」下拉框。"""
        from ..infra.llm.provider.openai_compatible import OpenAICompatibleProvider

        if self._model_worker is not None and self._model_worker.isRunning():
            return
        base_url = self.base_url.text().strip()
        if not base_url:
            self.model_status.setText("填写 Base URL 后可自动获取模型列表")
            return
        key = self.api_key.text().strip() or resolve_api_key(self.settings)
        provider = OpenAICompatibleProvider(
            base_url=base_url,
            api_key=key,
            model="",
            timeout=min(float(self.settings.get("llm.timeout_seconds", 180)), 30.0),
            max_retries=1,
        )
        self.btn_models.setEnabled(False)
        self.model_status.setText("正在获取模型列表…")
        self._model_worker = Worker(
            lambda _progress: provider.list_models(), parent=self
        )
        self._model_worker.completed.connect(self._on_models_loaded)
        self._model_worker.failed.connect(self._on_models_failed)
        self._model_worker.start()

    def _on_models_loaded(self, result) -> None:
        self.btn_models.setEnabled(True)
        ids, error = result if isinstance(result, tuple) else ([], "已取消")
        if error or not ids:
            self.model_status.setText(f"获取失败：{error or '模型列表为空'}")
            return
        current = self.model.currentText().strip()
        self.model.clear()
        self.model.addItems(ids)
        if current:
            self.model.setCurrentText(current)
        else:
            self.model.setCurrentIndex(-1)
        self.model_status.setText(f"已获取 {len(ids)} 个模型，可下拉选择")

    def _on_models_failed(self, message: str) -> None:
        self.btn_models.setEnabled(True)
        self.model_status.setText(f"获取失败：{message}")

    def _test_connection(self) -> None:
        """在后台线程用当前填写的参数做一次最小请求，避免卡死界面。"""
        from ..infra.llm.provider.base import LLMRequest
        from ..infra.llm.provider.openai_compatible import OpenAICompatibleProvider

        if self._test_worker is not None and self._test_worker.isRunning():
            return
        base_url = self.base_url.text().strip()
        model = self.model.currentText().strip()
        key = self.api_key.text().strip() or resolve_api_key(self.settings)
        if not base_url:
            QMessageBox.warning(self, "无法测试", "请先填写 Base URL")
            return
        self.btn_test.setEnabled(False)
        self.btn_test.setText("测试中…")

        provider = OpenAICompatibleProvider(
            base_url=base_url,
            api_key=key,
            model=model,
            timeout=float(self.settings.get("llm.timeout_seconds", 180)),
            max_retries=1,
            session_id=str(self.settings.get("llm.session_id", "") or ""),
        )

        def _run(_progress):
            return provider.complete(
                LLMRequest(system="连通性测试", user="只回复 OK", max_tokens=64)
            )

        self._test_worker = Worker(_run, parent=self)
        self._test_worker.completed.connect(lambda resp, m=model: self._on_test_done(resp, m))
        self._test_worker.failed.connect(self._on_test_failed)
        self._test_worker.start()

    def _on_test_done(self, response, model: str) -> None:
        self.btn_test.setEnabled(True)
        self.btn_test.setText("测试连接")
        if response is None:
            return
        if response.error:
            QMessageBox.critical(
                self,
                "测试失败",
                f"后端返回错误：\n\n{response.error[:600]}\n\n"
                "常见原因：API Key 无效/过期、Base URL 错误、模型名不可用。",
            )
            return
        if response.finish_reason == "length" and not response.content.strip():
            QMessageBox.warning(
                self,
                "已连通但输出被截断",
                f"模型 {model} 鉴权与地址均正常，但思考阶段耗尽了输出预算"
                "（finish_reason=length）。\n"
                "核对流程使用更大的预算；若频繁出现，请换非推理模型或调大 review_max_tokens。",
            )
            return
        QMessageBox.information(
            self,
            "连接正常",
            f"模型 {model} 调用成功（耗时 {response.latency_ms} ms）。",
        )

    def _on_test_failed(self, message: str) -> None:
        self.btn_test.setEnabled(True)
        self.btn_test.setText("测试连接")
        QMessageBox.critical(self, "测试失败", message)

    def _save(self) -> None:
        s = self.settings
        s.set("llm.provider", self.provider_combo.currentData())
        s.set("llm.base_url", self.base_url.text().strip())
        s.set("llm.model", self.model.currentText().strip())
        try:
            s.set("llm.temperature", float(self.temperature.text() or 0))
            s.set("check.confidence_threshold", float(self.threshold.text() or 0.8))
        except ValueError:
            QMessageBox.warning(self, "参数错误", "temperature / 置信度阈值必须是数字")
            return
        s.set("llm.max_batch_size", self.batch.value())
        s.set("llm.timeout_seconds", self.timeout.value())
        s.set("llm.review_batch_size", self.review_batch.value())
        s.set("llm.max_retries", self.retries.value())
        s.set("llm.use_structured_output", self.structured.isChecked())
        s.set(
            "check.llm_confidence_threshold",
            round(self.llm_threshold.value() / 100.0, 2),
        )
        s.set("check.use_llm", self.use_llm.isChecked())
        s.set("privacy.mask_sensitive", self.mask.isChecked())
        s.set("check.series", self.series_combo.currentData() or "auto")
        if self.profile is not None:
            values = [
                v.strip()
                for v in self.filter_values.text().replace("，", ",").split(",")
                if v.strip()
            ]
            s.set(
                f"profiles.{self.profile.id}.row_filter",
                {
                    "field": self.filter_combo.currentData() or "",
                    "values": values,
                },
            )
        # 去掉复制时带入的首尾空白/换行：非法字符会让请求头被 httpx 拒绝
        key = clean_credential(self.api_key.text())
        store = secret_store(s)
        if key:
            store.set(SECRET_KEY_NAME, key)
            # 先清除 YAML 中的明文密钥，再落盘 settings.local.yaml
            s.set("llm.api_key", "")
        elif store.has(SECRET_KEY_NAME):
            # 用户明确清空了 API Key 输入框时同步清理凭据库
            store.set(SECRET_KEY_NAME, "")
        s.save_local()
        self.accept()
