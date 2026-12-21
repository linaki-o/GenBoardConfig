"""Tests for Excel schema adaptation: models, fingerprints, templates, parser, LLM, resolver."""

from __future__ import annotations

from pathlib import Path

from genboardconfig.domain.excel_schema import (
    ExcelSchema,
    compute_fingerprints,
    normalize_header_text,
    series_contract,
)
from genboardconfig.domain.profiles import Profile

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def test_normalize_header_and_fingerprints_exact_vs_reordered():
    assert normalize_header_text("  GPIO   TYPE\n(输入输出) ") == "gpio type (输入输出)"
    exact1, set1 = compute_fingerprints("rtk", ["PIN #", "PIN Name", "Schematic Function", ""])
    exact2, set2 = compute_fingerprints("rtk", ["Schematic Function", "PIN #", "PIN Name"])
    exact3, set3 = compute_fingerprints("ntk", ["PIN #", "PIN Name", "Schematic Function"])
    assert exact1 != exact2
    assert set1 == set2
    assert set1 != set3


def test_series_contract_ntk_and_rtk():
    ntk = Profile.load(CONFIG_DIR / "profiles" / "ntk.yaml")
    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")

    c_ntk = series_contract(ntk)
    assert c_ntk.series == "ntk"
    assert "pin_name" in c_ntk.required_fields
    assert set(c_ntk.canonical_values["direction"]) == {"IN", "OUT"}
    assert set(c_ntk.canonical_values["io_type"]) == {"HIGH", "LOW"}
    assert set(c_ntk.canonical_values["power_on"]) == {"HIGH", "LOW"}

    c_rtk = series_contract(rtk)
    assert c_rtk.series == "rtk"
    assert {"net_name", "gpio_type"} <= set(c_rtk.required_fields)
    assert {"IN", "OUT", "SCL", "SDA", "ADC", "I/O"} <= set(c_rtk.canonical_values["gpio_type"])
    assert set(c_rtk.canonical_values["io_type"]) == {"GPO_OD", "GPO_PP"}

    c_gen = series_contract(None)
    assert c_gen.series == "generic"
    assert {"config_key", "expected_value"} <= set(c_gen.required_fields)


def test_template_store_save_and_match_exact_and_reordered(tmp_path):
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    store = ExcelTemplateStore(tmp_path)
    schema = ExcelSchema(
        series="rtk",
        sheet_name="GPIO_List",
        header_row=3,
        columns={0: "pin_name", 1: "net_name", 2: "gpio_type", 3: "io_type"},
        column_headers={0: "芯片脚位", 1: "信号名", 2: "I/O方向", 3: "驱动方式"},
        filter_field="gpio_type",
        filter_values=["IN", "OUT"],
        value_map={"io_type": {"O/D": "GPO_OD", "P/P": "GPO_PP"}},
        na_values=["UNUSED"],
    )
    saved_path = store.save(schema, name="客户X RTK")
    loaded = store.get(schema.template_id)
    assert loaded is not None
    assert loaded.name == "客户X RTK"
    assert store.get("nonexistent_id") is None
    assert saved_path.exists()

    hit = store.find_match(
        "rtk",
        [("GPIO_List", 3, ["芯片脚位", "信号名", "I/O方向", "驱动方式"])],
    )
    assert hit is not None
    assert hit.source == "template"
    assert hit.columns == {0: "pin_name", 1: "net_name", 2: "gpio_type", 3: "io_type"}
    assert hit.value_map == {"io_type": {"O/D": "GPO_OD", "P/P": "GPO_PP"}}
    assert hit.na_values == ["UNUSED"]

    hit_reordered = store.find_match(
        "rtk",
        [("IO_Sheet_V2", 5, ["驱动方式", "信号名", "芯片脚位", "I/O方向"])],
    )
    assert hit_reordered is not None
    assert hit_reordered.sheet_name == "IO_Sheet_V2"
    assert hit_reordered.header_row == 5
    assert hit_reordered.columns == {0: "io_type", 1: "net_name", 2: "pin_name", 3: "gpio_type"}


def test_template_store_ignores_corrupted_yaml(tmp_path):
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    (tmp_path / "broken.yaml").write_text(":::not valid yaml [", encoding="utf-8")
    (tmp_path / "incomplete.yaml").write_text("foo: bar\n", encoding="utf-8")
    store = ExcelTemplateStore(tmp_path)
    assert store.list_templates() == []
    assert store.find_match("rtk", [("S1", 1, ["A", "B"])]) is None


def test_template_store_handles_duplicate_and_blank_headers(tmp_path):
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    store = ExcelTemplateStore(tmp_path)
    schema = ExcelSchema(
        series="ntk",
        sheet_name="S1",
        header_row=1,
        columns={0: "pin_name", 2: "gpio_type", 3: "remark"},
        column_headers={0: "Pin", 1: "", 2: "Dir", 3: "Note", 4: "Note"},
        filter_field="gpio_type",
        filter_values=["IN", "OUT"],
    )
    store.save(schema, name="dup_headers")
    hit = store.find_match("ntk", [("S1", 1, ["Note", "Dir", "", "Pin", "Note"])])
    assert hit is not None
    assert hit.columns[3] == "pin_name"
    assert hit.columns[1] == "gpio_type"
    assert list(hit.columns.values()).count("remark") == 1


def test_excel_parser_with_custom_schema_ntk_and_merged_cells(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.reader import ExcelParser

    wb = Workbook()
    ws = wb.active
    ws.title = "Custom_IO"
    ws.append(["Title Banner"])
    ws.append(["脚位", "方向", "驱动", "上电"])
    ws.append(["PC1", "Output", "O/D", "H"])
    ws.append(["PC2", None, "P/P", "UNUSED"])
    ws.merge_cells("B3:B4")
    xlsx = tmp_path / "custom_ntk.xlsx"
    wb.save(xlsx)

    ntk = Profile.load(CONFIG_DIR / "profiles" / "ntk.yaml")
    schema = ExcelSchema(
        series="ntk",
        sheet_name="Custom_IO",
        header_row=2,
        columns={0: "pin_name", 1: "chip_section", 2: "io_type", 3: "power_on"},
        column_headers={0: "脚位", 1: "方向", 2: "驱动", 3: "上电"},
        filter_field="chip_section",
        filter_values=["OUTPUT"],
        value_map={
            "direction": {"Output": "OUT"},
            "io_type": {"O/D": "LOW", "P/P": "HIGH"},
            "power_on": {"H": "HIGH"},
        },
        na_values=["UNUSED"],
        source="manual",
    )
    res = ExcelParser(profile=ntk).parse(xlsx, schema=schema)
    assert len(res.requirements) == 2
    r1, r2 = res.requirements
    assert r1.pin_name_raw == "PC1"
    by_name1 = {a.name: a for a in r1.attributes}
    by_name2 = {a.name: a for a in r2.attributes}
    assert by_name1["direction"].normalized == "OUT"
    assert by_name1["io_type"].value == "O/D"
    assert by_name1["io_type"].normalized == "LOW"
    assert by_name1["power_on"].normalized == "HIGH"
    assert by_name2["direction"].normalized == "OUT"
    assert by_name2["power_on"].checkable is False
    assert by_name2["power_on"].value == "UNUSED"


def test_rtk_engine_consumes_normalized_nonstandard_values(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.domain.rtk import RtkEngine
    from genboardconfig.infra.cconfig.rtk_pinshare import RtkPinshareParser
    from genboardconfig.infra.excel.reader import ExcelParser

    wb = Workbook()
    ws = wb.active
    ws.title = "PIN_MAP"
    ws.append(["信号名", "类型", "输出方式"])
    ws.append(["HDMI2_HPD", "Output", "O/D"])
    xlsx = tmp_path / "custom_rtk.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    schema = ExcelSchema(
        series="rtk",
        sheet_name="PIN_MAP",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "类型", 2: "输出方式"},
        filter_field="gpio_type",
        filter_values=["OUTPUT"],
        value_map={
            "gpio_type": {"Output": "OUT"},
            "io_type": {"O/D": "GPO_OD"},
        },
        source="manual",
    )
    excel_res = ExcelParser(profile=rtk).parse(xlsx, schema=schema)
    c_text = """
//---------------------------------------------------------------------------
// Function : HDMI2_HPD
// Pinshare : 0x1000
//---------------------------------------------------------------------------
#define _PIN_C1 (_PIN_C1_GPO_OD)
typedef enum {
    _PIN_C1_GPI = 0x00,
    _PIN_C1_GPO_PP = 0x01,
    _PIN_C1_GPO_OD = 0x02,
} EnumPinshareInfoPINC1;
"""
    c_res = RtkPinshareParser().parse_text(c_text)
    results = RtkEngine(rtk, c_res.entries).check(excel_res.requirements)
    assert len(results) == 1
    assert results[0].status.value == "match"
    io_attr = results[0].attribute("io_type")
    assert io_attr is not None
    assert io_attr.expected == "O/D"


def _sample_summary():
    from genboardconfig.domain.excel_schema import ColumnSummary, SheetPreview, WorkbookSummary

    return WorkbookSummary(
        file_name="cust.xlsx",
        sheets=[
            SheetPreview(
                name="GPIO_List",
                total_rows=20,
                total_cols=3,
                preview_rows=[
                    [1, ["信号名", "方向", "驱动"]],
                    [2, ["HDMI_HPD", "Output", "O/D"]],
                ],
                columns=[
                    ColumnSummary(index=0, header="信号名", samples=["HDMI_HPD"], unique_values=["HDMI_HPD"]),
                    ColumnSummary(index=1, header="方向", samples=["Output"], unique_values=["Output", "Input"]),
                    ColumnSummary(index=2, header="驱动", samples=["O/D"], unique_values=["O/D", "P/P"]),
                ],
            )
        ],
    )


class _StubProvider:
    name = "stub"
    model_name = "stub-model"

    def __init__(self, parsed=None, error=""):
        self._parsed = parsed
        self._error = error

    def complete(self, request):
        from genboardconfig.infra.llm.provider.base import LLMResponse

        return LLMResponse(content="{}", parsed=self._parsed, error=self._error)


def test_orchestrator_infer_excel_schema_valid_and_sanitizes_hallucinations():
    from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
    from genboardconfig.infra.llm.prompt_repo import PromptRepo

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    contract = series_contract(rtk)
    provider = _StubProvider(
        parsed={
            "sheet_name": "GPIO_List",
            "header_row": 1,
            "columns": [
                {"col_index": 0, "field": "net_name", "confidence": 0.95},
                {"col_index": 1, "field": "gpio_type", "confidence": 0.9},
                {"col_index": 2, "field": "io_type", "confidence": 0.9},
                {"col_index": 99, "field": "pin_name", "confidence": 0.8},
                {"col_index": 0, "field": "made_up_field", "confidence": 0.8},
            ],
            "filter_field": "gpio_type",
            "filter_values": ["Output", "Input"],
            "value_map": {
                "gpio_type": {"Output": "OUT", "Bad": "ILLEGAL_ENUM"},
                "io_type": {"O/D": "GPO_OD", "P/P": "GPO_PP"},
            },
            "na_values": ["UNUSED"],
            "confidence": 0.91,
            "notes": "matched GPIO_List",
        }
    )
    orch = LLMOrchestrator(provider=provider, prompt_repo=PromptRepo(CONFIG_DIR))
    schema = orch.infer_excel_schema(_sample_summary(), contract)
    assert schema is not None
    assert schema.source == "llm"
    assert schema.sheet_name == "GPIO_List"
    assert schema.columns == {0: "net_name", 1: "gpio_type", 2: "io_type"}
    assert schema.value_map["gpio_type"] == {"Output": "OUT"}
    assert "Bad" not in schema.value_map["gpio_type"]
    assert schema.value_map["io_type"] == {"O/D": "GPO_OD", "P/P": "GPO_PP"}
    assert schema.na_values == ["UNUSED"]


def test_orchestrator_infer_excel_schema_error_returns_none():
    from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
    from genboardconfig.infra.llm.prompt_repo import PromptRepo

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    orch = LLMOrchestrator(provider=_StubProvider(error="timeout"), prompt_repo=PromptRepo(CONFIG_DIR))
    assert orch.infer_excel_schema(_sample_summary(), series_contract(rtk)) is None


def test_resolver_builtin_fast_path_on_real_samples(tmp_path):
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    ntk = Profile.load(CONFIG_DIR / "profiles" / "ntk.yaml")
    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)

    ntk_xlsx = next((Path(__file__).resolve().parent.parent / "samples" / "NTK").glob("*.xlsx"))
    res_ntk = resolver.resolve(ntk_xlsx, ntk, use_llm=False)
    assert res_ntk.needs_confirmation is True
    assert res_ntk.schema.source == "builtin"
    assert res_ntk.workbook_summary is not None

    rtk_xlsx = next((Path(__file__).resolve().parent.parent / "samples" / "RTK").glob("*.XLSX"))
    res_rtk = resolver.resolve(rtk_xlsx, rtk, use_llm=False)
    assert res_rtk.needs_confirmation is True
    assert res_rtk.schema.source == "builtin"
    assert res_rtk.workbook_summary is not None


def test_resolver_eswin_builtin_mapping_requires_confirmation(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    wb = Workbook()
    ws = wb.active
    ws.title = "HSI"
    ws.append(["PIN Name", "Schematic Function", "GPIO TYPE", "Output PIN"])
    ws.append(["TDI", "JTAG_TDI", "IN", ""])
    xlsx = tmp_path / "eswin.xlsx"
    wb.save(xlsx)

    eswin = Profile.load(CONFIG_DIR / "profiles" / "eswin.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)
    res = resolver.resolve(xlsx, eswin, use_llm=False)

    assert res.needs_confirmation is True
    assert res.schema.source == "builtin"
    assert res.schema.columns == {
        0: "pin_name",
        1: "net_name",
        2: "gpio_type",
        3: "io_type",
    }


def test_resolver_ignores_unknown_values_in_filtered_out_rows(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    wb = Workbook()
    ws = wb.active
    ws.title = "HSI"
    ws.append(["PIN Name", "Schematic Function", "GPIO TYPE", "Output PIN"])
    ws.append(["C1", "HDMI_HPD", "OUT", "Open-Drain Output"])
    ws.append(["C2", "UNUSED_NET", "", "WEIRD_NOISE_VALUE"])
    xlsx = tmp_path / "rtk_noise.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)
    res = resolver.resolve(xlsx, rtk, use_llm=False)
    # 无未知取值只代表无需补充值映射；列映射仍须由用户确认。
    assert res.needs_confirmation is True
    assert res.unknown_values == {}


def test_resolver_detects_unknown_value_in_active_row_and_prompts(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    wb = Workbook()
    ws = wb.active
    ws.title = "HSI"
    ws.append(["PIN Name", "Schematic Function", "GPIO TYPE", "Output PIN"])
    ws.append(["C1", "HDMI_HPD", "OUT", "O/D"])
    xlsx = tmp_path / "rtk_od.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)
    res = resolver.resolve(xlsx, rtk, use_llm=False)
    assert res.needs_confirmation is True
    assert "io_type" in res.unknown_values
    assert "O/D" in res.unknown_values["io_type"]


def test_resolver_tier_priority_manual_and_template(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore

    wb = Workbook()
    ws = wb.active
    ws.title = "Customer_IO"
    ws.append(["信号名", "方向", "驱动"])
    ws.append(["HDMI_HPD", "OUT", "O/D"])
    xlsx = tmp_path / "cust.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    store = ExcelTemplateStore(tmp_path)
    saved = ExcelSchema(
        series="rtk",
        sheet_name="Customer_IO",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "方向", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["OUT"],
        value_map={"io_type": {"O/D": "GPO_OD"}},
    )
    store.save(saved, name="cust_tpl")

    resolver = ExcelSchemaResolver(store, orchestrator=None)
    res_tpl = resolver.resolve(xlsx, rtk, use_llm=False)
    assert res_tpl.needs_confirmation is False
    assert res_tpl.schema.source == "template"

    manual = ExcelSchema(series="rtk", sheet_name="Customer_IO", header_row=1, columns={0: "net_name"}, source="manual")
    res_manual = resolver.resolve(xlsx, rtk, manual_schema=manual, use_llm=False)
    assert res_manual.needs_confirmation is False
    assert res_manual.schema.source == "manual"


def test_resolver_unknown_sheet_triggers_llm_and_confirmation(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import (
        ExcelSchemaResolver,
        count_matching_rows,
    )
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore
    from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
    from genboardconfig.infra.llm.prompt_repo import PromptRepo

    wb = Workbook()
    ws = wb.active
    ws.title = "GPIO_List"
    ws.append(["信号名", "方向", "驱动"])
    ws.append(["HDMI_HPD", "Output", "O/D"])
    xlsx = tmp_path / "new_cust.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    provider = _StubProvider(
        parsed={
            "sheet_name": "GPIO_List",
            "header_row": 1,
            "columns": [
                {"col_index": 0, "field": "net_name", "confidence": 0.95},
                {"col_index": 1, "field": "gpio_type", "confidence": 0.9},
                {"col_index": 2, "field": "io_type", "confidence": 0.9},
            ],
            "filter_field": "gpio_type",
            "filter_values": ["Output"],
            "value_map": {"gpio_type": {"Output": "OUT"}, "io_type": {"O/D": "GPO_OD"}},
            "na_values": [],
            "confidence": 0.92,
            "notes": "inferred",
        }
    )
    orch = LLMOrchestrator(provider=provider, prompt_repo=PromptRepo(CONFIG_DIR))
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=orch)
    res = resolver.resolve(xlsx, rtk, use_llm=True)
    assert res.needs_confirmation is True
    assert res.schema.source == "llm"
    assert res.schema.columns == {0: "net_name", 1: "gpio_type", 2: "io_type"}
    matched, total = count_matching_rows(xlsx, res.schema, rtk)
    assert (matched, total) == (1, 1)


def test_check_usecase_runs_with_custom_excel_schema(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.app.context import Session
    from genboardconfig.app.service_factory import build_check_usecase, build_schema_resolver
    from genboardconfig.infra.settings import load_settings

    wb = Workbook()
    ws = wb.active
    ws.title = "Custom_RTK"
    ws.append(["信号名", "类型", "驱动"])
    ws.append(["HDMI2_HPD", "Output", "O/D"])
    xlsx = tmp_path / "cust_rtk.xlsx"
    wb.save(xlsx)

    c_file = tmp_path / "PINSHARE.h"
    c_file.write_text(
        "// Function : HDMI2_HPD\n// Pinshare : 0x1000\n#define _PIN_C1 (_PIN_C1_GPO_PP)\n"
        "typedef enum { _PIN_C1_GPI = 0x00, _PIN_C1_GPO_PP = 0x01, _PIN_C1_GPO_OD = 0x02 } EnumPinshareInfoPINC1;\n",
        encoding="utf-8",
    )

    settings = load_settings()
    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    usecase = build_check_usecase(settings, profile=rtk)
    schema = ExcelSchema(
        series="rtk",
        sheet_name="Custom_RTK",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "类型", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["OUTPUT"],
        value_map={"gpio_type": {"Output": "OUT"}, "io_type": {"O/D": "GPO_OD"}},
        source="manual",
    )
    session = Session(excel_path=str(xlsx), c_path=str(c_file))
    result = usecase.run(session, use_llm=False, schema=schema)
    assert len(result.results) == 1
    assert result.results[0].status.value == "mismatch"
    assert result.extra.get("schema_source") == "manual"
    assert build_schema_resolver(settings) is not None


def test_orchestrator_infer_excel_schema_accepts_list_value_map_and_stripped_sheet_name():
    from genboardconfig.domain.excel_schema import ColumnSummary, SheetPreview, WorkbookSummary
    from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
    from genboardconfig.infra.llm.prompt_repo import PromptRepo
    from genboardconfig.infra.llm.schema import EXCEL_SCHEMA_JSON_SCHEMA

    # Ensure schema has no object-valued additionalProperties (strict OpenAI/MiniMax compatible)
    def _check_additional_props(node):
        if isinstance(node, dict):
            if "additionalProperties" in node:
                assert isinstance(node["additionalProperties"], bool)
            for v in node.values():
                _check_additional_props(v)
        elif isinstance(node, list):
            for v in node:
                _check_additional_props(v)

    _check_additional_props(EXCEL_SCHEMA_JSON_SCHEMA)

    summary = WorkbookSummary(
        file_name="ntk_custom.xlsx",
        sheets=[
            SheetPreview(
                name="NT68290 ",
                total_rows=10,
                total_cols=4,
                preview_rows=[[1, ["GPIO State Define", "In/Out", "User Set Structure", "User Define Initial State"]]],
                columns=[
                    ColumnSummary(index=0, header="GPIO State Define", samples=["PH7/SLE2_TX"], unique_values=["PH7/SLE2_TX"]),
                    ColumnSummary(index=1, header="In/Out", samples=["Output"], unique_values=["Output", "Input"]),
                    ColumnSummary(index=2, header="User Set Structure", samples=["Open Drain"], unique_values=["Open Drain", "Push pull"]),
                    ColumnSummary(index=3, header="User Define Initial State", samples=["High"], unique_values=["High", "Low"]),
                ],
            )
        ],
    )
    ntk = Profile.load(CONFIG_DIR / "profiles" / "ntk.yaml")
    provider = _StubProvider(
        parsed={
            "sheet_name": "NT68290",  # stripped trailing space
            "header_row": 1,
            "columns": [
                {"col_index": 0, "field": "pin_name", "confidence": 0.95},
                {"col_index": 1, "field": "gpio_type", "confidence": 0.95},
                {"col_index": 2, "field": "io_type", "confidence": 0.95},
                {"col_index": 3, "field": "power_on", "confidence": 0.95},
            ],
            "filter_field": "gpio_type",
            "filter_values": ["Output", "Input"],
            "value_map": [
                {"attribute": "direction", "raw_value": "Output", "canonical_value": "OUT"},
                {"attribute": "io_type", "raw_value": "Open Drain", "canonical_value": "LOW"},
            ],
            "na_values": ["X"],
            "confidence": 0.95,
            "notes": "ok",
        }
    )
    orch = LLMOrchestrator(provider=provider, prompt_repo=PromptRepo(CONFIG_DIR))
    schema = orch.infer_excel_schema(summary, series_contract(ntk))
    assert schema is not None
    assert schema.sheet_name == "NT68290 "
    assert schema.value_map == {"direction": {"Output": "OUT"}, "io_type": {"Open Drain": "LOW"}}


def test_parse_chip_pin_handles_leading_underscore_and_asterisk():
    from genboardconfig.domain.hsi import parse_chip_pin

    assert parse_chip_pin("_PH7/SLE2_TX/PSM8") == ("H", 7)
    assert parse_chip_pin("PK0*/URX5/PSM0") == ("K", 0)
    assert parse_chip_pin("PC1") == ("C", 1)


def test_resolver_prefer_llm_when_not_builtin_bypasses_saved_template(tmp_path):
    from openpyxl import Workbook
    from genboardconfig.infra.excel.schema_resolver import ExcelSchemaResolver
    from genboardconfig.infra.excel.template_store import ExcelTemplateStore
    from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
    from genboardconfig.infra.llm.prompt_repo import PromptRepo

    wb = Workbook()
    ws = wb.active
    ws.title = "CustomSheet"
    ws.append(["信号名", "类型", "驱动"])
    ws.append(["HDMI_HPD", "Output", "O/D"])
    xlsx = tmp_path / "custom.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    store = ExcelTemplateStore(tmp_path)
    saved = ExcelSchema(
        series="rtk",
        sheet_name="CustomSheet",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "类型", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["Output"],
        value_map={"gpio_type": {"Output": "OUT"}, "io_type": {"O/D": "GPO_OD"}},
    )
    store.save(saved, name="old_tpl")

    provider = _StubProvider(
        parsed={
            "sheet_name": "CustomSheet",
            "header_row": 1,
            "columns": [
                {"col_index": 0, "field": "net_name", "confidence": 0.96},
                {"col_index": 1, "field": "gpio_type", "confidence": 0.96},
                {"col_index": 2, "field": "io_type", "confidence": 0.96},
            ],
            "filter_field": "gpio_type",
            "filter_values": ["Output"],
            "value_map": [
                {"attribute": "gpio_type", "raw_value": "Output", "canonical_value": "OUT"},
                {"attribute": "io_type", "raw_value": "O/D", "canonical_value": "GPO_OD"},
            ],
            "na_values": [],
            "confidence": 0.96,
            "notes": "fresh llm",
        }
    )
    orch = LLMOrchestrator(provider=provider, prompt_repo=PromptRepo(CONFIG_DIR))
    resolver = ExcelSchemaResolver(store, orchestrator=orch)

    res = resolver.resolve(xlsx, rtk, use_llm=True, prefer_llm_when_not_builtin=True)
    assert res.schema.source == "llm"
    assert res.needs_confirmation is True
