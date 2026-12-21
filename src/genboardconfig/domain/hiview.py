"""HIVIEW 档案核对引擎（XML 引脚配置）。

对应关系（依据 samples/HIVIEW 样例与需求）：

    XML <PinIndex Value="N">        ↔ Excel「PIN #」
    XML <Function Name="...">       ↔ Excel「Schematic Function」
    XML <Pull Value="n">            ↔ Excel「Output PIN 设定类型」
    XML <DriverCap Value="n">       ↔ Excel「Driver Cap(驱动能力)」
    XML <Direction Value="n">       ↔ Excel「GPIO  TYPE(输入输出类别)」
    XML <DefaultLevel Value="n">    ↔ Excel「HW Initial」

取值比较忽略大小写差异；两侧都是「不适用」（NA / /）时不参与判定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import (
    AttributeResult,
    CheckStatus,
    ConfigEntry,
    EntryKind,
    Evidence,
    GPIORequirement,
    MatchResult,
    Source,
)
from .planner import aggregate_attribute_changes
from .profiles import Profile

# 状态严重度排序（取最严重者作为行状态）
_SEVERITY = {
    CheckStatus.MATCH.value: 0,
    CheckStatus.NOT_APPLICABLE.value: 1,
    CheckStatus.UNRESOLVED.value: 2,
    CheckStatus.AMBIGUOUS.value: 3,
    CheckStatus.MISSING.value: 4,
    CheckStatus.MISMATCH.value: 5,
}

# Excel 属性 → XML 侧角色
_ATTR_ROLES = {
    "function_name": "function_name",
    "pull": "pull",
    "driver_cap": "driver_cap",
    "direction": "direction",
    "default_level": "default_level",
}


def _fold(text: str) -> str:
    """比较用归一化：忽略大小写与首尾空白。"""
    return (text or "").strip().casefold()


@dataclass
class HiviewEngine:
    profile: Profile
    entries: list[ConfigEntry]

    def __post_init__(self) -> None:
        # 引脚号 → {属性角色: 条目}
        self.by_pin: dict[str, dict[str, ConfigEntry]] = {}
        for entry in self.entries:
            if entry.kind != EntryKind.HIVIEW_ATTR:
                continue
            self.by_pin.setdefault(entry.group, {})[entry.role] = entry
        self.missing_action = str(self.profile.c_cfg("missing_action") or "skip")
        self.na_values = {v.strip().upper() for v in (self.profile.na_values or [])}
        pattern = str(self.profile.c_cfg("pin_index_pattern") or "").strip()
        self.pin_pattern = re.compile(pattern) if pattern else None

    # ------------------------------------------------------------------
    def check(self, requirements: list[GPIORequirement]) -> list[MatchResult]:
        return [self._check_one(req) for req in requirements]

    @staticmethod
    def _pin_of(req: GPIORequirement) -> str:
        """取该行的引脚号（档案里的对应键）。"""
        for field in ("pin_index", "pin_name", "bom_ref"):
            value = (req.raw.get(field) or "").strip()
            if value:
                return value
        return ""

    def _check_one(self, req: GPIORequirement) -> MatchResult:
        pin_index = self._pin_of(req)
        result = MatchResult(
            requirement_id=req.id,
            expected_value=req.expected_value,
            source=Source.DETERMINISTIC,
            notes="",
        )
        result.symbol = f"PIN #{pin_index}" if pin_index else ""

        # 非引脚行（章节标题、空行等）：不纳入核对
        if not pin_index or (self.pin_pattern and not self.pin_pattern.match(pin_index)):
            result.status = CheckStatus.NOT_APPLICABLE
            result.notes = (
                f"「{pin_index}」不是合法引脚号（章节标题等），不纳入核对"
                if pin_index
                else "该行没有引脚号，不纳入核对"
            )
            self._fill_skipped(result, req)
            return result

        attrs = self.by_pin.get(pin_index)
        if not attrs:
            return self._unmatched_pin(result, req, pin_index)

        for spec in req.attributes:
            role = _ATTR_ROLES.get(spec.name)
            if role is None:
                continue
            entry = attrs.get(role)
            result.attribute_results.append(
                self._compare(req, spec, entry, pin_index)
            )

        # Excel 侧没取到值（列未映射或单元格为空）→ 无法核对，整行不能判「一致」
        unresolved = [
            a
            for a in result.attribute_results
            if a.status == CheckStatus.UNRESOLVED.value and not a.expected
        ]
        if unresolved:
            # 关键属性没取到值（列未映射或单元格为空）→ 无法完整核对，
            # 不能因为其余属性一致就判「一致」
            result.status = CheckStatus.UNRESOLVED
            result.confidence = 0.4
            result.notes = (
                f"PIN #{pin_index}：Excel 未取到"
                + "、".join(f"「{a.label}」" for a in unresolved)
                + " 的值（列未映射或单元格为空），无法完整核对"
            )
            aggregate_attribute_changes(result)
            return result

        checkable = [a for a in result.attribute_results if a.checkable]
        if not checkable:
            result.status = CheckStatus.NOT_APPLICABLE
            result.confidence = 0.6
            result.notes = f"PIN #{pin_index}：无可判定的属性"
        else:
            result.status = max(
                (a.status for a in checkable), key=lambda s: _SEVERITY.get(s, 0)
            )
            result.confidence = min((a.confidence for a in checkable), default=0.9)

        diffs = [
            f"{a.label}：期望 {a.expected}，实际 {a.actual}"
            for a in result.attribute_results
            if a.status == CheckStatus.MISMATCH.value
        ]
        notes = f"PIN #{pin_index} 与 XML 定义一致"
        if diffs:
            notes = f"PIN #{pin_index}：" + "；".join(diffs)
        result.notes = notes
        aggregate_attribute_changes(result)
        return result

    # ------------------------------------------------------------------
    def _fill_skipped(self, result: MatchResult, req: GPIORequirement) -> None:
        for attr in req.attributes:
            result.attribute_results.append(
                AttributeResult(
                    name=attr.name,
                    label=attr.label,
                    expected=attr.value,
                    normalized=attr.normalized,
                    actual="",
                    status=CheckStatus.NOT_APPLICABLE,
                    checkable=False,
                    confidence=0.5,
                    notes=result.notes,
                )
            )

    def _unmatched_pin(
        self, result: MatchResult, req: GPIORequirement, pin_index: str
    ) -> MatchResult:
        """XML 中没有该引脚。"""
        if self.missing_action == "report":
            result.status = CheckStatus.MISSING
            result.notes = f"XML 中未定义 PIN #{pin_index}"
        else:
            result.status = CheckStatus.NOT_APPLICABLE
            result.notes = f"XML 中未定义 PIN #{pin_index}，按规则不纳入核对"
        for attr in req.attributes:
            result.attribute_results.append(
                AttributeResult(
                    name=attr.name,
                    label=attr.label,
                    expected=attr.value,
                    normalized=attr.normalized,
                    actual="",
                    status=CheckStatus.NOT_APPLICABLE,
                    checkable=False,
                    confidence=0.5,
                    notes=result.notes,
                )
            )
        return result

    def _compare(
        self,
        req: GPIORequirement,
        spec,
        entry: ConfigEntry | None,
        pin_index: str,
    ) -> AttributeResult:
        """比对单个属性。"""
        expected = spec.value or ""
        result = AttributeResult(
            name=spec.name,
            label=spec.label,
            expected=expected,
            normalized=spec.normalized,
            actual="",
            source=Source.DETERMINISTIC,
        )
        if entry is None:
            result.status = CheckStatus.UNRESOLVED
            result.checkable = False
            result.notes = f"XML 的 PIN #{pin_index} 未给出该属性"
            return result

        actual = entry.value_raw or ""
        result.actual = actual
        result.evidence = [
            Evidence(entry_id=entry.id, line=entry.line, snippet=entry.raw_text.strip())
        ]
        result.notes = entry.context

        # Excel 侧没取到值 → 列未映射或单元格为空，无法核对（不是 NA）
        if not expected:
            result.status = CheckStatus.UNRESOLVED
            result.checkable = False
            result.notes = "Excel 未取到该属性的值（列未映射或单元格为空），无法核对"
            return result

        # 两侧任一为「不适用」→ 不参与判定
        if self._is_na(expected) or self._is_na(actual):
            result.status = CheckStatus.NOT_APPLICABLE
            result.checkable = False
            if self._is_na(expected):
                reason = f"Excel 侧标注「{expected}」（未指定/NA）"
            else:
                reason = f"XML 侧为「{actual}」（NA）"
            result.notes = f"{entry.context}；{reason}，不参与判定"
            return result

        if _fold(expected) == _fold(actual):
            result.status = CheckStatus.MATCH
            result.checkable = True
            result.confidence = 0.95
        else:
            result.status = CheckStatus.MISMATCH
            result.checkable = True
            result.confidence = 0.9
        return result

    def _is_na(self, value: str) -> bool:
        text = (value or "").strip().upper()
        if not text:
            return True
        return text in self.na_values
