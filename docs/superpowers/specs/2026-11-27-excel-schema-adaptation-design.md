# Excel 结构自适应校验设计文档

日期：2026-11-27  
状态：待审批  
适用项目：GenBoardConfig（NTK / RTK 板级 GPIO 配置核对工具）

---

## 1. 背景与目标（Why）

当前 GenBoardConfig 的校验流程中，Excel 解析与领域核对强绑定在 `config/profiles/{ntk,rtk}.yaml` 的静态结构假设上：

- **Sheet 名固定**：`Profile.match_sheet()` 锁定 `HSI`，客户表格换 Sheet 名直接跳过。
- **表头与列名静态匹配**：`ExcelParser._locate_header()` 仅在前 15 行按 `profile.columns` 关键字打分；换列名、缩写、中英混写时列映射失效。
- **行过滤与取值词表刚性**：`_apply_row_filter()` 与 `Profile.value_map` 只认预置列名和预置取值；遇到新写法（如 `O/D`、`P/P`、`Bi-dir`）会静默漏行或落入未识别状态。
- **`orchestrator.identify_columns()` 已实现但未接入**：`CheckUseCase` 从未调用。

实际业务中，**不同客户与芯片厂提供的 Excel 本质上仍是规范的二维表**，主要变异集中在：**Sheet 名、表头行号、列名与顺序、行过滤列、非标取值写法**。

目标是在**不改变下游确定性校验规则与安全写回机制**的前提下，引入一层可推断、可确认、可复用的 **Excel 结构适配层**，让工具能够无缝适应不同客户/芯片厂的二维表。

---

## 2. 范围：Goals / Non-Goals / Anti-Goals

### Goals
1. **结构解耦**：将「Excel 物理表结构 → 领域语义字段与规范值」抽象为独立的 `ExcelSchema` 适配层，与 C 侧校验规则分离。
2. **四级解析优先级**：手动配置 > 本地模板缓存 > 内置规则快路径 > LLM 单次整表推断（离线时降级为规则初猜 + 手动确认）。
3. **映射可核查**：现有标准 NTK / RTK / ESWIN 表格不增加 LLM 调用；内置规则命中后也弹出映射确认，手动配置与已保存模板不重复弹窗。
4. **首次确认 + 模板沉淀**：首次遇到新表结构（或关键列出现未知取值写法）时弹出确认窗口；用户确认并保存后，按结构指纹缓存至 `config/excel_templates/`，后续同类表格自动静默复用。
5. **随时可手动调整**：顶部工具栏提供手动入口，平时随时可点开查看或修改当前表格的映射与取值转换。

### Non-Goals
- 不处理极端非二维表版式（如自由文本段落、跨 Sheet 拼接同一引脚属性、单 Sheet 内嵌多套不同表头的子表、中段行发生无规律列错位）。
- 不改动 `HsiEngine` / `RtkEngine` 的核心判定逻辑（如电气属性矩阵、L0~L4 分层结论语义）与 `PatchApplier` 的写回机制；但允许修复 `RtkEngine` 优先消费属性归一化值（`attr.normalized`）的接线，使非标取值映射能真实生效且不破坏 Excel 原文展示。
- 不改变 C 侧解析器（`CConfigParser` / `RtkPinshareParser`）。

### Anti-Goals（即便技术可行也必须避免）
- **禁止逐行调 LLM 抽取 Excel**：规范二维表只需推断一次整表 Schema，逐行调用会带来高延迟、高成本与幻觉/行号错位风险。
- **禁止静默采纳未经确认的 LLM 映射**：LLM 推断的 Sheet/列/取值映射在首次出现时必须经人工确认，不得直接静默改写板级配置。
- **禁止污染内置 `config/profiles/*.yaml`**：客户自定义模板必须独立存储，不修改随软件分发的基准档案。

---

## 3. 备选方案与选型（Approaches）

| 方案 | 核心做法 | 权衡 | 结论 |
|---|---|---|---|
| **方案 A（已选）**：规则/缓存优先 + LLM 单次推断整表 Schema + 确认后持久化 | 固定下游语义契约；先查模板缓存与内置规则，未命中时抽轻量摘要发 1 次 LLM 请求推断整表映射与取值转换，弹窗确认后按表头指纹落盘缓存；离线时同一弹窗作手动向导 | 整表最多 1 次 LLM 调用，低成本低延迟；首次冷启动省心，后续零成本复用；完全保留确定性校验与人工把关。代价是需新增适配层、模板缓存与确认弹窗 | **采纳** |
| 方案 B：纯规则增强 + GUI 手动映射向导（零 LLM） | 多 Sheet 打分 + 无法确定时全部由用户在弹窗手动绑定列与取值 | 完全离线、零费用；但每次遇到新客户/芯片厂新写法都要人工从头配下拉框，首次体验繁琐 | 作为方案 A 的离线兜底 |
| 方案 C：逐行交 LLM 抽取标准 `GPIORequirement` | 跳过 Schema 映射，按批把原始行发给 LLM 抽结构化 JSON | 能硬吃极不规范文本表；但对规范二维表成本/延迟高一个数量级，且存在幻觉与漏行风险 | 放弃 |

---

## 4. 核心设计与数据契约

### 4.1 领域语义契约（C 侧真正需要的字段）

`ExcelParser` 输出给下游的 `GPIORequirement` 保持不变。各系列依赖的**必需语义字段**与**可选语义字段**如下：

| 系列 | 必需字段（缺一则判定未命中） | 常用可选字段 | 需校验规范值的属性 |
|---|---|---|---|
| **NTK** | `pin_name`、过滤/方向列（`gpio_type` 或其 fallback `chip_section`） | `net_name`、`io_type`、`power_on`、`description`、`bom_ref`、`remark` | `direction`（`IN`/`OUT`）、`io_type`（`HIGH`/`LOW`）、`power_on`（`HIGH`/`LOW`） |
| **RTK** | `net_name`、`gpio_type` | `pin_name`、`io_type`、`description`、`bom_ref`、`remark` | `gpio_type`（`IN`/`OUT`/`SCL`/`SDA`/`ADC`/`I/O`）、`io_type`（`GPO_OD`/`GPO_PP`） |
| **Generic** | `config_key`、`expected_value` | `pin_name`、`gpio_num`、`function` 等 | 无强制枚举 |

### 4.2 `ExcelSchema` 数据结构（新增模块 `domain/excel_schema.py`）

```python
@dataclass
class ExcelSchema:
    series: str                         # "ntk" | "rtk" | "generic"
    sheet_name: str                     # 选中的 Sheet 名
    header_row: int                     # 1-based 表头行号
    columns: dict[int, str]             # 0-based 列索引 → 语义字段名（空字符串/缺省表示忽略）
    column_headers: dict[int, str]      # 0-based 列索引 → 原始表头文本（用于展示与指纹）
    filter_field: str = ""              # 行过滤所用的语义字段名（如 "gpio_type"）
    filter_values: list[str] = field(default_factory=list)  # 允许参与核对的取值（大写匹配）
    value_map: dict[str, dict[str, str]] = field(default_factory=dict)
                                        # 属性/字段名 → {原始非标写法: 规范值}，合并覆盖 profile.value_map
    na_values: list[str] = field(default_factory=list)
                                        # 额外追加的「不适用(NA)」占位值（合并到 profile.na_values，大小写不敏感）
    source: str = "builtin"             # "manual" | "template" | "builtin" | "llm" | "heuristic"
    template_id: str = ""               # 命中或保存的模板 ID
    fingerprint: str = ""               # 结构指纹
    confidence: float = 1.0             # LLM 推断整体置信度（非 LLM 为 1.0）
    notes: str = ""                     # LLM 给出的简要说明或诊断
```

`SchemaResolution`（解析结果包装）：

```python
@dataclass
class SchemaResolution:
    schema: ExcelSchema
    needs_confirmation: bool            # True → UI 应弹出确认框
    reason: str = ""                    # 触发确认的原因（如 "未匹配内置列" / "发现未知取值: O/D, P/P"）
    unknown_values: dict[str, list[str]] = field(default_factory=dict)
                                        # {attr_name: [未在内置词表中的原始值]}
    workbook_summary: WorkbookSummary | None = None  # 供弹窗切换 Sheet / 预览样例
```

### 4.3 结构指纹与模板缓存（`infra/excel/template_store.py`）

- **存储位置**：`config/excel_templates/<template_id>.yaml`（目录不存在时按需创建；与 `config/profiles/` 同级，PyInstaller 打包后同样位于 exe 同级可写 `config/` 下，且可跨机器复制共享）。
- **指纹计算**（用于自动匹配同类表格）：
  - 输入：`series` + 目标 Sheet 表头行中所有非空表头文本经归一化（去首尾空白、合并多空格、转小写）后的**有序列表**与**无序集合**。
  - **两级命中**：
    1. 精确命中：`series` + 有序表头列表哈希一致（列顺序完全一致）→ 直接按原 `columns` 列索引套用。
    2. 列重排命中：`series` + 无序表头集合哈希一致（同一客户表头相同但列顺序调整）→ 按表头文本重新绑定到当前表格的列索引。
  - 匹配策略：遍历 `config/excel_templates/*.yaml`，对当前工作簿所有 Sheet 的候选表头行（优先前 20 行）计算指纹；命中精确指纹优先于集合指纹。
- **模板 YAML 结构**（人类可读、可手改、可团队共享）：
  ```yaml
  id: customer_x_rtk_20261127_a1b2
  name: "客户X RTK GPIO表"
  series: rtk
  fingerprint_exact: "..."
  fingerprint_set: "..."
  sheet_hint: "GPIO_List"          # 优先尝试的 Sheet 名（仅提示，改名后仍可按指纹命中）
  header_row_hint: 3
  header_to_field:                 # 归一化表头文本 → 语义字段（支持列顺序变化）
    "芯片脚位": pin_name
    "信号名": net_name
    "i/o方向": gpio_type
    "驱动方式": io_type
  filter_field: gpio_type
  filter_values: [IN, OUT, SCL, SDA]
  na_values: ["UNUSED", "NC"]
  value_map:
    io_type:
      "O/D": GPO_OD
      "P/P": GPO_PP
  ```
- **NA 占位值约定**（实施决策）：弹窗中将某未知取值选为「忽略(NA)」时，写入 `ExcelSchema.na_values`（并持久化到模板 YAML 的 `na_values` 列表），解析时与 `profile.na_values` 取并集，不污染 `value_map`，同时保留单元格原文显示并标注「不参与判定」。
- **取值漂移二次校验**：即使命中模板缓存，若当前表格在关键列中出现了模板与内置词表均未收录的新非标值，仍将 `needs_confirmation` 置为 `True`，并只把这些新增未知值交给 LLM 补全后弹窗确认（保存时增量更新该模板的 `value_map` / `na_values`）。

### 4.4 四级解析流程（`infra/excel/schema_resolver.py`）

```mermaid
flowchart TD
    S[开始解析 Excel] --> M{存在本次手动<br/>ExcelSchema?}
    M -- 是 --> OK[直接用该 Schema 解析]
    M -- 否 --> T{命中 config/excel_templates<br/>且无未知关键取值?}
    T -- 是 --> OK
    T -- 否 --> B{内置 Profile 规则完整命中<br/>且无未知关键取值?}
    B -- 是 --> CONF
    B -- 否 --> L{use_llm 且模型可用?}
    L -- 是 --> LLM[提取轻量工作簿摘要<br/>调 1 次 LLM 推断 ExcelSchema]
    L -- 否 --> HEU[规则初猜生成候选 Schema]
    LLM --> CONF[返回 needs_confirmation=True<br/>UI 弹出映射确认窗]
    HEU --> CONF
    CONF -- 用户确认 --> SAVE{勾选保存模板?}
    SAVE -- 是 --> WRITE[写入/更新 config/excel_templates/*.yaml] --> OK
    SAVE -- 否 --> OK
```

**内置规则完整命中判定**（确保零回归）：
1. 找到符合 `Profile.match_sheet()` 的 Sheet（若无，则不满足快路径）。
2. `_locate_header()` 找到表头行（扫描前 20 行）且所有**必需字段**均已映射。
3. 行过滤（含 NTK 的 `fallback` 回退机制）筛选出至少 1 行（或保持现有空表告警行为）。
4. 对所有参与核对行中需要规范值的关键属性（非空且非 `na_values`），检查其原始值是否全部能被 `profile.value_map`（或规范值自身，大小写不敏感）识别。
   - **全部识别** → 快路径通过，`needs_confirmation = True`，由用户确认列映射后再核对。
   - **存在未知值** → 收集 `unknown_values`，触发 LLM 补全取值映射 + 弹窗确认。

**边界约定**（实施决策）：
- **与 `SettingsDialog` 旧行过滤设置的关系**：保留 `SettingsDialog` 中既有的 `profiles.<id>.row_filter` 本地覆盖作为「内置规则快路径」层的一部分（不删除旧设置）；若命中更高优先级的手动 Schema 或已保存模板，则以手动/模板的 `filter_field` 与 `filter_values` 为准。
- **多 Sheet 与 `generic` 模式边界**：`ExcelSchema` 面向单目标主表（单 `sheet_name`）；当处于 `generic` 模式且无匹配档案、工作簿包含多张可解析 Sheet 且用户未手动打开「表结构映射」时，走原有全 Sheet 解析逻辑，不强行截断为单 Sheet。

### 4.5 LLM 单次整表推断设计

**接口位置**：在 `infra/llm/orchestrator.py` 新增 `infer_excel_schema(summary, series_spec)`，复用现有 `LLMProvider`、`Masker`、统计与日志机制；新增提示词模板 `config/prompts/infer_excel_schema.md` 与 Pydantic/JSON Schema（`infra/llm/schema.py`）。

**发给 LLM 的轻量摘要（`WorkbookSummary`）**：
- 为控制 Token 与保护隐私，只提取元数据而非全表：
  - 每个 Sheet 的名称、总行数、总列数、前 15 行预览（仅非空列，单元格截断 ≤ 80 字符）。
  - 对候选 Sheet 的每一列：列索引、表头文本、前 5 个非空样例值、去重取值列表（上限 30 个，超长截断）。
- 经过 `Masker.mask()` 脱敏后发送。
- 同时附带当前系列的语义契约说明（必需字段、可选字段及含义、各属性的合法规范值枚举）。

**LLM 输出 JSON Schema**：
```json
{
  "sheet_name": "string",
  "header_row": 1,
  "columns": [
    {"col_index": 0, "field": "pin_name", "confidence": 0.95}
  ],
  "filter_field": "gpio_type",
  "filter_values": ["In", "Out"],
  "value_map": {
    "direction": {"In": "IN", "Out": "OUT"},
    "io_type": {"O/D": "LOW", "P/P": "HIGH"}
  },
  "na_values": ["UNUSED"],
  "confidence": 0.92,
  "notes": "简要说明映射依据"
}
```

**容错与校验**：
- 解析响应前复用 `<think>…</think>` 剥离逻辑（兼容推理模型）。
- 对 LLM 输出的 `sheet_name`、`header_row`、`col_index`、`field`（必须在白名单内）以及 `value_map` 目标规范值做严格校验；非法项丢弃并记录到 `notes`，不抛异常崩溃。
- 若 LLM 调用失败/超时/未配置（如 `MockProvider`），降级为规则初猜（跨所有 Sheet 关键字打分 + 已有列映射），弹窗顶部明确提示原因，由用户手动完成映射。

### 4.6 `ExcelParser` 与引擎适配改造

`ExcelParser.parse(path, sheet=None, schema: ExcelSchema | None = None)`：
- 当传入 `schema` 时，直接按 `schema.sheet_name`、`schema.header_row`、`schema.columns`、`schema.filter_field`、`schema.filter_values` 解析，并将 `schema.value_map` 合并覆盖到 `profile.value_map`、`schema.na_values` 并入 `profile.na_values` 后构建 `GPIORequirement`。
- **过滤列切换同步属性来源**（实施决策）：当 `schema.filter_field` 与 `profile.filter_field` 不同（例如 NTK 使用 `chip_section` 过滤，而该表 `gpio_type` 为空或未映射）时，复用现有 `_field_override` 机制，将该过滤字段对应的方向/类别属性取数列同步切到 `schema.filter_field`，避免过滤命中但方向列为空。
- **RTK 归一化值消费修复**（实施决策）：修复 `ExcelParser._apply_profile()` 按 `spec.name` 与 `spec.from_field` 双键查 `value_map`（兼容 `rtk.yaml` 中 `attributes[].name=elec_type` 而 `value_map` 键为 `gpio_type` 的历史命名），并让 `RtkEngine` 在判定电气方向与输出类型时优先使用 `attr.normalized`（缺失时回退原值），确保 `"O/D" → GPO_OD`、`"Output" → OUT` 等映射真实生效且界面仍保留 Excel 原始文本。
- 当未传入 `schema` 时，完全保持原有行为（向后兼容所有既有单测与脚本）。
- 合并单元格预处理（轻量增强）：读取表头行及数据区时，对**横向/纵向合并单元格**展开左上角值（仅当单元格为空且落在 merged range 内时填充），避免常见标题/分组列空白问题。

### 4.7 UI 交互与触发流程

1. **工具栏新增「表结构映射」按钮**（位于「选择 Excel / 选择配置」与「开始核对」之间，选中 Excel 与 C 文件后可用）：
   - 随时可点击打开映射确认弹窗，查看当前命中的模板/规则，调整 Sheet、表头行、列映射、过滤取值或非标值转换，并可点击「用 LLM 重新识别」。
   - 若用户手动修改并确认，将该 `ExcelSchema` 暂存到当前 `MainWindow`（绑定 `(excel_path, series)`）；切换 Excel 文件或切换系列时自动清空。
2. **「开始核对」的两阶段衔接**：
   - 在后台线程先执行 `resolve_excel_schema(...)`（包含查缓存、规则快路径、必要时的单次 LLM 推断）。
   - 若 `resolution.needs_confirmation == False`（已手动确认或复用已保存模板）→ 直接执行 `CheckUseCase.run(..., schema=resolution.schema)`。
   - 若 `resolution.needs_confirmation == True` → 回到主线程弹出 `ExcelSchemaDialog`；用户调整确认后（若勾选「记住此表结构模板」则调用 `ExcelTemplateStore.save(...)`），再用确认后的 `ExcelSchema` 启动 `CheckUseCase.run(...)`；用户点取消则中止本次核对。
3. **弹窗功能要点（`ui/schema_dialog.py`）**：
   - 顶部：来源标签（LLM 推断 / 模板缓存 / 规则初猜 / 手动）+ 触发原因提示 +「重新用 LLM 识别」按钮。
   - Sheet 下拉框 + 表头行号微调框（改动后实时刷新下方列清单与预览行数）。
   - 列映射表：展示 `列字母 | 原始表头 | 样例值（前3条） | 映射字段（下拉）`。
   - 行过滤区：过滤字段下拉框 + 该列去重取值的复选框组。
   - 非标取值映射表：仅展示关键列中未在内置词表内的取值，右侧下拉选择目标规范值或「忽略(NA)」。
   - 底部：实时显示「预计参与核对：X / Y 行」、勾选框「记住此表结构模板（下次自动套用）」、模板名称输入框（可选，默认用文件名/Sheet 生成）、取消 / 确认并核对按钮。
4. **CLI / 无头模式兼容**：
   - `CheckUseCase.run()` 新增可选参数 `schema: ExcelSchema | None = None`。
   - 非 GUI 调用（如 `tools/smoke_*.py`、`pytest`）不弹窗；若传 `schema` 则按 `schema` 解析，不传则走原逻辑。

### 4.8 打包与配置兼容

- `tools/build_exe.py` 的 `CONFIG_ITEMS` 增加 `"excel_templates"`（目录存在时复制，不存在不报错）及新增 prompt 文件（`prompts/` 目录已在 `CONFIG_ITEMS` 中整体复制）。
- `config/excel_templates/` 在仓库中可放一个 `.gitkeep`（或仅存放示例说明），用户运行时生成的本地模板落盘于此。

---

## 5. 留给实施阶段决定的细节（Left to the Builder）

以下实现细节由实施者按项目既有风格自行决定，无需再回问：
- `ExcelTemplateStore` 的文件命名规则与哈希算法（如 SHA256 前 8~12 位）。
- `ExcelSchemaDialog` 的具体 Qt 布局细节、配色与 QSS 样式（遵循现有 `resources/style.qss` 风格即可）。
- `infer_excel_schema.md` 的具体措辞与 few-shot 示例编写。
- `MockProvider` 对 `infer_excel_schema` 的离线 mock 返回逻辑（供单元测试与离屏 GUI 冒烟使用）。
- 单元测试用例组织方式（建议新增 `tests/test_excel_schema.py`，覆盖指纹匹配、列重排、未知取值触发、LLM 响应容错、模板持久化、`ExcelParser` 带 schema 解析、RTK 归一化取值生效）。
