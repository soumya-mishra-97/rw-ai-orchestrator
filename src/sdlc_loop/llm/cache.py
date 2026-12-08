"""Prompt-cache layout.

OpenAI automatically caches byte-identical prefixes of at least 1,024 tokens.
The layout keeps stable instructions first:

1. shared preamble + rubric — identical on every call
2. persona system prompt — identical for every call of that persona
3. user message — the per-call artifacts

With caching enabled, volatile timestamps, run ids and attempt numbers stay in
``CallTags`` rather than instructions. Cache hits also depend on model and schema.
"""

from __future__ import annotations

from dataclasses import dataclass

from sdlc_loop.llm.models import ModelSpec
from sdlc_loop.llm.token_meter import estimate_tokens
from sdlc_loop.llm.types import SystemBlock
from sdlc_loop.prompts import shared_preamble


@dataclass(frozen=True, slots=True)
class CachePlan:
    blocks: tuple[SystemBlock, ...]
    eligible: bool  # prefix is at least the model's minimum cacheable size


class CachePolicy:
    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    def plan(self, persona_prompt: str, spec: ModelSpec) -> CachePlan:
        preamble = shared_preamble()
        prefix_tokens = estimate_tokens(preamble) + estimate_tokens(persona_prompt)
        eligible = prefix_tokens >= spec.cache_min_tokens
        # Cache hits are automatic; API-reported cached tokens determine actual savings.
        # Disabled caching adds a unique prefix in the transport for the ablation.
        mark = self._enabled
        return CachePlan(
            blocks=(SystemBlock(preamble, cache=mark), SystemBlock(persona_prompt, cache=mark)),
            eligible=eligible,
        )
