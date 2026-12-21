"""Excel 结构四级解析器与轻量工作簿摘要。

解析优先级：
1. 本次手动配置（manual_schema）
2. 本地模板缓存（config/excel_templates/*.yaml）
3. 内置档案规则快路径（ntk.yaml / rtk.yaml）
4. LLM 单次整表推断（离线或未配置时降级为规则初猜）→ 需弹窗确认
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ...domain.excel_schema import (
    ColumnSummary,
    ExcelSchema,
    SchemaResolution,
    SeriesContract,
    SheetPreview,
    WorkbookSummary,
    series_contract,
)
from ...domain.normalize import clean_text
from ...domain.profiles import Profile
from ..llm.orchestrator import LLMOrchestrator
from .reader import ColumnMapper, ExcelParser, expand_merged_rows
from .template_store import ExcelTemplateStore

MAX_HEADER_SCAN = 20
MAX_CELL_LEN = 80


def _clip(value: Any, limit: int = MAX_CELL_LEN) -> str:
    text = clean_text(value)
    return text[:limit] if len(text) > limit else text


def _build_columns_summary(
    rows: list[tuple[Any, ...]],
    header_row_1based: int,
    max_unique_values: int = 30,
) -> list[ColumnSummary]:
    if not rows:
        return []
    h_idx = max(0, min(header_row_1based - 1, len(rows) - 1))
    header_row = rows[h_idx]
    data_rows = rows[h_idx + 1 :]
    col_count = max((len(r) for r in rows[h_idx : h_idx + 50]), default=len(header_row))
    # 裁剪尾部全空列
    while col_count > 0:
        has_any = (col_count - 1 < len(header_row) and bool(clean_text(header_row[col_count - 1]))) or any(
            col_count - 1 < len(r) and bool(clean_text(r[col_count - 1]))
            for r in data_rows[:100]
        )
        if has_any:
            break
        col_count -= 1

    summaries: list[ColumnSummary] = []
    for c_idx in range(col_count):
        hdr = _clip(header_row[c_idx]) if c_idx < len(header_row) else ""
        samples: list[str] = []
        seen: list[str] = []
        seen_set: set[str] = set()
        for r in data_rows:
            if c_idx >= len(r):
                continue
            val = _clip(r[c_idx])
            if not val:
                continue
            if len(samples) < 5:
                samples.append(val)
            if val not in seen_set and len(seen) < max_unique_values:
                seen_set.add(val)
                seen.append(val)
        summaries.append(
            ColumnSummary(
                index=c_idx,
                header=hdr,
                samples=samples,
                unique_values=seen,
            )
        )
    return summaries


def _preview_from_rows(
    name: str,
    rows: list[tuple[Any, ...]],
    header_row_1based: int = 1,
    max_preview_rows: int = 15,
    max_unique_values: int = 30,
) -> SheetPreview:
    non_empty_cols = 0
    preview: list[list[Any]] = []
    for idx, row in enumerate(rows[:max_preview_rows], start=1):
        clipped = [_clip(v) for v in row]
        # 去掉尾部空单元格，减小摘要体积
        while clipped and not clipped[-1]:
            clipped.pop()
        if clipped:
            non_empty_cols = max(non_empty_cols, len(clipped))
            preview.append([idx, clipped])
    cols = _build_columns_summary(rows, header_row_1based, max_unique_values=max_unique_values)
    total_cols = max(non_empty_cols, len(cols))
    return SheetPreview(
        name=name,
        total_rows=len(rows),
        total_cols=total_cols,
        header_row=header_row_1based,
        preview_rows=preview,
        columns=cols,
    )


def summarize_workbook(
    path: str | Path,
    max_preview_rows: int = 15,
    max_unique_values: int = 30,
) -> WorkbookSummary:
    """提取轻量工作簿摘要（用于 LLM 单次推断与弹窗切换 Sheet）。"""
    path = Path(path)
    wb = load_workbook(path, data_only=True, read_only=False)
    try:
        sheets: list[SheetPreview] = []
        for ws in wb.worksheets:
            rows = expand_merged_rows(ws)
            sheets.append(
                _preview_from_rows(
                    ws.title,
                    rows,
                    header_row_1based=1,
                    max_preview_rows=max_preview_rows,
                    max_unique_values=max_unique_values,
                )
            )
        return WorkbookSummary(file_name=path.name, sheets=sheets)
    finally:
        wb.close()


def preview_sheet_at_header(
    path: str | Path,
    sheet_name: str,
    header_row: int,
    max_unique_values: int = 30,
) -> SheetPreview:
    """按指定 Sheet 与表头行号生成列摘要（供 GUI 实时刷新）。"""
    path = Path(path)
    wb = load_workbook(path, data_only=True, read_only=False)
    try:
        if sheet_name not in wb.sheetnames:
            return SheetPreview(name=sheet_name, header_row=header_row)
        rows = expand_merged_rows(wb[sheet_name])
        return _preview_from_rows(
            sheet_name,
            rows,
            header_row_1based=max(1, header_row),
            max_unique_values=max_unique_values,
        )
    finally:
        wb.close()


def count_matching_rows(
    path: str | Path,
    schema: ExcelSchema,
    profile: Profile | None,
) -> tuple[int, int]:
    """计算给定 Schema 下 (预计参与核对行数, 总非空数据行数)。"""
    path = Path(path)
    if not schema.sheet_name:
        return 0, 0
    wb = load_workbook(path, data_only=True, read_only=False)
    try:
        if schema.sheet_name not in wb.sheetnames:
            return 0, 0
        rows = expand_merged_rows(wb[schema.sheet_name])
        if not rows:
            return 0, 0
        h_idx = max(0, min(schema.header_row - 1, len(rows) - 1))
        data_rows = [
            r for r in rows[h_idx + 1 :] if r is not None and any(clean_text(v) for v in r)
        ]
        total = len(data_rows)
        if not schema.filter_field or not schema.filter_values:
            return total, total
        filter_cols = [idx for idx, fld in schema.columns.items() if fld == schema.filter_field]
        if not filter_cols:
            return 0, total
        f_col = filter_cols[0]
        allowed = {str(v).strip().upper() for v in schema.filter_values if str(v).strip()}
        vmap_for_filter = _combined_value_map(schema, profile, schema.filter_field, schema.filter_field)
        matched = 0
        for r in data_rows:
            raw = clean_text(r[f_col]) if f_col < len(r) else ""
            if not raw:
                continue
            mapped = vmap_for_filter.get(raw.lower(), raw.upper())
            if raw.upper() in allowed or mapped.upper() in allowed:
                matched += 1
        return matched, total
    finally:
        wb.close()


def _combined_na_set(schema: ExcelSchema, profile: Profile | None) -> set[str]:
    out = {str(v).strip().upper() for v in (schema.na_values or []) if str(v).strip()}
    if profile is not None:
        out.update(profile.na_values)
    return out


def _combined_value_map(
    schema: ExcelSchema,
    profile: Profile | None,
    attr_name: str,
    field_name: str,
) -> dict[str, str]:
    """返回 {小写原始值: 规范值}。schema 优先于 profile。"""
    out: dict[str, str] = {}
    if profile is not None:
        for key in (field_name, attr_name):
            if not key:
                continue
            for k, v in (profile.value_map.get(key) or {}).items():
                out[str(k).strip().lower()] = str(v).strip()
    if schema.value_map:
        for key in (field_name, attr_name):
            if not key:
                continue
            for k, v in (schema.value_map.get(key) or {}).items():
                out[str(k).strip().lower()] = str(v).strip()
    return out


def _missing_contract_fields(
    schema: ExcelSchema, contract: SeriesContract
) -> list[str]:
    """契约要求的属性字段是否都被映射到了具体列。

    映射不全的表结构无法完成比对（例如把「Output PIN 设定类型」列映射成了
    别的字段名），不能直接采信 —— 否则属性取不到值，会被误判成「一致」。
    """
    mapped = {fld for fld in schema.columns.values() if fld}
    return [
        attr_name
        for attr_name, source_field in contract.attr_to_field.items()
        if source_field not in mapped
    ]


def _find_unknown_values(
    rows: list[tuple[Any, ...]],
    schema: ExcelSchema,
    profile: Profile | None,
    contract: SeriesContract,
) -> dict[str, list[str]]:
    """仅在通过行过滤的有效行中，检查关键属性是否出现未知非标取值。"""
    if not rows or not contract.canonical_values:
        return {}
    h_idx = max(0, min(schema.header_row - 1, len(rows) - 1))
    data_rows = [
        r for r in rows[h_idx + 1 :] if r is not None and any(clean_text(v) for v in r)
    ]
    # 章节标题行（合并单元格铺满各列）不是数据行，不参与取值统计
    field_to_col_all = {fld: idx for idx, fld in schema.columns.items() if fld}
    data_rows = [
        r
        for r in data_rows
        if not ExcelParser._is_footnote(
            {
                fld: clean_text(r[col]) if col < len(r) else ""
                for fld, col in field_to_col_all.items()
            }
        )
    ]

    # 先按过滤条件筛出有效行
    field_to_col = {fld: idx for idx, fld in schema.columns.items() if fld}
    if schema.filter_field and schema.filter_values and schema.filter_field in field_to_col:
        f_col = field_to_col[schema.filter_field]
        allowed = {str(v).strip().upper() for v in schema.filter_values if str(v).strip()}
        f_vmap = _combined_value_map(schema, profile, schema.filter_field, schema.filter_field)
        active_rows = []
        for r in data_rows:
            raw = clean_text(r[f_col]) if f_col < len(r) else ""
            if not raw:
                continue
            mapped = f_vmap.get(raw.lower(), raw.upper())
            if raw.upper() in allowed or mapped.upper() in allowed:
                active_rows.append(r)
    else:
        active_rows = data_rows

    na_set = _combined_na_set(schema, profile)
    unknown: dict[str, list[str]] = {}
    for attr_name, canonicals in contract.canonical_values.items():
        if not canonicals:
            continue
        source_field = contract.attr_to_field.get(attr_name, attr_name)
        if (
            profile is not None
            and profile.filter_field
            and source_field == profile.filter_field
            and schema.filter_field
            and schema.filter_field != profile.filter_field
        ):
            source_field = schema.filter_field
        col_idx = field_to_col.get(source_field)
        if col_idx is None:
            continue
        canon_upper = {c.upper() for c in canonicals}
        vmap = _combined_value_map(schema, profile, attr_name, source_field)
        g_vmap = (
            _combined_value_map(schema, profile, "gpio_type", "gpio_type")
            if (contract.series in {"rtk", "eswin"} and attr_name == "io_type")
            else {}
        )
        g_col = field_to_col.get("gpio_type") if (contract.series in {"rtk", "eswin"} and attr_name == "io_type") else None
        seen: list[str] = []
        seen_lower: set[str] = set()
        for r in active_rows:
            if col_idx >= len(r):
                continue
            raw = clean_text(r[col_idx])
            if not raw or raw.upper() in na_set:
                continue
            # RTK 输出类型列只对输出类信号检查
            if g_col is not None and g_col < len(r):
                g_raw = clean_text(r[g_col])
                g_norm = g_vmap.get(g_raw.lower(), g_raw.upper()).upper()
                if g_norm and g_norm != "OUT":
                    continue
            if raw.upper() in canon_upper or raw.lower() in vmap:
                continue
            if raw.lower() not in seen_lower:
                seen_lower.add(raw.lower())
                seen.append(raw)
        if seen:
            unknown[attr_name] = seen
    return unknown


class ExcelSchemaResolver:
    """四级 Excel Schema 解析器。"""

    def __init__(
        self,
        template_store: ExcelTemplateStore,
        orchestrator: LLMOrchestrator | None = None,
    ):
        self.template_store = template_store
        self.orchestrator = orchestrator

    def resolve(
        self,
        excel_path: str | Path,
        profile: Profile | None,
        manual_schema: ExcelSchema | None = None,
        use_llm: bool = True,
        force_llm: bool = False,
        prefer_llm_when_not_builtin: bool = False,
    ) -> SchemaResolution:
        path = Path(excel_path)
        contract = series_contract(profile)

        # Tier 1: 手动配置直接生效
        if manual_schema is not None and not force_llm:
            return SchemaResolution(
                schema=manual_schema,
                needs_confirmation=False,
                reason="使用当前手动配置的表结构映射",
            )

        wb = load_workbook(path, data_only=True, read_only=False)
        try:
            sheet_rows: dict[str, list[tuple[Any, ...]]] = {
                ws.title: expand_merged_rows(ws) for ws in wb.worksheets
            }
        finally:
            wb.close()

        # Generic 模式多 Sheet 且未强制 LLM 时，保持原全 Sheet 逻辑
        if profile is None and not force_llm and len(sheet_rows) > 1:
            return SchemaResolution(
                schema=ExcelSchema(series="generic", sheet_name="", source="builtin"),
                needs_confirmation=False,
                reason="通用模式多 Sheet，沿用默认全表解析",
            )

        # Tier 2: 内置档案规则快路径（当 prefer_llm_when_not_builtin=True 时优先于模板检查，未命中则直达 LLM）
        if not force_llm and prefer_llm_when_not_builtin and profile is not None:
            builtin_res = self._try_builtin(path.name, sheet_rows, profile, contract, use_llm)
            if builtin_res is not None:
                return builtin_res

        # Tier 2b: 模板缓存指纹命中（未开启 prefer_llm_when_not_builtin 时使用）
        if not force_llm and not prefer_llm_when_not_builtin:
            candidates: list[tuple[str, int, list[Any]]] = []
            for s_name, rows in sheet_rows.items():
                for r_idx, row in enumerate(rows[:MAX_HEADER_SCAN], start=1):
                    if any(clean_text(v) for v in row):
                        candidates.append((s_name, r_idx, list(row)))
            tpl_schema = self.template_store.find_match(contract.series, candidates)
            if tpl_schema is not None and _missing_contract_fields(tpl_schema, contract):
                # 模板的字段命名与本系列的契约不符（多半是大模型推断时用了别的
                # 系列的字段名），采信会导致属性取不到值 → 弃用该模板，
                # 落到内置规则 / 大模型重新推断
                tpl_schema = None
            if tpl_schema is not None:
                unknown = _find_unknown_values(
                    sheet_rows.get(tpl_schema.sheet_name, []),
                    tpl_schema,
                    profile,
                    contract,
                )
                if not unknown:
                    return SchemaResolution(
                        schema=tpl_schema,
                        needs_confirmation=False,
                        reason=tpl_schema.notes,
                    )
                summary = self._build_summary(path.name, sheet_rows, tpl_schema.sheet_name, tpl_schema.header_row)
                if use_llm and self._can_use_llm():
                    llm_schema = self.orchestrator.infer_excel_schema(  # type: ignore[union-attr]
                        summary, contract, unknown_values=unknown
                    )
                    if llm_schema is not None and llm_schema.value_map:
                        for attr, mapping in llm_schema.value_map.items():
                            tpl_schema.value_map.setdefault(attr, {}).update(mapping)
                        if llm_schema.na_values:
                            tpl_schema.na_values = sorted(set(tpl_schema.na_values) | set(llm_schema.na_values))
                return SchemaResolution(
                    schema=tpl_schema,
                    needs_confirmation=True,
                    reason=self._format_unknown_reason(unknown),
                    unknown_values=unknown,
                    workbook_summary=summary,
                )

        # Tier 3: 内置档案规则快路径（默认顺序）
        if not force_llm and not prefer_llm_when_not_builtin and profile is not None:
            builtin_res = self._try_builtin(path.name, sheet_rows, profile, contract, use_llm)
            if builtin_res is not None:
                return builtin_res

        # Tier 4: 未命中内置规则 → LLM 单次整表推断（离线或失败时降级为规则初猜并带出原因）
        heuristic = self._heuristic_schema(sheet_rows, profile, contract)
        summary = self._build_summary(
            path.name, sheet_rows, heuristic.sheet_name, heuristic.header_row
        )
        llm_error_detail = ""
        if use_llm and self._can_use_llm():
            prev_msg_count = len(self.orchestrator.stats.messages)  # type: ignore[union-attr]
            llm_schema = self.orchestrator.infer_excel_schema(summary, contract)  # type: ignore[union-attr]
            if llm_schema is not None and llm_schema.columns:
                # 用 LLM 选定的 header_row 真实表头回填 column_headers，避免沿用行 1 表头
                llm_rows = sheet_rows.get(llm_schema.sheet_name, [])
                if 1 <= llm_schema.header_row <= len(llm_rows):
                    llm_schema.column_headers = {
                        i: clean_text(v)
                        for i, v in enumerate(llm_rows[llm_schema.header_row - 1])
                    }
                unknown = _find_unknown_values(
                    llm_rows,
                    llm_schema,
                    profile,
                    contract,
                )
                return SchemaResolution(
                    schema=llm_schema,
                    needs_confirmation=True,
                    reason="未命中内置规则，已由大模型自动推断映射，请确认",
                    unknown_values=unknown,
                    workbook_summary=summary,
                )
            new_msgs = self.orchestrator.stats.messages[prev_msg_count:]  # type: ignore[union-attr]
            if new_msgs:
                llm_error_detail = new_msgs[-1]

        unknown = _find_unknown_values(
            sheet_rows.get(heuristic.sheet_name, []),
            heuristic,
            profile,
            contract,
        )
        if not (use_llm and self._can_use_llm()):
            reason = "未命中内置规则（未启用云端大模型，已按规则初猜，请手动确认）"
        elif llm_error_detail:
            reason = f"大模型表结构识别失败（{llm_error_detail}），已降级为规则初猜，请手动确认"
        else:
            reason = "大模型推断未返回有效映射，已降级为规则初猜，请手动确认"
        return SchemaResolution(
            schema=heuristic,
            needs_confirmation=True,
            reason=reason,
            unknown_values=unknown,
            workbook_summary=summary,
        )

    # ------------------------------------------------------------------
    def _can_use_llm(self) -> bool:
        if self.orchestrator is None:
            return False
        provider_name = getattr(self.orchestrator.provider, "name", "")
        return provider_name != "mock"

    def _try_builtin(
        self,
        file_name: str,
        sheet_rows: dict[str, list[tuple[Any, ...]]],
        profile: Profile,
        contract: SeriesContract,
        use_llm: bool,
    ) -> SchemaResolution | None:
        matched_sheets = [name for name in sheet_rows if profile.match_sheet(name)]
        if not matched_sheets:
            return None
        s_name = matched_sheets[0]
        rows = sheet_rows[s_name]
        if not rows:
            return None

        mapper = ColumnMapper({"fields": profile.columns})
        best_idx, best_score = -1, 0.0
        for idx, row in enumerate(rows[:MAX_HEADER_SCAN]):
            score = mapper.score_header_row(list(row))
            if score > best_score:
                best_idx, best_score = idx, score
        if best_idx < 0 or best_score < 2:
            return None

        header_vals = list(rows[best_idx])
        data_rows = [
            (idx, r)
            for idx, r in enumerate(rows[best_idx + 1 :], start=best_idx + 2)
            if r is not None and any(clean_text(v) for v in r)
        ]
        filled = ExcelParser._column_fill_counts(data_rows)
        candidates: dict[str, list[tuple[int, float]]] = {}
        for c_idx, val in enumerate(header_vals):
            fld, sc = mapper.match_header(clean_text(val))
            if fld:
                candidates.setdefault(fld, []).append((c_idx, sc))
        columns: dict[int, str] = {}
        for fld, items in candidates.items():
            items.sort(key=lambda it: (-filled.get(it[0], 0), -it[1], it[0]))
            columns[items[0][0]] = fld

        mapped_fields = set(columns.values())
        for req_field in contract.required_fields:
            alts = contract.alt_required.get(req_field, [])
            if req_field not in mapped_fields and not any(a in mapped_fields for a in alts):
                return None

        # 确定实际生效的过滤列（兼容 NTK fallback）
        filter_field = profile.filter_field
        filter_values = list(profile.filter_values)
        if filter_field:
            f_col = next((i for i, f in columns.items() if f == filter_field), None)
            has_match = False
            if f_col is not None:
                allowed = {v.upper() for v in filter_values}
                has_match = any(
                    f_col < len(r) and clean_text(r[f_col]).upper() in allowed
                    for _, r in data_rows
                )
            if not has_match and profile.fallback_field:
                fb_col = next((i for i, f in columns.items() if f == profile.fallback_field), None)
                if fb_col is not None:
                    fb_allowed = {v.upper() for v in profile.fallback_values}
                    if any(
                        fb_col < len(r) and clean_text(r[fb_col]).upper() in fb_allowed
                        for _, r in data_rows
                    ):
                        filter_field = profile.fallback_field
                        filter_values = list(profile.fallback_values)

        schema = ExcelSchema(
            series=contract.series,
            sheet_name=s_name,
            header_row=best_idx + 1,
            columns=columns,
            column_headers={
                i: clean_text(v) for i, v in enumerate(header_vals)
            },
            filter_field=filter_field,
            filter_values=filter_values,
            source="builtin",
            notes=f"命中内置档案「{profile.name}」规则",
        )
        unknown = _find_unknown_values(rows, schema, profile, contract)
        if not unknown:
            return SchemaResolution(
                schema=schema,
                needs_confirmation=True,
                reason=f"{schema.notes}，请确认 Excel 列映射后再核对",
                workbook_summary=self._build_summary(
                    file_name, sheet_rows, s_name, schema.header_row
                ),
            )

        summary = self._build_summary(file_name, sheet_rows, s_name, schema.header_row)
        if use_llm and self._can_use_llm():
            llm_schema = self.orchestrator.infer_excel_schema(  # type: ignore[union-attr]
                summary, contract, unknown_values=unknown
            )
            if llm_schema is not None and llm_schema.value_map:
                schema.value_map.update(llm_schema.value_map)
                if llm_schema.na_values:
                    schema.na_values = list(llm_schema.na_values)
                schema.source = "llm"
        return SchemaResolution(
            schema=schema,
            needs_confirmation=True,
            reason=self._format_unknown_reason(unknown),
            unknown_values=unknown,
            workbook_summary=summary,
        )

    def _heuristic_schema(
        self,
        sheet_rows: dict[str, list[tuple[Any, ...]]],
        profile: Profile | None,
        contract: SeriesContract,
    ) -> ExcelSchema:
        mapper = ColumnMapper({"fields": profile.columns} if profile is not None else {})
        best_sheet = next(iter(sheet_rows), "")
        best_row = 1
        best_score = -1.0
        for s_name, rows in sheet_rows.items():
            for idx, row in enumerate(rows[:MAX_HEADER_SCAN]):
                sc = mapper.score_header_row(list(row))
                if sc > best_score:
                    best_score = sc
                    best_sheet = s_name
                    best_row = idx + 1

        rows = sheet_rows.get(best_sheet, [])
        header_vals = list(rows[best_row - 1]) if rows and best_row - 1 < len(rows) else []
        columns: dict[int, str] = {}
        used: set[str] = set()
        for c_idx, val in enumerate(header_vals):
            fld, _ = mapper.match_header(clean_text(val))
            if fld and fld not in used:
                columns[c_idx] = fld
                used.add(fld)

        return ExcelSchema(
            series=contract.series,
            sheet_name=best_sheet,
            header_row=best_row,
            columns=columns,
            column_headers={i: clean_text(v) for i, v in enumerate(header_vals)},
            filter_field=profile.filter_field if profile else "",
            filter_values=list(profile.filter_values) if profile else [],
            source="heuristic",
            confidence=0.5,
            notes="规则初猜结果",
        )

    @staticmethod
    def _build_summary(
        file_name: str,
        sheet_rows: dict[str, list[tuple[Any, ...]]],
        focus_sheet: str,
        focus_header_row: int,
    ) -> WorkbookSummary:
        sheets = [
            _preview_from_rows(
                s_name,
                rows,
                header_row_1based=focus_header_row if s_name == focus_sheet else 1,
            )
            for s_name, rows in sheet_rows.items()
        ]
        return WorkbookSummary(file_name=file_name, sheets=sheets)

    @staticmethod
    def _format_unknown_reason(unknown: dict[str, list[str]]) -> str:
        parts = [f"{k}: {', '.join(vals[:5])}" for k, vals in unknown.items()]
        return "发现未登记的非标取值（" + "；".join(parts) + "），请确认归一化映射"
