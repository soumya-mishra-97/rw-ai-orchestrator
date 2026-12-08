"""OpenAI batch JSONL transport, result routing and failure propagation."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any, cast

import openai
import pytest

from sdlc_loop.llm.batch_client import BatchingLLMClient
from sdlc_loop.llm.types import CallTags, LLMError, LLMRequest, LLMResponse, SystemBlock
from sdlc_loop.schemas import Persona, ProblemBrief


class FakeBatchAPI:
    def __init__(self, *, status: str = "completed", item_error: bool = False) -> None:
        self.created: list[list[Any]] = []
        self.status = status
        self.item_error = item_error
        self.requests: list[Any] = []

    def upload(self, *, file: tuple[str, bytes], purpose: str) -> SimpleNamespace:
        assert purpose == "batch"
        self.requests = [json.loads(line) for line in file[1].decode().splitlines()]
        return SimpleNamespace(id="input-file")

    def create(self, **kwargs: Any) -> SimpleNamespace:
        assert kwargs == {
            "input_file_id": "input-file",
            "endpoint": "/v1/responses",
            "completion_window": "24h",
        }
        self.created.append(self.requests)
        return SimpleNamespace(id="batch-1")

    def retrieve(self, batch_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            status=self.status,
            output_file_id="output-file"
            if self.status == "completed" and not self.item_error
            else None,
            error_file_id="error-file" if self.item_error else None,
        )

    def content(self, file_id: str) -> SimpleNamespace:
        results = []
        for req in reversed(self.requests):  # results can arrive out of order
            assert req["url"] == "/v1/responses" and req["method"] == "POST"
            body = req["body"]
            results.append(
                {
                    "custom_id": req["custom_id"],
                    "response": None
                    if self.item_error
                    else {
                        "status_code": 200,
                        "body": {
                            "id": "resp_1",
                            "object": "response",
                            "created_at": 0,
                            "status": "completed",
                            "model": body["model"],
                            "parallel_tool_calls": False,
                            "tools": [],
                            "tool_choice": "auto",
                            "output": [
                                {
                                    "type": "message",
                                    "id": "msg_1",
                                    "role": "assistant",
                                    "status": "completed",
                                    "content": [
                                        {
                                            "type": "output_text",
                                            "text": body["input"],
                                            "annotations": [],
                                        }
                                    ],
                                }
                            ],
                            "usage": {
                                "input_tokens": 100,
                                "output_tokens": 10,
                                "total_tokens": 110,
                                "input_tokens_details": {
                                    "cached_tokens": 0,
                                    "cache_write_tokens": 0,
                                },
                                "output_tokens_details": {"reasoning_tokens": 0},
                            },
                        },
                    },
                    "error": {"message": "bad request"} if self.item_error else None,
                }
            )
        return SimpleNamespace(text="\n".join(json.dumps(r) for r in results))

    def client(self) -> openai.OpenAI:
        return cast(
            openai.OpenAI,
            SimpleNamespace(
                batches=self, files=SimpleNamespace(create=self.upload, content=self.content)
            ),
        )


def _request(i: int) -> LLMRequest:
    return LLMRequest(
        model_id="gpt-4.1-mini",
        system=(SystemBlock("sys", cache=True),),
        user_content=f"run-{i}",
        output_schema=ProblemBrief,
        max_tokens=100,
        tags=CallTags(run_id=f"r{i}", persona=Persona.PM, purpose="persona:pm"),
    )


def test_concurrent_runs_are_coalesced_into_one_batch() -> None:
    api = FakeBatchAPI()
    client = BatchingLLMClient(api.client(), max_wait_s=30, poll_interval_s=0)
    results: dict[int, LLMResponse] = {}
    errors: list[Exception] = []
    ready = threading.Barrier(3)

    def worker(i: int) -> None:
        try:
            with client.worker():
                ready.wait()
                results[i] = client.complete(_request(i))
        except (LLMError, threading.BrokenBarrierError) as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
        assert not errors
        assert len(api.created) == 1 and len(api.created[0]) == 3
        assert {i: r.text for i, r in results.items()} == {i: f"run-{i}" for i in range(3)}
        assert all(r.batched for r in results.values())
    finally:
        client.close()


@pytest.mark.parametrize("status", ["failed", "cancelled", "expired"])
def test_terminal_batch_status_releases_waiters(status: str) -> None:
    client = BatchingLLMClient(FakeBatchAPI(status=status).client(), poll_interval_s=0)
    try:
        with pytest.raises(LLMError, match="missing"):
            client.complete(_request(0))
    finally:
        client.close()


def test_item_errors_release_waiters() -> None:
    client = BatchingLLMClient(FakeBatchAPI(item_error=True).client(), poll_interval_s=0)
    try:
        with pytest.raises(LLMError, match="failed"):
            client.complete(_request(0))
    finally:
        client.close()
