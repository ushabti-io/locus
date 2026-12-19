"""Tests for locus.agent.main.run() with the SDK query stubbed out."""

from __future__ import annotations

import json

import anyio
import pytest

pytest.importorskip("claude_agent_sdk")

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TextBlock,
)

import locus.agent.main as agent_main  # noqa: E402


def _result() -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="s",
        total_cost_usd=0.01,
    )


def _run(monkeypatch, tmp_path, messages):
    (tmp_path / "INDEX.md").write_text("# Index\n")

    async def fake_query(*, prompt, options):
        for m in messages:
            yield m

    monkeypatch.setattr(agent_main, "query", fake_query)
    out = tmp_path / "out.json"
    metrics = anyio.run(
        agent_main.run, tmp_path, "task", 5, True, out, None, False
    )
    return metrics, json.loads(out.read_text())


def test_model_recorded_from_assistant_message(monkeypatch, tmp_path):
    msgs = [
        AssistantMessage(content=[TextBlock(text="hi")], model="claude-test-1"),
        _result(),
    ]
    metrics, data = _run(monkeypatch, tmp_path, msgs)
    assert metrics.model == "claude-test-1"
    assert data["agent"]["model"] == "claude-test-1"


def test_model_recorded_from_system_init(monkeypatch, tmp_path):
    msgs = [
        SystemMessage(subtype="init", data={"model": "claude-init-model"}),
        AssistantMessage(content=[TextBlock(text="hi")], model="claude-other"),
        _result(),
    ]
    metrics, data = _run(monkeypatch, tmp_path, msgs)
    assert data["agent"]["model"] == "claude-init-model"


def test_model_null_when_sdk_reports_none(monkeypatch, tmp_path):
    metrics, data = _run(monkeypatch, tmp_path, [_result()])
    assert data["agent"]["model"] is None
