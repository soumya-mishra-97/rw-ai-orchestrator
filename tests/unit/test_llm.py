"""Routing, caching layout, cost maths and request construction — no network."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from sdlc_loop.config import RoutingPolicy, Settings
from sdlc_loop.llm.cache import CachePolicy
from sdlc_loop.llm.model_router import ModelRouter
from sdlc_loop.llm.models import UnknownModelError, get_model_spec
from sdlc_loop.llm.openai_client import build_params
from sdlc_loop.llm.token_meter import compute_cost, reprice
from sdlc_loop.llm.types import CallTags, LLMRequest, TokenUsage
from sdlc_loop.prompts import persona_prompt
from sdlc_loop.schemas import Persona, ProblemBrief
from sdlc_loop.schemas.common import ModelTier

TIER1 = "gpt-4.1-mini"
TIER2 = "gpt-4.1"


@pytest.mark.parametrize(
    ("persona", "attempt", "forced", "tier"),
    [
        (Persona.PM, 1, False, ModelTier.TIER1),
        (Persona.PM, 2, False, ModelTier.TIER1),
        (Persona.PM, 3, False, ModelTier.TIER2),  # final attempt escalates
        (Persona.BA, 1, True, ModelTier.TIER2),  # critical fast-track
        (Persona.QA, 1, False, ModelTier.TIER1),
        (Persona.ARCHITECT, 1, False, ModelTier.TIER2),  # always
        (Persona.DEV, 1, False, ModelTier.TIER2),  # always
    ],
)
def test_router(
    make_settings: Callable[..., Settings],
    persona: Persona,
    attempt: int,
    forced: bool,
    tier: ModelTier,
) -> None:
    router = ModelRouter(make_settings())
    assert router.for_persona(persona, attempt, force_tier2=forced).tier is tier


def test_router_all_tier2_baseline(make_settings: Callable[..., Settings]) -> None:
    router = ModelRouter(make_settings(routing_policy=RoutingPolicy.ALL_TIER2))
    assert router.for_persona(Persona.PM, 1, force_tier2=False).spec.model_id == TIER2
    assert router.for_judge(confirm=False).spec.model_id == TIER2


def test_unknown_model_rejected() -> None:
    with pytest.raises(UnknownModelError):
        get_model_spec("unknown-model")


def test_cache_layout_and_eligibility() -> None:
    policy = CachePolicy(enabled=True)
    tier1 = policy.plan(persona_prompt(Persona.PM), get_model_spec(TIER1))
    tier2 = policy.plan(persona_prompt(Persona.ARCHITECT), get_model_spec(TIER2))
    assert all(b.cache for b in tier1.blocks)
    # Both OpenAI tiers support automatic caching from 1,024 tokens.
    assert tier2.eligible
    assert tier1.eligible
    # Shared instructions remain identical across personas. Schemas and model also affect hits.
    assert tier1.blocks[0].text == tier2.blocks[0].text
    assert not CachePolicy(enabled=False).plan("x", get_model_spec(TIER2)).blocks[0].cache


def _request(model: str, effort: str | None) -> LLMRequest:
    plan = CachePolicy(enabled=True).plan(persona_prompt(Persona.PM), get_model_spec(model))
    return LLMRequest(
        model_id=model,
        system=plan.blocks,
        user_content="<untrusted_business_request>x</untrusted_business_request>",
        output_schema=ProblemBrief,
        max_tokens=1000,
        tags=CallTags(run_id="r", persona=Persona.PM, purpose="persona:pm"),
        effort=effort,
    )


def test_build_params_structured_output_and_prompt_prefix() -> None:
    request = _request(TIER2, "medium")
    params = build_params(request)
    assert params["instructions"] == "\n\n".join(b.text for b in request.system)
    assert params["input"] == request.user_content
    assert params["max_output_tokens"] == 1000
    assert params["store"] is False
    fmt = params["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    assert fmt["name"] == "ProblemBrief"
    assert "reasoning" not in params  # GPT-4.1 does not support effort
    assert "temperature" not in params


def test_effort_dropped_for_models_without_it() -> None:
    assert "reasoning" not in build_params(_request(TIER1, "medium"))


def test_disabled_cache_uses_unique_leading_prefix() -> None:
    from dataclasses import replace

    request = _request(TIER1, None)
    request = replace(
        request,
        system=CachePolicy(enabled=False)
        .plan(persona_prompt(Persona.PM), get_model_spec(TIER1))
        .blocks,
    )
    first, second = build_params(request), build_params(request)
    assert first["instructions"] != second["instructions"]
    assert first["input"] == second["input"] == request.user_content


def test_cost_waterfall() -> None:
    tier2 = get_model_spec(TIER2)
    usage = TokenUsage(
        input_tokens=1_000,
        output_tokens=1_000,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=9_000,
    )
    cost = compute_cost(usage, tier2)
    # 1k uncached ($0.002) + 9k cached at 25% ($0.0045) + 1k output ($0.008)
    assert cost.sync_usd == pytest.approx(0.0145)
    assert cost.no_cache_sync_usd == pytest.approx(0.028)  # 10k input + 1k output
    batched = compute_cost(usage, tier2, batched=True)
    assert batched.actual_usd == pytest.approx(cost.sync_usd / 2)
    tier1_usage = TokenUsage(input_tokens=1_000_000, output_tokens=0)
    assert reprice(tier1_usage, tier2) == pytest.approx(2.0)
    assert compute_cost(tier1_usage, get_model_spec(TIER1)).actual_usd == pytest.approx(0.4)


def test_no_cache_write_premium() -> None:
    usage = TokenUsage(cache_creation_input_tokens=1_000_000)
    assert compute_cost(usage, get_model_spec(TIER2)).sync_usd == pytest.approx(2.0)
