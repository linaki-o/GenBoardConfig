# GenBoardConfig

按 GPIO 分配 Excel 核对并修正板级配置文件（`.c` / `.h`）的 Windows 桌面工具。
核对与判定由大模型（云端 API）完成，**文件写回由确定性代码执行**（LLM 只输出结构化结论，不直接改文件）。

![主界面](docs/screenshot_main.png)

---

## 1. 真实场景（NTK / RTK / ESWIN / HiView New）

界面 IC 类型下拉框可选 **RTK / MTK / NTK / ASL / HiView New / ESWIN**（默认按板级配置文件特征自动识别）；旧版 **HIVIEW（XML 引脚配置）** 已取消前端下拉显示，仅保留后端档案与自动识别兼容。

### 1.1 NTK 系列（Novatek，端口位表）

- `samples/NTK/05_Hardware_Software_Interface(HSI)-....xlsx` → 关键 Sheet **HSI**（表头第 5 行）
- `samples/NTK/BoardCfg.h` → 核对目标是**端口位表**：

```c
#define PORT_C_DEFAULT_OUT     BitsToByte(HIGH, HIGH, HIGH, HIGH, HIGH,  LOW,  LOW, HIGH)  // 上电电平 bit7..bit0
#define PORT_C_DEFAULT_DIR     BitsToByte( IN,  IN,  IN,  IN, IN, OUT, OUT,  IN)             // 方向
#define PORT_C_DEFAULT_PP      BitsToByte( LOW,  LOW,  LOW,  LOW, LOW, HIGH, HIGH,  LOW)      // 1=推挽 0=开漏
#define PORT_C_DEFAULT_PU      BitsToByte( LOW,  LOW,  LOW,  LOW,  LOW,  LOW,  LOW,  LOW)      // 上拉
```

| 板级配置宏 | Excel 列 | 属性 |
|---|---|---|
| `PORT_X_DEFAULT_DIR[bit]` | **G 列**「GPIO  TYPE(输入输出类别)」 | 方向 |
| `PORT_X_DEFAULT_PP[bit]` | **H 列**「Output PIN 设定类型」 | 输出类型 |
| `PORT_X_DEFAULT_OUT[bit]` | **I 列**「Power On」 | 上电电平 |
| `PORT_X_DEFAULT_PU[bit]` | — | **暂时忽略** |

### 1.2 RTK 系列（Realtek RL6829，引脚复用表）

- `samples/RTK/Hardware_Software_Interface_PHL 27M2N5500X_20250611.XLSX` → 同样是 **HSI** Sheet（127 行）
- `samples/RTK/TPV_21_715GF225_2H1DP_EDP_PINSHARE.h` → 核对目标是**引脚复用**：

```c
// Function : HDMI2_HPD            ← 原理图网络名（对应 Excel F 列）
#define _PIN_C1                  (_PIN_C1_GPO_OD)   ← ★ 实际生效的复用功能
```

RTK 核的是「引脚被复用成了哪个功能、什么电气属性」，分五层：
L0 行筛选（G 列非空 → 58 行）→ L1 电气属性（`GPI`/`GPO_PP`/`GPO_OD` 与 G/H 列比对）
→ L2 功能名（专用功能名与 Excel (App) 名不一致 → **交大模型**判定等效，输入含 **D 列「Description/ Function」**与 **H 列「Output PIN 设定类型」**；Excel 未标 (App) 的行不判功能名）
→ L3 存在性（**按 Excel「PIN #」引脚号**找 `.h` 的引脚；找不到 → **不核对**）→ L4 噪声（模板占位符/`(SPI)` 等 → 跳过）。

> **为什么存在性按引脚号而不是网络名**：`.h` 的 `// Function :` 注释语义**随板而异** —— 旧板记原理图网络名，新板（`RTK_NEW_NEW`）记芯片内部功能名。按网络名匹配在新板上会整片漏判（`PMIC EN` 在 `.h` 里对应的是引脚 `A5` 的 `PD_EN_1` 复用块）。引脚号是物理事实，名称匹配仅作回退。

> **OFF_REGION 写法**：Realtek 会把「该引脚在 off 区域的功能」写成 `#define _PIN_E18_OFF_REGION (_PIN_E18_EDPTX_HPD_ORG_3)` —— 宏名带 `_OFF_REGION` 后缀而右值不带。解析器按「去掉后缀的宏名」计算右值前缀，因此这类区块**照常参与核对**，其引脚标识不含后缀。

实测：

| 样例 | Sheet | 参与 | 一致 | 不一致 | 歧义 | 不适用 | 其中「未定义」 |
|---|---|---|---|---|---|---|---|
| `samples/RTK` | `HSI`（内置规则） | 58 | 35 | 2 | 6 | 15 | 4 |
| `samples/RTK_NEW` | `HSI`（内置规则） | 46 | 27 | 9 | 4 | 6 | 6 |
| `samples/RTK_NEW_NEW` | `HSI List`（表结构模板） | 63 | 44 | 8 | 10 | 1 | 0 |

> **双向引脚**：G 列 `I/O: Bi-direction` 等价于 `OUT|IN` —— 该引脚既可作输入也可作输出，`GPI` 与 `GPO_*` 都算方向正确；H 列「Output PIN 设定类型」只在引脚被用作**输出**时生效，用来区分推挽 / 开漏。档案写法：`expected_gpio: {"I/O": "GPI|GPO_PP|GPO_OD"}` + `bidirectional_gpio: ["I/O"]`。

剩余的「未定义」行全部是评审结论里列明「不在本文件核对」的项：`XI`/`XO`（晶振专用功能域）、`RESETB`/`REXT`（其它配置域）、`CLK (SPI)` 等 SPI 专用功能域、`AJ19_FUNCTION` 等 Excel 模板占位符。

完整规则见 **[docs/comparison_rules.md](docs/comparison_rules.md)**、**[docs/comparison_rules_rtk.md](docs/comparison_rules_rtk.md)** 与 **[docs/comparison_rules_hiview.md](docs/comparison_rules_hiview.md)**。

### 1.3 HIVIEW 系列（XML 引脚配置，已取消前端显示）

> 注：前端下拉框已隐藏旧版 `HIVIEW`（XML），请优先使用 **`HiView New`**（联动 HiView ScalerTool 导出 `.c` 后归一化对比）；以下规则仅保留给 `.xml` 自动识别与历史回归兼容。

- `samples/HIVIEW/Hardware_Software_Interface_24B2N2100F_20260303.xlsx` → 同样是 **HSI** Sheet（表头第 5 行）
- `samples/HIVIEW/hv_cal_Pinshare_24B2N2100F_lk.xml` → 核对目标是 **XML 引脚配置**：

```xml
<Chip Name="HT6315A" PinType="881A1H">
  <PinIndex Value="7">                          ← ★ 对应 Excel「PIN #」列
    <Function Value="1" Name="STBY_GPIO14" />   ← 对应 Excel「Schematic Function」列
    <Pull Value="1" />                          ← 对应 Excel「Output PIN 设定类型」列
    <DriverCap Value="0" />                     ← 对应 Excel「Driver Cap(驱动能力)」列
    <Direction Value="1" />                     ← 对应 Excel「GPIO  TYPE(输入输出类别)」列
    <DefaultLevel Value="0" />                  ← 对应 Excel「HW Initial」列
  </PinIndex>
</Chip>
```

对应关系与枚举语义（**已内置为默认表结构映射**）：标准版式的表**直接命中内置规则，不需要大模型推断、也不需要人工确认**（表结构来源显示 `builtin`）。规则写在 `config/profiles/hiview.yaml` 的 `excel.columns`（列 → 字段）与 `domain/excel_schema.py` 的 HIVIEW 语义契约（字段含义与合法取值）里：

| XML 标签 | Excel 列 | 档案字段 | 枚举 → 取值 |
|---|---|---|---|
| `PinIndex@Value` | **A 列**「PIN #」 | `pin_index` | — （对应键，按引脚号配对） |
| `Function@Name` | **G 列**「Schematic Function」 | `net_name` | — （原理图功能名） |
| `Pull@Value` | **H 列**「Output PIN 设定类型」 | `pull` | 0=Pull Up、1=Pull Down、2=No Pull、3=Pull Up&Down、4=Not Required |
| `DriverCap@Value` | **I 列**「Driver Cap(驱动能力)」 | `driver_cap` | 0=4mA、1=8mA、2=12mA、3=16mA |
| `Direction@Value` | **J 列**「GPIO  TYPE(输入输出类别)」 | `direction` | 0=Input、1=Output、2/3=NA |
| `DefaultLevel@Value` | **K 列**「HW Initial」 | `default_level` | 0=Low、1=High、2/3=NA |

> **可扩展性不受影响**：版式不同的表仍可走「表结构映射」对话框手工指定、或由大模型推断（`config/excel_templates/` 的模板优先级最高）；只是标准版式不再需要这些步骤。若某列没映射上，该行会标为**未解析**并说明缺哪一列 —— 不会因为「其余属性恰好一致」就误判成「一致」。

- 取值比较**忽略大小写差异**（Excel「OutPut」与 XML「Output」判为一致）。
- 两侧都是「不适用」（`NA` / `/`）时不参与判定。
- XML 未定义的引脚按档案默认**不纳入核对**（`missing_action: skip`，可在档案里改为 `report` 判为「缺失」）。
- 章节标题行（合并单元格、非数字引脚号）自动跳过。
- ⚠ **HIVIEW 目前只做核对与报告，不支持自动写回 XML** —— 差异需人工在 XML 中改完后重新核对。

实测（样例 XML 覆盖 3 个引脚）：**3 一致 / 32 不适用**（其余 32 行 XML 未定义）。

完整规则见 **[docs/comparison_rules_hiview.md](docs/comparison_rules_hiview.md)**。

> Excel 第 6 行是横向合并的章节标题（`Genreal I/O`），展开合并单元格后各列取值相同，解析阶段即被排除，不进入核对结果。

### ⚠ 当前 NTK 样例的一个事实

NTK 样例 HSI 表的 **`GPIO  TYPE(输入输出类别)`（G 列）确实全为空**——三重验证一致：
openpyxl `data_only=True/False` 两种读法、以及 xlsx 的 **raw XML**（`<c r="G6" s="49"/>` 只有样式没有值）；
全工作簿唯一的 `IN`/`OUT` 文本在 `Sheet1!C4='In'`、`Sheet1!C5='out'`（I/O 类型图例表）。

因此 NTK 档案加了**自动回退**：主过滤列无匹配行时改用备用列 `Chip Section`（`Output`/`Input`），
并在报告与界面明确标注「回退」及实际使用的列：

```
[HSI] 「gpio_type」列无匹配行（该列取值：无），已自动改用备用列「chip_section」参与核对，共 14 行。
```

→ NTK 实际核对 **14 行：8 一致 / 6 不一致**（6 条全为上电电平）。
→ 换成 G 列已填写的版本时，工具会自动用 G 列，**无需任何配置改动**。

---

## 2. 快速开始

### 方式 A：一键脚本（推荐，无需激活虚拟环境）

```bat
run_gui.bat
```

脚本会自己建 `.venv`、装依赖、启动 GUI，**不依赖 `activate`**，因此不受 PowerShell 执行策略限制。

### 方式 B：直接调用虚拟环境里的 python（PowerShell 友好）

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PYTHONPATH="src"
.venv\Scripts\python.exe -m genboardconfig
```

### 方式 C：激活虚拟环境

PowerShell 若提示「禁止运行脚本」，三选一：

```powershell
# 1) 仅当前终端会话放开（推荐，不改系统设置）
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\activate

# 2) 当前用户永久放开（需管理员关闭组策略限制）
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned

# 3) 用 cmd 激活（不受 PowerShell 执行策略影响）
cmd /c ".venv\Scripts\activate.bat && python -m genboardconfig"
```

> `pyproject.toml` 里已声明 `genboardconfig` 控制台入口，执行
> `.venv\Scripts\python.exe -m pip install -e .` 后可直接用 `genboardconfig` 命令启动。

### 打包成 exe（Windows）

```bash
.venv\Scripts\python.exe -m pip install pyinstaller

# 目录模式（推荐）：启动快，便于替换文件
.venv\Scripts\python.exe tools\build_exe.py

# 单文件模式：一个 exe，配置目录放在 exe 同级
.venv\Scripts\python.exe tools\build_exe.py --onefile
```

产物：

```
dist/GenBoardConfig/            ← 目录模式
├── GenBoardConfig.exe          ← 主程序
├── config/                     ← 提示词 / 档案 / 设置（可改、可写）
└── _internal/                  ← Qt 与依赖

dist/GenBoardConfig.exe         ← 单文件模式（配 dist/config/）
```

要点：

- `config/` **不打包进 exe**，由构建脚本复制到 exe 同级目录——提示词与档案可随时改，
  `settings.local.yaml` 与 `secrets.bin` 也需要可写。
- 本机的 `config/settings.local.yaml`、`config/secrets.bin`（含 API Key）**不会被复制**，
  打包版首次运行请在「设置」页重新填后端地址、模型与密钥。
- **密钥存储与适用范围**：用户在「设置」页填的 API Key 存在 exe 同级的 `config/secrets.bin`，
  用 **Windows DPAPI（当前用户范围）**加密——数据与「本机 + 当前 Windows 登录账号」绑定，
  **换用户登录、换一台机器、重装系统后都无法解密**，工具会读不到密钥而报鉴权失败，
  须在新环境重新填写；非 Windows 环境 DPAPI 不可用时退化为明文保存（带 `_plain: true` 标记）。
  因此**换机部署时请让对方自行填写，不要拷贝 `secrets.bin`**。
- `config/` 目录必须可写，请把 exe 放在有写权限的位置（不要放 `C:\Program Files\`）。
- 验证产物：`GenBoardConfig.exe --selftest` 会离屏加载配置、构造窗口并打印结果。
- 打包配置在 `packaging/genboardconfig.spec`（已排除未使用的 Qt 模块，体积约
  目录模式 126 MB / 单文件 54 MB）。
- 想换图标：把 `.ico` 放到 `src/genboardconfig/resources/`，在 spec 的 `EXE(...)` 里
  加 `icon="src/genboardconfig/resources/app.ico"`。

### 试用

在界面里：选择 `samples/*.xlsx` → 选择 `samples/BoardCfg.h` → **开始核对** → 「不一致」的行默认全部纳入修改 → 应用修改（写回后自动显示 diff）。

> 选中 Excel 后界面会自动识别**核对档案**（左下角「核对档案」显示），HSI 表命中 `hsi` 档案并启用逐属性比对。

---

## 3. 界面说明

| 区域 | 内容 |
|---|---|
| 顶部工具条 | 选 Excel / 选配置文件 → 开始核对 → 停止 → 应用修改 → 导出报告 |
| 顶部菜单栏 | 文件（开始核对 / 导出报告）、设置（参数设置）、视图（核对概览 / 条目详情） |
| 左侧「核对概览」 | **默认折叠**（从「视图」菜单展开）；6 个状态统计卡（点击即筛选）、条目统计、**核对档案**、**行过滤**、文件指纹、警告区 |
| 中部标签页 | **核对明细**（主表）/ **差异预览**（彩色 diff）/ **并排对比** / **运行日志**；与右侧「条目详情」按**黄金比例 φ ≈ 1.618** 分配宽度 |
| 右侧「条目详情」 | 选中行信息、**逐属性核对表**、原文依据（含条件编译上下文）、建议修改、人工改判 |
| 底部状态栏 | 实时进度条与阶段提示 |

> 侧栏显隐在「**视图**」菜单中切换（核对概览 / 条目详情）；窗口尺寸变化时，中部与右侧按黄金比例自动重排。

### 并排对比视图（Excel ↔ 板级配置）

![并排对比](docs/screenshot_compare.png)

- **左表 = Excel 数据**：`行 | 管脚 | 网络名 | 方向(G) | 输出类型(H) | 上电电平(I) | 状态 | 差异说明`
  - G/H/I 三个单元格按核对结论着色：**绿=一致、红=不一致、灰=不参与核对**
- **右表 = 板级配置条目**：`行 | 键 | 期望值 | 实际值 | 判定 | 定义原文`
  - 每行自洽（期望 vs 实际 vs 判定），**红=不一致 / 绿=一致**；
  - 差异所在位表的其它位标淡黄（上下文）
- **按 Excel 行分组**：同一引脚的 `DIR → PP → OUT` 三条紧邻排列，左右一一对应
- **双向联动**：选中左表某行 → 右表自动选中并滚动到对应的 3 个条目；反之亦然
- 右侧范围可切：`仅核对相关的位表单元`（默认）/ `全部位表单元` / `全部条目`
- 切到该标签页时自动隐藏左右侧栏，把整幅宽度让给对比区

### 核对明细主表

列：`应用 | 状态 | 网络名 | 引脚 | 占用信号 | 方向 | 输出类型 | 上电电平 | 说明`，
属性列显示 `期望 → 实际`，不一致标红。左侧概览还会显示**行过滤**情况（过滤列、取值、参与/跳过行数）。

---

## 4. 工作原理

```mermaid
graph LR
    X[("HSI Excel<br/>只取 GPIO TYPE=IN/OUT 的行")] --> P["档案解析<br/>行过滤·列语义·逐属性展开"]
    C[("BoardCfg.h<br/>PORT_X_DEFAULT_* 位表")] --> Q["C 侧解析<br/>BitsToByte 逐位展开 + 精确落点"]
    P --> M["逐位比对<br/>DIR/PP/OUT/PU"]
    Q --> M
    M -- 判定不清 --> L["云端 LLM 复核<br/>带证据·置信度闸门"]
    L --> R["逐属性结论 + 证据"]
    R -- 人工确认 --> W["受控写回<br/>备份·位内改写·复检·回滚"]
```

四层保障：

1. **确定性优先**：引脚来自 Excel、位表是位表，绝大多数判定无需模型；只有判定不清的残余项才送模型。
2. **证据强制**：每条结论带宏名 + 行号 + 原文；无证据的模型结论自动降级为「歧义」。
3. **置信度闸门**：模型复核置信度 < 0.7 → 保持歧义，不生成修改。
4. **安全写回**：只允许白名单编辑（宏右值 / 结构体字段 / 数组元素 / **端口位表单比特**）；
   同一 (端口, 位, 属性) 被多行要求且期望值冲突时**禁止自动改写**；
   写回后自动结构校验 + 逐属性复检，失败回滚。

---

## 5. 目录

```
config/
  settings.yaml            模型、批量、阈值、项目系列(auto/ntk/rtk/hiview_new/eswin)
  column_mapping.yaml      通用列映射
  aliases.yaml             别名与等价值
  profiles/ntk.yaml        ★ NTK 档案：端口位表口径
  profiles/rtk.yaml        ★ RTK 档案：引脚复用表口径
  profiles/hiview_new.yaml ★ HiView New 档案：ScalerTool 导出 .c 归一化对比口径
  profiles/hiview.yaml     HIVIEW 档案：XML 引脚配置口径（前端已隐藏，仅保留后端兼容）
  prompts/                 check_gpio.md / map_symbols.md / review_functions.md
src/genboardconfig/
  domain/
    models.py              实体：Requirement/Entry/AttributeResult/ChangePlan
    profiles.py            档案加载与匹配
    hsi.py                 ★ HSI 逐属性比对引擎
    hiview.py              ★ HIVIEW 逐属性比对引擎（XML）
    normalize.py matcher.py rules.py planner.py
  infra/
    excel/reader.py        档案驱动解析（表头探测·列语义·同字段多列取舍）
    cconfig/parser.py      ★ 宏组/位表/注释/条件编译解析 + 精确落点
    cconfig/rtk_pinshare.py  ★ RTK 引脚复用区块解析
    cconfig/hiview_xml.py    ★ HIVIEW XML 引脚配置解析
    llm/                   Provider 抽象、编排、Prompt 仓库、脱敏、Schema
    diff/ validate/ report/ secrets/
  app/                     用例编排（Check/Apply/Report）+ 服务工厂
  ui/                      PySide6 界面（含 ui/compare_view.py 并排对比视图）
tools/                     样例生成、端到端冒烟、离屏截图、exe 打包
packaging/                 run_gui.py（exe 入口，含 --selftest）+ genboardconfig.spec（PyInstaller 配置）
tests/                     领域层/解析层/HSI 引擎单测
samples/                   真实样例（Excel + BoardCfg.h / PINSHARE.h / Pinshare.xml）
docs/                      需求、架构、比对规则、截图
```

---

## 6. 常用命令

```bat
python -m pytest tests -q        :: 单元测试（37 项）
python tools/smoke_real.py       :: 真实样例端到端（副本上做写回，不动原文件）
python tools/verify_filter.py    :: 行过滤行为验证（构造 GPIO TYPE 已填写的 HSI 表）
python tools/verify_compare_view.py :: 并排对比视图验证（着色 + 联动）
python tools/smoke.py            :: 通用模式端到端
python tools/gui_smoke.py        :: 离屏 GUI 冒烟
python tools/screenshot.py       :: 生成界面截图
python tools/sample_gen.py       :: 生成通用模式样例数据
python tools/inspect_rtk_excel.py   :: RTK 样例 Excel 结构探查
python tools/inspect_rtk_cross.py   :: RTK Excel × .h 交叉对照探查
python tools/inspect_rtk_rules2.py  :: RTK 规则分层量化
python tools/build_exe.py          :: 打包 Windows exe（--onefile 打单文件）
```

---

## 7. 文档

| 文档 | 内容 |
|---|---|
| **[docs/SOP.html](docs/SOP.html)** | **带图示的使用 SOP**：环境准备、界面分区、七步操作流程、表结构解析层级、状态图例、NTK/RTK/HIVIEW 规则差异、安全写回机制、常见问题排查 |
| [docs/requirements.md](docs/requirements.md) | 需求分析：目标、范围、功能/非功能需求、异常场景 |
| [docs/architecture.md](docs/architecture.md) | 架构设计：分层图、流程图、LLM 集成、ADR |
| [docs/comparison_rules.md](docs/comparison_rules.md) | **NTK 核对规则**：端口位表口径、逐属性映射、实测结论 |
| [docs/comparison_rules_rtk.md](docs/comparison_rules_rtk.md) | **RTK 核对规则**：PINSHARE 三层判定、量化结果、待确认项 |
| [docs/comparison_rules_hiview.md](docs/comparison_rules_hiview.md) | **HIVIEW 核对规则**：XML ↔ Excel 默认表结构映射、逐属性比对、实测结论、已知限制 |

---

## 8. 待确认（影响下一轮迭代）

1. **`GPIO TYPE` 列在其它板型是否填写？** 当前样例全空 → 默认 0 行参与核对。
   若该列长期为空，建议把过滤列改为 `Chip Section`（设置页可切，或改 `config/profiles/hsi.yaml`）。
2. **PWM/PSM 型引脚**（BL_ADIM / BL_PDIM）的上电电平，是否应改取宏组 `_POL`（`BKL_ADIM_POL = HIGH`）而非端口位表？
   按当前规则（只核对位表）判为不一致。
3. `Power Saving` / `Power Off` 两列在固件中由谁实现，是否要扩展核对到 `.c` 实现文件。
4. 是否需要**多文件**核对（`BoardCfg.h` + `ModelAppCfgList.h` + 实现文件）。
5. 条件编译宏（如 `TPV_EDP_PANEL_POWER_SEQUENCE`）是否需要接入实际编译命令行以确定生效分支。
6. 云端 API 具体用哪家（OpenAI / Claude / 通义 / DeepSeek / 内部网关）？当前默认离线 Mock。
