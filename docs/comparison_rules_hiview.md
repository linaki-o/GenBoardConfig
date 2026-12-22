# HIVIEW 系列核对规则（XML · 前端已隐藏，仅保留后端兼容）

> 适用范围：`config/profiles/hiview.yaml`（档案 id `hiview`，`c_config.kind: hiview_xml`）。
> 前端 IC 类型下拉框已取消显示旧版 `HIVIEW`（请优先使用 `HiView New`）；本文档与后端解析逻辑仅保留给 `.xml` 自动识别与历史回归兼容。
> 板级配置为 **XML 引脚配置表**，Excel 侧仍是 GPIO 分配表（HSI Sheet）。
> 实现见 `src/genboardconfig/domain/hiview.py` 与 `src/genboardconfig/infra/cconfig/hiview_xml.py`。

---

## 0. 结论先行

HIVIEW 的核对对象是 XML 里的**引脚复用配置**，与 NTK（端口位表）、RTK（引脚复用区块）是**三套不同机制**：

| 系列 | 板级配置 | 核对粒度 | 引擎 |
|---|---|---|---|
| NTK | `BoardCfg.h` 宏组 | 端口位表的每一位 | `domain/hsi.py` |
| RTK | `*PINSHARE.h` | 引脚复用区块（一个 pad 一个功能） | `domain/rtk.py` |
| **HIVIEW** | `*Pinshare.xml` | XML 里每个 `PinIndex` 的若干属性 | `domain/hiview.py` |

核心差异：HIVIEW 的 XML **没有** `#define` 形态的宏，取值写在 XML 属性里（`Pull Value="1"`），因此解析、落点、写回策略都与 RTK 不同。

---

## 1. XML 结构

```xml
<Chip Name="HT6315A" PinType="881A1H">
  <PinIndex Value="7">
    <Function Value="1" Name="STBY_GPIO14" />
    <Pull Value="1" />
    <DriverCap Value="0" />
    <Direction Value="1" />
    <DefaultLevel Value="0" />
  </PinIndex>
</Chip>
```

- `<PinIndex Value="N">` —— 一个引脚，`N` 即 Excel 的「PIN #」
- 子标签的 `Value` 是**枚举编码**，`Function` 另有 `Name` 属性（原理图功能名）

---

## 2. 与 Excel 的对应关系（默认表结构映射）

以下对应关系已内置在档案里，**标准版式的表直接命中内置规则**（表结构来源 `builtin`），
不需要大模型推断、也不需要人工确认。

| XML | Excel 列 | 档案字段 | 枚举 → 取值 |
|---|---|---|---|
| `PinIndex@Value` | **A**「PIN #」 | `pin_index` | — （对应键） |
| `Function@Name` | **G**「Schematic Function」 | `net_name` | — （原理图功能名） |
| `Pull@Value` | **H**「Output PIN 设定类型」 | `pull` | 0=Pull Up、1=Pull Down、2=No Pull、3=Pull Up&Down、4=Not Required |
| `DriverCap@Value` | **I**「Driver Cap(驱动能力)」 | `driver_cap` | 0=4mA、1=8mA、2=12mA、3=16mA |
| `Direction@Value` | **J**「GPIO  TYPE(输入输出类别)」 | `direction` | 0=Input、1=Output、2/3=NA |
| `DefaultLevel@Value` | **K**「HW Initial」 | `default_level` | 0=Low、1=High、2/3=NA |

规则落点：

- 列 → 字段：`config/profiles/hiview.yaml` → `excel.columns`（表头文本别名）
- 字段含义与合法取值：`src/genboardconfig/domain/excel_schema.py` → `series_contract()` 的 HIVIEW 分支

> **比较忽略大小写差异**：Excel「OutPut」与 XML「Output」判为一致。

---

## 3. 判定规则

### L0 行筛选

无行过滤 —— Excel 的每一行都参与（`filter_field` 为空）。

章节标题行（横向合并单元格，如 `Genreal I/O`）在**解析阶段**即被排除：
合并区域展开后各列取值完全相同，据此识别为章节标题行，不计入核对。

### L1 属性比对（确定性）

对 `PinIndex` 已定义、且 Excel 侧取到值的引脚，逐属性比对：

| XML 侧 | Excel 侧 | 一致条件 |
|---|---|---|
| `Function@Name` | 「Schematic Function」 | 忽略大小写后相同 |
| `Pull` 枚举文本 | 「Output PIN 设定类型」 | 忽略大小写后相同 |
| `DriverCap` 枚举文本 | 「Driver Cap(驱动能力)」 | 忽略大小写后相同 |
| `Direction` 枚举文本 | 「GPIO  TYPE(输入输出类别)」 | 忽略大小写后相同 |
| `DefaultLevel` 枚举文本 | 「HW Initial」 | 忽略大小写后相同 |

### L2 「不适用」（NA）处理

- Excel 侧取值为 `NA` / `/`（档案 `na_values`）→ 该属性**不参与判定**
- XML 侧枚举为 `2`/`3`（direction / default_level）→ 同样不参与判定

两侧都是 NA 时该属性静默跳过，不产生结论。

### L3 存在性层

- XML 中**没有**该 `PinIndex` → 按档案 `missing_action` 处理：
  默认 `skip`（不纳入核对，标为「不适用」）；改成 `report` 则判为「缺失」。
- XML 缺某个子标签 → 该属性标为「未解析」，其余属性照常判定。

### L4 未映射兜底

若某列没映射上（表结构推断错误），该属性取不到值 → 属性标为**未解析**，
整行**不会**判成「一致」，并在备注里说明缺哪一列。

> 这一条是刻意的：早期版本里 4 个属性全是空值，行状态却仍报「一致」，
> 属于静默漏检。

---

## 4. 实测（`samples/HIVIEW`）

```
Excel 行数 35   （36 行数据 − 1 行章节标题）
状态分布 {'match': 3, 'not_applicable': 32}
```

参与核对的 3 个引脚（XML 覆盖范围）全部一致：

| PIN # | 网络名 | Pull | DriverCap | Direction | DefaultLevel |
|---|---|---|---|---|---|
| 1 | STBY_GPIO29 | `/`（NA） | 4mA ✓ | Input ✓ | `NA` |
| 2 | STBY_GPIO28 | `/`（NA） | 4mA ✓ | Input ✓ | `NA` |
| 7 | STBY_GPIO14 | Pull Down ✓ | 4mA ✓ | Output ✓ | Low ✓ |

其余 32 行是 XML 未定义的引脚，按 `missing_action: skip` 不纳入核对。

---

## 5. 表结构解析的层级（可扩展性）

HIVIEW 用上内置规则只是**提前命中**，不影响其它版式的处理路径：

```
Tier 1   手工指定（「表结构映射」对话框）
Tier 2   内置档案规则     ← 标准版式命中这里，不调模型
Tier 2b  已保存模板       ← 非标准版式可用（config/excel_templates/）
Tier 3   内置档案规则
Tier 4   规则初猜 + 大模型
```

**模板采信前提**：模板映射出的字段名必须覆盖本系列契约要求的属性字段。
字段名不符（例如大模型用 NTK 词汇 `io_type`/`gpio_type` 推断 HIVIEW 表）时，
该模板会被弃用并落到内置规则/重新推断 —— 否则属性取不到值，会被误判成「一致」。

---

## 6. 实现落点

| 模块 | 位置 | 说明 |
|---|---|---|
| 档案 | `config/profiles/hiview.yaml` | 列映射、XML 枚举表、`na_values`、`missing_action`、`pin_index_pattern` |
| 语义契约 | `domain/excel_schema.py` | HIVIEW 分支：必需/可选字段、字段标签、合法取值、属性↔字段 |
| XML 解析 | `infra/cconfig/hiview_xml.py` | XML → 「引脚 × 属性」条目 |
| 核对引擎 | `domain/hiview.py` | 逐属性比对、NA 处理、存在性、未映射兜底 |
| 接入 | `app/service_factory.py`、`app/check_usecase.py` | `.xml` → HIVIEW 系列；档案/解析器按 `kind` 分派 |
| 界面 | `ui/main_window.py`、`ui/settings_dialog.py`、`ui/compare_view.py` | 文件过滤器、系列选项、并排对比标签 |

---

## 7. 已知限制

- **不支持自动写回 XML**。本系列只做核对与报告，差异需人工在 XML 中改完后重新核对
  （写回 XML 需要新的补丁器：改属性值、保持缩进与属性顺序）。
- 「Schematic Function」列既是网络名、又承载 `Function@Name` 的比对。
  若某板子的这两者不同，需另加一个字段区分。
