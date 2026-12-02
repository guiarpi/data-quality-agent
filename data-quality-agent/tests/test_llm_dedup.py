"""Contract tests for the optional LLM deduplication (backlog P1.4).

No network: every test passes a fake client with the same shape as the
Anthropic SDK (`client.messages.create(**kwargs)` returning an object with
`content`, `stop_reason` and `model`). Whatever the model or the network
does, assess_pairs must never raise, and a pair it cannot assess must say so.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import sys
from collections import Counter
from types import SimpleNamespace

import pandas as pd
import pytest

from agent.tasks import llm_dedup
from agent.tasks.categorical_cleaning import CategoricalCleaningTask
from agent.tasks.llm_dedup import MAX_TOKENS, assess_pairs
from tests.helpers import report_text, run

CFG = {"enabled": True, "model": "claude-test-model", "min_similarity": 0.7, "max_pairs_per_column": 10}


def text_reply(text: str, stop: str = "end_turn", model: str = "claude-test-model-2026") -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, model=model)


class FakeClient:
    """Returns (or raises) the given answers in order, one per call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def pairs(n: int = 1, similarity: float = 0.9) -> list[dict]:
    return [{"a": f"Label{i}", "b": f"label {i}", "similarity": similarity, "count_a": 1200, "count_b": 3}
            for i in range(n)]


def assess(client, items=None, cfg=CFG, **kw):
    return assess_pairs(pairs=items if items is not None else pairs(), column="channel",
                        dict_definition="Sales channel used", cfg=cfg, client=client, **kw)


# ── Valid responses ─────────────────────────────────────────────────────────


def test_valid_response_adds_verdict_reasoning_and_model():
    client = FakeClient(text_reply('{"verdict": "same", "reasoning": "Only case differs."}'))
    [pair] = assess(client)
    assert pair["llm_verdict"] == "same"
    assert pair["llm_reasoning"] == "Only case differs."
    assert pair["llm_model"] == "claude-test-model-2026"     # the model that answered
    assert "llm_failed" not in pair


def test_request_carries_model_limits_and_context():
    client = FakeClient(text_reply('{"verdict": "different", "reasoning": "x"}'))
    assess(client)
    [call] = client.calls
    assert call["model"] == "claude-test-model"
    assert call["max_tokens"] == MAX_TOKENS
    assert '"verdict": "same" | "different" | "uncertain"' in call["system"]
    [message] = call["messages"]
    assert message["role"] == "user"
    for expected in ("Column: channel", "Definition: Sales channel used", "Label A: 'Label0'",
                     "(appears 1,200 times)", "Label B: 'label 0'", "(appears 3 times)",
                     "String similarity score: 90%"):
        assert expected in message["content"]


def test_missing_definition_is_stated():
    client = FakeClient(text_reply('{"verdict": "same", "reasoning": ""}'))
    assess_pairs(pairs=pairs(), column="c", dict_definition="", cfg=CFG, client=client)
    assert "Definition: No definition available." in client.calls[0]["messages"][0]["content"]


@pytest.mark.parametrize("text, verdict", [
    ('```json\n{"verdict": "same", "reasoning": "r"}\n```', "same"),
    ('```\n{"verdict": "different", "reasoning": "r"}\n```', "different"),
    ('  {"verdict": " SAME ", "reasoning": "r"}  ', "same"),
    ('{"verdict": "uncertain", "reasoning": "r"}', "uncertain"),
])
def test_accepted_answer_formats(text, verdict):
    [pair] = assess(FakeClient(text_reply(text)))
    assert pair["llm_verdict"] == verdict and "llm_failed" not in pair


def test_text_after_a_thinking_block_is_read():
    reply = SimpleNamespace(stop_reason="end_turn", model="m", content=[
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text='{"verdict": "different", "reasoning": "r"}'),
    ])
    [pair] = assess(FakeClient(reply))
    assert pair["llm_verdict"] == "different"


def test_missing_reasoning_becomes_empty_text():
    [pair] = assess(FakeClient(text_reply('{"verdict": "same", "reasoning": null}')))
    assert pair["llm_reasoning"] == ""


# ── Every failure falls back to "uncertain", marked as failed ───────────────


@pytest.mark.parametrize("reply, reason", [
    (text_reply("Sure! They look the same to me."), "answer is not JSON"),
    (text_reply('{"verdict": "same", "reas', stop="max_tokens"), "cut off at max_tokens"),
    (text_reply('{"verdict": "maybe", "reasoning": "r"}'), "verdict 'maybe' is not"),
    (text_reply('{"verdict": 1, "reasoning": "r"}'), "verdict 1 is not"),
    (text_reply('{"reasoning": "no verdict"}'), "verdict None is not"),
    (text_reply('["same"]'), "not a JSON object"),
    (text_reply(""), "answer is not JSON"),
    (SimpleNamespace(content=[], stop_reason="refusal", model="m"), "declined"),
    (SimpleNamespace(content=[], stop_reason="end_turn", model="m"), "no text in the response"),
    (SimpleNamespace(content=None, stop_reason=None, model=None), "no text in the response"),
    (TimeoutError("request timed out"), "request timed out"),
    (ConnectionError("connection reset"), "connection reset"),
    (RuntimeError("HTTP 529 overloaded"), "HTTP 529 overloaded"),
])
def test_failures_fall_back_to_uncertain(reply, reason, caplog):
    with caplog.at_level(logging.WARNING, logger="agent.tasks.llm_dedup"):
        [pair] = assess(FakeClient(reply))
    assert pair["llm_verdict"] == "uncertain"
    assert pair["llm_failed"] is True
    assert pair["llm_reasoning"].startswith("Assessment failed: ")
    assert reason in pair["llm_reasoning"]
    assert "could not assess pair ('Label0', 'label 0')" in caplog.text


def test_partial_batch_failure_keeps_the_other_verdicts():
    client = FakeClient(
        text_reply('{"verdict": "same", "reasoning": "a"}'),
        TimeoutError("slow"),
        text_reply("not json"),
        text_reply('{"verdict": "different", "reasoning": "d"}'),
    )
    result = assess(client, pairs(4))
    assert [p["llm_verdict"] for p in result] == ["same", "uncertain", "uncertain", "different"]
    assert [p.get("llm_failed", False) for p in result] == [False, True, True, False]


# ── Which pairs are sent ────────────────────────────────────────────────────


def test_max_pairs_counts_failed_calls_too():
    client = FakeClient(TimeoutError("t"), TimeoutError("t"))
    result = assess(client, pairs(3), cfg={**CFG, "max_pairs_per_column": 2})
    assert len(client.calls) == 2
    assert "llm_verdict" not in result[2]


def test_pairs_below_min_similarity_and_already_assessed_are_not_sent():
    items = pairs(1, similarity=0.69) + pairs(1, similarity=0.70)
    items.append({**pairs(1)[0], "llm_verdict": "same"})
    client = FakeClient(text_reply('{"verdict": "same", "reasoning": "r"}'))
    result = assess(client, items)
    assert len(client.calls) == 1
    assert "llm_verdict" not in result[0] and result[1]["llm_verdict"] == "same"


def test_default_limits():
    client = FakeClient(*[text_reply('{"verdict": "same", "reasoning": "r"}')] * 11)
    result = assess(client, pairs(11) + pairs(1, similarity=0.69), cfg={"enabled": True})
    assert len(client.calls) == 10
    assert client.calls[0]["model"] == llm_dedup.DEFAULT_MODEL
    assert "llm_verdict" not in result[-1]


def test_disabled_makes_no_call():
    client = FakeClient()
    items = pairs(2)
    assert assess(client, items, cfg={**CFG, "enabled": False}) == pairs(2)
    assert client.calls == []


# ── Building the real client ────────────────────────────────────────────────


def test_without_an_api_key_pairs_are_unchanged(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert assess_pairs(pairs=pairs(), column="c", dict_definition="", cfg=CFG) == pairs()


def test_without_the_anthropic_package_pairs_are_unchanged(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "anthropic", None)      # import raises ImportError
    with caplog.at_level(logging.WARNING, logger="agent.tasks.llm_dedup"):
        assert assess_pairs(pairs=pairs(), column="c", dict_definition="", cfg=CFG) == pairs()
    assert "'anthropic' package not installed" in caplog.text


def test_real_client_is_built_with_the_key_and_timeout(monkeypatch):
    built = {}

    class Anthropic:
        def __init__(self, **kwargs):
            built.update(kwargs)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=Anthropic))
    assert isinstance(llm_dedup.build_client({"timeout": 15}), Anthropic)
    assert built == {"api_key": "test-key", "timeout": 15.0}
    llm_dedup.build_client({})
    assert built["timeout"] == 10.0


# ── Through the categorical task ────────────────────────────────────────────


def channel_frame() -> pd.DataFrame:
    return pd.DataFrame({"channel": ["Online"] * 30 + ["Onlinee"] * 10 + ["Store"] * 20})


@pytest.mark.parametrize("answer, verdict, reasoning", [
    (text_reply('{"verdict": "same", "reasoning": "Typo of Online."}'), "same", "Typo of Online."),
    (RuntimeError("network down"), "uncertain", "Assessment failed: network down"),
])
def test_categorical_task_reports_llm_verdicts(env, monkeypatch, answer, verdict, reasoning):
    env["config"]["llm_dedup"] = CFG
    monkeypatch.setattr(llm_dedup, "build_client", lambda cfg: FakeClient(answer))
    result = run(CategoricalCleaningTask(), env, channel_frame())
    [finding] = result.raw_findings["categorical_findings"]
    [pair] = finding["fuzzy_pairs"]
    assert (pair["a"], pair["b"]) == ("Online", "Onlinee")
    assert (pair["llm_verdict"], pair["llm_reasoning"]) == (verdict, reasoning)
    assert reasoning in report_text(result)


# ── Evaluation set and script (run on demand against the real API) ──────────


def test_eval_set_is_well_formed():
    from ci.llm_dedup_eval_set import CASES

    assert len(CASES) >= 40
    assert {c["label"] for c in CASES} == {"same", "different"}
    labels = Counter(c["label"] for c in CASES)
    assert abs(labels["same"] - labels["different"]) <= 2           # balanced
    assert sum(c["hard"] for c in CASES) >= 10
    assert len({(c["column"], c["a"], c["b"]) for c in CASES}) == len(CASES)
    for c in CASES:
        assert c["definition"] and c["a"] != c["b"] and c["count_a"] > 0 and c["count_b"] > 0


def test_eval_script_runs_offline_and_records_the_model(tmp_path):
    from ci import eval_llm_dedup

    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert eval_llm_dedup.main(["--fake", "--model", "m-1", "--out-dir", str(tmp_path)]) == 0
    [path] = tmp_path.glob("eval_fake_*.json")
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["fake"] is True
    assert result["model_requested"] == "m-1"
    assert result["models_answered"] == ["fake-always-same"]
    # Always answering "same" is right exactly on the "same" cases.
    s = result["scores"]
    assert (s["decided"], s["correct"], s["coverage"]) == (s["cases"], 21, 1.0)
    assert result["confusion"] == {"different->same": 21, "same->same": 21}
    assert "Disagreements:" in out.getvalue()


def test_eval_scores_separate_uncertain_failed_and_wrong():
    from ci.eval_llm_dedup import scores

    rows = [
        {"label": "same", "verdict": "same", "failed": False},
        {"label": "same", "verdict": "different", "failed": False},
        {"label": "different", "verdict": "uncertain", "failed": False},
        {"label": "different", "verdict": "uncertain", "failed": True},
    ]
    assert scores(rows) == {"cases": 4, "decided": 2, "correct": 1, "uncertain": 1, "failed": 1,
                            "agreement": 0.5, "coverage": 0.5, "accuracy": 0.25}
    assert scores([])["agreement"] is None


def test_eval_script_needs_a_key_unless_fake(monkeypatch, capsys):
    from ci import eval_llm_dedup

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert eval_llm_dedup.main([]) == 2
    assert "needs ANTHROPIC_API_KEY" in capsys.readouterr().err
