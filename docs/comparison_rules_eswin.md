# ESWIN 系列核对规则（引脚功能表 PINFUNC）

## 0. 结论先行：判定规则不同，核对均以 Excel 为准

| 系列 | 核对对象 | 驱动方向 |
|---|---|---|
| NTK | 端口位表 `PORT_X_DEFAULT_{OUT,DIR,PP}` | Excel 行 → 板级配置 |
| RTK | 引脚复用 `#define _PIN_<PAD> (_PIN_<PAD>_<FUNC>)` | Excel 行 → 板级配置 |
| **ESWIN** | 引脚功能表 `#define PIN_CFG_<n>  E_PIN_CFG_<n>_<FUNC>` | **Excel 行 → 板级配置** |

ESWIN 按 HSI 中 Excel 行的原始顺序逐行核对：用 C 列 `PIN Name` 首项定位代码区块的
注释网络名（如 `//TRST_N      [STB_GPIO_004]`），再把 Excel 的方向 / 输出类型与代码中
**生效的 GPIO 记号**一一对应。Code 独有区块不生成结果，也不产生缺失提醒。

## 1. 代码侧结构

```c
//TRST_N      [STB_GPIO_004]        ← 网络名（定位键）+ GPIO 名
#ifndef PIN_CFG_76
  #define PIN_CFG_76  E_PIN_CFG_76_TRST_N   ← 当前生效的枚举成员
#endif
typedef enum {
  E_PIN_CFG_76_GPO_NC = GPIO_NC,
  E_PIN_CFG_76_GPO_OD = GPIO_OD,
  E_PIN_CFG_76_GPO_PP = GPIO_PP,
  E_PIN_CFG_76_GPI    = GPIO_I,
  E_PIN_CFG_76_TRST_N = GPIO_F1,             ← 功能复用
}E_PIN_CFG_76;
```

生效值解析：右值可能是 `E_PIN_CFG_183_GPO_PP | POUT_HIGH` 这类按位或组合，
逐个记号查枚举取值，得到 `GPIO_PP|POUT_HIGH`。功能复用记号形如 `GPIO_F1…GPIO_F4`。

## 2. Excel 侧结构（HSI Sheet，表头第 5 行）

| 列 | 含义 | 用途 |
|---|---|---|
| C `PIN Name` | 芯片引脚名（`/` 分隔复用项，如 `TMS/EINT0/SPI0_DIO0`） | **定位键（取首项）** |
| F `Schematic Function` | 原理图网络名（`/` 或 `→` 表示别名/改名） | 兜底定位的候选依据 |
| G `GPIO TYPE` | `IN` / `OUT` / `I/O: Bi-direction` / `SCL` / `SDA` / `ADC` | 方向/类别 |
| H `Output PIN 设置类型` | `Open-Drain Output` / `Push-Pull Output` / `Push-Pull PWM` | 开漏/推挽 |

## 3. 定位规则

- **L0 精确**：C 列 `PIN Name` 按 `/` 拆分并依序查询：首项未命中时再查第二项及后续项，不得提前判 Code 缺失。
  代码备注支持 `PWR_CTRL0 -> VDDQ_EN`、斜杠及箭头别名；任一别名均可定位。
  `I2S_OUT_WS, using HPOUTL` 这类逗号说明以逗号前名称定位，说明文字不并入定位名。
  别名或说明备注必须开启自己的 PIN 区块，不得沿用上一个区块的备注。同一候选项命中多个不同 PIN 区块时才标「需人工确认」。
- **L1 兜底**：把未匹配的代码区块与未匹配 Excel 行按名称相似度生成候选（默认最多 10 行），
  交给大模型判断是否同一物理引脚；置信度低于 `llm_confidence_threshold`（默认 0.7）视为未匹配。
- 一个 HSI 行只绑定一个引脚区块；模型采纳结果时原位更新该 Excel 行，不新增、不重排结果。

## 4. 判定规则

| HSI 期望 | 代码应配置 | 说明 |
|---|---|---|
| `IN` | `GPIO_I`（`E_PIN_CFG_<n>_GPI`） | 不符即「不一致」 |
| `OUT` + `Open-Drain*` | `GPIO_OD`（`_GPO_OD`） | 不符即「不一致」 |
| `OUT` + `Push-Pull*` | `GPIO_PP`（`_GPO_PP`） | 不符即「不一致」 |
| 专用功能：生效 enum 后缀与 F 列功能/别名或 C 列首项对应 | `GPIO_F*` / `GPIO_INPUT_F*` / `GPIO_OUTPUT_F*` | 功能名一致，且 GPIO 方向兼容即「一致」 |
| `OUT` + `Push-Pull PWM` | 生效 enum 为 `PWM*`，GPIO 为输出功能 | 「一致」，例如 `E_PIN_CFG_2_PWM1 = GPIO_OUTPUT_F1` |
| `I/O: Bi-direction` + QSPI 功能 | `E_PIN_CFG_16_BOOT_QSPI_DIO0 = GPIO_F1` | F 列 `QSPI_DIO0` 与 enum 后缀对应，判「一致」 |
| 通用 GPIO + `I/O: Bi-direction` / `SCL` / `SDA` / `ADC` | `GPIO_I` / `GPIO_OD` / `GPIO_PP` | 无法直接对应，需人工确认 |
| 专用功能名未直接对应 HSI | — | 沿用 RTK 方式交模型复核功能等效性及电气方向 |

功能名匹配不扫描 C 列除首项外的其它可选功能，避免仅因某功能出现在复用清单中就误判为当前设定。
`GPIO_OUTPUT_F*` 与 HSI `IN`、`GPIO_INPUT_F*` 与 HSI `OUT` 等明确方向冲突仍判「不一致」。

## 5. 缺失分类与提醒

缺失在统计和筛选中仍统一归入 `missing`，界面、警告及 HTML/CSV 报告按来源标注：

1. 依次尝试 C 列全部候选项后，仍在代码中找不到对应引脚区块 → **Code 缺失信息**。
2. 已定位 Code，但 HSI 行未填 `GPIO TYPE` → **HSI 缺失信息**。
3. 已定位 Code，HSI 标 `OUT` 但未填 `Output PIN 设置类型` → **HSI 缺失信息**。
4. 代码引脚区块在 HSI 中没有对应行 → 不核对、不提醒。

## 6. 只报告不写回

ESWIN 档案**不生成可自动写回的修改**：不一致时只在说明里给出建议
（如「建议改为 `E_PIN_CFG_112_GPO_OD`（需人工修改，本档案不自动写回）」），
应用修改不会改动 ESWIN 文件。

## 7. 结果范围与顺序

- 结果数量等于解析后参与核对的 HSI 数据行数，每行均有一致 / 不一致 / 缺失 / 需人工确认等结论。
- `CheckResult.results` 与 `CheckResult.requirements` 均保持 HSI 原始行顺序，二者按需求 ID 一一对应。
- 代码独有区块仅保留在原始 C 条目数据中，不进入核对结果。
- 可用 `python tools/smoke_eswin.py --no-llm` 对真实样例做端到端核对。

## 8. 实现落点

- 档案：`config/profiles/eswin.yaml`（`c_config.kind: eswin_pinfunc`）
- 解析：`src/genboardconfig/infra/cconfig/eswin_pinfunc.py`
- 引擎：`src/genboardconfig/domain/eswin.py`
- 兜底匹配提示词：`config/prompts/match_pins.md`
- 冒烟：`python tools/smoke_eswin.py [--no-llm] [--mock]`
