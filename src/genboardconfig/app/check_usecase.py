"""核对用例：Excel + .c → 逐项差异结论。

两种模式：
- 通用模式：一行 Excel ↔ 一个配置项（config_key / expected_value）
- 档案模式（HSI 等）：一行 Excel ↔ 多个属性（引脚/方向/输出类型/上电电平…）
"""

from __future__ import annotations

import re
from pathlib import Path

from ..domain.excel_schema import ExcelSchema
from ..domain.eswin import EswinEngine
from ..domain.hiview import HiviewEngine
from ..domain.hiview_new import compare_hiview_new_files
from ..domain.hsi import HsiEngine, parse_chip_pin
from ..domain.matcher import Matcher
from ..domain.models import (
    ChangeType,
    CheckResult,
    CheckStatus,
    CheckSummary,
    GPIORequirement,
    Source,
)
from ..domain.normalize import norm_key
from ..domain.planner import Planner, aggregate_attribute_changes, recompute_status
from ..domain.profiles import Profile
from ..domain.rules import RuleEngine
from ..domain.rtk import RtkEngine
from ..infra.cconfig.parser import CConfigParser
from ..infra.excel.reader import ExcelParser
from ..infra.llm.orchestrator import LLMOrchestrator
from .context import ProgressFn, Session

# 送模型的可选功能清单里的噪声：测试脚（TEST12B_OUT3…）对等效性判定无意义
OPTION_NOISE = re.compile(r"^TEST.*_OUT\d+$", re.IGNORECASE)


class CheckUseCase:
    def __init__(
        self,
        excel_parser: ExcelParser,
        c_parser: CConfigParser,
        matcher: Matcher,
        rules: RuleEngine,
        planner: Planner,
        orchestrator: LLMOrchestrator | None = None,
        profile: Profile | None = None,
        settings: object | None = None,
    ):
        self.excel_parser = excel_parser
        self.c_parser = c_parser
        self.matcher = matcher
        self.rules = rules
        self.planner = planner
        self.orchestrator = orchestrator
        self.profile = profile
        self.settings = settings
        self._symbol_overrides: dict[str, str] = {}

    # ------------------------------------------------------------------
    def run(
        self,
        session: Session,
        progress: ProgressFn | None = None,
        use_llm: bool = True,
        schema: ExcelSchema | None = None,
    ) -> CheckResult:
        def report(message: str, percent: float) -> None:
            if progress:
                progress(message, percent)

        if self.profile is not None and self._kind() == "hiview_new":
            return self._run_hiview_new(session, report)

        report("解析 Excel ...", 0.05)
        active_schema = schema if (schema is not None and schema.sheet_name) else None
        excel_result = self.excel_parser.parse(session.excel_path, schema=active_schema)
        report(f"Excel 解析完成：{len(excel_result.requirements)} 行", 0.2)
        report("解析 C 配置文件 ...", 0.3)
        c_result = self.c_parser.parse(session.c_path)
        report(f"C 文件解析完成：{len(c_result.entries)} 个配置项", 0.42)

        session.c_parse = c_result
        session.parser = self.c_parser
        session.warnings.extend(excel_result.warnings)
        session.warnings.extend(c_result.warnings)

        if self.profile is not None and self._kind() == "rtk":
            results, engine = self._run_rtk(excel_result, c_result, report, use_llm)
        elif self.profile is not None and self._kind() == "eswin":
            results, engine = self._run_eswin(excel_result, c_result, report, use_llm)
        elif self.profile is not None and self._kind() == "hiview":
            results, engine = self._run_hiview(excel_result, c_result, report)
        elif self.profile is not None and self._kind() == "hsi":
            results, engine = self._run_profile(excel_result, c_result, report, use_llm)
            entries_by_id = {e.id: e for e in c_result.entries}
            candidates_by_req = {}
        else:
            results = self._run_generic(excel_result, c_result, report, use_llm)
            entries_by_id = {e.id: e for e in c_result.entries}
            engine = None

        summary = self._summarize(results, excel_result, c_result)
        requirements = list(excel_result.requirements)
        if engine is not None:
            session.warnings.extend(getattr(engine, "warnings", []) or [])
        extra: dict = {"profile": self.profile.id if self.profile else "generic"}
        if excel_result.filter_stats:
            extra["filter_stats"] = excel_result.filter_stats
        if schema is not None:
            extra["schema_source"] = schema.source
            if schema.template_id:
                extra["template_id"] = schema.template_id
        check_result = CheckResult(
            requirements=requirements,
            entries=c_result.entries,
            results=results,
            summary=summary,
            excel_path=session.excel_path,
            c_path=session.c_path,
            c_file_hash=c_result.file_hash,
            column_mapping=excel_result.column_mapping,
            llm_calls=self.orchestrator.stats.calls if self.orchestrator else 0,
            llm_tokens=(
                self.orchestrator.stats.prompt_tokens
                + self.orchestrator.stats.completion_tokens
                if self.orchestrator
                else 0
            ),
            llm_errors=self.orchestrator.stats.errors if self.orchestrator else 0,
            llm_events=list(self.orchestrator.stats.events) if self.orchestrator else [],
            warnings=session.warnings,
            extra=extra,
        )
        session.check_result = check_result
        session.profile = self.profile
        report("核对完成", 1.0)
        return check_result

    # ------------------------------------------------------------------
    def _kind(self) -> str:
        """核对模式：rtk（引脚复用表）/ eswin（引脚功能表）/ hiview（XML 引脚配置）/ hsi（端口位表）/ generic。"""
        if self.profile is None:
            return "generic"
        kind = self.profile.c_cfg("kind")
        if kind == "pinshare":
            return "rtk"
        if kind == "eswin_pinfunc":
            return "eswin"
        if kind == "hiview_xml":
            return "hiview"
        if kind == "hiview_new_diff":
            return "hiview_new"
        if any(spec.check != "none" for spec in self.profile.attributes):
            return "hsi"
        return "generic"

    def _is_profile_mode(self) -> bool:
        if self.profile is None:
            return False
        return any(spec.check != "none" for spec in self.profile.attributes)

    def _run_hiview_new(self, session: Session, report: ProgressFn) -> CheckResult:
        """HiView New：直接归一化对比 ScalerTool Save 的 .c 与板级配置 .c。"""
        report("对比 ScalerTool 导出 .c 与板级配置 .c ...", 0.2)
        requirements, entries, results, c_hash, warnings = compare_hiview_new_files(
            session.excel_path, session.c_path
        )
        session.warnings.extend(warnings)
        counts: dict[str, int] = {}
        for res in results:
            counts[res.status.value] = counts.get(res.status.value, 0) + 1
        summary = CheckSummary(
            total=len(results),
            counts=counts,
            mismatches=counts.get(CheckStatus.MISMATCH.value, 0),
            missing=counts.get(CheckStatus.MISSING.value, 0),
            ambiguous=counts.get(CheckStatus.AMBIGUOUS.value, 0),
            match=counts.get(CheckStatus.MATCH.value, 0),
            not_applicable=counts.get(CheckStatus.NOT_APPLICABLE.value, 0),
            unresolved=counts.get(CheckStatus.UNRESOLVED.value, 0),
            excel_rows=len(requirements),
            c_entries=len(entries),
        )
        check_result = CheckResult(
            requirements=requirements,
            entries=entries,
            results=results,
            summary=summary,
            excel_path=session.excel_path,
            c_path=session.c_path,
            c_file_hash=c_hash,
            column_mapping={},
            warnings=session.warnings,
            extra={"profile": self.profile.id if self.profile else "hiview_new"},
        )
        session.check_result = check_result
        session.profile = self.profile
        report("核对完成", 1.0)
        return check_result

    # ------------------------------------------------------------------
    def _run_rtk(
        self, excel_result, c_result, report: ProgressFn, use_llm: bool
    ):
        """RTK：引脚复用表核对。"""
        assert self.profile is not None
        report("按档案核对引脚复用表 ...", 0.5)
        engine = RtkEngine(self.profile, c_result.entries)
        results = engine.check(excel_result.requirements)
        checked = sum(
            1
            for r in results
            if r.status not in {CheckStatus.NOT_APPLICABLE.value}
        )
        report(f"核对完成：{checked}/{len(results)} 行纳入核对", 0.7)

        if use_llm and self.orchestrator is not None:
            self._llm_function_review(results, excel_result.requirements, engine, report)

        report("生成修改建议 ...", 0.95)
        for res in results:
            self._plan_rtk(res)
        return results, engine

    def _run_eswin(
        self, excel_result, c_result, report: ProgressFn, use_llm: bool
    ):
        """ESWIN：按 Excel 行及原顺序核对引脚功能表，只报告不写回。"""
        assert self.profile is not None
        report("按档案核对引脚功能表 ...", 0.5)
        engine = EswinEngine(self.profile, c_result.entries)
        results = engine.check(excel_result.requirements)
        report(f"核对完成：{len(results)} 个 Excel 行", 0.7)

        if use_llm and self.orchestrator is not None and engine.llm_matching:
            items = engine.llm_items()
            if items:
                report(f"大模型兜底定位 {len(items)} 个引脚 ...", 0.75)
                verdicts = self.orchestrator.match_pins(
                    items, progress=lambda msg, p: report(msg, 0.75 + 0.15 * p)
                )
                for item in items:
                    if item["entry_id"] not in verdicts:
                        engine.append_note(
                            item["entry_id"], self._llm_failure_note(item["entry_id"])
                        )
                engine.apply_llm_matches(verdicts, threshold=self._llm_threshold())
                report("大模型定位完成", 0.92)
        if use_llm and self.orchestrator is not None:
            self._llm_function_review(results, excel_result.requirements, engine, report)

        report("整理核对结论 ...", 0.95)
        return results, engine

    def _llm_function_review(
        self, results, requirements, engine, report: ProgressFn
    ) -> None:
        """RTK/ESWIN 功能名等效关系与电气方向交大模型复核。"""
        reqs = {r.id: r for r in requirements}
        items = []
        index = {}
        for res in results:
            attr = res.attribute("function_name")
            elec_attr = res.attribute("elec_type") or res.attribute("gpio_type")
            header_fn = ""
            if attr is not None and attr.status == CheckStatus.AMBIGUOUS.value:
                target_attr = attr
                excel_fn = attr.expected
                header_fn = attr.actual
            elif self._kind() == "eswin":
                # ESWIN：除复用功能外，也将 GPIO_DIS/未知记号等歧义交模型结合注释复核；
                # 通用 GPIO 的特殊类别（I/O、SCL、SDA、ADC）仍保留人工确认。
                if (
                    res.status != CheckStatus.AMBIGUOUS.value
                    or elec_attr is None
                    or elec_attr.status != CheckStatus.AMBIGUOUS.value
                ):
                    continue
                target_attr = elec_attr
                excel_fn = reqs[res.requirement_id].net_name or reqs[res.requirement_id].pin_name_raw if res.requirement_id in reqs else ""
            elif elec_attr is not None and elec_attr.status == CheckStatus.AMBIGUOUS.value:
                # 专用功能未标 (App) 但 L1 无法判定电气类别时，同样交模型复核
                target_attr = elec_attr
                excel_fn = ""
                header_fn = elec_attr.actual
            else:
                continue
            req = reqs.get(res.requirement_id)
            entry = next(
                (e for e in engine.entries if e.id == target_attr.evidence[0].entry_id),
                None,
            ) if target_attr.evidence else None
            if entry is None or req is None:
                continue
            if (
                self._kind() == "eswin"
                and target_attr.name != "function_name"
                and engine._mode(engine._tokens(entry)) != "unknown"
            ):
                continue
            if self._kind() == "eswin" and not header_fn:
                header_fn = engine._selected_function(entry) or entry.value_normalized or entry.value_raw
            rid = res.requirement_id
            payload = {
                "requirement_id": rid,
                "net_name": req.net_name or req.config_key,
                "excel_function": excel_fn,
                "header_function": header_fn,
                "pad": entry.group,
                # 喂给模型的 GPIO 类别必须取 G 列，不能误传期望功能名
                "excel_gpio_type": engine.gpio_category(req),
                # Excel D 列「Description/ Function」：该引脚可复用的功能描述
                "excel_description": engine.description_of(req),
                # Excel H 列「Output PIN 设定类型」：开漏/推挽输出类别
                "excel_output_pin_type": engine.output_pin_type(req),
                "options": self._useful_options(entry.members),
            }
            if self._kind() == "eswin":
                payload["excel_pin_name"] = req.pin_name_raw
                payload["gpio_tokens"] = entry.value_normalized
                payload["code_comment"] = entry.comment if entry.comment != entry.function else ""
            items.append(payload)
            index[rid] = target_attr
        if not items:
            return
        report(f"大模型复核 {len(items)} 条功能名等效关系 ...", 0.75)
        verdicts = self.orchestrator.review_functions(
            items, progress=lambda msg, p: report(msg, 0.75 + 0.15 * p)
        )
        threshold = self._llm_threshold()
        res_by_id = {r.requirement_id: r for r in results}
        for rid, attr in index.items():
            verdict = verdicts.get(rid)
            if verdict is None:
                attr.notes += "；" + self._llm_failure_note(rid)
                continue
            equivalent, confidence, reason, electrical, electrical_reason = verdict
            attr.llm_equivalent = equivalent
            attr.llm_confidence = confidence
            attr.llm_reason = reason
            if confidence < threshold:
                attr.notes += (
                    f"；模型判定：{'等效' if equivalent else '不等效'}"
                    f"（置信度 {confidence:.2f} 低于阈值 {threshold:.2f}，未采纳，待人工确认）"
                    f"——{reason}"
                )
                continue
            if attr.name == "function_name":
                attr.status = CheckStatus.MATCH if equivalent else CheckStatus.MISMATCH
                attr.confidence = confidence
                attr.source = Source.LLM
                attr.notes += (
                    f"；模型判定：{'等效' if equivalent else '不等效'}"
                    f"（置信度 {confidence:.2f}）——{reason}"
                )
                # 电气方向结论同时用于解决该行「方向/类别」属性的歧义
                owner = res_by_id.get(rid)
                elec_attr = (
                    (owner.attribute("elec_type") or owner.attribute("gpio_type"))
                    if owner
                    else None
                )
                if elec_attr is not None and elec_attr.status == CheckStatus.AMBIGUOUS:
                    elec_ok = electrical if electrical is not None else equivalent
                    elec_attr.status = (
                        CheckStatus.MATCH if elec_ok else CheckStatus.MISMATCH
                    )
                    elec_attr.confidence = confidence
                    elec_attr.source = Source.LLM
                    elec_attr.llm_equivalent = elec_ok
                    elec_attr.llm_confidence = confidence
                    elec_attr.llm_reason = electrical_reason or reason
                    elec_attr.notes += (
                        f"；模型判定电气方向"
                        f"{'兼容' if elec_ok else '不兼容'}"
                        f"（置信度 {confidence:.2f}）——{electrical_reason or reason}"
                    )
            else:
                # 仅对 L1 歧义属性（无 (App) 标记）做电气方向复核
                elec_ok = electrical if electrical is not None else equivalent
                attr.status = CheckStatus.MATCH if elec_ok else CheckStatus.MISMATCH
                attr.confidence = confidence
                attr.source = Source.LLM
                attr.llm_equivalent = elec_ok
                attr.notes += (
                    f"；模型判定电气方向{'兼容' if elec_ok else '不兼容'}"
                    f"（置信度 {confidence:.2f}）——{electrical_reason or reason}"
                )
        # 模型复核后必须重算行状态，否则行状态仍是复核前的「歧义」
        for res in results:
            recompute_status(res)
        report("大模型复核完成", 0.92)

    @staticmethod
    def _plan_rtk(res) -> None:
        """RTK 行级修改建议：取属性级变更。"""
        aggregate_attribute_changes(res)

    # ------------------------------------------------------------------
    def _run_hiview(self, excel_result, c_result, report: ProgressFn):
        """HIVIEW：XML 引脚配置核对（按 PIN # 对应，逐属性比对）。"""
        assert self.profile is not None
        report("按档案核对 XML 引脚配置 ...", 0.5)
        engine = HiviewEngine(self.profile, c_result.entries)
        results = engine.check(excel_result.requirements)
        matched = sum(
            1
            for r in results
            if r.status not in {CheckStatus.NOT_APPLICABLE.value}
        )
        report(f"核对完成：{matched}/{len(results)} 行纳入核对", 0.7)
        if matched < len(results):
            report(
                f"提示：XML 共定义 {len(engine.by_pin)} 个引脚，"
                f"Excel 中有 {len(results) - matched} 行未在 XML 中定义（按规则不纳入核对）",
                0.72,
            )
        report("生成核对结论 ...", 0.95)
        for res in results:
            aggregate_attribute_changes(res)
        return results, engine

    # ------------------------------------------------------------------
    def _run_profile(
        self, excel_result, c_result, report: ProgressFn, use_llm: bool
    ):
        assert self.profile is not None
        report("按档案核对端口位表 ...", 0.5)
        engine = HsiEngine(self.profile, c_result.entries)
        results = engine.check(excel_result.requirements)
        report(f"核对完成：{len(results)} 行", 0.7)

        if use_llm and self.orchestrator is not None:
            self._llm_review(results, engine, report)

        report("生成修改建议 ...", 0.95)
        for res in results:
            self._plan_profile(res)
        return results, engine

    def _llm_review(self, results, engine: HsiEngine, report: ProgressFn) -> None:
        """对规则无法判定的残余项，交给大模型复核。"""
        reqs: list[GPIORequirement] = []
        candidates: dict[str, list[dict]] = {}
        index: dict[str, object] = {}
        for res in results:
            for attr in res.attribute_results:
                if not attr.checkable:
                    continue
                if attr.status not in {CheckStatus.AMBIGUOUS, CheckStatus.UNRESOLVED}:
                    continue
                entry = (
                    engine.entries_by_id.get(attr.evidence[0].entry_id)
                    if attr.evidence
                    else None
                )
                if entry is None:
                    continue
                rid = f"{res.requirement_id}#{attr.name}"
                reqs.append(
                    GPIORequirement(
                        id=rid,
                        sheet=res.requirement_id,
                        function_name=attr.label,
                        config_key=entry.key,
                        config_key_norm=norm_key(entry.key),
                        expected_value=attr.expected,
                    )
                )
                candidates[rid] = [
                    {
                        "id": entry.id,
                        "key": entry.key,
                        "value": entry.value_raw,
                        "line": entry.line,
                        "raw": entry.raw_text.strip()[:200],
                    }
                ]
                index[rid] = attr
        if not reqs:
            return
        report(f"大模型复核 {len(reqs)} 条判定不清的项 ...", 0.75)
        llm_results = self.orchestrator.check(
            reqs,
            candidates,
            entries_by_id=engine.entries_by_id,
            progress=lambda msg, p: report(msg, 0.75 + 0.15 * p),
        )
        for lr in llm_results:
            attr = index.get(lr.requirement_id)
            if attr is None:
                continue
            if (
                lr.status in {CheckStatus.MATCH, CheckStatus.MISMATCH}
                and lr.confidence >= 0.7
                and lr.evidence
            ):
                attr.status = lr.status
                attr.confidence = lr.confidence
                attr.source = Source.LLM
                attr.llm_equivalent = lr.status == CheckStatus.MATCH
                attr.llm_confidence = lr.confidence
                attr.llm_reason = lr.notes
                attr.notes += f"；模型复核：{lr.notes}"
                if lr.status == CheckStatus.MISMATCH and lr.proposed_change.type != "none":
                    attr.change = lr.proposed_change
            else:
                attr.notes += "；模型复核未给出确定结论，仍需人工确认"
        for res in results:
            recompute_status(res)
        report("大模型复核完成", 0.92)

    def _llm_threshold(self) -> float:
        """模型结论采纳阈值：设置项优先，其次档案默认值。"""
        default = float(self.profile.c_cfg("llm_confidence_threshold", default=0.7))
        if self.settings is None:
            return default
        return float(self.settings.get("check.llm_confidence_threshold", default))

    @staticmethod
    def _useful_options(members: list[str], limit: int = 12) -> list[str]:
        """可选功能清单：去掉 TESTxxB_OUT* 之类测试脚，只留真正能复用的功能。

        这些测试脚会显著拉长模型输入与推理长度，却对功能等效性判定毫无帮助。
        """
        out = [m for m in (members or []) if m and not OPTION_NOISE.match(m)]
        return out[:limit]

    def _llm_failure_note(self, requirement_id: str = "") -> str:
        """模型未给出结论时，说明原因（调用失败 / 输出被截断 / 漏判等）。"""
        rid = f"{requirement_id} " if requirement_id else ""
        detail = ""
        if self.orchestrator is not None:
            getter = getattr(self.orchestrator, "review_failure", None)
            if callable(getter):
                detail = getter(requirement_id)
        if detail:
            return f"{rid}模型未给出结论，需人工确认：{detail[:160]}"
        if self.orchestrator and self.orchestrator.stats.messages:
            return (
                f"{rid}模型调用失败，未能复核，需人工确认："
                f"{self.orchestrator.stats.messages[-1][:160]}"
            )
        return f"{rid}模型未给出结论，需人工确认"

    @staticmethod
    def _plan_profile(res) -> None:
        """把属性级结论汇总为行级修改建议。"""
        aggregate_attribute_changes(res)

    # ------------------------------------------------------------------
    def _run_generic(
        self, excel_result, c_result, report: ProgressFn, use_llm: bool
    ):
        entries = c_result.entries
        entries_by_id = {e.id: e for e in entries}

        report("归一化与候选匹配 ...", 0.5)
        candidates_by_req: dict[str, list[dict]] = {}
        results = []
        for req in excel_result.requirements:
            candidates = self.matcher.candidates(req, entries)
            candidates_by_req[req.id] = [
                {
                    "id": c.entry.id,
                    "key": c.entry.key,
                    "value": c.entry.value_raw,
                    "owner": c.entry.owner,
                    "line": c.entry.line,
                    "raw": c.entry.raw_text.strip()[:200],
                    "score": round(c.score, 2),
                }
                for c in candidates[:6]
            ]
            results.append(self.rules.decide(req, candidates, entries_by_id))

        report("规则判定完成，整理歧义项 ...", 0.6)
        results = [self.rules.downgrade(r) for r in results]

        if use_llm and self.orchestrator is not None:
            pending = [
                req
                for req, res in zip(excel_result.requirements, results)
                if res.status in {CheckStatus.AMBIGUOUS, CheckStatus.UNRESOLVED}
            ]
            if pending:
                report(f"大模型核对 {len(pending)} 条歧义/未决项 ...", 0.65)
                llm_results = self.orchestrator.check(
                    pending,
                    candidates_by_req,
                    entries_by_id=entries_by_id,
                    progress=lambda msg, p: report(msg, 0.65 + 0.25 * p),
                )
                by_req = {r.requirement_id: r for r in llm_results}
                for idx, res in enumerate(results):
                    replacement = by_req.get(res.requirement_id)
                    if replacement is not None:
                        results[idx] = replacement
                report("大模型核对完成", 0.92)

        report("生成变更建议 ...", 0.95)
        for res in results:
            res.proposed_change = self.planner.plan(res, entries_by_id)
        return results

    @staticmethod
    def _summarize(results, excel_result, c_result) -> CheckSummary:
        counts: dict[str, int] = {}
        for res in results:
            counts[res.status.value] = counts.get(res.status.value, 0) + 1
        return CheckSummary(
            total=len(results),
            counts=counts,
            mismatches=counts.get(CheckStatus.MISMATCH.value, 0),
            missing=counts.get(CheckStatus.MISSING.value, 0),
            ambiguous=counts.get(CheckStatus.AMBIGUOUS.value, 0),
            match=counts.get(CheckStatus.MATCH.value, 0),
            not_applicable=counts.get(CheckStatus.NOT_APPLICABLE.value, 0),
            unresolved=counts.get(CheckStatus.UNRESOLVED.value, 0),
            excel_rows=len(excel_result.requirements),
            c_entries=len(c_result.entries),
        )


def build_matcher(aliases: dict) -> Matcher:
    return Matcher((aliases or {}).get("config_key_aliases") or {})


def build_rules(aliases: dict, threshold: float) -> RuleEngine:
    return RuleEngine(
        value_aliases=(aliases or {}).get("value_aliases") or {},
        confidence_threshold=threshold,
    )


def build_planner() -> Planner:
    return Planner()


def describe_key(req_config_key: str) -> str:
    return norm_key(req_config_key)
