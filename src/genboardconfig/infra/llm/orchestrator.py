"""LLM 编排：分批、组装提示、结构化校验、重试与预算控制。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ...domain.models import (
    CheckStatus,
    ConfigEntry,
    Evidence,
    GPIORequirement,
    MatchResult,
    ProposedChange,
    Source,
)
from ...domain.excel_schema import ExcelSchema, SeriesContract, WorkbookSummary
from .masker import Masker
from .prompt_repo import PROMPT_VERSION, PromptRepo
from .provider.base import LLMProvider, LLMRequest
from .schema import (
    CHECK_JSON_SCHEMA,
    COLUMN_JSON_SCHEMA,
    EXCEL_SCHEMA_JSON_SCHEMA,
    FUNCTION_JSON_SCHEMA,
    PIN_MATCH_JSON_SCHEMA,
    SYMBOL_JSON_SCHEMA,
    LlmCheckResponse,
    LlmColumnResponse,
    LlmExcelSchemaResponse,
    LlmFunctionResponse,
    LlmPinMatchResponse,
    LlmSymbolResponse,
)

ProgressFn = Callable[[str, float], None]


@dataclass
class OrchestratorStats:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    errors: int = 0
    latency_ms: int = 0
    batches: int = 0
    messages: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)   # 供界面日志展示


class LLMOrchestrator:
    def __init__(
        self,
        provider: LLMProvider,
        prompt_repo: PromptRepo,
        masker: Masker | None = None,
        temperature: float = 0.0,
        batch_size: int = 20,
        max_tokens: int = 3072,
        review_batch_size: int = 3,
        review_max_tokens: int = 8192,
    ):
        self.provider = provider
        self.prompt_repo = prompt_repo
        self.masker = masker or Masker()
        self.temperature = temperature
        self.batch_size = max(1, batch_size)
        self.max_tokens = max_tokens
        # 功能名等效性判定：推理模型每条都要长思考，批次大 + 输出预算小就会被截断
        self.review_batch_size = max(1, review_batch_size)
        self.review_max_tokens = review_max_tokens
        self.stats = OrchestratorStats()
        self._review_failures: dict[str, str] = {}

    # ------------------------------------------------------------------
    def check(
        self,
        requirements: list[GPIORequirement],
        candidates_by_req: dict[str, list[dict[str, Any]]],
        entries_by_id: dict[str, ConfigEntry] | None = None,
        progress: ProgressFn | None = None,
    ) -> list[MatchResult]:
        """对歧义/未决项调用 LLM 判定。"""
        results: list[MatchResult] = []
        if not requirements:
            return results
        by_id = entries_by_id or {}
        total = len(requirements)
        done = 0
        for start in range(0, total, self.batch_size):
            batch = requirements[start : start + self.batch_size]
            results.extend(self._check_batch(batch, candidates_by_req, by_id))
            done += len(batch)
            if progress:
                progress(f"大模型核对 {done}/{total}", done / total)
        return results

    def _check_batch(
        self,
        batch: list[GPIORequirement],
        candidates_by_req: dict[str, list[dict[str, Any]]],
        by_id: dict[str, ConfigEntry],
    ) -> list[MatchResult]:
        payload = {
            "requirements": [
                self._req_payload(req, candidates_by_req.get(req.id, []))
                for req in batch
            ]
        }
        user = json.dumps(payload, ensure_ascii=False, indent=2)
        system = self._system_prompt("check_gpio")
        self.stats.events.append(
            f"→ 请求模型复核 {len(batch)} 条（后端 {self.provider.name}/"
            f"{self.provider.model_name}）："
            + "、".join(f"{r.id}={r.expected_value}" for r in batch[:5])
        )
        response = self.provider.complete(
            LLMRequest(
                system=system,
                user=self.masker.mask(user),
                json_schema=CHECK_JSON_SCHEMA,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
        )
        self._absorb(response)
        split = self._split_plan(batch, response)
        if split is not None:
            return self._check_batch(batch[:split], candidates_by_req, by_id) + self._check_batch(
                batch[split:], candidates_by_req, by_id
            )
        if response.error or not isinstance(response.parsed, dict):
            return self._fallback(batch, response.error or "模型输出无法解析")
        try:
            parsed = LlmCheckResponse.model_validate(response.parsed)
        except Exception as exc:  # noqa: BLE001
            return self._fallback(batch, f"结构校验失败: {exc}")
        return self._to_results(parsed, batch, by_id)

    def _split_plan(self, batch: list, response) -> int | None:
        """超时或输出被截断时返回拆分位置（一半），否则 None。

        推理模型批次越大思考越久，拆小重试通常能过；鉴权/参数类错误拆了也没用，不拆。
        """
        if len(batch) < 2:
            return None
        if response.error:
            if "超时" not in response.error and "timeout" not in response.error.lower():
                return None
            reason = "超时"
        elif str(getattr(response, "finish_reason", "") or "") == "length":
            reason = "输出被截断"
        else:
            return None
        half = len(batch) // 2
        self.stats.events.append(
            f"  ↻ {len(batch)} 条一批{reason}，拆成 {half}+{len(batch) - half} 重试"
        )
        return half

    def review_functions(
        self,
        items: list[dict[str, Any]],
        progress: ProgressFn | None = None,
    ) -> dict[str, tuple[bool, float, str, bool | None, str]]:
        """功能名等效关系复核（RTK (App) 功能名 / ESWIN C、F 列功能名）。

        items: [{requirement_id, net_name, excel_function, header_function,
                 pad, excel_gpio_type, excel_description, options:[...]}]
        返回 {requirement_id: (equivalent, confidence, reason, electrical_match,
                              electrical_reason)}

        推理模型逐条长思考，一次送太多条目会在 JSON 产出前耗尽 max_tokens，
        因此按 review_batch_size 分批请求，逐批合并结论。
        """
        out: dict[str, tuple[bool, float, str, bool | None, str]] = {}
        if not items:
            return out
        batches = [
            items[start : start + self.review_batch_size]
            for start in range(0, len(items), self.review_batch_size)
        ]
        done = 0
        for batch in batches:
            self._review_function_batch(batch, out)
            done += len(batch)
            if progress:
                progress(f"功能名复核完成：{done}/{len(items)}", done / len(items))
        return out

    def review_failure(self, requirement_id: str) -> str:
        """某个条目复核失败的具体原因（没有则空串）。"""
        return self._review_failures.get(requirement_id, "")

    def match_pins(
        self,
        items: list[dict[str, Any]],
        progress: ProgressFn | None = None,
    ) -> dict[str, tuple[str, float, str]]:
        """引脚区块 ↔ HSI 行的兜底匹配（ESWIN：注释网络名精确匹配不上时）。

        items: [{entry_id, net_name, gpio_name, macro, options, candidates:[...]}]
        返回 {entry_id: (requirement_id, confidence, reason)}；
        ``requirement_id`` 为空串表示模型认为 HSI 中没有对应行。
        """
        out: dict[str, tuple[str, float, str]] = {}
        if not items:
            return out
        batches = [
            items[start : start + self.batch_size]
            for start in range(0, len(items), self.batch_size)
        ]
        done = 0
        for batch in batches:
            self._match_pins_batch(batch, out)
            done += len(batch)
            if progress:
                progress(f"引脚定位完成：{done}/{len(items)}", done / len(items))
        return out

    def _match_pins_batch(
        self,
        batch: list[dict[str, Any]],
        out: dict[str, tuple[str, float, str]],
    ) -> None:
        """送一批引脚做 HSI 行定位，结论合并进 out。"""
        payload = {"task": "match_pins", "items": batch}
        net_by_id = {i.get("entry_id", ""): i.get("net_name", "") for i in batch}
        self.stats.events.append(
            f"→ 请求模型定位引脚所在 HSI 行 {len(batch)} 条"
            f"（后端 {self.provider.name}/{self.provider.model_name}）："
            + "、".join(str(i.get("net_name")) for i in batch[:5])
        )
        response = self.provider.complete(
            LLMRequest(
                system=self._system_prompt("match_pins"),
                user=self.masker.mask(json.dumps(payload, ensure_ascii=False, indent=2)),
                json_schema=PIN_MATCH_JSON_SCHEMA,
                temperature=0.0,
                max_tokens=self.max_tokens,
            )
        )
        self._absorb(response)
        split = self._split_plan(batch, response)
        if split is not None:
            self._match_pins_batch(batch[:split], out)
            self._match_pins_batch(batch[split:], out)
            return
        if response.error:
            self._mark_review_failed(net_by_id, f"模型调用失败：{response.error[:180]}")
            return
        if not isinstance(response.parsed, dict):
            self._mark_review_failed(
                net_by_id, self._describe_bad_output(response, max_tokens=self.max_tokens)
            )
            return
        try:
            parsed = LlmPinMatchResponse.model_validate(response.parsed)
        except Exception as exc:  # noqa: BLE001
            self._mark_review_failed(
                net_by_id, f"模型输出结构校验失败：{str(exc)[:180]}"
            )
            return
        for item in parsed.matches:
            out[item.entry_id] = (item.requirement_id, item.confidence, item.reason)
            net = net_by_id.get(item.entry_id, item.entry_id)
            self.stats.events.append(
                f"  · {net}：模型定位到 {item.requirement_id or '（无对应行）'}"
                f"，置信度 {item.confidence:.2f} —— {item.reason}"
            )
        missing = [eid for eid in net_by_id if eid not in out]
        if missing:
            reason = f"模型未对 {'、'.join(net_by_id.get(e, e) for e in missing)} 给出结论"
            for eid in missing:
                self._review_failures[eid] = reason
            self._note_failure(reason)

    def _review_function_batch(
        self,
        batch: list[dict[str, Any]],
        out: dict[str, tuple[bool, float, str, bool | None, str]],
    ) -> None:
        """送一批做功能名等效性复核，结论合并进 out。"""
        payload = {"items": batch}
        net_by_id = {i.get("requirement_id", ""): i.get("net_name", "") for i in batch}
        self.stats.events.append(
            f"→ 请求模型判定功能名等效关系 {len(batch)} 条"
            f"（后端 {self.provider.name}/{self.provider.model_name}）："
            + "、".join(
                f"{i.get('net_name')}({i.get('excel_function')}↔{i.get('header_function')})"
                for i in batch[:5]
            )
        )
        response = self.provider.complete(
            LLMRequest(
                system=self._system_prompt("review_functions"),
                user=self.masker.mask(json.dumps(payload, ensure_ascii=False, indent=2)),
                json_schema=FUNCTION_JSON_SCHEMA,
                temperature=0.0,
                max_tokens=self.review_max_tokens,
            )
        )
        self._absorb(response)
        split = self._split_plan(batch, response)
        if split is not None:
            self._review_function_batch(batch[:split], out)
            self._review_function_batch(batch[split:], out)
            return
        if response.error:
            self._mark_review_failed(net_by_id, f"模型调用失败：{response.error[:180]}")
            return
        if not isinstance(response.parsed, dict):
            self._mark_review_failed(net_by_id, self._describe_bad_output(response))
            return
        try:
            parsed = LlmFunctionResponse.model_validate(response.parsed)
        except Exception as exc:  # noqa: BLE001
            self._mark_review_failed(
                net_by_id, f"模型输出结构校验失败：{str(exc)[:180]}"
            )
            return
        for item in parsed.results:
            out[item.requirement_id] = (
                item.equivalent,
                item.confidence,
                item.reason,
                item.electrical_match,
                item.electrical_reason,
            )
            net = net_by_id.get(item.requirement_id, item.requirement_id)
            elec = "" if item.electrical_match is None else (
                "，电气方向兼容" if item.electrical_match else "，电气方向不兼容"
            )
            self.stats.events.append(
                f"  · {net}：模型判定 "
                f"{'等效' if item.equivalent else '不等效'}{elec}，"
                f"置信度 {item.confidence:.2f} —— {item.reason}"
            )
        missing = [rid for rid in net_by_id if rid not in out]
        if missing:
            reason = f"模型未对 {'、'.join(missing)} 给出结论"
            for rid in missing:
                self._review_failures[rid] = reason
            self._note_failure(reason)

    def _describe_bad_output(self, response, max_tokens: int | None = None) -> str:
        """说明模型为什么没给出可解析的结论。"""
        finish = str(getattr(response, "finish_reason", "") or "").strip()
        limit = max_tokens if max_tokens is not None else self.review_max_tokens
        if finish == "length":
            return (
                f"模型输出被 max_tokens={limit} 截断"
                "（finish_reason=length），未产出 JSON 结论"
            )
        if finish:
            return f"模型输出未完成（finish_reason={finish}），未产出 JSON 结论"
        return "模型输出无法解析为 JSON 结论"
    def _mark_review_failed(self, net_by_id: dict[str, str], reason: str) -> None:
        """记录本批失败原因（既进日志也进统计，便于界面显示真实原因）。"""
        for rid in net_by_id:
            self._review_failures[rid] = reason
        self._note_failure(reason)

    def _note_failure(self, reason: str) -> None:
        self.stats.messages.append(reason[:200])
        self.stats.events.append(f"✗ {reason[:300]}")

    def map_symbols(
        self,
        items: list[dict[str, Any]],
        progress: ProgressFn | None = None,
    ) -> dict[str, tuple[str, float]]:
        """网络名 → 板级配置宏组前缀的语义映射。

        items 形如 {"net_name": "EE_SCL", "pin": "PD2", "candidates": [...]}
        返回 {net_name: (group, confidence)}；无法确定的不返回。
        """
        mapping: dict[str, tuple[str, float]] = {}
        if not items:
            return mapping
        payload = {"items": items}
        response = self.provider.complete(
            LLMRequest(
                system=self._system_prompt("map_symbols"),
                user=self.masker.mask(json.dumps(payload, ensure_ascii=False, indent=2)),
                json_schema=SYMBOL_JSON_SCHEMA,
                temperature=0.0,
                max_tokens=2048,
            )
        )
        self._absorb(response)
        if response.error or not isinstance(response.parsed, dict):
            return mapping
        try:
            parsed = LlmSymbolResponse.model_validate(response.parsed)
        except Exception:  # noqa: BLE001
            return mapping
        for item in parsed.mappings:
            if item.group and item.group != "none":
                mapping[item.net_name] = (item.group, item.confidence)
        if progress:
            progress(f"符号映射完成：{len(mapping)}/{len(items)}", 1.0)
        return mapping

    def identify_columns(
        self,
        headers: list[str],
        sample_rows: list[list[str]],
        candidate_fields: list[str],
    ) -> LlmColumnResponse:
        payload = {
            "headers": headers,
            "sample_rows": sample_rows[:5],
            "fields": candidate_fields,
        }
        response = self.provider.complete(
            LLMRequest(
                system=self._system_prompt("identify_columns"),
                user=self.masker.mask(json.dumps(payload, ensure_ascii=False, indent=2)),
                json_schema=COLUMN_JSON_SCHEMA,
                temperature=0.0,
                max_tokens=1024,
            )
        )
        self._absorb(response)
        if response.error or not isinstance(response.parsed, dict):
            return LlmColumnResponse()
        try:
            return LlmColumnResponse.model_validate(response.parsed)
        except Exception:  # noqa: BLE001
            return LlmColumnResponse()

    def infer_excel_schema(
        self,
        summary: WorkbookSummary,
        contract: SeriesContract,
        unknown_values: dict[str, list[str]] | None = None,
    ) -> ExcelSchema | None:
        """单次整表推断 Excel 结构映射与非标取值归一化。"""
        if not summary.sheets:
            return None
        payload: dict[str, Any] = {
            "task": "infer_excel_schema",
            "file_name": summary.file_name,
            "contract": {
                "series": contract.series,
                "required_fields": contract.required_fields,
                "allowed_fields": sorted(contract.allowed_fields),
                "field_labels": contract.field_labels,
                "canonical_values": contract.canonical_values,
            },
            "sheets": [
                {
                    "name": s.name,
                    "total_rows": s.total_rows,
                    "total_cols": s.total_cols,
                    "preview_rows": s.preview_rows[:8],
                    "columns": [
                        {
                            "index": c.index,
                            "header": c.header,
                            "samples": c.samples[:3],
                            # 低基数枚举列（方向/输出类型/电平）保留去重值，高基数名称列只给前 6 个样例即可
                            "unique_values": c.unique_values[:15]
                            if len(c.unique_values) <= 15
                            else c.unique_values[:6],
                        }
                        for c in s.columns
                    ],
                }
                for s in summary.sheets
            ],
        }
        if unknown_values:
            payload["unknown_values"] = unknown_values

        schema_max_tokens = max(self.review_max_tokens, self.max_tokens, 8192)
        self.stats.events.append(
            f"→ 请求模型推断 Excel 表结构（{summary.file_name}，系列 {contract.series}）"
        )
        response = self.provider.complete(
            LLMRequest(
                system=self._system_prompt("infer_excel_schema"),
                user=self.masker.mask(json.dumps(payload, ensure_ascii=False)),
                json_schema=EXCEL_SCHEMA_JSON_SCHEMA,
                temperature=0.0,
                max_tokens=schema_max_tokens,
            )
        )
        self._absorb(response)
        if response.error:
            return None
        if not isinstance(response.parsed, dict):
            self._note_failure(self._describe_bad_output(response, max_tokens=schema_max_tokens))
            return None
        try:
            parsed = LlmExcelSchemaResponse.model_validate(response.parsed)
        except Exception as exc:  # noqa: BLE001
            self._note_failure(f"Excel Schema 结构校验失败: {exc}")
            return None
        sheet = summary.sheet(parsed.sheet_name)
        if sheet is None:
            # 兼容模型把带尾随空格的 Sheet 名（如 "NT68290 "）自动 strip 的情况
            target_stripped = (parsed.sheet_name or "").strip().lower()
            sheet = next(
                (s for s in summary.sheets if s.name.strip().lower() == target_stripped),
                None,
            )
        if sheet is None:
            self._note_failure(f"模型返回的 Sheet 不存在: {parsed.sheet_name!r}")
            return None
        allowed_fields = contract.allowed_fields
        max_cols = max(
            sheet.total_cols,
            max((c.index + 1 for c in sheet.columns), default=0),
        )
        clean_cols: dict[int, str] = {}
        field_best: dict[str, tuple[int, float]] = {}
        dropped_notes: list[str] = []
        for col_item in parsed.columns:
            idx = col_item.col_index
            fld = (col_item.field or "").strip()
            if idx < 0 or (max_cols > 0 and idx >= max_cols):
                dropped_notes.append(f"忽略越界列 {idx}")
                continue
            if not fld or fld not in allowed_fields:
                if fld:
                    dropped_notes.append(f"忽略未知字段 {fld}")
                continue
            if idx in clean_cols:
                continue
            prev = field_best.get(fld)
            if prev is not None:
                prev_idx, prev_conf = prev
                if col_item.confidence > prev_conf:
                    clean_cols.pop(prev_idx, None)
                    clean_cols[idx] = fld
                    field_best[fld] = (idx, col_item.confidence)
                    dropped_notes.append(f"重复字段 {fld} 保留列 {idx}，忽略列 {prev_idx}")
                else:
                    dropped_notes.append(f"重复字段 {fld} 保留列 {prev_idx}，忽略列 {idx}")
                continue
            clean_cols[idx] = fld
            field_best[fld] = (idx, col_item.confidence)

        header_row = max(1, min(parsed.header_row, max(1, sheet.total_rows)))
        col_headers = {c.index: c.header for c in sheet.columns}
        if not col_headers:
            for r_no, vals in sheet.preview_rows:
                if r_no == header_row and isinstance(vals, list):
                    col_headers = {
                        i: ("" if v is None else str(v).strip())
                        for i, v in enumerate(vals)
                    }
                    break

        raw_vmap: dict[str, dict[str, str]] = {}
        if isinstance(parsed.value_map, dict):
            raw_vmap = parsed.value_map
        elif isinstance(parsed.value_map, list):
            for item in parsed.value_map:
                attr = (item.attribute or "").strip()
                rk = (item.raw_value or "").strip()
                cv = (item.canonical_value or "").strip()
                if attr and rk and cv:
                    raw_vmap.setdefault(attr, {})[rk] = cv

        clean_vmap: dict[str, dict[str, str]] = {}
        for attr_name, mapping in raw_vmap.items():
            if not isinstance(mapping, dict):
                continue
            allowed_canon = contract.canonical_values.get(attr_name)
            allowed_upper = (
                {v.upper(): v for v in allowed_canon} if allowed_canon else None
            )
            sub: dict[str, str] = {}
            for raw_k, target_v in mapping.items():
                k_str = str(raw_k).strip()
                v_str = str(target_v).strip()
                if not k_str or not v_str:
                    continue
                if allowed_upper is not None:
                    canon = allowed_upper.get(v_str.upper())
                    if canon is None:
                        dropped_notes.append(
                            f"忽略非法规范值 {attr_name}:{k_str}→{v_str}"
                        )
                        continue
                    sub[k_str] = canon
                else:
                    sub[k_str] = v_str
            if sub:
                clean_vmap[attr_name] = sub
        filter_field = (parsed.filter_field or "").strip()
        if filter_field and filter_field not in allowed_fields:
            dropped_notes.append(f"忽略未知过滤列 {filter_field}")
            filter_field = ""

        notes = (parsed.notes or "").strip()
        if dropped_notes:
            suffix = "；".join(dropped_notes)
            notes = f"{notes}（已清洗：{suffix}）" if notes else f"已清洗：{suffix}"

        return ExcelSchema(
            series=contract.series,
            sheet_name=sheet.name,
            header_row=header_row,
            columns=clean_cols,
            column_headers=col_headers,
            filter_field=filter_field,
            filter_values=[str(v).strip() for v in parsed.filter_values if str(v).strip()],
            value_map=clean_vmap,
            na_values=[str(v).strip() for v in parsed.na_values if str(v).strip()],
            source="llm",
            confidence=float(parsed.confidence),
            notes=notes,
        )

    # ------------------------------------------------------------------
    def _req_payload(
        self, req: GPIORequirement, candidates: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {
            "id": req.id,
            "excel_row": req.row_no,
            "sheet": req.sheet,
            "pin_name": req.pin_name_raw,
            "gpio_num": req.gpio_num,
            "function": req.function_name,
            "config_key": req.config_key,
            "expected_value": req.expected_value,
            "chip_instance": req.chip_instance,
            "polarity": req.polarity,
            "pull": req.pull,
            "candidates": candidates,
        }

    def _system_prompt(self, name: str) -> str:
        template = self.prompt_repo.get(name)
        body = (template.text if template is not None else "") or (
            "（提示词模板缺失，请检查 config/prompts）"
        )
        return f"{body}\n\n[prompt_version: {PROMPT_VERSION} | template: {name}]"

    def _absorb(self, response) -> None:
        self.stats.calls += 1
        self.stats.batches += 1
        self.stats.prompt_tokens += response.usage.prompt_tokens
        self.stats.completion_tokens += response.usage.completion_tokens
        self.stats.latency_ms += response.latency_ms
        if response.error:
            self.stats.errors += 1
            self.stats.messages.append(response.error[:200])
            self.stats.events.append(
                f"✗ 模型调用失败（{self.provider.name}/{self.provider.model_name}）："
                f"{response.error[:300]}"
            )
        else:
            self.stats.events.append(
                f"✓ 模型调用成功（{self.provider.name}/{self.provider.model_name}）："
                f"耗时 {response.latency_ms} ms，令牌 "
                f"{response.usage.prompt_tokens}+{response.usage.completion_tokens}"
            )

    def _fallback(self, batch: list[GPIORequirement], reason: str) -> list[MatchResult]:
        return [
            MatchResult(
                requirement_id=req.id,
                status=CheckStatus.UNRESOLVED,
                confidence=0.0,
                expected_value=req.expected_value,
                source=Source.LLM,
                notes=f"模型调用失败：{reason}",
            )
            for req in batch
        ]

    def _to_results(
        self,
        parsed: LlmCheckResponse,
        batch: list[GPIORequirement],
        by_id: dict[str, ConfigEntry],
    ) -> list[MatchResult]:
        out: list[MatchResult] = []
        item_map = {item.requirement_id: item for item in parsed.items}
        for req in batch:
            item = item_map.get(req.id)
            if item is None:
                out.append(
                    MatchResult(
                        requirement_id=req.id,
                        status=CheckStatus.UNRESOLVED,
                        expected_value=req.expected_value,
                        source=Source.LLM,
                        notes="模型未返回该条结论",
                    )
                )
                continue
            status = CheckStatus(item.status)
            evidence = [
                Evidence(entry_id=e.entry_id, line=e.line, snippet=e.snippet)
                for e in item.evidence
                if not e.entry_id or e.entry_id in by_id
            ]
            if status in {CheckStatus.MATCH, CheckStatus.MISMATCH} and not evidence:
                status = CheckStatus.AMBIGUOUS
                item.notes = (item.notes + "；模型结论缺少证据引用，已降级").strip("；")
            change = ProposedChange(
                type=item.proposed_change.type,
                target=item.proposed_change.target,
                old_value=item.proposed_change.old_value,
                new_value=item.proposed_change.new_value,
                reason=item.proposed_change.reason,
            )
            out.append(
                MatchResult(
                    requirement_id=req.id,
                    status=status,
                    confidence=item.confidence,
                    matched_entry_ids=[e for e in item.matched_entry_ids if e in by_id],
                    current_value=item.current_value,
                    expected_value=item.expected_value or req.expected_value,
                    evidence=evidence,
                    proposed_change=change,
                    source=Source.LLM,
                    notes=item.notes,
                )
            )
        return out
