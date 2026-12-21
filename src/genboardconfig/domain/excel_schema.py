"""Excel 结构适配领域模型：ExcelSchema、结构指纹与系列语义契约。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from .profiles import Profile


def normalize_header_text(text: Any) -> str:
    """表头文本归一化：去首尾空白、合并连续空白（含换行）、转小写。"""
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text).strip()).lower()


def compute_fingerprints(series: str, headers: list[Any]) -> tuple[str, str]:
    """计算结构指纹，返回 (fingerprint_exact, fingerprint_set)。

    - fingerprint_exact: 保持列顺序（相同表头与列序）
    - fingerprint_set: 忽略列顺序（相同表头集合但列重排）
    """
    prefix = (series or "generic").strip().lower()
    normed = [h for h in (normalize_header_text(v) for v in headers) if h]
    exact_payload = f"{prefix}|" + "|".join(normed)
    set_payload = f"{prefix}|" + "|".join(sorted(normed))
    fp_exact = hashlib.sha256(exact_payload.encode("utf-8")).hexdigest()[:16]
    fp_set = hashlib.sha256(set_payload.encode("utf-8")).hexdigest()[:16]
    return fp_exact, fp_set


@dataclass
class ExcelSchema:
    """描述一份 Excel 如何映射到领域语义字段与规范值。"""

    series: str = "generic"
    sheet_name: str = ""
    header_row: int = 1
    columns: dict[int, str] = field(default_factory=dict)
    column_headers: dict[int, str] = field(default_factory=dict)
    filter_field: str = ""
    filter_values: list[str] = field(default_factory=list)
    value_map: dict[str, dict[str, str]] = field(default_factory=dict)
    na_values: list[str] = field(default_factory=list)
    source: str = "builtin"        # manual | template | builtin | llm | heuristic
    template_id: str = ""
    fingerprint: str = ""
    confidence: float = 1.0
    notes: str = ""
    fallback: bool = False
    fallback_note: str = ""


@dataclass
class ColumnSummary:
    """单列轻量摘要（用于 LLM 推断与弹窗预览）。"""

    index: int
    header: str = ""
    samples: list[str] = field(default_factory=list)
    unique_values: list[str] = field(default_factory=list)


@dataclass
class SheetPreview:
    """单 Sheet 轻量摘要。"""

    name: str
    total_rows: int = 0
    total_cols: int = 0
    header_row: int = 1
    preview_rows: list[list[Any]] = field(default_factory=list)
    columns: list[ColumnSummary] = field(default_factory=list)


@dataclass
class WorkbookSummary:
    """工作簿轻量摘要。"""

    file_name: str = ""
    sheets: list[SheetPreview] = field(default_factory=list)

    def sheet(self, name: str) -> SheetPreview | None:
        for item in self.sheets:
            if item.name == name:
                return item
        return None


@dataclass
class SchemaResolution:
    """Schema 解析结果。"""

    schema: ExcelSchema
    needs_confirmation: bool = False
    reason: str = ""
    unknown_values: dict[str, list[str]] = field(default_factory=dict)
    workbook_summary: WorkbookSummary | None = None


@dataclass
class SeriesContract:
    """不同系列（NTK / RTK / Generic）对 Excel 侧的语义契约。"""

    series: str
    required_fields: list[str] = field(default_factory=list)
    optional_fields: list[str] = field(default_factory=list)
    field_labels: dict[str, str] = field(default_factory=dict)
    canonical_values: dict[str, list[str]] = field(default_factory=dict)
    attr_to_field: dict[str, str] = field(default_factory=dict)
    alt_required: dict[str, list[str]] = field(default_factory=dict)

    @property
    def allowed_fields(self) -> set[str]:
        fields = set(self.required_fields) | set(self.optional_fields)
        for alts in self.alt_required.values():
            fields.update(alts)
        return fields


def series_contract(profile: Profile | None) -> SeriesContract:
    """根据当前档案返回对应的语义契约。"""
    if profile is None:
        return SeriesContract(
            series="generic",
            required_fields=["config_key", "expected_value"],
            optional_fields=[
                "pin_name",
                "gpio_num",
                "function",
                "chip_instance",
                "polarity",
                "pull",
                "mux",
                "bom_ref",
                "remark",
                "source",
            ],
            field_labels={
                "config_key": "配置项 / 宏名",
                "expected_value": "期望值",
                "pin_name": "管脚名",
                "gpio_num": "GPIO 编号",
                "function": "功能名称",
                "chip_instance": "芯片实例",
                "polarity": "极性",
                "pull": "上下拉",
                "mux": "复用功能",
                "bom_ref": "位号",
                "remark": "备注",
                "source": "来源",
            },
            canonical_values={},
            attr_to_field={},
        )

    if profile.c_cfg("kind") == "pinshare" or profile.id.lower() == "rtk":
        return SeriesContract(
            series="rtk",
            required_fields=["net_name", "gpio_type"],
            optional_fields=[
                "pin_name",
                "io_type",
                "description",
                "power_on",
                "power_saving",
                "power_off",
                "bom_ref",
                "remark",
            ],
            field_labels={
                "net_name": "原理图网络名 (Schematic Function)",
                "gpio_type": "方向/类别 (GPIO TYPE)",
                "pin_name": "引脚/功能名 (PIN Name)",
                "io_type": "输出类型 (Output PIN)",
                "description": "复用功能描述 (Description)",
                "power_on": "上电电平 (Power On)",
                "power_saving": "省电电平 (Power Saving)",
                "power_off": "关机电平 (Power Off)",
                "bom_ref": "封装脚位 (PIN #)",
                "remark": "备注 (Remark)",
            },
            canonical_values={
                "gpio_type": ["IN", "OUT", "SCL", "SDA", "ADC", "I/O"],
                "io_type": ["GPO_OD", "GPO_PP"],
            },
            attr_to_field={
                "gpio_type": "gpio_type",
                "elec_type": "gpio_type",
                "io_type": "io_type",
            },
        )

    if profile.c_cfg("kind") == "eswin_pinfunc" or profile.id.lower() == "eswin":
        return SeriesContract(
            series="eswin",
            required_fields=["pin_name", "gpio_type"],
            optional_fields=[
                "net_name",
                "io_type",
                "description",
                "bom_ref",
                "remark",
            ],
            field_labels={
                "pin_name": "芯片引脚 (PIN Name)",
                "gpio_type": "方向/类别 (GPIO TYPE)",
                "net_name": "原理图网络名 (Schematic Function)",
                "io_type": "输出类型 (Output PIN)",
                "description": "功能描述 (Description)",
                "bom_ref": "封装脚位 (PIN #)",
                "remark": "备注 (Remark)",
            },
            canonical_values={
                "gpio_type": ["IN", "OUT", "I/O", "SCL", "SDA", "ADC"],
                "io_type": ["GPIO_OD", "GPIO_PP"],
            },
            attr_to_field={
                "gpio_type": "gpio_type",
                "io_type": "io_type",
            },
        )

    if profile.c_cfg("kind") == "hiview_xml" or profile.id.lower() == "hiview":
        # HIVIEW：XML 引脚配置 ↔ Excel HSI 表
        #   PinIndex@Value     ↔ 「PIN #」
        #   Function@Name      ↔ 「Schematic Function」
        #   Pull@Value         ↔ 「Output PIN 设定类型」
        #   DriverCap@Value    ↔ 「Driver Cap(驱动能力)」
        #   Direction@Value    ↔ 「GPIO  TYPE(输入输出类别)」
        #   DefaultLevel@Value ↔ 「HW Initial」
        return SeriesContract(
            series="hiview",
            required_fields=["pin_index", "net_name"],
            optional_fields=[
                "pull",
                "driver_cap",
                "direction",
                "default_level",
                "description",
                "power_on",
                "power_saving",
                "power_off",
                "remark",
            ],
            field_labels={
                "pin_index": "引脚号 (PIN #)",
                "net_name": "原理图功能名 (Schematic Function)",
                "pull": "输出类型/上下拉 (Output PIN 设定类型)",
                "driver_cap": "驱动能力 (Driver Cap)",
                "direction": "方向 (GPIO TYPE 输入输出类别)",
                "default_level": "硬件默认电平 (HW Initial)",
                "description": "功能描述 (Description)",
                "power_on": "上电电平 (Power On)",
                "power_saving": "省电电平 (Power Saving)",
                "power_off": "关机电平 (Power Off)",
                "remark": "备注 (Remark)",
            },
            canonical_values={
                "pull": [
                    "PULL UP",
                    "PULL DOWN",
                    "NO PULL",
                    "PULL UP&DOWN",
                    "NOT REQUIRED",
                ],
                "driver_cap": ["4MA", "8MA", "12MA", "16MA"],
                "direction": ["INPUT", "OUTPUT", "NA"],
                "default_level": ["LOW", "HIGH", "NA"],
            },
            attr_to_field={
                "function_name": "net_name",
                "pull": "pull",
                "driver_cap": "driver_cap",
                "direction": "direction",
                "default_level": "default_level",
            },
            alt_required={"pin_index": ["pin_name", "bom_ref"]},
        )

    return SeriesContract(
        series="ntk",
        required_fields=["pin_name", "gpio_type"],
        optional_fields=[
            "chip_section",
            "net_name",
            "io_type",
            "power_on",
            "power_saving",
            "power_off",
            "description",
            "bom_ref",
            "remark",
        ],
        field_labels={
            "pin_name": "芯片引脚 (PIN Name)",
            "gpio_type": "方向/类别 (GPIO TYPE)",
            "chip_section": "备用方向列 (Chip Section)",
            "net_name": "原理图网络名 (Schematic Function)",
            "io_type": "输出类型 (Output PIN)",
            "power_on": "上电电平 (Power On)",
            "power_saving": "省电电平 (Power Saving)",
            "power_off": "关机电平 (Power Off)",
            "description": "功能描述 (Description)",
            "bom_ref": "封装脚位 (PIN #)",
            "remark": "备注 (Remark)",
        },
        canonical_values={
            "direction": ["IN", "OUT"],
            "io_type": ["HIGH", "LOW"],
            "power_on": ["HIGH", "LOW"],
        },
        attr_to_field={
            "direction": "gpio_type",
            "io_type": "io_type",
            "power_on": "power_on",
        },
        alt_required={"gpio_type": ["chip_section"]},
    )
