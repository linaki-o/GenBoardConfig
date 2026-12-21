"""ESWIN 档案核对引擎（PINFUNC 引脚功能表）。

与 NTK / RTK 一样，ESWIN 以 **Excel 行及其顺序**为驱动。HSI C 列「PIN Name」
首项用于定位代码注释里的网络名（如 ``//TRST_N      [STB_GPIO_004]``），再把
Excel 的方向/输出类型与代码中生效的 GPIO 记号一一对应：

  L0 定位 —— HSI 的 C 列「PIN Name」首项精确匹配代码注释网络名
  L1 兜底 —— 精确匹配不上的 Excel 行交给大模型判断是否同一代码引脚（可关闭）
  L2 判定 —— 生效 enum 与 HSI C 列首项/F 列功能对应，且 GPIO 方向/类型兼容 → 一致
  L3 复核 —— 功能名未直接对应时交模型判断等效性；通用 GPIO 的特殊类别仍需人工确认
  L4 缺失 —— Code 无对应区块、HSI 未填方向/输出类型 → 缺失并提醒

Code 中存在但 Excel 未列出的引脚区块不参与核对，也不生成结果。

评审结论：本引擎只出结论与建议，**不生成可自动写回的修改**。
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
from .profiles import Profile

SEVERITY = {
    CheckStatus.MATCH.value: 0,
    CheckStatus.NOT_APPLICABLE.value: 1,
    CheckStatus.UNRESOLVED.value: 2,
    CheckStatus.AMBIGUOUS.value: 3,
    CheckStatus.MISSING.value: 4,
    CheckStatus.MISMATCH.value: 5,
}

RE_GPIO_FUNC = re.compile(r"^GPIO_(?:(INPUT|OUTPUT)_)?F\d+$")
RE_ACTIVE_ENUM = re.compile(r"\bE_PIN_CFG_\d+_([A-Z0-9_]+)\b", re.IGNORECASE)
RE_NON_ALNUM = re.compile(r"[^A-Z0-9]+")
RE_WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def norm_token(text: str) -> str:
    """网络名/引脚名归一化：转大写并去掉所有非字母数字（``LT-SCL`` → ``LTSCL``）。"""
    return RE_NON_ALNUM.sub("", (text or "").upper())


def pin_key(raw_pin_name: str) -> str:
    """HSI C 列「PIN Name」首项（形如 ``TMS/EINT0/SPI0_DIO0``）。"""
    return norm_token((raw_pin_name or "").split("/")[0])


def function_key(text: str) -> str:
    """功能名归一化：忽略括号标注与分隔符，但保留词边界供前缀别名判断。"""
    cleaned = re.sub(r"\(.*?\)", " ", text or "")
    return re.sub(r"[^A-Z0-9]+", "_", cleaned.upper()).strip("_")


def comment_keys(text: str) -> list[str]:
    """代码备注定位键：支持 ``PWR_CTRL0 -> VDDQ_EN`` 等别名。"""
    keys = [norm_token(part) for part in re.split(r"->|→|/", text or "")]
    return list(dict.fromkeys(key for key in keys if key))


def _words(text: str) -> set[str]:
    return {w for w in RE_WORD_SPLIT.split((text or "").upper()) if w}


@dataclass
class EswinEngine:
    profile: Profile
    entries: list[ConfigEntry]

    def __post_init__(self) -> None:
        cfg = self.profile.c_config or {}
        self.pin_entries = [e for e in self.entries if e.kind == EntryKind.ESWIN_BLOCK]
        self.gpio_input = str(cfg.get("gpio_input") or "GPIO_I").upper()
        self.gpio_outputs = {
            str(v).upper() for v in (cfg.get("gpio_outputs") or ["GPIO_OD", "GPIO_PP"])
        }
        self.gpio_nc = str(cfg.get("gpio_nc") or "GPIO_NC").upper()
        self.confirm_types = {str(v).upper() for v in (cfg.get("confirm_types") or [])}
        self.member_suffix = {
            str(k).upper(): str(v) for k, v in (cfg.get("gpio_member_suffix") or {}).items()
        }
        self.llm_matching = bool(cfg.get("llm_pin_matching", True))
        self.llm_threshold = float(cfg.get("llm_confidence_threshold", 0.7))
        self.candidate_limit = int(cfg.get("llm_candidate_limit", 10))

        self.warnings: list[str] = []
        self._rows: list[GPIORequirement] = []
        self._by_function: dict[str, list[ConfigEntry]] = {}
        self._entries_by_id = {entry.id: entry for entry in self.pin_entries}
        self._results: list[MatchResult] = []
        self._result_by_req: dict[str, MatchResult] = {}
        self._matched: dict[str, str] = {}
        self._missing_kind: dict[str, str] = {}
        self._claimed: dict[str, str] = {}
        self._claimed_entry_ids: set[str] = set()
        self._llm_candidates: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    def check(self, requirements: list[GPIORequirement]) -> list[MatchResult]:
        self._rows = list(requirements)
        self._by_function = {}
        for entry in self.pin_entries:
            for key in comment_keys(entry.function):
                self._by_function.setdefault(key, []).append(entry)

        self._results = []
        self._result_by_req = {}
        self._claimed = {}
        self._claimed_entry_ids = set()
        self._missing_kind = {}
        self._matched = {}
        self._llm_candidates = {}
        for req in self._rows:
            result = self._build(req)
            self._results.append(result)
            self._result_by_req[req.id] = result
        self._collect_warnings()
        return self._results

    # ------------------------------------------------------------------
    @classmethod
    def _is_nc(cls, req: GPIORequirement) -> bool:
        net = re.sub(r"\s+", "", cls._net_name_of(req)).upper()
        return net in {"NC", "N/C", "N.C.", "N.C"}

    def _nc_skip(self, req: GPIORequirement) -> MatchResult:
        name = self._pin_name_of(req) or self._net_name_of(req) or req.id
        return MatchResult(
            requirement_id=req.id,
            status=CheckStatus.MATCH,
            display_label="NC跳过",
            confidence=1.0,
            source=Source.DETERMINISTIC,
            expected_value="NC",
            notes=f"HSI 第 {req.row_no} 行 · {name}；HSI 明确标注 NC，无需核对，直接跳过",
        )

    def _build(self, req: GPIORequirement) -> MatchResult:
        if self._is_nc(req):
            self._matched[req.id] = "nc"
            # 若该 NC 行能确定性定位到某个 Code 区块，仅标记为已认领，
            # 防止该区块在 llm_items() 中被误送给 match_pins 与其它行硬配。
            entry, method, _note = self._locate(req)
            if entry is not None and method == "exact":
                self._claimed_entry_ids.add(entry.id)
            return self._nc_skip(req)
        entry, method, note = self._locate(req)
        self._matched[req.id] = method
        if entry is None:
            return self._unmatched(req, note, ambiguous=method == "ambiguous")
        self._claimed[req.id] = entry.id
        self._claimed_entry_ids.add(entry.id)
        return self._judge(entry, req, method, note)

    def _locate(self, req: GPIORequirement) -> tuple[ConfigEntry | None, str, str]:
        pin_name = self._pin_name_of(req)
        names = [part.strip() for part in pin_name.split("/") if part.strip()]
        for index, name in enumerate(names):
            candidates = self._by_function.get(pin_key(name), [])
            pool = [e for e in candidates if e.id not in self._claimed_entry_ids]
            if not pool:
                continue
            if len(pool) > 1:
                lines = "、".join(f"L{e.line}" for e in pool[:5])
                return (
                    None,
                    "ambiguous",
                    f"HSI 的 PIN Name 第 {index + 1} 项「{name}」命中多个代码区块"
                    f"（{lines}），需人工确认",
                )
            note = (
                ""
                if index == 0
                else f"HSI C 列首项未命中，改用第 {index + 1} 项「{name}」定位"
            )
            return pool[0], "exact", note
        return None, "none", ""

    def _judge(
        self,
        entry: ConfigEntry,
        req: GPIORequirement,
        method: str,
        match_note: str,
    ) -> MatchResult:
        tokens = self._tokens(entry)
        mode = self._mode(tokens)
        described = self._describe(entry, tokens)
        evidence = [
            Evidence(entry_id=entry.id, line=entry.line, snippet=entry.raw_text.strip())
        ]
        self._missing_kind.pop(req.id, None)

        selected = self._selected_function(entry)
        function = self._judge_function(req, selected, mode, evidence)
        function_matched = bool(
            function is not None and function.status == CheckStatus.MATCH
        )
        elec = self._judge_direction(
            entry, req, mode, described, evidence, tokens, selected, function_matched
        )
        io = self._judge_output(
            entry, req, mode, described, evidence, tokens, selected, function_matched
        )
        attributes = [elec, io]
        if function is not None:
            attributes.append(function)

        result = MatchResult(
            requirement_id=req.id,
            matched_entry_ids=[entry.id],
            evidence=evidence,
            attribute_results=attributes,
            symbol=entry.group,
            source=Source.LLM if method == "llm" else Source.DETERMINISTIC,
            expected_value=elec.expected,
            current_value="|".join(tokens),
        )
        self._apply_status(result)
        if result.status == CheckStatus.MISSING:
            result.missing_source = "hsi"

        parts = [f"HSI 第 {req.row_no} 行 · {entry.owner}（{entry.group or '—'}）{described}"]
        if match_note:
            parts.append(match_note)
        diffs = [
            f"{a.label}：期望 {a.expected}，实际 {a.actual or '—'}"
            for a in result.attribute_results
            if a.checkable and a.status == CheckStatus.MISMATCH.value
        ]
        if diffs:
            parts.append("；".join(diffs))
            parts.append(self._suggestion(entry, self._target_of(req)))
        result.notes = "；".join(part for part in parts if part)
        if result.missing_source == "hsi":
            result.notes = "HSI 缺失信息；" + result.notes
        return result

    def _unmatched(
        self, req: GPIORequirement, note: str, ambiguous: bool = False
    ) -> MatchResult:
        reason = note or "板级配置中未找到与该 Excel 行对应的引脚区块"
        status = CheckStatus.AMBIGUOUS if ambiguous else CheckStatus.MISSING
        confidence = 0.5 if ambiguous else 0.9
        gpio = self._attr(req, "gpio_type")
        gpio_raw = (gpio.value or "").strip() if gpio else ""
        gpio_norm = (gpio.normalized or "").strip().upper() if gpio else ""
        io = self._attr(req, "io_type")
        io_raw = (io.value or "").strip() if io else ""
        is_output = gpio_norm == "OUT"
        attrs = [
            AttributeResult(
                name="gpio_type",
                label="方向/类别",
                normalized=gpio_norm,
                expected=gpio_raw,
                actual="",
                status=status,
                checkable=True,
                confidence=confidence,
                notes=f"{reason}，无法核对方向/类别",
            ),
            AttributeResult(
                name="io_type",
                label="输出类型",
                normalized=(io.normalized or "") if io else "",
                expected=io_raw,
                actual="",
                status=status if is_output else CheckStatus.NOT_APPLICABLE,
                checkable=is_output,
                confidence=confidence if is_output else 0.6,
                notes=(
                    f"{reason}，无法核对输出类型"
                    if is_output
                    else f"HSI 方向为「{gpio_raw or '未填'}」（非输出），输出类型列不适用"
                ),
            ),
        ]
        name = self._net_name_of(req) or self._pin_name_of(req) or req.id
        return MatchResult(
            requirement_id=req.id,
            status=status,
            confidence=confidence,
            attribute_results=attrs,
            source=Source.DETERMINISTIC,
            expected_value=gpio_raw,
            missing_source="" if ambiguous else "code",
            notes=(
                f"HSI 第 {req.row_no} 行 · {name}；"
                f"{'歧义' if ambiguous else 'Code 缺失信息'}；{reason}"
            ),
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _selected_function(entry: ConfigEntry) -> str:
        """从生效 #define 右值提取 ``E_PIN_CFG_<n>_<FUNC>`` 的功能后缀。"""
        match = RE_ACTIVE_ENUM.search(entry.value_raw or "")
        return match.group(1).upper() if match else ""

    @staticmethod
    def _expected_function_names(req: GPIORequirement) -> list[tuple[str, str]]:
        """功能期望来源：优先 F 列原理图功能/别名，再兼容 C 列首项。"""
        names: list[tuple[str, str]] = []
        net_name = EswinEngine._net_name_of(req)
        for part in re.split(r"[/→]", net_name):
            if part.strip():
                names.append((part.strip(), "F"))
        pin_name = EswinEngine._pin_name_of(req)
        first = pin_name.split("/")[0].strip()
        if first:
            names.append((first, "C"))
        return names

    def _judge_function(
        self,
        req: GPIORequirement,
        selected: str,
        mode: str,
        evidence: list[Evidence],
    ) -> AttributeResult | None:
        if mode != "func":
            return None
        expected = self._net_name_of(req) or self._pin_name_of(req)
        common = dict(
            name="function_name",
            label="功能名",
            expected=expected,
            actual=selected or "（未解析 enum 功能名）",
            evidence=evidence,
            checkable=True,
        )
        if not selected:
            return AttributeResult(
                **common,
                status=CheckStatus.AMBIGUOUS,
                confidence=0.4,
                notes="代码使用功能复用，但无法从生效右值解析 E_PIN_CFG_<n>_<FUNC> 功能名",
            )
        selected_key = function_key(selected)
        for candidate, source in self._expected_function_names(req):
            candidate_key = function_key(candidate)
            same = selected_key == candidate_key
            prefixed_alias = (
                len(candidate_key) >= 4
                and selected_key.endswith(f"_{candidate_key}")
            )
            if same or prefixed_alias:
                return AttributeResult(
                    **common,
                    status=CheckStatus.MATCH,
                    confidence=0.98,
                    notes=f"生效 enum 功能「{selected}」与 HSI {source} 列「{candidate}」对应",
                )
        return AttributeResult(
            **common,
            status=CheckStatus.AMBIGUOUS,
            confidence=0.5,
            notes=(
                f"生效 enum 功能「{selected}」未直接对应 HSI F 列功能或 C 列首项，"
                "需模型复核功能等效性"
            ),
        )

    @staticmethod
    def _function_direction(tokens: list[str]) -> str:
        for token in tokens:
            match = RE_GPIO_FUNC.match(token)
            if match:
                return {"INPUT": "IN", "OUTPUT": "OUT"}.get(match.group(1) or "", "")
        return ""

    @staticmethod
    def _actual_value(
        entry: ConfigEntry, mode: str, tokens: list[str], selected: str
    ) -> str:
        """属性「实际值」显示：避免把 E_PIN_CFG_*_GPIO_DIS 等有效定义抹成 unknown。"""
        if mode == "func" and selected:
            return selected
        if mode == "unknown":
            return (entry.value_raw or "").strip() or "|".join(tokens) or "unknown"
        return mode

    def _judge_direction(
        self,
        entry: ConfigEntry,
        req: GPIORequirement,
        mode: str,
        described: str,
        evidence: list[Evidence],
        tokens: list[str],
        selected: str,
        function_matched: bool,
    ) -> AttributeResult:
        attr = self._attr(req, "gpio_type")
        raw = (attr.value or "").strip() if attr else ""
        norm = (attr.normalized or "").strip().upper() if attr else ""
        actual = self._actual_value(entry, mode, tokens, selected)
        common = dict(
            name="gpio_type",
            label="方向/类别",
            normalized=norm,
            actual=actual,
            evidence=evidence,
        )
        if not raw:
            self._missing_kind[req.id] = "no_direction"
            return AttributeResult(
                **common,
                expected="（HSI 未填方向/类别）",
                status=CheckStatus.MISSING,
                checkable=True,
                confidence=0.9,
                notes=f"HSI 未填写 GPIO TYPE，无法核对；代码当前为 {described}",
            )
        if norm not in {"IN", "OUT"} | self.confirm_types:
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.AMBIGUOUS,
                checkable=True,
                confidence=0.4,
                notes=f"未登记的 HSI 方向/类别「{raw}」，需人工确认",
            )
        if mode == "unknown":
            token_text = "|".join(tokens) or "空"
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.AMBIGUOUS,
                checkable=True,
                confidence=0.4,
                notes=f"代码生效值为 {actual}（{token_text}），非通用输入/输出或标准复用功能，需人工确认",
            )
        if mode == "func":
            if not function_matched:
                return AttributeResult(
                    **common,
                    expected=raw,
                    status=CheckStatus.AMBIGUOUS,
                    checkable=True,
                    confidence=0.5,
                    notes=(
                        f"代码使用功能复用（{selected or '|'.join(tokens)}），"
                        "功能名尚未与 HSI 对应，需复核"
                    ),
                )
            direction = self._function_direction(tokens)
            compatible = True
            if direction == "OUT":
                compatible = norm in {"OUT", "I/O", "SCL", "SDA"}
            elif direction == "IN":
                compatible = norm in {"IN", "I/O", "SCL", "SDA", "ADC"}
            gpio_text = "|".join(tokens)
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.MATCH if compatible else CheckStatus.MISMATCH,
                checkable=True,
                confidence=0.95 if compatible else 0.92,
                notes=(
                    f"生效 enum「{selected}」与 HSI 功能对应，GPIO 记号 {gpio_text} "
                    f"与方向/类别「{raw}」兼容"
                    if compatible
                    else f"GPIO 记号 {gpio_text} 表示 {direction}，与 HSI「{raw}」不兼容"
                ),
            )
        if norm in self.confirm_types:
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.AMBIGUOUS,
                checkable=True,
                confidence=0.5,
                notes=(
                    f"HSI 标注「{raw}」无法与通用 GPIO 记号一一对应，需人工确认；"
                    f"代码当前为 {described}"
                ),
            )
        if norm == "IN":
            return self._verdict(
                common,
                expected=raw,
                ok=mode == self.gpio_input,
                target=self.gpio_input,
                mode=mode,
                why=f"HSI 要求输入（{raw}）",
                described=described,
            )
        return self._verdict(
            common,
            expected=raw,
            ok=mode in self.gpio_outputs,
            target="/".join(sorted(self.gpio_outputs)),
            mode=mode,
            why=f"HSI 要求输出（{raw}）",
            described=described,
        )

    def _judge_output(
        self,
        entry: ConfigEntry,
        req: GPIORequirement,
        mode: str,
        described: str,
        evidence: list[Evidence],
        tokens: list[str],
        selected: str,
        function_matched: bool,
    ) -> AttributeResult:
        io = self._attr(req, "io_type")
        raw = (io.value or "").strip() if io else ""
        norm = (io.normalized or "").strip().upper() if io else ""
        g = self._attr(req, "gpio_type")
        g_raw = (g.value or "").strip() if g else ""
        g_norm = (g.normalized or "").strip().upper() if g else ""
        actual = self._actual_value(entry, mode, tokens, selected)
        common = dict(
            name="io_type",
            label="输出类型",
            normalized=norm,
            actual=actual,
            evidence=evidence,
        )
        if g_norm != "OUT":
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.NOT_APPLICABLE,
                checkable=False,
                confidence=0.6,
                notes=f"HSI 方向为「{g_raw or '未填'}」（非输出），输出类型列不适用",
            )
        if mode == "unknown":
            token_text = "|".join(tokens) or "空"
            extra = "；HSI 未填写输出类型" if not raw else ""
            return AttributeResult(
                **common,
                expected=raw or "（HSI 未填输出类型）",
                status=CheckStatus.AMBIGUOUS,
                checkable=True,
                confidence=0.4,
                notes=f"代码生效值为 {actual}（{token_text}），非标准通用输出，需人工确认{extra}",
            )
        if not raw:
            self._missing_kind.setdefault(req.id, "no_output_type")
            return AttributeResult(
                **common,
                expected="（HSI 未填输出类型）",
                status=CheckStatus.MISSING,
                checkable=True,
                confidence=0.9,
                notes=(
                    "HSI 标注为输出但未填写 Output PIN 设置类型，无法判定开漏/推挽；"
                    f"代码当前为 {described}"
                ),
            )
        target = norm if norm in self.gpio_outputs else ""
        if not target:
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.AMBIGUOUS,
                checkable=True,
                confidence=0.4,
                notes=f"未登记的输出类型取值「{raw}」，需人工确认",
            )
        if mode == "func":
            push_pull_pwm = "PUSH-PULL" in raw.upper() and "PWM" in raw.upper()
            if function_matched and push_pull_pwm:
                compatible = "PWM" in selected.upper()
                return AttributeResult(
                    **common,
                    expected=raw,
                    status=CheckStatus.MATCH if compatible else CheckStatus.MISMATCH,
                    checkable=True,
                    confidence=0.95 if compatible else 0.92,
                    notes=(
                        f"HSI 要求推挽 PWM，生效 enum「{selected}」属于 PWM 功能"
                        if compatible
                        else f"HSI 要求推挽 PWM，但生效 enum「{selected}」不是 PWM 功能"
                    ),
                )
            return AttributeResult(
                **common,
                expected=raw,
                status=CheckStatus.NOT_APPLICABLE,
                checkable=False,
                confidence=0.6,
                notes=f"配置使用专用功能「{selected or mode}」，开漏/推挽由功能本身决定",
            )
        return self._verdict(
            common,
            expected=raw,
            ok=mode == target,
            target=target,
            mode=mode,
            why=f"HSI 要求「{raw}」",
            described=described,
        )

    @staticmethod
    def _verdict(
        common: dict,
        expected: str,
        ok: bool,
        target: str,
        mode: str,
        why: str,
        described: str,
    ) -> AttributeResult:
        if ok:
            return AttributeResult(
                **common,
                expected=expected,
                status=CheckStatus.MATCH,
                checkable=True,
                confidence=0.95,
                notes=f"{why}，代码配置为 {mode}，一致",
            )
        return AttributeResult(
            **common,
            expected=expected,
            status=CheckStatus.MISMATCH,
            checkable=True,
            confidence=0.92,
            notes=f"{why}，应配置为 {target}，代码实际为 {mode}（{described}）",
        )

    # ------------------------------------------------------------------
    def llm_items(self) -> list[dict]:
        """把未匹配代码区块与未匹配 Excel 行的候选关系交给模型复核。"""
        items: list[dict] = []
        self._llm_candidates = {}
        for entry in self.pin_entries:
            if entry.id in self._claimed_entry_ids:
                continue
            cands = self._shortlist(entry)
            if not cands:
                continue
            self._llm_candidates[entry.id] = [r.id for r in cands]
            items.append(
                {
                    "entry_id": entry.id,
                    "net_name": entry.function,
                    "gpio_name": entry.group,
                    "macro": entry.owner,
                    "options": list(entry.members[:12]),
                    "candidates": [
                        {
                            "requirement_id": r.id,
                            "row_no": r.row_no,
                            "pin_name": self._pin_name_of(r),
                            "net_name": self._net_name_of(r),
                            "gpio_type": self._attr_value(r, "gpio_type"),
                            "io_type": self._attr_value(r, "io_type"),
                        }
                        for r in cands
                    ],
                }
            )
        return items

    def apply_llm_matches(
        self, verdicts: dict[str, tuple[str, float, str]], threshold: float | None = None
    ) -> None:
        """在原 Excel 行上采纳模型匹配；置信度不足时保留缺失结论。"""
        limit = self.llm_threshold if threshold is None else threshold
        for entry_id, (req_id, confidence, reason) in verdicts.items():
            entry = self._entries_by_id.get(entry_id)
            req = next((r for r in self._rows if r.id == req_id), None) if req_id else None
            old = self._result_by_req.get(req.id) if req is not None else None
            if old is not None and confidence < limit:
                old.notes += (
                    f"；模型未能定位代码引脚（置信度 {confidence:.2f}，阈值 {limit:.2f}）"
                    f"——{reason}"
                )
                continue
            if (
                entry is None
                or req is None
                or old is None
                or entry.id in self._claimed_entry_ids
                or req.id in self._claimed
            ):
                continue
            self._claimed[req.id] = entry.id
            self._claimed_entry_ids.add(entry.id)
            new = self._judge(
                entry,
                req,
                "llm",
                f"由大模型匹配到代码区块 {entry.owner}（置信度 {confidence:.2f}）——{reason}",
            )
            self._replace(old, new)
            self._matched[req.id] = "llm"
        self._collect_warnings()

    def append_note(self, entry_id: str, note: str) -> None:
        if not note:
            return
        for req_id in self._llm_candidates.get(entry_id, []):
            result = self._result_by_req.get(req_id)
            if result is not None:
                result.notes += "；" + note

    # ------------------------------------------------------------------
    def _shortlist(self, entry: ConfigEntry) -> list[GPIORequirement]:
        key = norm_token(entry.function)
        if not key:
            return []
        key_words = _words(entry.function)
        scored: list[tuple[float, int, GPIORequirement]] = []
        for req in self._rows:
            if self._matched.get(req.id) != "none":
                continue
            score = 0.0
            for token in self._tokens_of(req):
                if token == key:
                    score = max(score, 3.0)
                elif len(key) >= 3 and len(token) >= 3 and (key in token or token in key):
                    score = max(score, 1.5)
            shared = key_words & (
                _words(self._pin_name_of(req)) | _words(self._net_name_of(req))
            )
            score += 0.5 * len(shared)
            if score > 0:
                scored.append((score, req.row_no, req))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [req for _score, _row, req in scored[: self.candidate_limit]]

    def _tokens_of(self, req: GPIORequirement) -> set[str]:
        out: set[str] = set()
        for text in (self._pin_name_of(req), self._net_name_of(req)):
            for part in re.split(r"[/→]", text or ""):
                token = norm_token(part)
                if token:
                    out.add(token)
        return out

    def _target_of(self, req: GPIORequirement) -> str:
        """HSI 期望的 GPIO 记号（输出类未填输出类型时没有明确目标）。"""
        g = self._attr(req, "gpio_type")
        norm = (g.normalized or "").strip().upper() if g else ""
        if norm == "IN":
            return self.gpio_input
        if norm == "OUT":
            io = self._attr(req, "io_type")
            io_norm = (io.normalized or "").strip().upper() if io else ""
            return io_norm if io_norm in self.gpio_outputs else ""
        return ""

    def _suggestion(self, entry: ConfigEntry, target: str) -> str:
        """只给建议，不生成可写回的修改：指出该改成哪个枚举成员。"""
        suffix = self.member_suffix.get(target, "")
        if not suffix or suffix not in entry.members:
            return ""
        prefix = entry.owner.replace("PIN_CFG_", "E_PIN_CFG_")
        return f"建议改为 {prefix}_{suffix}（需人工修改，本档案不自动写回）"

    # ------------------------------------------------------------------
    def _collect_warnings(self) -> None:
        warnings: list[str] = []
        unmatched = [r for r in self._rows if self._matched.get(r.id) == "none"]
        if unmatched:
            warnings.append(
                f"Code 缺失信息：HSI 中有 {len(unmatched)} 行未找到对应引脚区块："
                + self._sample_names(
                    [self._net_name_of(r) or self._pin_name_of(r) for r in unmatched]
                )
            )
        ambiguous = [r for r in self._rows if self._matched.get(r.id) == "ambiguous"]
        if ambiguous:
            warnings.append(
                f"有 {len(ambiguous)} 个 HSI 行命中多个代码引脚区块，需人工确认："
                + self._sample_names(
                    [self._net_name_of(r) or self._pin_name_of(r) for r in ambiguous]
                )
            )
        no_dir = [r for r in self._rows if self._missing_kind.get(r.id) == "no_direction"]
        if no_dir:
            warnings.append(
                f"HSI 缺失信息：有 {len(no_dir)} 个引脚未填写 GPIO TYPE，无法核对方向："
                + self._sample_names(
                    [self._net_name_of(r) or self._pin_name_of(r) for r in no_dir]
                )
            )
        no_io = [r for r in self._rows if self._missing_kind.get(r.id) == "no_output_type"]
        if no_io:
            warnings.append(
                f"HSI 缺失信息：有 {len(no_io)} 个输出引脚未填写 Output PIN 设置类型，无法判定开漏/推挽："
                + self._sample_names(
                    [self._net_name_of(r) or self._pin_name_of(r) for r in no_io]
                )
            )
        self.warnings = warnings

    @staticmethod
    def _sample_names(names: list[str], limit: int = 15) -> str:
        picked = [n for n in names if n][:limit]
        tail = f" 等 {len(names)} 项" if len(names) > limit else ""
        return "、".join(picked) + tail

    # ------------------------------------------------------------------
    @staticmethod
    def _apply_status(result: MatchResult) -> None:
        checkable = [a for a in result.attribute_results if a.checkable]
        if not checkable:
            result.status = CheckStatus.NOT_APPLICABLE
            result.confidence = 0.5
            return
        result.status = max(
            (a.status for a in checkable),
            key=lambda s: SEVERITY.get(getattr(s, "value", s), 0),
        )
        result.confidence = min(a.confidence for a in checkable)

    @staticmethod
    def _replace(old: MatchResult, new: MatchResult) -> None:
        old.requirement_id = new.requirement_id
        old.status = new.status
        old.missing_source = new.missing_source
        old.confidence = new.confidence
        old.matched_entry_ids = new.matched_entry_ids
        old.current_value = new.current_value
        old.expected_value = new.expected_value
        old.evidence = new.evidence
        old.source = new.source
        old.notes = new.notes
        old.attribute_results = new.attribute_results
        old.symbol = new.symbol

    @staticmethod
    def _tokens(entry: ConfigEntry) -> list[str]:
        return [t for t in (entry.value_normalized or "").split("|") if t]

    def _mode(self, tokens: list[str]) -> str:
        """把解析出的记号归类：GPIO_I / GPIO_OD / GPIO_PP / GPIO_NC / func / unknown。"""
        if not tokens:
            return "unknown"
        if any(RE_GPIO_FUNC.match(t) for t in tokens):
            return "func"
        if self.gpio_input in tokens:
            return self.gpio_input
        for token in tokens:
            if token in self.gpio_outputs:
                return token
        if self.gpio_nc in tokens:
            return self.gpio_nc
        return "unknown"

    @staticmethod
    def _describe(entry: ConfigEntry, tokens: list[str]) -> str:
        resolved = "|".join(tokens) or "（未解析）"
        return f"生效 {entry.value_raw or '（无 #define）'} → {resolved}"

    @staticmethod
    def _attr(req: GPIORequirement, name: str):
        for attr in req.attributes:
            if attr.name == name:
                return attr
        return None

    def _attr_value(self, req: GPIORequirement, name: str) -> str:
        attr = self._attr(req, name)
        return (attr.value or "").strip() if attr else ""

    def gpio_category(self, req: GPIORequirement) -> str:
        """供功能等效复核使用的 HSI G 列规范值。"""
        attr = self._attr(req, "gpio_type")
        if attr is None:
            return ""
        return (attr.normalized or attr.value or "").strip().upper()

    @staticmethod
    def description_of(req: GPIORequirement) -> str:
        return str((req.raw or {}).get("description", "") or "").strip()

    def output_pin_type(self, req: GPIORequirement) -> str:
        attr = self._attr(req, "io_type")
        if attr is None or not attr.checkable:
            return ""
        return (attr.value or "").strip()

    @staticmethod
    def _pin_name_of(req: GPIORequirement) -> str:
        return str((req.raw or {}).get("pin_name", "") or req.pin_name_raw or "").strip()

    @staticmethod
    def _net_name_of(req: GPIORequirement) -> str:
        return str((req.raw or {}).get("net_name", "") or req.net_name or "").strip()
