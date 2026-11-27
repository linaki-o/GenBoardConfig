"""Excel 结构模板持久化与指纹匹配。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ...domain.excel_schema import (
    ExcelSchema,
    compute_fingerprints,
    normalize_header_text,
)


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff]+", "_", (text or "").strip())
    return cleaned.strip("_")[:40] or "template"


@dataclass
class ExcelTemplate:
    id: str
    name: str
    series: str
    fingerprint_exact: str
    fingerprint_set: str
    sheet_hint: str = ""
    header_row_hint: int = 1
    columns_exact: dict[int, str] = field(default_factory=dict)
    header_to_field: dict[str, str] = field(default_factory=dict)
    filter_field: str = ""
    filter_values: list[str] = field(default_factory=list)
    value_map: dict[str, dict[str, str]] = field(default_factory=dict)
    na_values: list[str] = field(default_factory=list)
    path: Path | None = None


class ExcelTemplateStore:
    """管理 `config/excel_templates/*.yaml` 中的客户表格模板。"""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def list_templates(self, series: str | None = None) -> list[ExcelTemplate]:
        if not self.directory.exists():
            return []
        target_series = (series or "").strip().lower()
        out: list[ExcelTemplate] = []
        for path in sorted(self.directory.glob("*.yaml")):
            tpl = self._load_one(path)
            if tpl is None:
                continue
            if target_series and tpl.series != target_series:
                continue
            out.append(tpl)
        return out

    def get(self, template_id: str) -> ExcelTemplate | None:
        """按模板 ID 加载单个模板，不存在或损坏时返回 None。"""
        tpl_id = (template_id or "").strip()
        if not tpl_id:
            return None
        direct = self.directory / f"{tpl_id}.yaml"
        if direct.exists():
            tpl = self._load_one(direct)
            if tpl is not None and tpl.id == tpl_id:
                return tpl
        for tpl in self.list_templates():
            if tpl.id == tpl_id:
                return tpl
        return None

    def save(self, schema: ExcelSchema, name: str = "") -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        series = (schema.series or "generic").strip().lower()
        ordered_headers = [
            schema.column_headers[idx]
            for idx in sorted(schema.column_headers)
        ]
        fp_exact, fp_set = compute_fingerprints(series, ordered_headers)

        header_to_field: dict[str, str] = {}
        columns_exact: dict[int, str] = {}
        for col_idx, field_name in sorted(schema.columns.items()):
            if not field_name:
                continue
            columns_exact[int(col_idx)] = field_name
            norm_h = normalize_header_text(schema.column_headers.get(col_idx, ""))
            if norm_h and norm_h not in header_to_field:
                header_to_field[norm_h] = field_name

        tpl_id = schema.template_id.strip() if schema.template_id else ""
        if not tpl_id:
            tpl_id = f"{_slug(name or schema.sheet_name)}_{series}_{fp_set[:8]}"

        display_name = (name or schema.sheet_name or tpl_id).strip()
        payload = {
            "id": tpl_id,
            "name": display_name,
            "series": series,
            "fingerprint_exact": fp_exact,
            "fingerprint_set": fp_set,
            "sheet_hint": schema.sheet_name,
            "header_row_hint": int(schema.header_row),
            "columns_exact": columns_exact,
            "header_to_field": header_to_field,
            "filter_field": schema.filter_field,
            "filter_values": list(schema.filter_values),
            "na_values": list(schema.na_values),
            "value_map": {
                k: dict(v) for k, v in (schema.value_map or {}).items() if v
            },
        }
        target = self.directory / f"{tpl_id}.yaml"
        target.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        schema.template_id = tpl_id
        schema.fingerprint = fp_exact
        return target

    def find_match(
        self,
        series: str,
        sheet_candidates: list[tuple[str, int, list[Any]]],
    ) -> ExcelSchema | None:
        """在模板库中按两级指纹查找匹配（精确列序优先于列重排集合）。"""
        templates = self.list_templates(series=series)
        if not templates or not sheet_candidates:
            return None

        by_exact = {t.fingerprint_exact: t for t in templates if t.fingerprint_exact}
        by_set = {t.fingerprint_set: t for t in templates if t.fingerprint_set}

        computed: list[tuple[str, int, list[Any], str, str]] = []
        for sheet_name, header_row, raw_headers in sheet_candidates:
            fp_exact, fp_set = compute_fingerprints(series, raw_headers)
            computed.append((sheet_name, header_row, raw_headers, fp_exact, fp_set))

        # Pass 1: 精确列序指纹命中
        for sheet_name, header_row, raw_headers, fp_exact, _fp_set in computed:
            tpl = by_exact.get(fp_exact)
            if tpl is not None:
                return self._instantiate(tpl, sheet_name, header_row, raw_headers, exact=True)

        # Pass 2: 无序表头集合指纹命中（支持列重排）
        for sheet_name, header_row, raw_headers, _fp_exact, fp_set in computed:
            tpl = by_set.get(fp_set)
            if tpl is not None:
                return self._instantiate(tpl, sheet_name, header_row, raw_headers, exact=False)

        return None

    # ------------------------------------------------------------------
    @staticmethod
    def _instantiate(
        tpl: ExcelTemplate,
        sheet_name: str,
        header_row: int,
        raw_headers: list[Any],
        exact: bool,
    ) -> ExcelSchema:
        column_headers = {
            idx: ("" if val is None else str(val).strip())
            for idx, val in enumerate(raw_headers)
        }
        columns: dict[int, str] = {}
        if exact and tpl.columns_exact:
            max_idx = len(raw_headers)
            if all(0 <= idx < max_idx for idx in tpl.columns_exact):
                columns = dict(tpl.columns_exact)

        if not columns:
            # 按归一化表头文本重绑定；重复表头只绑定一次，避免字段冲突
            used_fields: set[str] = set()
            for idx, val in enumerate(raw_headers):
                norm_h = normalize_header_text(val)
                if not norm_h:
                    continue
                field_name = tpl.header_to_field.get(norm_h, "")
                if field_name and field_name not in used_fields:
                    columns[idx] = field_name
                    used_fields.add(field_name)

        return ExcelSchema(
            series=tpl.series,
            sheet_name=sheet_name,
            header_row=header_row,
            columns=columns,
            column_headers=column_headers,
            filter_field=tpl.filter_field,
            filter_values=list(tpl.filter_values),
            value_map={k: dict(v) for k, v in tpl.value_map.items()},
            na_values=list(tpl.na_values),
            source="template",
            template_id=tpl.id,
            fingerprint=tpl.fingerprint_exact if exact else tpl.fingerprint_set,
            confidence=1.0,
            notes=f"命中已保存模板「{tpl.name}」" + ("" if exact else "（列顺序已自动重排适配）"),
        )

    @staticmethod
    def _load_one(path: Path) -> ExcelTemplate | None:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict):
            return None
        series = str(data.get("series") or "").strip().lower()
        fp_set = str(data.get("fingerprint_set") or "").strip()
        if not series or not fp_set:
            return None
        raw_exact = data.get("columns_exact") or {}
        columns_exact: dict[int, str] = {}
        if isinstance(raw_exact, dict):
            for k, v in raw_exact.items():
                try:
                    columns_exact[int(k)] = str(v)
                except (TypeError, ValueError):
                    continue
        raw_h2f = data.get("header_to_field") or {}
        header_to_field = (
            {normalize_header_text(k): str(v) for k, v in raw_h2f.items() if v}
            if isinstance(raw_h2f, dict)
            else {}
        )
        raw_vmap = data.get("value_map") or {}
        value_map: dict[str, dict[str, str]] = {}
        if isinstance(raw_vmap, dict):
            for attr, mapping in raw_vmap.items():
                if isinstance(mapping, dict):
                    value_map[str(attr)] = {str(k): str(v) for k, v in mapping.items()}
        return ExcelTemplate(
            id=str(data.get("id") or path.stem),
            name=str(data.get("name") or path.stem),
            series=series,
            fingerprint_exact=str(data.get("fingerprint_exact") or ""),
            fingerprint_set=fp_set,
            sheet_hint=str(data.get("sheet_hint") or ""),
            header_row_hint=int(data.get("header_row_hint") or 1),
            columns_exact=columns_exact,
            header_to_field=header_to_field,
            filter_field=str(data.get("filter_field") or ""),
            filter_values=[str(v) for v in (data.get("filter_values") or [])],
            value_map=value_map,
            na_values=[str(v) for v in (data.get("na_values") or [])],
            path=path,
        )
