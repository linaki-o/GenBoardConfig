"""批次过大导致超时/截断时，自动拆半重试（推理模型思考预算随条数增长）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from genboardconfig.domain.models import GPIORequirement  # noqa: E402
from genboardconfig.infra.llm.orchestrator import LLMOrchestrator  # noqa: E402
from genboardconfig.infra.llm.prompt_repo import PromptRepo  # noqa: E402
from genboardconfig.infra.llm.provider.base import (  # noqa: E402
    LLMProvider,
    LLMRequest,
    LLMResponse,
    TokenUsage,
)

ROOT = Path(__file__).resolve().parents[1]


class _StubProvider(LLMProvider):
    """按调用顺序返回预设响应的假 Provider。"""

    name = "stub"

    def __init__(self, responses: list[LLMResponse]):
        super().__init__()
        self.model = "stub-model"
        self.responses = list(responses)
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        idx = min(len(self.calls) - 1, len(self.responses) - 1)
        return self.responses[idx]


def _orchestrator(provider, batch_size: int = 20) -> LLMOrchestrator:
    return LLMOrchestrator(
        provider=provider,
        prompt_repo=PromptRepo(ROOT / "config"),
        masker=None,
        batch_size=batch_size,
        review_batch_size=3,
    )


def _timeout() -> LLMResponse:
    return LLMResponse(
        error="请求超时（单次上限 600s，已尝试 3/3 次）：ReadTimeout: The read operation timed out"
    )


def _truncated() -> LLMResponse:
    return LLMResponse(content="<think>还在思考…", parsed=None, finish_reason="length")


def _pin_matches(pairs: list[tuple[str, str]]) -> LLMResponse:
    payload = {
        "matches": [
            {
                "entry_id": entry_id,
                "requirement_id": requirement_id,
                "confidence": 0.9,
                "reason": "同一引脚",
            }
            for entry_id, requirement_id in pairs
        ]
    }
    return LLMResponse(
        content=json.dumps(payload, ensure_ascii=False),
        parsed=payload,
        usage=TokenUsage(prompt_tokens=1, completion_tokens=1),
        finish_reason="stop",
    )


def _function_results(ids: list[str]) -> LLMResponse:
    payload = {
        "results": [
            {
                "requirement_id": rid,
                "equivalent": True,
                "confidence": 0.9,
                "reason": "同一功能",
                "electrical_match": True,
                "electrical_reason": "方向一致",
            }
            for rid in ids
        ]
    }
    return LLMResponse(
        content=json.dumps(payload, ensure_ascii=False),
        parsed=payload,
        finish_reason="stop",
    )


def _check_items(ids: list[str]) -> LLMResponse:
    payload = {
        "items": [
            {
                "requirement_id": rid,
                "status": "ambiguous",
                "matched_entry_ids": [],
                "current_value": "",
                "expected_value": "GPIO_I",
                "confidence": 0.5,
                "evidence": [],
                "proposed_change": {
                    "type": "none",
                    "target": "",
                    "old_value": "",
                    "new_value": "",
                    "reason": "",
                },
                "notes": "待人工确认",
            }
            for rid in ids
        ],
        "unresolved_reason": "",
    }
    return LLMResponse(
        content=json.dumps(payload, ensure_ascii=False),
        parsed=payload,
        finish_reason="stop",
    )


def _pin_item(entry_id: str) -> dict:
    return {
        "entry_id": entry_id,
        "net_name": f"NET_{entry_id}",
        "gpio_name": "GPIO_001",
        "macro": "PIN_CFG_1",
        "options": ["GPI", "GPO_PP"],
        "candidates": [{"requirement_id": "R0001", "pin_name": "X", "net_name": "Y"}],
    }


def _function_item(rid: str) -> dict:
    return {
        "requirement_id": rid,
        "net_name": f"NET_{rid}",
        "excel_function": "PWM_2",
        "header_function": "PWM2_PP",
        "pad": "109",
        "excel_gpio_type": "OUT",
        "excel_description": "PWM_2/GPIO",
        "options": ["GPI", "PWM2_PP"],
    }


def _batch_sizes(calls: list[LLMRequest], key: str) -> list[int]:
    return [len(json.loads(c.user)[key]) for c in calls]


# ----------------------------------------------------------------------
def test_match_pins_splits_on_timeout():
    provider = _StubProvider(
        [
            _timeout(),
            _pin_matches([("E1", "R1"), ("E2", "R2")]),
            _pin_matches([("E3", "R3"), ("E4", "R4")]),
        ]
    )
    orch = _orchestrator(provider)
    out = orch.match_pins([_pin_item(f"E{i}") for i in range(1, 5)])

    assert _batch_sizes(provider.calls, "items") == [4, 2, 2]
    assert {k: v[0] for k, v in out.items()} == {
        "E1": "R1",
        "E2": "R2",
        "E3": "R3",
        "E4": "R4",
    }
    assert any("↻" in e and "超时" in e for e in orch.stats.events)
    assert orch.review_failure("E1") == ""


def test_match_pins_splits_on_truncated_output():
    provider = _StubProvider(
        [_truncated(), _pin_matches([("E1", "R1")]), _pin_matches([("E2", "R2")])]
    )
    orch = _orchestrator(provider)
    out = orch.match_pins([_pin_item("E1"), _pin_item("E2")])

    assert _batch_sizes(provider.calls, "items") == [2, 1, 1]
    assert set(out) == {"E1", "E2"}
    assert any("截断" in e for e in orch.stats.events)


def test_review_functions_splits_on_timeout():
    provider = _StubProvider(
        [_timeout(), _function_results(["R1"]), _function_results(["R2", "R3"])]
    )
    orch = _orchestrator(provider)
    out = orch.review_functions([_function_item(f"R{i}") for i in range(1, 4)])

    assert _batch_sizes(provider.calls, "items") == [3, 1, 2]
    assert set(out) == {"R1", "R2", "R3"}


def test_check_splits_on_timeout():
    provider = _StubProvider(
        [_timeout(), _check_items(["R1", "R2"]), _check_items(["R3", "R4"])]
    )
    orch = _orchestrator(provider)
    reqs = [GPIORequirement(id=f"R{i}", expected_value="GPIO_I") for i in range(1, 5)]
    results = orch.check(reqs, {})

    assert _batch_sizes(provider.calls, "requirements") == [4, 2, 2]
    assert [r.requirement_id for r in results] == ["R1", "R2", "R3", "R4"]
    assert all("模型调用失败" not in r.notes for r in results)


def test_auth_error_is_not_split():
    """鉴权类错误拆了也没用，只发一次请求。"""
    provider = _StubProvider([LLMResponse(error="HTTP 401: Invalid API-key provided")])
    orch = _orchestrator(provider)
    out = orch.match_pins([_pin_item(f"E{i}") for i in range(1, 5)])

    assert len(provider.calls) == 1
    assert out == {}
    assert "401" in orch.review_failure("E1")


def test_single_item_timeout_is_not_split():
    """只剩一条时不再拆分，避免无限重试。"""
    provider = _StubProvider([_timeout()])
    orch = _orchestrator(provider)
    out = orch.match_pins([_pin_item("E1")])

    assert len(provider.calls) == 1
    assert out == {}
    assert "超时" in orch.review_failure("E1")
