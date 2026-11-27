# Excel 结构自适应校验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Decouple Excel physical layout (sheet name, header row, column names/order, filter column, non-standard cell values) from NTK/RTK board-config checking via a 4-tier `ExcelSchema` adaptation layer (manual → template cache → builtin fast-path → single-shot LLM inference + confirmation dialog).

**Architecture:** Introduce `ExcelSchema` and `SeriesContract` in `domain/excel_schema.py`, persist reusable templates by header fingerprint in `config/excel_templates/*.yaml` via `infra/excel/template_store.py`, resolve schemas via `infra/excel/schema_resolver.py` (with single-shot LLM inference in `infra/llm/orchestrator.py`), feed `ExcelSchema` into `ExcelParser.parse()` (plus RTK normalized-value consumption fix), and integrate a confirmation/manual-adjustment dialog (`ui/schema_dialog.py`) into `MainWindow`.

**Tech Stack:** Python 3.11+, PySide6, openpyxl, Pydantic v2, PyYAML, pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-excel-schema-adaptation-design.md`

## Global Constraints

- Do NOT call the LLM per row; at most 1 LLM call per workbook to infer整表 `ExcelSchema`.
- Never silently adopt an unconfirmed LLM-inferred schema; first-time new structures or unknown critical values MUST set `needs_confirmation=True`.
- Never modify builtin `config/profiles/*.yaml`; store user templates in `config/excel_templates/*.yaml` (writable alongside `GenBoardConfig.exe` when packaged).
- Preserve 100% backward compatibility for existing NTK/RTK samples, CLI/headless callers (`CheckUseCase.run()` without `schema`), and all existing tests (zero extra LLM calls, no popups on standard tables).
- Keep `SettingsDialog` `profiles.<id>.row_filter` intact as part of the builtin tier; manual schema and saved templates take precedence over it.
- Keep `HsiEngine` / `RtkEngine` core judgment matrices and `PatchApplier` untouched, except wiring `RtkEngine` to prefer `attr.normalized` over raw `attr.value` while keeping raw text in `AttributeResult.expected`.

## Review Focus

1. **Corrupted or hand-edited template YAML in `config/excel_templates/`** — malformed YAML or missing required keys must be ignored safely without crashing resolution or blocking checks. (Pinned in Task 2)
2. **Duplicate or blank header cells in an Excel sheet** — repeated header strings (e.g., two `"Remark"` columns) or empty headers must not break fingerprint matching or clobber mapped columns during column-reorder rebinding. (Pinned in Task 2)
3. **LLM hallucinates invalid `sheet_name`, out-of-range `col_index`, unknown `field`, or illegal canonical value** — `infer_excel_schema` must drop/clamp invalid items and record diagnostics in `notes`, never raise `KeyError`/`IndexError`. (Pinned in Task 4)
4. **Unknown values appearing only in filtered-out rows** — unknown-value detection must inspect only rows passing the active row filter, so non-standard text in skipped rows does not trigger false-positive confirmation popups. (Pinned in Task 5)
5. **Switching Excel file or project series after setting a manual schema** — `MainWindow` must clear the cached manual `ExcelSchema` whenever the Excel path or detected/configured series changes. (Pinned in Task 7)

---

### Task 1: Domain Schema Models, Fingerprints & Series Contracts

**Files:**
- Create: `src/genboardconfig/domain/excel_schema.py`
- Test: `tests/test_excel_schema.py`

**Interfaces:**
- Consumes: `Profile` from `src/genboardconfig/domain/profiles.py`
- Produces:
  - `normalize_header_text(text: Any) -> str`
  - `compute_fingerprints(series: str, headers: list[str]) -> tuple[str, str]` (returns `(fingerprint_exact, fingerprint_set)`)
  - `ExcelSchema` dataclass (`series`, `sheet_name`, `header_row`, `columns`, `column_headers`, `filter_field`, `filter_values`, `value_map`, `na_values`, `source`, `template_id`, `fingerprint`, `confidence`, `notes`)
  - `ColumnSummary`, `SheetPreview`, `WorkbookSummary`, `SchemaResolution` dataclasses
  - `SeriesContract` dataclass (`series`, `required_fields`, `optional_fields`, `field_labels`, `canonical_values`, `attr_to_field`, property `allowed_fields: set[str]`)
  - `series_contract(profile: Profile | None) -> SeriesContract`
- [ ] **Step 1: Write failing unit tests for fingerprints and series contracts**

Create `tests/test_excel_schema.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'genboardconfig.domain.excel_schema'`

- [ ] **Step 3: Implement `src/genboardconfig/domain/excel_schema.py`**

Implement:
- `normalize_header_text(text: Any) -> str`: strip, collapse any whitespace (`\s+`) to single space, lowercase.
- `compute_fingerprints(series: str, headers: list[str]) -> tuple[str, str]`: filter non-empty normalized headers; hash `f"{series.lower()}|" + "|".join(normed)` for `exact` and `f"{series.lower()}|" + "|".join(sorted(normed))` for `set` using `hashlib.sha256(...).hexdigest()[:16]`.
- Dataclasses `ExcelSchema`, `ColumnSummary`, `SheetPreview`, `WorkbookSummary`, `SchemaResolution`, `SeriesContract` matching spec §4.1–4.2 and §4.5.
- `series_contract(profile: Profile | None) -> SeriesContract`:
  - `ntk` (or `profile.id in {"ntk", "hsi"}`): `required_fields=["pin_name", "gpio_type"]` (with `chip_section` accepted as alternate direction field via `alt_required={"gpio_type": ["chip_section"]}`), `canonical_values={"direction": ["IN", "OUT"], "io_type": ["HIGH", "LOW"], "power_on": ["HIGH", "LOW"]}`.
  - `rtk`: `required_fields=["net_name", "gpio_type"]`, `canonical_values={"gpio_type": ["IN", "OUT", "SCL", "SDA", "ADC", "I/O"], "io_type": ["GPO_OD", "GPO_PP"]}`.
  - `generic`: `required_fields=["config_key", "expected_value"]`, `canonical_values={}`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/domain/excel_schema.py` and `tests/test_excel_schema.py`.

---

### Task 2: Excel Template Store & Packaging Config

**Files:**
- Create: `src/genboardconfig/infra/excel/template_store.py`
- Create: `config/excel_templates/.gitkeep`
- Modify: `tools/build_exe.py:33-41`
- Test: `tests/test_excel_schema.py`

**Interfaces:**
- Consumes: `ExcelSchema`, `compute_fingerprints`, `normalize_header_text` from `domain/excel_schema.py`
- Produces:
  - `ExcelTemplate` dataclass (serializable YAML representation)
  - `ExcelTemplateStore(directory: Path)`:
    - `list_templates(series: str | None = None) -> list[ExcelTemplate]`
    - `save(schema: ExcelSchema, name: str = "") -> Path`
    - `find_match(series: str, sheet_candidates: list[tuple[str, int, list[str]]]) -> ExcelSchema | None` (each candidate is `(sheet_name, header_row_1based, raw_headers)`)

- [ ] **Step 1: Write failing tests for template persistence, exact/reordered matching, corrupted YAML, and duplicate headers**

Append to `tests/test_excel_schema.py`:

```python
from genboardconfig.infra.excel.template_store import ExcelTemplateStore


def test_template_store_save_and_match_exact_and_reordered(tmp_path):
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
    assert saved_path.exists()

    # Exact match
    hit = store.find_match(
        "rtk",
        [("GPIO_List", 3, ["芯片脚位", "信号名", "I/O方向", "驱动方式"])],
    )
    assert hit is not None
    assert hit.source == "template"
    assert hit.columns == {0: "pin_name", 1: "net_name", 2: "gpio_type", 3: "io_type"}
    assert hit.value_map == {"io_type": {"O/D": "GPO_OD", "P/P": "GPO_PP"}}
    assert hit.na_values == ["UNUSED"]

    # Reordered columns + renamed sheet
    hit_reordered = store.find_match(
        "rtk",
        [("IO_Sheet_V2", 5, ["驱动方式", "信号名", "芯片脚位", "I/O方向"])],
    )
    assert hit_reordered is not None
    assert hit_reordered.sheet_name == "IO_Sheet_V2"
    assert hit_reordered.header_row == 5
    assert hit_reordered.columns == {0: "io_type", 1: "net_name", 2: "pin_name", 3: "gpio_type"}


def test_template_store_ignores_corrupted_yaml(tmp_path):
    (tmp_path / "broken.yaml").write_text(":::not valid yaml [", encoding="utf-8")
    (tmp_path / "incomplete.yaml").write_text("foo: bar\n", encoding="utf-8")
    store = ExcelTemplateStore(tmp_path)
    assert store.list_templates() == []
    assert store.find_match("rtk", [("S1", 1, ["A", "B"])]) is None


def test_template_store_handles_duplicate_and_blank_headers(tmp_path):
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
    # Only one of the duplicate "Note" columns is bound to remark
    assert list(hit.columns.values()).count("remark") == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'genboardconfig.infra.excel.template_store'`

- [ ] **Step 3: Implement `ExcelTemplateStore` and update `tools/build_exe.py`**

- Implement `src/genboardconfig/infra/excel/template_store.py`:
  - `save()` computes `fingerprint_exact` & `fingerprint_set` from `schema.column_headers`, builds `header_to_field` (only mapped columns), generates stable `template_id` (reusing `schema.template_id` if already set so incremental updates overwrite in place), and writes YAML per spec §4.3.
  - `list_templates()` safely skips unreadable/malformed YAML files or dicts missing `series` / `fingerprint_set`.
  - `find_match()` scans all candidates in two passes: pass 1 matches `fingerprint_exact` (preserving original column indices when column count/headers align, else rebinding by normalized header), pass 2 matches `fingerprint_set` (rebinding each `header_to_field` entry to the first unmatched column with that normalized header so duplicate headers never bind twice).
- Create `config/excel_templates/.gitkeep`.
- Add `"excel_templates"` to `CONFIG_ITEMS` in `tools/build_exe.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/infra/excel/template_store.py`, `config/excel_templates/.gitkeep`, `tools/build_exe.py`, and `tests/test_excel_schema.py`.

---

### Task 3: `ExcelParser` Schema Support, Merged-Cell Expansion & RTK Normalization Wiring

**Files:**
- Modify: `src/genboardconfig/infra/excel/reader.py`
- Modify: `src/genboardconfig/domain/rtk.py:181-335`
- Test: `tests/test_excel_schema.py`, `tests/test_rtk.py`, `tests/test_hsi.py`, `tests/test_parsers.py`

**Interfaces:**
- Consumes: `ExcelSchema` from `domain/excel_schema.py`
- Produces:
  - `ExcelParser.parse(self, path: str | Path, sheet: str | None = None, schema: ExcelSchema | None = None) -> ExcelParseResult`
  - `expand_merged_rows(ws) -> list[tuple[Any, ...]]` helper in `infra/excel/reader.py` (also reusable by Task 5)

- [ ] **Step 1: Write failing tests for schema-driven parsing, merged cells, filter-field override, NA values, and RTK normalized values**

Append to `tests/test_excel_schema.py`:

```python
from openpyxl import Workbook
from genboardconfig.domain.rtk import RtkEngine
from genboardconfig.infra.cconfig.rtk_pinshare import RtkPinshareParser
from genboardconfig.infra.excel.reader import ExcelParser


def test_excel_parser_with_custom_schema_ntk_and_merged_cells(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Custom_IO"
    ws.append(["Title Banner"])
    ws.append(["脚位", "方向", "驱动", "上电"])
    ws.append(["PC1", "Output", "O/D", "H"])
    ws.append(["PC2", None, "P/P", "UNUSED"])
    ws.merge_cells("B3:B4")  # PC2 inherits "Output" from merged cell B3:B4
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
    assert r1.attr("direction").normalized == "OUT"
    assert r1.attr("io_type").value == "O/D"
    assert r1.attr("io_type").normalized == "LOW"
    assert r1.attr("power_on").normalized == "HIGH"
    # PC2 inherited merged direction and treated UNUSED as NA
    assert r2.attr("direction").normalized == "OUT"
    assert r2.attr("power_on").checkable is False
    assert r2.attr("power_on").value == "UNUSED"


def test_rtk_engine_consumes_normalized_nonstandard_values(tmp_path):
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
    # Raw Excel values remain preserved for UI display
    io_attr = results[0].attribute("io_type")
    assert io_attr is not None
    assert io_attr.expected == "O/D"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: FAIL (`ExcelParser.parse()` unexpected keyword argument `schema`)

- [ ] **Step 3: Implement `ExcelParser` schema support & `RtkEngine` normalization wiring**

- In `src/genboardconfig/infra/excel/reader.py`:
  - Add `expand_merged_rows(ws) -> list[tuple[Any, ...]]`: materialize `ws.iter_rows(values_only=True)` into mutable lists and, for each `ws.merged_cells.ranges`, copy the top-left cell value into any empty cells within that range.
  - Update `ExcelParser.parse(self, path, sheet=None, schema: ExcelSchema | None = None)`:
    - When `schema` is provided: locate `wb[schema.sheet_name]`, use `schema.header_row` (1-based) and `schema.columns`, apply `schema.filter_field` / `schema.filter_values` (matching uppercase raw OR mapped value), set `self._field_override[profile.filter_field] = schema.filter_field` whenever `profile` exists and `schema.filter_field` differs from `profile.filter_field`, and pass active `schema` into `_apply_profile`.
    - In `_apply_profile()`:
      - Merge `schema.na_values` with `profile.na_values` for `is_na`.
      - Look up `value_map` by checking `schema.value_map` first then `profile.value_map`, trying both `spec.name` and `spec.from_field` (case-insensitive key match), so both NTK (`direction` / `io_type` / `power_on`) and RTK (`elec_type` ↔ `gpio_type`, `io_type`) normalize cleanly.
    - When `schema` is `None`: keep existing behavior intact (also using `expand_merged_rows(ws)` safely).
- In `src/genboardconfig/domain/rtk.py`:
  - Add helper `_attr_norm(self, req: GPIORequirement, field_name: str) -> str` returning `(attr.normalized or attr.value).strip()`.
  - Update `_expected_gpio`, `_check_electrical`, `_check_io_type`, and `gpio_category` to use normalized values (`OUT`, `IN`, `SCL`, `SDA`, `ADC`, `GPO_OD`, `GPO_PP`) when making decisions, while keeping `expected=raw_value` on `AttributeResult` for UI display. If `io_type` normalized value is already in `self.generic_gpio` (e.g. `GPO_OD`/`GPO_PP`), use it directly without requiring a second lookup in `self.expected_io`.

- [ ] **Step 4: Run new and existing tests**

Run: `python -m pytest tests/test_excel_schema.py tests/test_rtk.py tests/test_hsi.py tests/test_parsers.py -v`
Expected: ALL PASS

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/infra/excel/reader.py`, `src/genboardconfig/domain/rtk.py`, and `tests/test_excel_schema.py`.

---

### Task 4: LLM Single-Shot Excel Schema Inference

**Files:**
- Create: `config/prompts/infer_excel_schema.md`
- Modify: `src/genboardconfig/infra/llm/schema.py`
- Modify: `src/genboardconfig/infra/llm/orchestrator.py`
- Modify: `src/genboardconfig/infra/llm/provider/mock.py`
- Test: `tests/test_excel_schema.py`

**Interfaces:**
- Consumes: `WorkbookSummary`, `SeriesContract`, `ExcelSchema` from `domain/excel_schema.py`
- Produces:
  - `LlmExcelSchemaResponse`, `EXCEL_SCHEMA_JSON_SCHEMA` in `infra/llm/schema.py`
  - `LLMOrchestrator.infer_excel_schema(self, summary: WorkbookSummary, contract: SeriesContract, unknown_values: dict[str, list[str]] | None = None) -> ExcelSchema | None`

- [ ] **Step 1: Write failing tests for LLM schema inference, hallucination sanitization, and error fallback**

Append to `tests/test_excel_schema.py`:

```python
from genboardconfig.domain.excel_schema import ColumnSummary, SheetPreview, WorkbookSummary
from genboardconfig.infra.llm.orchestrator import LLMOrchestrator
from genboardconfig.infra.llm.prompt_repo import PromptRepo
from genboardconfig.infra.llm.provider.base import LLMProvider, LLMRequest, LLMResponse


class _StubProvider(LLMProvider):
    name = "stub"

    def __init__(self, parsed=None, error=""):
        self._parsed = parsed
        self._error = error

    def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(content="{}", parsed=self._parsed, error=self._error)


def _sample_summary() -> WorkbookSummary:
    return WorkbookSummary(
        file_name="cust.xlsx",
        sheets=[
            SheetPreview(
                name="GPIO_List",
                total_rows=20,
                total_cols=3,
                preview_rows=[[1, ["信号名", "方向", "驱动"]], [2, ["HDMI_HPD", "Output", "O/D"]]],
                columns=[
                    ColumnSummary(index=0, header="信号名", samples=["HDMI_HPD"], unique_values=["HDMI_HPD"]),
                    ColumnSummary(index=1, header="方向", samples=["Output"], unique_values=["Output", "Input"]),
                    ColumnSummary(index=2, header="驱动", samples=["O/D"], unique_values=["O/D", "P/P"]),
                ],
            )
        ],
    )


def test_orchestrator_infer_excel_schema_valid_and_sanitizes_hallucinations():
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
                {"col_index": 99, "field": "pin_name", "confidence": 0.8},        # out-of-range col
                {"col_index": 0, "field": "made_up_field", "confidence": 0.8},    # illegal field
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
    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    orch = LLMOrchestrator(provider=_StubProvider(error="timeout"), prompt_repo=PromptRepo(CONFIG_DIR))
    assert orch.infer_excel_schema(_sample_summary(), series_contract(rtk)) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_excel_schema.py -k infer_excel_schema -v`
Expected: FAIL (`LLMOrchestrator` has no attribute `infer_excel_schema`)

- [ ] **Step 3: Implement schema, prompt, orchestrator method, and `MockProvider` support**

- Add `LlmExcelSchemaColumn`, `LlmExcelSchemaResponse`, `EXCEL_SCHEMA_JSON_SCHEMA` to `src/genboardconfig/infra/llm/schema.py` matching spec §4.5.
- Create `config/prompts/infer_excel_schema.md` instructing the model to identify `sheet_name`, `header_row` (1-based), `columns`, `filter_field`, `filter_values`, `value_map` (strictly using canonical values from `contract`), `na_values`, `confidence`, and `notes`.
- Add `LLMOrchestrator.infer_excel_schema()` in `src/genboardconfig/infra/llm/orchestrator.py`:
  - Serialize `WorkbookSummary` + `SeriesContract` (+ optional `unknown_values`), mask via `self.masker.mask()`, call `self.provider.complete()` with `EXCEL_SCHEMA_JSON_SCHEMA`.
  - Validate with `LlmExcelSchemaResponse.model_validate()`, then sanitize:
    - Verify `sheet_name` exists in `summary.sheets` (if not, return `None`).
    - Clamp/drop `col_index` outside `[0, sheet.total_cols)` and `field` outside `contract.allowed_fields`.
    - Drop any `value_map` entry whose target canonical value is not in `contract.canonical_values[attr]` (when canonical values are defined for that attr), recording dropped items in `schema.notes`.
  - Populate `column_headers` from the matched sheet preview and return `ExcelSchema(source="llm", ...)`.
- Update `MockProvider.complete()` in `src/genboardconfig/infra/llm/provider/mock.py` to recognize `infer_excel_schema` payloads and return a simple heuristic JSON response.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

Commit `config/prompts/infer_excel_schema.md`, `src/genboardconfig/infra/llm/schema.py`, `src/genboardconfig/infra/llm/orchestrator.py`, `src/genboardconfig/infra/llm/provider/mock.py`, and `tests/test_excel_schema.py`.

---

### Task 5: Workbook Summarizer & 4-Tier Schema Resolver

**Files:**
- Create: `src/genboardconfig/infra/excel/schema_resolver.py`
- Test: `tests/test_excel_schema.py`

**Interfaces:**
- Consumes: `domain/excel_schema.py`, `infra/excel/template_store.py`, `infra/excel/reader.py` (`ColumnMapper`, `expand_merged_rows`), `infra/llm/orchestrator.py` (`infer_excel_schema`)
- Produces:
  - `summarize_workbook(path: str | Path, max_preview_rows: int = 15, max_unique_values: int = 30) -> WorkbookSummary`
  - `preview_sheet_at_header(path: str | Path, sheet_name: str, header_row: int, max_unique_values: int = 30) -> SheetPreview` (used by GUI when user changes sheet/header row)
  - `count_matching_rows(path: str | Path, schema: ExcelSchema, profile: Profile | None) -> tuple[int, int]` (returns `(matched_rows, total_data_rows)` for dialog live preview)
  - `ExcelSchemaResolver(template_store: ExcelTemplateStore, orchestrator: LLMOrchestrator | None = None)`:
    - `resolve(self, excel_path: str | Path, profile: Profile | None, manual_schema: ExcelSchema | None = None, use_llm: bool = True, force_llm: bool = False) -> SchemaResolution`

- [ ] **Step 1: Write failing tests for all 4 tiers, unknown-value scoping, generic multi-sheet bypass, and offline fallback**

Append to `tests/test_excel_schema.py`:

```python
from genboardconfig.infra.excel.schema_resolver import (
    ExcelSchemaResolver,
    count_matching_rows,
    summarize_workbook,
)


def test_resolver_builtin_fast_path_on_real_samples(tmp_path):
    ntk = Profile.load(CONFIG_DIR / "profiles" / "ntk.yaml")
    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)

    ntk_xlsx = next((Path(__file__).resolve().parent.parent / "samples" / "NTK").glob("*.xlsx"))
    res_ntk = resolver.resolve(ntk_xlsx, ntk, use_llm=False)
    assert res_ntk.needs_confirmation is False
    assert res_ntk.schema.source == "builtin"

    rtk_xlsx = next((Path(__file__).resolve().parent.parent / "samples" / "RTK").glob("*.XLSX"))
    res_rtk = resolver.resolve(rtk_xlsx, rtk, use_llm=False)
    assert res_rtk.needs_confirmation is False
    assert res_rtk.schema.source == "builtin"


def test_resolver_ignores_unknown_values_in_filtered_out_rows(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "HSI"
    ws.append(["PIN Name", "Schematic Function", "GPIO TYPE", "Output PIN"])
    ws.append(["C1", "HDMI_HPD", "OUT", "Open-Drain Output"])
    ws.append(["C2", "UNUSED_NET", "", "WEIRD_NOISE_VALUE"])  # filtered out (G col empty)
    xlsx = tmp_path / "rtk_noise.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    resolver = ExcelSchemaResolver(ExcelTemplateStore(tmp_path), orchestrator=None)
    res = resolver.resolve(xlsx, rtk, use_llm=False)
    assert res.needs_confirmation is False
    assert res.unknown_values == {}


def test_resolver_detects_unknown_value_in_active_row_and_prompts(tmp_path):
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_excel_schema.py -k resolver -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'genboardconfig.infra.excel.schema_resolver'`)

- [ ] **Step 3: Implement `src/genboardconfig/infra/excel/schema_resolver.py`**

Implement:
- `summarize_workbook()`, `preview_sheet_at_header()`, `count_matching_rows()` using `expand_merged_rows()` and capping preview rows (15), cell length (80), and unique values (30).
- `_find_unknown_values(rows, header_row, schema, profile, contract) -> dict[str, list[str]]`:
  - First filter data rows using `schema.filter_field` & `schema.filter_values` (matching uppercase raw or mapped value).
  - For each kept row and each attribute in `contract.canonical_values`, check non-empty values not in combined `na_values`; if not in combined `value_map` (case-insensitive) and not already a canonical value, add to `unknown_values[attr]`.
- `ExcelSchemaResolver.resolve()`:
  1. If `manual_schema` is provided and not `force_llm`: return `SchemaResolution(manual_schema, needs_confirmation=False)`.
  2. If not `force_llm`: build candidate header rows (first 20 rows of each sheet) and check `template_store.find_match()`; if hit, run `_find_unknown_values()` — if empty, return `needs_confirmation=False`; if non-empty, optionally call `orchestrator.infer_excel_schema(..., unknown_values=unknown)` to fill missing value mappings and return `needs_confirmation=True`.
  3. If not `force_llm`: try builtin `Profile` fast-path (for `generic` mode with multiple sheets, return `SchemaResolution` with `sheet_name=""`, `source="builtin"`, `needs_confirmation=False` so `ExcelParser` runs multi-sheet generic logic). For profiled mode, check `match_sheet`, `_locate_header` (first 20 rows), required fields (respecting NTK `chip_section` fallback when `gpio_type` is empty), and `_find_unknown_values()`; if all pass, return `needs_confirmation=False`.
  4. Tier 4: if `use_llm` and `orchestrator` is configured (and not `MockProvider` unless explicitly testing), call `orchestrator.infer_excel_schema(summary, contract)`; else build heuristic candidate schema by scoring all sheets/rows with `ColumnMapper`. Always return `needs_confirmation=True` with `reason` and `workbook_summary`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/infra/excel/schema_resolver.py` and `tests/test_excel_schema.py`.

---

### Task 6: `CheckUseCase` & `service_factory` Integration

**Files:**
- Modify: `src/genboardconfig/app/check_usecase.py:59-121`
- Modify: `src/genboardconfig/app/service_factory.py`
- Test: `tests/test_excel_schema.py`

**Interfaces:**
- Consumes: `ExcelSchema`, `ExcelTemplateStore`, `ExcelSchemaResolver`
- Produces:
  - `CheckUseCase.run(self, session: Session, progress: ProgressFn | None = None, use_llm: bool = True, schema: ExcelSchema | None = None) -> CheckResult`
  - `build_schema_resolver(settings: Settings, orchestrator: LLMOrchestrator | None = None) -> ExcelSchemaResolver` in `app/service_factory.py`

- [ ] **Step 1: Write failing end-to-end test for `CheckUseCase.run(..., schema=...)`**

Append to `tests/test_excel_schema.py`:

```python
from genboardconfig.app.context import Session
from genboardconfig.app.service_factory import build_check_usecase, build_schema_resolver
from genboardconfig.infra.settings import load_settings


def test_check_usecase_runs_with_custom_excel_schema(tmp_path):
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
    assert build_schema_resolver(settings) is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_excel_schema.py::test_check_usecase_runs_with_custom_excel_schema -v`
Expected: FAIL (`CheckUseCase.run()` got unexpected keyword argument `schema`)

- [ ] **Step 3: Wire `schema` into `CheckUseCase.run` and add `build_schema_resolver`**

- In `src/genboardconfig/app/check_usecase.py`:
  - Add `schema: ExcelSchema | None = None` to `CheckUseCase.run()`.
  - Pass `schema=schema` (when `schema` has a non-empty `sheet_name`) to `self.excel_parser.parse(session.excel_path, schema=schema)`.
  - Record `extra["schema_source"] = schema.source` and `extra["template_id"] = schema.template_id` in `CheckResult.extra` when `schema` is provided.
- In `src/genboardconfig/app/service_factory.py`:
  - Add `build_schema_resolver(settings: Settings, orchestrator: LLMOrchestrator | None = None) -> ExcelSchemaResolver` pointing `ExcelTemplateStore` to `Path(settings.config_dir) / "excel_templates"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_excel_schema.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/app/check_usecase.py`, `src/genboardconfig/app/service_factory.py`, and `tests/test_excel_schema.py`.

---

### Task 7: GUI `ExcelSchemaDialog` & `MainWindow` Integration

**Files:**
- Create: `src/genboardconfig/ui/schema_dialog.py`
- Modify: `src/genboardconfig/ui/main_window.py`
- Test: `tests/test_ui_schema_dialog.py`

**Interfaces:**
- Consumes: `ExcelSchema`, `SchemaResolution`, `SeriesContract`, `ExcelSchemaResolver`, `preview_sheet_at_header`, `count_matching_rows`, `build_schema_resolver`
- Produces:
  - `ExcelSchemaDialog(QDialog)`:
    - `__init__(self, excel_path: str, resolution: SchemaResolution, contract: SeriesContract, profile: Profile | None, re_infer_fn: Callable[[], SchemaResolution] | None = None, parent=None)`
    - `result_schema() -> ExcelSchema`
    - `should_save_template() -> bool`
    - `template_name() -> str`
  - `MainWindow`:
    - Topbar button `self.btn_schema`（「表结构映射」）
    - `self._manual_schema: ExcelSchema | None` cleared on Excel path or series change
    - Two-phase `_start_check()`: resolve schema in `Worker` → if `needs_confirmation`, open `ExcelSchemaDialog` on main thread → save template if checked → run `CheckUseCase.run(..., schema=confirmed)` in `Worker`.

- [ ] **Step 1: Write failing offscreen Qt tests for `ExcelSchemaDialog` and `MainWindow` manual-schema reset**

Create `tests/test_ui_schema_dialog.py`:

```python
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from genboardconfig.domain.excel_schema import ExcelSchema, SchemaResolution, series_contract
from genboardconfig.domain.profiles import Profile
from genboardconfig.infra.excel.schema_resolver import summarize_workbook
from genboardconfig.ui.main_window import MainWindow
from genboardconfig.ui.schema_dialog import ExcelSchemaDialog

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _app():
    return QApplication.instance() or QApplication([])


def test_schema_dialog_builds_schema_with_na_and_value_map(tmp_path):
    _app()
    wb = Workbook()
    ws = wb.active
    ws.title = "GPIO_List"
    ws.append(["信号名", "方向", "驱动"])
    ws.append(["HDMI_HPD", "OUT", "O/D"])
    ws.append(["NC_PIN", "OUT", "UNUSED"])
    xlsx = tmp_path / "dlg.xlsx"
    wb.save(xlsx)

    rtk = Profile.load(CONFIG_DIR / "profiles" / "rtk.yaml")
    contract = series_contract(rtk)
    schema = ExcelSchema(
        series="rtk",
        sheet_name="GPIO_List",
        header_row=1,
        columns={0: "net_name", 1: "gpio_type", 2: "io_type"},
        column_headers={0: "信号名", 1: "方向", 2: "驱动"},
        filter_field="gpio_type",
        filter_values=["OUT"],
        value_map={"io_type": {"O/D": "GPO_OD"}},
        source="llm",
    )
    resolution = SchemaResolution(
        schema=schema,
        needs_confirmation=True,
        reason="发现未知取值",
        unknown_values={"io_type": ["O/D", "UNUSED"]},
        workbook_summary=summarize_workbook(xlsx),
    )
    dlg = ExcelSchemaDialog(str(xlsx), resolution, contract, rtk)
    out = dlg.result_schema()
    assert out.sheet_name == "GPIO_List"
    assert out.columns == {0: "net_name", 1: "gpio_type", 2: "io_type"}
    assert out.value_map["io_type"]["O/D"] == "GPO_OD"
    assert dlg.should_save_template() is True
    dlg.close()


def test_main_window_clears_manual_schema_on_file_or_series_change():
    _app()
    win = MainWindow()
    assert hasattr(win, "btn_schema")
    win._manual_schema = ExcelSchema(series="rtk", sheet_name="S1", header_row=1, source="manual")
    win.excel_edit.setText("a.xlsx")
    win._on_excel_changed()
    assert win._manual_schema is None
    win.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ui_schema_dialog.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'genboardconfig.ui.schema_dialog'`)

- [ ] **Step 3: Implement `src/genboardconfig/ui/schema_dialog.py` and integrate into `src/genboardconfig/ui/main_window.py`**

- Implement `ExcelSchemaDialog` per spec §4.7:
  - Header bar: source badge, reason label,「重新用 LLM 识别」button (calls `re_infer_fn` when provided and reloads controls).
  - Sheet selector (`QComboBox`) + header row (`QSpinBox`, 1-based); changing either calls `preview_sheet_at_header()` and rebuilds column table, filter checkboxes, and row count.
  - Column mapping table (`QTableWidget`): `列 | 原始表头 | 样例值 | 映射字段` with `QComboBox` per row (`(忽略)` + contract fields).
  - Filter section: filter field `QComboBox` + horizontal flow/grid of `QCheckBox` for unique values in that column.
  - Non-standard value mapping table: rows for unknown values + existing `schema.value_map` / `schema.na_values`; target combo offers canonical values for that attribute + `忽略 (NA)`.
  - Footer: live `预计参与核对：X / Y 行` label (from `count_matching_rows`), `记住此表结构模板` checkbox (default checked when `needs_confirmation=True`), template name `QLineEdit`, Cancel / Confirm buttons.
- Update `src/genboardconfig/ui/main_window.py`:
  - Add `self.btn_schema = QPushButton("表结构映射")` in `_build_topbar()`, enabled when `excel_edit` and `c_edit` are set and `self.worker is None`.
  - Add `self._manual_schema: ExcelSchema | None = None` and `_on_excel_changed()` helper; clear `self._manual_schema` in `_pick_excel()` and whenever `_detect_profile()` switches series.
  - Clicking `btn_schema` resolves current schema (without forcing LLM unless user clicks「重新用 LLM 识别」inside dialog), opens `ExcelSchemaDialog`, and on accept saves template (if checked) and stores `self._manual_schema`.
  - Update `_start_check()`:
    - Phase 1 (background `Worker`): run `resolver.resolve(excel_path, self.profile, manual_schema=self._manual_schema, use_llm=use_llm)`.
    - If `resolution.needs_confirmation` is `True`: open `ExcelSchemaDialog` on main thread; if cancelled, stop; if accepted, optionally save template and proceed with confirmed `ExcelSchema`.
    - Phase 2 (background `Worker`): run `self.check_usecase.run(self.session, progress=progress, use_llm=use_llm, schema=active_schema)`.

- [ ] **Step 4: Run full test suite**

Run: `python -m pytest tests -v`
Expected: ALL PASS (existing tests + all new schema and UI tests)

- [ ] **Step 5: Commit**

Commit `src/genboardconfig/ui/schema_dialog.py`, `src/genboardconfig/ui/main_window.py`, and `tests/test_ui_schema_dialog.py`.
