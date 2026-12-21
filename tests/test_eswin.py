"""ESWIN 档案（PINFUNC 引脚功能表）单测。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genboardconfig.domain.eswin import EswinEngine, norm_token, pin_key  # noqa: E402
from genboardconfig.domain.models import (  # noqa: E402
    CheckStatus,
    ExpectedAttribute,
    GPIORequirement,
)
from genboardconfig.domain.profiles import Profile  # noqa: E402
from genboardconfig.infra.cconfig.eswin_pinfunc import EswinPinfuncParser  # noqa: E402

PROFILE_PATH = Path(__file__).resolve().parents[1] / "config" / "profiles" / "eswin.yaml"
REAL_DIR = Path(__file__).resolve().parents[1] / "参考PIN脚" / "ESWIN"

SAMPLE = """//TRST_N      [STB_GPIO_004]
#ifndef PIN_CFG_76
  #define PIN_CFG_76  E_PIN_CFG_76_TRST_N
#endif
typedef enum {
  E_PIN_CFG_76_GPO_NC = GPIO_NC,
  E_PIN_CFG_76_GPO_OD = GPIO_OD,
  E_PIN_CFG_76_GPO_PP = GPIO_PP,
  E_PIN_CFG_76_GPI = GPIO_I,
  E_PIN_CFG_76_TRST_N = GPIO_F1,
}E_PIN_CFG_76;

//DAC_EN      [GPIO_022]
#ifndef PIN_CFG_183
  #define PIN_CFG_183  (E_PIN_CFG_183_GPO_PP | POUT_HIGH)
#endif
typedef enum {
  E_PIN_CFG_183_GPO_NC = GPIO_NC,
  E_PIN_CFG_183_GPO_OD = GPIO_OD,
  E_PIN_CFG_183_GPO_PP = GPIO_PP,
  E_PIN_CFG_183_GPI = GPIO_I,
}E_PIN_CFG_183;
"""


def _block(net: str, gpio: str, macro: str, active: str, members: str = "") -> str:
    no = macro.rsplit("_", 1)[-1]
    return (
        f"//{net}      [{gpio}]\n"
        f"#ifndef {macro}\n"
        f"  #define {macro}  {active}\n"
        f"#endif\n"
        f"typedef enum {{\n"
        f"  E_PIN_CFG_{no}_GPO_NC = GPIO_NC,\n"
        f"  E_PIN_CFG_{no}_GPO_OD = GPIO_OD,\n"
        f"  E_PIN_CFG_{no}_GPO_PP = GPIO_PP,\n"
        f"  E_PIN_CFG_{no}_GPI = GPIO_I,\n"
        f"{members}}}E_PIN_CFG_{no};\n"
    )


def _profile() -> Profile:
    return Profile.load(PROFILE_PATH)


def _engine(text: str = SAMPLE) -> EswinEngine:
    entries = EswinPinfuncParser().parse_text(text).entries
    return EswinEngine(_profile(), entries)


def _req(
    pin_name: str,
    gpio_type: str = "",
    io_type: str = "",
    row_no: int = 6,
    req_id: str = "R0001",
    net_name: str = "",
) -> GPIORequirement:
    profile = _profile()
    attrs = [
        ExpectedAttribute(
            name="gpio_type",
            label="方向/类别",
            source_field="gpio_type",
            value=gpio_type,
            normalized=profile.map_value("gpio_type", gpio_type),
            checkable=bool(gpio_type),
            check="eswin_gpio",
        ),
        ExpectedAttribute(
            name="io_type",
            label="输出类型",
            source_field="io_type",
            value=io_type,
            normalized=profile.map_value("io_type", io_type),
            checkable=bool(io_type),
            check="eswin_gpio",
        ),
    ]
    return GPIORequirement(
        id=req_id,
        sheet="HSI",
        row_no=row_no,
        pin_name_raw=pin_name,
        net_name=net_name,
        raw={"pin_name": pin_name, "net_name": net_name},
        attributes=attrs,
    )


def _result_for(engine: EswinEngine, results, net: str):
    req = next(
        r
        for r in engine._rows
        if net in (r.pin_name_raw or "") or net in (r.net_name or "")
    )
    return next(r for r in results if r.requirement_id == req.id)


# ----------------------------------------------------------------------
def test_norm_and_pin_key():
    assert norm_token("LT-SCL") == "LTSCL"
    assert pin_key("TMS/EINT0/SPI0_DIO0") == "TMS"
    assert pin_key("  DP0_HPD ") == "DP0HPD"


def test_parser_extracts_block_and_resolves_tokens():
    result = EswinPinfuncParser().parse_text(SAMPLE)
    assert len(result.entries) == 2
    trst = next(e for e in result.entries if e.function == "TRST_N")
    assert trst.owner == "PIN_CFG_76"
    assert trst.group == "STB_GPIO_004"
    assert trst.value_raw == "E_PIN_CFG_76_TRST_N"
    assert trst.value_normalized == "GPIO_F1"
    assert trst.members == ["GPO_NC", "GPO_OD", "GPO_PP", "GPI", "TRST_N"]
    # 右值带括号与按位或：解析成 GPIO 记号 + 修饰符
    dac = next(e for e in result.entries if e.function == "DAC_EN")
    assert dac.value_normalized == "GPIO_PP|POUT_HIGH"


def test_parser_ignores_trailing_comment_on_define():
    text = _block("EE_WP", "STB_GPIO_015", "PIN_CFG_103", "E_PIN_CFG_103_GPO_OD")
    text = text.replace(
        "#define PIN_CFG_103  E_PIN_CFG_103_GPO_OD",
        "#define PIN_CFG_103  E_PIN_CFG_103_GPO_OD // E_PIN_CFG_103_STB_GPIO2",
    )
    entry = EswinPinfuncParser().parse_text(text).entries[0]
    assert entry.value_raw == "E_PIN_CFG_103_GPO_OD"
    assert entry.value_normalized == "GPIO_OD"


def test_arrow_alias_comment_separates_blocks_and_locates_ddr():
    code = _block(
        "PWM3",
        "GPIO_024",
        "PIN_CFG_4",
        "E_PIN_CFG_4_GPI",
        members="  E_PIN_CFG_4_PWM3 = GPIO_OUTPUT_F1,\n",
    ) + _block(
        "PWR_CTRL0 -> VDDQ_EN",
        "GPIO_027",
        "PIN_CFG_5",
        "(E_PIN_CFG_5_GPO_PP|POUT_HIGH)",
        members="  E_PIN_CFG_5_PWR_CTRL0 = GPIO_OUTPUT_F1,\n",
    )
    entries = EswinPinfuncParser().parse_text(code).entries

    assert len(entries) == 2
    assert entries[0].function == "PWM3"
    assert entries[1].function == "PWR_CTRL0 -> VDDQ_EN"
    assert entries[1].owner == "PIN_CFG_5"
    assert entries[1].group == "GPIO_027"

    engine = EswinEngine(_profile(), entries)
    requirements = [
        _req("PWM3/HW_MON5", net_name="TP5513", req_id="R0009", row_no=9),
        _req(
            "PWR_CTRL0",
            "OUT",
            "Push-Pull Output",
            net_name="DDR_VDDQ_EN",
            req_id="R0010",
            row_no=10,
        ),
    ]
    results = engine.check(requirements)

    assert results[0].matched_entry_ids == [entries[0].id]
    assert results[0].status == CheckStatus.MISSING  # HSI 未填 G 列，并非多区块歧义
    assert "多个代码区块" not in results[0].notes
    assert results[1].matched_entry_ids == [entries[1].id]
    assert results[1].status == CheckStatus.MATCH
    assert results[1].symbol == "GPIO_027"


def test_c_column_second_candidate_and_comma_comment_locate_aout():
    code = _block(
        "I2S_OUT_WS, using HPOUTL",
        "GPIO_019",
        "PIN_CFG_52",
        "E_PIN_CFG_52_GPIO_DIS",
        members="  E_PIN_CFG_52_GPIO_DIS = GPIO_IO_DIS,\n",
    )
    entries = EswinPinfuncParser().parse_text(code).entries
    assert len(entries) == 1
    assert entries[0].function == "I2S_OUT_WS"
    assert entries[0].group == "GPIO_019"

    engine = EswinEngine(_profile(), entries)
    req = _req(
        "DAC_HPOUTL/I2S_OUT_WS",
        "OUT",
        net_name="AOUT_L / HPOUTL",
        req_id="R0041",
        row_no=41,
    )
    res = engine.check([req])[0]

    assert res.matched_entry_ids == [entries[0].id]
    assert res.symbol == "GPIO_019"
    assert "第 2 项「I2S_OUT_WS」" in res.notes
    assert res.status == CheckStatus.AMBIGUOUS
    assert res.missing_source == ""
    assert res.attribute("gpio_type").actual == "E_PIN_CFG_52_GPIO_DIS"
    assert res.attribute("io_type").actual == "E_PIN_CFG_52_GPIO_DIS"
    assert "unknown" not in res.notes
    assert "Code 缺失信息" not in res.notes


def test_same_comment_on_distinct_pin_blocks_is_still_ambiguous():
    code = _block(
        "DUPLICATE", "GPIO_001", "PIN_CFG_101", "E_PIN_CFG_101_GPI"
    ) + _block(
        "DUPLICATE", "GPIO_002", "PIN_CFG_102", "E_PIN_CFG_102_GPI"
    )
    engine = _engine(code)

    res = engine.check([_req("DUPLICATE", "IN")])[0]

    assert res.status == CheckStatus.AMBIGUOUS
    assert res.matched_entry_ids == []
    assert "多个代码区块" in res.notes


def test_detect_series_recognizes_eswin(tmp_path):
    from genboardconfig.app.service_factory import detect_series

    path = tmp_path / "pinfunc.h"
    path.write_text(SAMPLE, encoding="utf-8")
    assert detect_series(path) == "eswin"


def test_input_expects_gpio_i():
    code = _block("TDI", "STB_GPIO_000", "PIN_CFG_79", "E_PIN_CFG_79_GPI")
    engine = _engine(code)
    results = engine.check([_req("TDI", "IN")])
    res = _result_for(engine, results, "TDI")
    assert res.status == CheckStatus.MATCH
    assert res.attribute("gpio_type").actual == "GPIO_I"


def test_input_with_output_mode_is_mismatch():
    code = _block("HDMI0_RX_CABLE_DET", "STB_GPIO_020", "PIN_CFG_86", "E_PIN_CFG_86_GPO_NC")
    engine = _engine(code)
    res = _result_for(engine, engine.check([_req("HDMI0_RX_CABLE_DET", "IN")]), "HDMI0_RX_CABLE_DET")
    assert res.status == CheckStatus.MISMATCH
    assert res.attribute("gpio_type").actual == "GPIO_NC"
    assert "GPIO_I" in res.attribute("gpio_type").notes


def test_open_drain_and_push_pull_mapping():
    od_code = _block("LED_OUT1", "STB_GPIO_010", "PIN_CFG_111", "E_PIN_CFG_111_GPO_OD")
    engine = _engine(od_code)
    res = _result_for(
        engine, engine.check([_req("LED_OUT1/PWM5/HW_MON1", "OUT", "Open-Drain Output")]), "LED_OUT1"
    )
    assert res.status == CheckStatus.MATCH

    pp_code = _block("LED_OUT0", "STB_GPIO_009", "PIN_CFG_112", "E_PIN_CFG_112_GPO_PP")
    engine = _engine(pp_code)
    res = _result_for(
        engine, engine.check([_req("LED_OUT0/PWM4/HW_MON0", "OUT", "Open-Drain Output")]), "LED_OUT0"
    )
    assert res.status == CheckStatus.MISMATCH
    assert res.attribute("io_type").status == CheckStatus.MISMATCH
    assert "GPO_OD" in res.notes


def test_bi_direction_requires_confirmation():
    code = _block("BOOT_QSPI_DIO0", "GPIO_002", "PIN_CFG_177", "E_PIN_CFG_177_GPI")
    engine = _engine(code)
    res = _result_for(
        engine, engine.check([_req("BOOT_QSPI_DIO0", "I/O: Bi-direction")]), "BOOT_QSPI_DIO0"
    )
    assert res.status == CheckStatus.AMBIGUOUS
    assert "需人工确认" in res.attribute("gpio_type").notes


def test_unmatched_function_mux_requires_confirmation():
    code = _block(
        "PWM1",
        "GPIO_025",
        "PIN_CFG_146",
        "E_PIN_CFG_146_PWM0",
        members="  E_PIN_CFG_146_PWM0 = GPIO_F1,\n",
    )
    engine = _engine(code)
    res = _result_for(
        engine, engine.check([_req("PWM1/BOOT_CFG1/HW_MON3", "OUT", "Push-Pull PWM")]), "PWM1"
    )
    assert res.status == CheckStatus.AMBIGUOUS
    assert "功能复用" in res.attribute("gpio_type").notes


def test_pwm_enum_and_output_function_gpio_are_match():
    code = _block(
        "PWM1",
        "GPIO_022",
        "PIN_CFG_2",
        "E_PIN_CFG_2_PWM1",
        members="  E_PIN_CFG_2_PWM1 = GPIO_OUTPUT_F1,\n",
    )
    engine = _engine(code)
    req = _req(
        "PWM1/BOOT_CFG1/HW_MON3",
        "OUT",
        "Push-Pull PWM",
        net_name="BL_PWM / CFG1",
    )

    res = _result_for(engine, engine.check([req]), "PWM1")

    assert res.status == CheckStatus.MATCH
    assert res.attribute("function_name").status == CheckStatus.MATCH
    assert res.attribute("function_name").actual == "PWM1"
    assert res.attribute("gpio_type").status == CheckStatus.MATCH
    assert res.attribute("io_type").status == CheckStatus.MATCH


def test_qspi_schematic_alias_and_bidirectional_function_are_match():
    code = _block(
        "BOOT_QSPI_DIO0",
        "GPIO_007",
        "PIN_CFG_16",
        "E_PIN_CFG_16_BOOT_QSPI_DIO0",
        members="  E_PIN_CFG_16_BOOT_QSPI_DIO0 = GPIO_F1,\n",
    )
    engine = _engine(code)
    req = _req(
        "BOOT_QSPI_DIO0",
        "I/O: Bi-direction",
        net_name="QSPI_DIO0",
    )

    res = _result_for(engine, engine.check([req]), "BOOT_QSPI_DIO0")

    assert res.status == CheckStatus.MATCH
    assert res.attribute("function_name").status == CheckStatus.MATCH
    assert "F 列" in res.attribute("function_name").notes
    assert res.attribute("gpio_type").status == CheckStatus.MATCH


def test_output_function_gpio_conflicts_with_input_expectation():
    code = _block(
        "PWM1",
        "GPIO_022",
        "PIN_CFG_2",
        "E_PIN_CFG_2_PWM1",
        members="  E_PIN_CFG_2_PWM1 = GPIO_OUTPUT_F1,\n",
    )
    engine = _engine(code)
    res = _result_for(engine, engine.check([_req("PWM1", "IN")]), "PWM1")

    assert res.attribute("function_name").status == CheckStatus.MATCH
    assert res.attribute("gpio_type").status == CheckStatus.MISMATCH
    assert res.status == CheckStatus.MISMATCH


def test_missing_direction_and_output_type_are_reported():
    code = _block("TDO", "STB_GPIO_001", "PIN_CFG_78", "E_PIN_CFG_78_GPO_PP")
    engine = _engine(code)
    res = _result_for(engine, engine.check([_req("TDO", "OUT")]), "TDO")
    assert res.attribute("gpio_type").status == CheckStatus.MATCH
    assert res.attribute("io_type").status == CheckStatus.MISSING
    assert res.status == CheckStatus.MISSING
    assert res.missing_source == "hsi"
    assert res.notes.startswith("HSI 缺失信息")
    assert any("HSI 缺失信息" in w and "未填写 Output PIN" in w for w in engine.warnings)

    engine = _engine(code)
    res = _result_for(engine, engine.check([_req("TDO", "")]), "TDO")
    assert res.attribute("gpio_type").status == CheckStatus.MISSING
    assert res.status == CheckStatus.MISSING
    assert res.missing_source == "hsi"


def test_excel_row_without_code_is_reported_as_missing():
    engine = _engine(_block("GS_I2C_SDA", "STB_GPIO_006", "PIN_CFG_97", "E_PIN_CFG_97_GPI"))
    results = engine.check([_req("TDI", "IN")])
    res = _result_for(engine, results, "TDI")
    assert res.status == CheckStatus.MISSING
    assert res.missing_source == "code"
    assert "Code 缺失信息" in res.notes
    assert res.matched_entry_ids == []
    assert res.requirement_id == "R0001"
    assert any("Code 缺失信息" in w and "未找到对应引脚区块" in w for w in engine.warnings)
    # 候选行里没有名称相关的行 → 不必再问模型
    assert engine.llm_items() == []


def test_missing_source_labels_reach_tables_and_reports():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from genboardconfig.domain.models import CheckResult
    from genboardconfig.infra.report.html_report import render_csv, render_html
    from genboardconfig.ui.compare_view import CompareView
    from genboardconfig.ui.models import ResultTableModel

    QApplication.instance() or QApplication([])
    engine = _engine(
        _block("TDO", "STB_GPIO_001", "PIN_CFG_78", "E_PIN_CFG_78_GPO_PP")
    )
    requirements = [
        _req("TDO", "OUT", req_id="R0001", row_no=6),
        _req("EXCEL_ONLY", "IN", req_id="R0002", row_no=7),
    ]
    results = engine.check(requirements)
    result = CheckResult(
        requirements=requirements,
        entries=engine.entries,
        results=results,
        warnings=engine.warnings,
    )

    model = ResultTableModel()
    model.set_result(result)
    assert model.data(model.index(0, 0), Qt.DisplayRole) == "HSI 缺失信息"
    assert model.data(model.index(1, 0), Qt.DisplayRole) == "Code 缺失信息"

    view = CompareView()
    view.set_result(result)
    status_col = view.left_model.columnCount() - 2
    assert view.left_model.data(view.left_model.index(0, status_col), Qt.DisplayRole) == "HSI 缺失信息"
    assert view.left_model.data(view.left_model.index(1, status_col), Qt.DisplayRole) == "Code 缺失信息"
    view.close()

    for report in (render_html(result), render_csv(result)):
        assert "HSI 缺失信息" in report
        assert "Code 缺失信息" in report


def test_hsi_nc_row_passes_with_nc_skip_label():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from genboardconfig.domain.models import CheckResult
    from genboardconfig.infra.report.html_report import render_csv, render_html
    from genboardconfig.ui.compare_view import CompareView
    from genboardconfig.ui.models import ResultTableModel

    QApplication.instance() or QApplication([])
    engine = _engine(_block("PWM0", "GPIO_021", "PIN_CFG_1", "E_PIN_CFG_1_GPI"))
    requirements = [
        _req("PWM0/BOOT_CFG2/HW_MON2", net_name="NC", req_id="R0006", row_no=6),
        _req("DP1_AUXP", net_name="N/C", req_id="R0090", row_no=90),
    ]
    results = engine.check(requirements)

    assert all(r.status == CheckStatus.MATCH for r in results)
    assert all(r.display_label == "NC跳过" for r in results)
    assert all(r.matched_entry_ids == [] for r in results)
    assert all(r.missing_source == "" for r in results)
    assert engine.warnings == []
    # NC 行确定性命中的 Code 区块不得再进入 llm_items() 误送 match_pins
    assert engine.llm_items() == []

    result = CheckResult(
        requirements=requirements,
        entries=engine.entries,
        results=results,
        warnings=engine.warnings,
    )
    model = ResultTableModel()
    model.set_result(result)
    assert model.data(model.index(0, 0), Qt.DisplayRole) == "NC跳过"

    view = CompareView()
    view.set_result(result)
    status_col = view.left_model.columnCount() - 2
    assert view.left_model.data(view.left_model.index(0, status_col), Qt.DisplayRole) == "NC跳过"
    view.close()

    for report in (render_html(result), render_csv(result)):
        assert "NC跳过" in report


def test_results_follow_excel_order_and_ignore_code_only_blocks():
    code = "".join(
        [
            _block("CODE_ONLY", "GPIO_099", "PIN_CFG_199", "E_PIN_CFG_199_GPI"),
            _block("PIN_B", "GPIO_002", "PIN_CFG_102", "E_PIN_CFG_102_GPO_PP"),
            _block("PIN_A", "GPIO_001", "PIN_CFG_101", "E_PIN_CFG_101_GPI"),
        ]
    )
    engine = _engine(code)
    requirements = [
        _req("PIN_A", "IN", row_no=20, req_id="R0020"),
        _req("EXCEL_ONLY", "IN", row_no=21, req_id="R0021"),
        _req("PIN_B", "OUT", "Open-Drain Output", row_no=22, req_id="R0022"),
    ]

    results = engine.check(requirements)

    assert [r.requirement_id for r in results] == ["R0020", "R0021", "R0022"]
    assert [r.status for r in results] == [
        CheckStatus.MATCH,
        CheckStatus.MISSING,
        CheckStatus.MISMATCH,
    ]
    assert results[1].matched_entry_ids == []
    assert all("CODE_ONLY" not in r.notes for r in results)
    assert all("CODE_ONLY" not in warning for warning in engine.warnings)


def test_each_pin_name_candidate_can_match_deterministically():
    code = _block("SPI0_DIO0", "GPIO_010", "PIN_CFG_160", "E_PIN_CFG_160_GPO_NC")
    engine = _engine(code)
    results = engine.check([_req("TMS/EINT0/SPI0_DIO0", "OUT", "Open-Drain Output")])

    assert results[0].matched_entry_ids == [engine.pin_entries[0].id]
    assert "第 3 项「SPI0_DIO0」" in results[0].notes
    assert engine.llm_items() == []


def test_llm_fallback_match_is_applied():
    code = _block("LED_A", "STB_GPIO_009", "PIN_CFG_112", "E_PIN_CFG_112_GPO_OD")
    engine = _engine(code)
    engine.check([_req("LEDR → LED_A", "OUT", "Open-Drain Output")])
    engine.apply_llm_matches({"E0000": ("R0001", 0.9, "同一引脚")})
    res = _result_for(engine, engine._results, "LED_A")
    assert res.status == CheckStatus.MATCH
    assert res.source.value == "llm"
    assert res.missing_source == ""
    assert [r.requirement_id for r in engine._results] == ["R0001"]


def test_low_confidence_llm_match_is_not_adopted():
    code = _block("LED_A", "STB_GPIO_009", "PIN_CFG_112", "E_PIN_CFG_112_GPO_OD")
    engine = _engine(code)
    engine.check([_req("LEDR → LED_A", "OUT", "Open-Drain Output")])
    engine.apply_llm_matches({"E0000": ("R0001", 0.4, "不确定")}, threshold=0.7)
    res = _result_for(engine, engine._results, "LED_A")
    assert res.status == CheckStatus.MISSING
    assert "置信度" in res.notes


def test_engine_never_proposes_writeback():
    code = _block("LED_A", "STB_GPIO_009", "PIN_CFG_112", "E_PIN_CFG_112_GPO_PP")
    engine = _engine(code)
    results = engine.check([_req("LEDR → LED_A", "OUT", "Open-Drain Output")])
    for res in results:
        assert res.proposed_change.type.value == "none"
        for attr in res.attribute_results:
            assert attr.change is None


def test_real_sample_parses_and_detects():
    headers = list(REAL_DIR.glob("*.h")) if REAL_DIR.exists() else []
    if not headers:
        return
    from genboardconfig.app.service_factory import detect_series

    assert detect_series(headers[0]) == "eswin"
    entries = EswinPinfuncParser().parse(headers[0]).entries
    assert len(entries) > 50
    assert all(e.value_normalized for e in entries)


def test_real_function_rows_and_arrow_alias_location():
    if not REAL_DIR.exists():
        return
    from genboardconfig.infra.excel.reader import ExcelParser

    excels = list(REAL_DIR.glob("*.xlsx"))
    header = REAL_DIR / "PCB_TPV_PINFUNC.h"
    if not excels or not header.exists():
        return
    profile = _profile()
    requirements = ExcelParser(profile=profile).parse(excels[0]).requirements
    entries = EswinPinfuncParser().parse(header).entries
    results = EswinEngine(profile, entries).check(requirements)
    req_by_id = {req.id: req for req in requirements}
    by_row = {req_by_id[res.requirement_id].row_no: res for res in results}

    assert by_row[7].status == CheckStatus.MATCH
    assert by_row[7].attribute("function_name").actual == "PWM1"
    assert by_row[18].status == CheckStatus.MATCH
    assert by_row[18].attribute("function_name").actual == "BOOT_QSPI_DIO0"
    assert by_row[10].status == CheckStatus.MATCH
    assert by_row[10].symbol == "GPIO_027"
    entry_by_id = {entry.id: entry for entry in entries}
    pwm3_owner = entry_by_id[by_row[9].matched_entry_ids[0]].owner
    assert pwm3_owner == "PIN_CFG_4"
    assert by_row[9].status == CheckStatus.MISSING
    assert "多个代码区块" not in by_row[9].notes
    aout_l = by_row[41]
    assert entry_by_id[aout_l.matched_entry_ids[0]].owner == "PIN_CFG_52"
    assert aout_l.symbol == "GPIO_019"
    assert "第 2 项「I2S_OUT_WS」" in aout_l.notes
    assert aout_l.status == CheckStatus.AMBIGUOUS
    assert aout_l.missing_source == ""
    assert aout_l.attribute("gpio_type").actual == "E_PIN_CFG_52_GPIO_DIS"
    assert aout_l.attribute("io_type").actual == "E_PIN_CFG_52_GPIO_DIS"
    aout_r = by_row[42]
    assert entry_by_id[aout_r.matched_entry_ids[0]].owner == "PIN_CFG_53"
    assert aout_r.symbol == "GPIO_020"
    assert aout_r.status == CheckStatus.AMBIGUOUS
    assert aout_r.missing_source == ""
    assert aout_r.attribute("gpio_type").actual == "E_PIN_CFG_53_GPIO_DIS"
    assert aout_r.attribute("io_type").actual == "E_PIN_CFG_53_GPIO_DIS"
    assert by_row[6].status == CheckStatus.MATCH
    assert by_row[6].display_label == "NC跳过"
    assert by_row[90].status == CheckStatus.MATCH
    assert by_row[90].display_label == "NC跳过"


def test_block_comment_is_attached_only_to_following_block():
    code = (
        "/* could not used if EDP AUX Logic is ON, default disable GPIO */\n"
        + _block(
            "EDP0_AUXP",
            "GPIO_050",
            "PIN_CFG_55",
            "E_PIN_CFG_55_GPIO_DIS",
            members="  E_PIN_CFG_55_GPIO_DIS = GPIO_IO_DIS,\n",
        )
        + _block(
            "EDP0_AUXN",
            "GPIO_051",
            "PIN_CFG_56",
            "E_PIN_CFG_56_GPIO_DIS",
            members="  E_PIN_CFG_56_GPIO_DIS = GPIO_IO_DIS,\n",
        )
    )
    entries = EswinPinfuncParser().parse_text(code).entries
    assert len(entries) == 2
    assert "EDP AUX Logic is ON" in entries[0].comment
    assert "注释：" in entries[0].context
    assert entries[1].comment == "EDP0_AUXN"


def test_eswin_llm_review_receives_full_c_column_and_block_comment():
    from genboardconfig.app.check_usecase import CheckUseCase

    code = (
        _block(
            "LED_OUT1",
            "GPIO_026",
            "PIN_CFG_35",
            "E_PIN_CFG_35_PWM5",
            members="  E_PIN_CFG_35_PWM5 = GPIO_OUTPUT_F2,\n",
        )
        + "/* could not used if EDP AUX Logic is ON, default disable GPIO */\n"
        + _block(
            "EDP0_AUXP",
            "GPIO_050",
            "PIN_CFG_55",
            "E_PIN_CFG_55_GPIO_DIS",
            members="  E_PIN_CFG_55_GPIO_DIS = GPIO_IO_DIS,\n",
        )
        + _block("UART0_TXD", "GPIO_028", "PIN_CFG_12", "E_PIN_CFG_12_GPI")
    )
    engine = _engine(code)
    reqs = [
        _req("LED_OUT1/PWM5/HW_MON1", "OUT", "Push-Pull PWM", net_name="LEDG → LED_G", req_id="R0036", row_no=36),
        _req("EDP0_AUXP", "I/O: Bi-direction", net_name="EDP1_AUXP", req_id="R0101", row_no=101),
        _req("UART0_TXD", "OUT", "Push-Pull Output", net_name="U0TXD", req_id="R0015", row_no=15),
    ]
    results = engine.check(reqs)

    captured = []

    class FakeOrchestrator:
        def review_functions(self, items, progress=None):
            captured.extend(items)
            return {
                "R0036": (True, 0.9, "PWM5 在 C 列可选功能内，适配 LED 调光", True, "输出兼容"),
                "R0101": (True, 0.85, "注释说明 AUX 启用时默认禁用 GPIO", True, "符合预期"),
            }

    usecase = CheckUseCase(
        None, None, None, None, None,
        orchestrator=FakeOrchestrator(),
        profile=_profile(),
    )
    usecase._llm_function_review(results, reqs, engine, lambda *a: None)

    by_id = {it["requirement_id"]: it for it in captured}
    assert set(by_id) == {"R0036", "R0101"}  # 明确的 mismatch R0015 不交给 AI
    assert by_id["R0036"]["excel_pin_name"] == "LED_OUT1/PWM5/HW_MON1"
    assert by_id["R0036"]["header_function"] == "PWM5"
    assert by_id["R0036"]["gpio_tokens"] == "GPIO_OUTPUT_F2"
    assert by_id["R0101"]["header_function"] == "GPIO_DIS"
    assert by_id["R0101"]["gpio_tokens"] == "GPIO_IO_DIS"
    assert "EDP AUX Logic is ON" in by_id["R0101"]["code_comment"]

    res_by_id = {r.requirement_id: r for r in results}
    assert res_by_id["R0036"].status == CheckStatus.MATCH
    assert res_by_id["R0101"].status == CheckStatus.MATCH
    assert res_by_id["R0015"].status == CheckStatus.MISMATCH


def test_export_excel_report_styling_and_order(tmp_path):
    from openpyxl import load_workbook

    from genboardconfig.domain.models import CheckResult
    from genboardconfig.infra.report.excel_report import export_excel

    code = _block("TDO", "STB_GPIO_001", "PIN_CFG_78", "E_PIN_CFG_78_GPO_PP")
    engine = _engine(code)
    requirements = [
        _req("PWM0", net_name="NC", req_id="R0006", row_no=6),
        _req("TDO", "OUT", req_id="R0007", row_no=7),
        _req("EXCEL_ONLY", "IN", req_id="R0008", row_no=8),
    ]
    results = engine.check(requirements)
    result = CheckResult(
        requirements=requirements,
        entries=engine.entries,
        results=results,
        warnings=engine.warnings,
        excel_path="HSI_demo.xlsx",
        c_path="PCB_TPV_PINFUNC.h",
    )
    out = tmp_path / "eswin_report.xlsx"
    export_excel(result, out)
    assert out.exists()

    wb = load_workbook(out)
    assert wb.sheetnames == ["汇总", "核对明细"]

    ws_sum = wb["汇总"]
    summary_values = {ws_sum.cell(r, 1).value: ws_sum.cell(r, 2).value for r in range(1, ws_sum.max_row + 1)}
    assert summary_values["NC跳过"] == 1
    assert summary_values["HSI 缺失信息"] == 1
    assert summary_values["Code 缺失信息"] == 1
    assert summary_values["总计"] == 3

    ws = wb["核对明细"]
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref is not None
    # 保持 Excel 原顺序
    assert [ws.cell(r, 2).value for r in range(2, 5)] == [6, 7, 8]
    assert [ws.cell(r, 3).value for r in range(2, 5)] == [
        "NC跳过",
        "HSI 缺失信息",
        "Code 缺失信息",
    ]
    # 状态列具备独立背景填充与加粗样式
    assert ws.cell(1, 1).fill.fill_type == "solid"
    assert ws.cell(2, 3).fill.start_color.rgb.endswith("ECFEFF")
    assert ws.cell(3, 3).fill.start_color.rgb.endswith("FEF3C7")
    assert ws.cell(4, 3).fill.start_color.rgb.endswith("FFEDD5")
    assert ws.cell(2, 3).font.bold is True


def test_ui_models_accept_eswin_result():
    """离屏：按 Excel 行生成的 ESWIN 结果能被明细表与并排对比视图加载。"""
    excels = list(REAL_DIR.glob("*.xlsx")) if REAL_DIR.exists() else []
    headers = list(REAL_DIR.glob("*.h")) if REAL_DIR.exists() else []
    if not excels or not headers:
        return

    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from genboardconfig.app.context import Session
    from genboardconfig.app.service_factory import build_check_usecase, profile_for_series
    from genboardconfig.infra.settings import load_settings
    from genboardconfig.ui.compare_view import CompareView
    from genboardconfig.ui.models import ResultTableModel

    QApplication.instance() or QApplication([])
    settings = load_settings()
    profile = profile_for_series(settings, "eswin")
    assert profile is not None
    usecase = build_check_usecase(settings, profile)
    session = Session(excel_path=str(excels[0]), c_path=str(headers[0]))
    result = usecase.run(session, use_llm=False)

    model = ResultTableModel()
    model.set_result(result)
    assert model.rowCount() == len(result.results)
    assert len(result.results) == len(result.requirements)
    assert [r.requirement_id for r in result.results] == [r.id for r in result.requirements]
    assert model.profile_mode is True

    view = CompareView()
    view.set_result(result)
    assert view.left_model.rowCount() == len(result.requirements)
