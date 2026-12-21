"""HIVIEW 系列（XML 引脚配置）核对单测。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from genboardconfig.app.context import Session  # noqa: E402
from genboardconfig.app.service_factory import (  # noqa: E402
    build_check_usecase,
    detect_series,
    profile_for_series,
)
from genboardconfig.domain.hiview import HiviewEngine  # noqa: E402
from genboardconfig.domain.models import CheckStatus, EntryKind  # noqa: E402
from genboardconfig.domain.profiles import Profile  # noqa: E402
from genboardconfig.infra.cconfig.hiview_xml import HiviewXmlParser  # noqa: E402
from genboardconfig.infra.settings import load_settings  # noqa: E402

SAMPLE = ROOT / "samples" / "HIVIEW"

XML_TEXT = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<Chip Name="HT6315A" PinType="881A1H">
  <PinIndex Value="1">
    <Function Value="1" Name="STBY_GPIO29" />
    <Pull Value="4" />
    <DriverCap Value="0" />
    <Direction Value="0" />
    <DefaultLevel Value="3" />
  </PinIndex>
  <PinIndex Value="7">
    <Function Value="1" Name="STBY_GPIO14" />
    <Pull Value="1" />
    <DriverCap Value="0" />
    <Direction Value="1" />
    <DefaultLevel Value="0" />
  </PinIndex>
</Chip>
"""


def _profile() -> Profile:
    return Profile.load(ROOT / "config" / "profiles" / "hiview.yaml")


def _sample_files() -> tuple[Path, Path]:
    excel = next(iter(list(SAMPLE.glob("*.xlsx")) + list(SAMPLE.glob("*.XLSX"))))
    cfile = next(iter(SAMPLE.glob("*.xml")))
    return excel, cfile


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def test_parser_extracts_pin_attributes():
    """每个 PinIndex 拆成 5 条属性条目。"""
    parser = HiviewXmlParser(_profile())
    result = parser.parse_text(XML_TEXT)
    assert len(result.entries) == 10                      # 2 个引脚 × 5 个属性
    assert all(e.kind == EntryKind.HIVIEW_ATTR for e in result.entries)
    by_key = {e.key: e for e in result.entries}
    assert by_key["1#pull"].value_raw == "Not Required"
    assert by_key["1#driver_cap"].value_raw == "4mA"
    assert by_key["1#direction"].value_raw == "Input"
    assert by_key["1#default_level"].value_raw == "NA"
    assert by_key["1#function_name"].value_raw == "STBY_GPIO29"
    assert by_key["7#pull"].value_raw == "Pull Down"
    assert by_key["7#default_level"].value_raw == "Low"


def test_parser_records_pin_and_function():
    parser = HiviewXmlParser(_profile())
    result = parser.parse_text(XML_TEXT)
    entry = next(e for e in result.entries if e.key == "7#pull")
    assert entry.group == "7"                # 引脚号
    assert entry.role == "pull"              # 属性角色
    assert entry.function == "STBY_GPIO14"   # 该引脚的功能名
    assert entry.owner == "PinIndex[7]"


def test_parser_reports_invalid_xml():
    parser = HiviewXmlParser(_profile())
    result = parser.parse_text("<Chip><PinIndex Value=")
    assert result.entries == []
    assert result.warnings and "XML 解析失败" in result.warnings[0]


def test_detect_series_on_xml():
    _, cfile = _sample_files()
    assert detect_series(cfile) == "hiview"


# ---------------------------------------------------------------------------
# 核对
# ---------------------------------------------------------------------------
def _run(xml_text: str | None = None, tmp_path: Path | None = None):
    """跑一次完整核对；xml_text 非空时用临时 XML 覆盖样例。"""
    excel, cfile = _sample_files()
    settings = load_settings()
    settings.set("llm.provider", "mock")
    profile = profile_for_series(settings, "hiview")
    assert profile is not None
    if xml_text is not None:
        target = (tmp_path / "pinshare.xml")
        target.write_text(xml_text, encoding="utf-8")
        cfile = target
    uc = build_check_usecase(settings, profile)
    return uc.run(Session(excel_path=str(excel), c_path=str(cfile)), use_llm=False)


def test_end_to_end_on_sample():
    """样例：XML 的 3 个引脚全部一致，其余行不纳入核对。

    Excel 第 6 行是合并单元格的章节标题（Genreal I/O），解析阶段即被排除，
    因此参与核对的是 35 行（36 行数据 − 1 行标题）。
    """
    result = _run()
    assert result.summary.counts.get("match") == 3
    assert result.summary.counts.get("not_applicable") == 32
    assert result.summary.counts.get("mismatch", 0) == 0
    assert result.summary.excel_rows == 35


def test_comparison_ignores_case():
    """Excel「OutPut」与 XML「Output」应判为一致。"""
    result = _run()
    row = next(r for r in result.results if r.symbol == "PIN #7")
    attr = row.attribute("direction")
    assert attr.expected == "OutPut"
    assert attr.actual == "Output"
    assert attr.status == CheckStatus.MATCH.value


def test_na_values_are_not_compared():
    """Excel 标注 NA / 「/」的属性不参与判定。"""
    result = _run()
    row = next(r for r in result.results if r.symbol == "PIN #1")
    pull = row.attribute("pull")
    assert pull.expected == "/"
    assert pull.status == CheckStatus.NOT_APPLICABLE.value
    assert not pull.checkable
    level = row.attribute("default_level")
    assert level.status == CheckStatus.NOT_APPLICABLE.value


def test_mismatch_is_detected(tmp_path):
    """把 XML 的 Pull 改掉，应判为不一致。"""
    broken = XML_TEXT.replace('<Pull Value="1" />', '<Pull Value="0" />')
    result = _run(broken, tmp_path)
    assert result.summary.counts.get("mismatch") == 1
    row = next(r for r in result.results if r.symbol == "PIN #7")
    assert row.status == CheckStatus.MISMATCH.value
    assert row.attribute("pull").status == CheckStatus.MISMATCH.value
    assert "期望 Pull Down" in row.notes
    assert "实际 Pull Up" in row.notes


def test_direction_mismatch_is_detected(tmp_path):
    """把 XML 的 Direction 改掉，应判为不一致。"""
    broken = XML_TEXT.replace('<Direction Value="1" />', '<Direction Value="0" />')
    result = _run(broken, tmp_path)
    row = next(r for r in result.results if r.symbol == "PIN #7")
    assert row.attribute("direction").status == CheckStatus.MISMATCH.value


def test_function_name_mismatch_is_detected(tmp_path):
    """功能名不同应判为不一致。"""
    broken = XML_TEXT.replace('Name="STBY_GPIO14"', 'Name="OTHER_NAME"')
    result = _run(broken, tmp_path)
    row = next(r for r in result.results if r.symbol == "PIN #7")
    assert row.attribute("function_name").status == CheckStatus.MISMATCH.value


def test_pin_not_in_xml_is_skipped():
    """XML 未定义的引脚按规则不纳入核对（missing_action: skip）。"""
    result = _run()
    row = next(r for r in result.results if r.symbol == "PIN #42")
    assert row.status == CheckStatus.NOT_APPLICABLE.value
    assert "未定义" in row.notes


def test_section_header_row_is_excluded_at_parse_time():
    """章节标题行（合并单元格铺满各列）应在解析阶段就被排除，不进入结果。"""
    result = _run()
    symbols = {r.symbol for r in result.results}
    assert not any("Genreal" in s for s in symbols), symbols
    reqs = {r.pin_name_raw for r in result.requirements}
    assert "Genreal I/O" not in reqs


def test_excel_net_name_and_pin_are_mapped():
    """网络名 / 引脚列要正确映射，供界面展示。"""
    result = _run()
    req = next(r for r in result.requirements if r.row_no == 9)
    assert req.net_name == "STBY_GPIO14"       # Schematic Function
    assert req.pin_name_raw == "7"             # PIN #


def test_missing_action_report_marks_missing():
    """missing_action=report 时，XML 未定义的引脚判为「缺失」。"""
    from genboardconfig.domain.models import GPIORequirement

    profile = _profile()
    profile.c_config["missing_action"] = "report"
    entries = HiviewXmlParser(profile).parse_text(XML_TEXT).entries
    engine = HiviewEngine(profile, entries)
    req = GPIORequirement(id="r1", raw={"pin_index": "42"})
    result = engine.check([req])[0]
    assert result.status == CheckStatus.MISSING.value


def test_unknown_xml_enum_is_kept_verbatim(tmp_path):
    """档案里没登记的枚举值原样保留，便于排查而不是静默吞掉。"""
    profile = _profile()
    text = XML_TEXT.replace('<Pull Value="1" />', '<Pull Value="9" />')
    entries = HiviewXmlParser(profile).parse_text(text).entries
    pull = next(e for e in entries if e.key == "7#pull")
    assert pull.value_raw == "9"


# ---------------------------------------------------------------------------
# 档案识别：多个系列的 HSI Sheet 同名，必须按板级配置区分
# ---------------------------------------------------------------------------
def test_detect_profile_uses_board_config_not_sheet_name():
    """Sheet 名相同时，按板级配置文件选档案（否则会选错系列）。"""
    from genboardconfig.app.service_factory import detect_profile, load_profiles
    from genboardconfig.infra.settings import load_settings

    settings = load_settings()
    profiles = load_profiles(settings)
    excel, hiview_xml = _sample_files()

    # XML → HIVIEW 档案
    picked = detect_profile(str(excel), profiles, str(hiview_xml))
    assert picked is not None and picked.id == "hiview"

    # NTK 的板级配置 → NTK 档案（不能因为 Sheet 也叫 HSI 就选成 hiview）
    ntk_c = ROOT / "samples" / "NTK" / "BoardCfg.h"
    if ntk_c.exists():
        picked = detect_profile(str(excel), profiles, str(ntk_c))
        assert picked is not None and picked.id == "ntk"


def test_profiles_share_hsi_sheet_name():
    """三个系列的档案都用 HSI Sheet —— 靠板级配置区分，因此不能只按 Sheet 名选。"""
    from genboardconfig.domain.profiles import Profile

    profiles = Profile.load_dir(ROOT / "config" / "profiles")
    sheets = {p.excel_sheet for p in profiles if p.excel_sheet}
    assert len(profiles) >= 3
    assert sheets == {"HSI"}


# ---------------------------------------------------------------------------
# 默认表结构映射：按档案内置规则命中，不需要大模型推断
# ---------------------------------------------------------------------------
def test_hiview_contract_declares_six_mapping_rules():
    """HIVIEW 的语义契约按 6 条规则声明字段与取值。"""
    from genboardconfig.domain.excel_schema import series_contract

    contract = series_contract(_profile())
    assert contract.series == "hiview"
    assert contract.required_fields == ["pin_index", "net_name"]
    assert contract.attr_to_field == {
        "function_name": "net_name",
        "pull": "pull",
        "driver_cap": "driver_cap",
        "direction": "direction",
        "default_level": "default_level",
    }
    assert contract.canonical_values["pull"] == [
        "PULL UP",
        "PULL DOWN",
        "NO PULL",
        "PULL UP&DOWN",
        "NOT REQUIRED",
    ]
    assert contract.canonical_values["driver_cap"] == ["4MA", "8MA", "12MA", "16MA"]
    assert contract.canonical_values["direction"] == ["INPUT", "OUTPUT", "NA"]
    assert contract.canonical_values["default_level"] == ["LOW", "HIGH", "NA"]


def test_builtin_schema_matches_six_rules_without_llm():
    """标准版式的表应直接命中档案内置规则，不必调大模型、也不必人工确认。"""
    from genboardconfig.app.service_factory import build_schema_resolver

    excel, _cfile = _sample_files()
    settings = load_settings()
    settings.set("llm.provider", "mock")
    profile = profile_for_series(settings, "hiview")
    uc = build_check_usecase(settings, profile)
    resolver = build_schema_resolver(settings, uc.orchestrator)
    res = resolver.resolve(excel, profile, use_llm=False, prefer_llm_when_not_builtin=True)

    assert res.schema.source == "builtin"
    # 内置规则命中后同样弹出列映射确认，确保用户可核查映射
    assert res.needs_confirmation is True
    # 列号 → 字段：A=PIN #、G=Schematic Function、H=Output PIN、I=Driver Cap、
    #           J=GPIO TYPE、K=HW Initial
    assert res.schema.columns == {
        0: "pin_index",
        6: "net_name",
        7: "pull",
        8: "driver_cap",
        9: "direction",
        10: "default_level",
    }
    assert res.schema.header_row == 5


def test_all_attributes_get_values_with_builtin_mapping():
    """用内置映射解析时，每个待核对属性都取到值。"""
    from genboardconfig.app.service_factory import build_schema_resolver
    from genboardconfig.infra.excel.reader import ExcelParser

    excel, _cfile = _sample_files()
    settings = load_settings()
    settings.set("llm.provider", "mock")
    profile = profile_for_series(settings, "hiview")
    uc = build_check_usecase(settings, profile)
    res = build_schema_resolver(settings, uc.orchestrator).resolve(
        excel, profile, use_llm=False
    )
    parsed = ExcelParser(settings.column_mapping, profile=profile).parse(
        excel, schema=res.schema
    )
    req = parsed.requirements[0]
    assert req.pin_name_raw == "1"           # PIN # 仍用于「引脚」列
    values = {a.name: a.value for a in req.attributes}
    assert values["function_name"] == "STBY_GPIO29"
    assert values["driver_cap"] == "4mA"
    assert values["direction"] == "Input"
    assert values["pull"] == "/"             # NA 占位
    assert values["default_level"] == "NA"    # NA 占位


def test_schema_with_foreign_field_names_is_rejected():
    """字段命名与契约不符的表结构（如大模型用别的系列的字段名推断的）不能直接采信。"""
    from genboardconfig.domain.excel_schema import ExcelSchema, series_contract
    from genboardconfig.infra.excel.schema_resolver import _missing_contract_fields

    contract = series_contract(_profile())
    foreign = ExcelSchema(
        series="hiview",
        sheet_name="HSI",
        header_row=5,
        columns={0: "bom_ref", 6: "net_name", 7: "io_type", 9: "gpio_type"},
    )
    missing = _missing_contract_fields(foreign, contract)
    assert set(missing) == {"pull", "driver_cap", "direction", "default_level"}

    good = ExcelSchema(
        series="hiview",
        sheet_name="HSI",
        header_row=5,
        columns={
            0: "pin_index",
            6: "net_name",
            7: "pull",
            8: "driver_cap",
            9: "direction",
            10: "default_level",
        },
    )
    assert _missing_contract_fields(good, contract) == []


def test_missing_column_does_not_report_false_match():
    """列没映射上时不能判「一致」——应标为未解析。"""
    from genboardconfig.domain.hiview import HiviewEngine
    from genboardconfig.domain.models import ExpectedAttribute, GPIORequirement
    from genboardconfig.infra.cconfig.hiview_xml import HiviewXmlParser

    entries = HiviewXmlParser(_profile()).parse_text(XML_TEXT).entries
    engine = HiviewEngine(_profile(), entries)

    # 只有 net_name 映射上了（其余列未映射 → 取值为空）
    attrs = [
        ExpectedAttribute(
            name="function_name", label="原理图功能名", source_field="net_name",
            value="STBY_GPIO29", normalized="STBY_GPIO29", checkable=True, check="info",
        ),
        ExpectedAttribute(
            name="pull", label="输出类型（上下拉）", source_field="pull",
            value="", normalized="", checkable=False, check="info",
        ),
        ExpectedAttribute(
            name="driver_cap", label="驱动能力", source_field="driver_cap",
            value="", normalized="", checkable=False, check="info",
        ),
        ExpectedAttribute(
            name="direction", label="方向（输入输出类别）", source_field="direction",
            value="", normalized="", checkable=False, check="info",
        ),
    ]
    req = GPIORequirement(
        id="r1", net_name="STBY_GPIO29", raw={"pin_index": "1"}, attributes=attrs
    )
    result = engine.check([req])[0]
    assert result.status.value == "unresolved"
    assert "未取到" in result.notes
