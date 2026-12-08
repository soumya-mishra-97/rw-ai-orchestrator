"""Startup mode selection: live (OpenAI API) or demo (curated examples + simulator).

``SDLC_MODE=auto`` (the default) chooses live when OpenAI credentials are
found *and* accepted by the API, otherwise demo, and records why. Forcing
``live`` fails fast with instructions instead of silently degrading, and
``demo`` never touches the network. Both modes drive the same orchestrator,
graph, evaluator gates and audit log; only the LLM backend differs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from sdlc_loop.config import Settings
from sdlc_loop.demo.library import DemoLibrary, DemoLLMClient
from sdlc_loop.llm.types import LLMClient
from sdlc_loop.orchestrator import OrchestratorMode

CREDENTIAL_ENV_VARS = ("OPENAI_API_KEY",)


class LiveModeUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Runtime:
    mode: OrchestratorMode
    reason: str
    llm: LLMClient
    demo: DemoLLMClient | None


def load_environment(env_file: Path = Path(".env")) -> None:
    """Export ``.env`` into the process so the OpenAI SDK can read its key.

    Real environment variables always win (``override=False``).
    """
    if env_file.is_file():
        load_dotenv(env_file, override=False)


def credentials_present() -> bool:
    return any(os.environ.get(name, "").strip() for name in CREDENTIAL_ENV_VARS)


def _demo(settings: Settings, reason: str) -> Runtime:
    demo = DemoLLMClient(DemoLibrary(), playback_delay_s=settings.demo_playback_delay_s)
    return Runtime(OrchestratorMode.OFFLINE, reason, demo, demo)


def resolve_runtime(settings: Settings, requested: str | None = None) -> Runtime:
    requested = requested or settings.mode
    if requested == "demo":
        return _demo(settings, "Demo mode was requested.")
    if not credentials_present():
        if requested == "live":
            raise LiveModeUnavailableError(
                "Live mode needs OpenAI credentials: set OPENAI_API_KEY in the "
                "environment or in .env."
            )
        return _demo(settings, "No OpenAI credentials were found (OPENAI_API_KEY is unset).")

    from sdlc_loop.llm.openai_client import OpenAILLMClient

    client = OpenAILLMClient(
        max_retries=settings.openai_max_retries, timeout_s=settings.openai_timeout_s
    )
    if settings.verify_credentials and (problem := client.verify(settings.tier1_model)):
        if requested == "live":
            raise LiveModeUnavailableError(f"OpenAI credentials are unusable: {problem}.")
        return _demo(settings, f"OpenAI credentials were found but {problem}.")
    return Runtime(OrchestratorMode.LIVE, "OpenAI credentials found and verified.", client, None)
