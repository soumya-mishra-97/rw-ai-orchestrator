"""Model catalog: capabilities and list prices that routing and costing depend on.

Prices are USD per million tokens (OpenAI first-party list prices).
GPT-4.1 models cache prefixes automatically from 1,024 tokens, with no write
premium and cached reads at 25% of the normal input price.
"""

from __future__ import annotations

from dataclasses import dataclass

CACHE_WRITE_MULTIPLIER = 1.0  # GPT-4.1 has no cache-write premium
CACHE_READ_MULTIPLIER = 0.25
BATCH_DISCOUNT = 0.50


@dataclass(frozen=True, slots=True)
class ModelSpec:
    model_id: str
    display_name: str
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    cache_min_tokens: int
    supports_effort: bool


_CATALOG: dict[str, ModelSpec] = {
    spec.model_id: spec
    for spec in (
        ModelSpec("gpt-4.1-mini", "GPT-4.1 mini", 0.40, 1.60, 1024, False),
        ModelSpec("gpt-4.1-mini-2025-04-14", "GPT-4.1 mini", 0.40, 1.60, 1024, False),
        ModelSpec("gpt-4.1", "GPT-4.1", 2.00, 8.00, 1024, False),
        ModelSpec("gpt-4.1-2025-04-14", "GPT-4.1", 2.00, 8.00, 1024, False),
        # Demo-mode stand-in (sdlc_loop.demo.simulator): no model, no cost.
        ModelSpec("local-simulator", "Local simulator (no model)", 0.0, 0.0, 0, False),
    )
}


class UnknownModelError(ValueError):
    pass


def get_model_spec(model_id: str) -> ModelSpec:
    try:
        return _CATALOG[model_id]
    except KeyError as exc:
        known = ", ".join(sorted(_CATALOG))
        raise UnknownModelError(
            f"Model {model_id!r} is not in the catalog (known: {known}). "
            "Add it to sdlc_loop/llm/models.py with its prices and cache minimum."
        ) from exc
