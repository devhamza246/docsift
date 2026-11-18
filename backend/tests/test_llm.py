from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from sqlalchemy import select

from app.llm.client import (
    AnthropicClient,
    FakeClient,
    ImageBlock,
    LLMError,
    LLMRefusal,
    LLMResult,
    RecordingClient,
    ReplayClient,
    TextBlock,
    ToolSpec,
)
from app.llm.pricing import PRICES, cost_usd, record_usage
from app.models import Document, SpendDay, Usage

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
TOOL = ToolSpec(name="extract", schema={"type": "object", "properties": {}})


def _call(client, text="hello", model=HAIKU):
    return client.complete(
        model=model, system="sys", content=[TextBlock(text), ImageBlock(b"\x89PNG")],
        tool=TOOL, stage="classify",
    )


def test_cost_usd_haiku_example():
    assert cost_usd(HAIKU, 1_000_000, 0) == PRICES[HAIKU].input
    assert cost_usd(SONNET, 0, 1_000_000) == PRICES[SONNET].output
    assert isinstance(cost_usd(HAIKU, 10, 10), Decimal)


def test_fake_client_returns_in_order_and_raises_exceptions():
    fake = FakeClient([{"a": 1}, LLMError("boom", retryable=True), {"b": 2}])
    assert _call(fake).data == {"a": 1}
    with pytest.raises(LLMError) as ei:
        _call(fake)
    assert ei.value.retryable is True
    assert _call(fake).data == {"b": 2}


def test_record_replay_roundtrip(tmp_path):
    rec = RecordingClient(FakeClient([{"x": 1}]), tmp_path)
    first = _call(rec)
    assert len(list(tmp_path.glob("*.json"))) == 1
    second = _call(ReplayClient(tmp_path))
    assert second.data == first.data == {"x": 1}


def test_replay_missing_key_raises(tmp_path):
    with pytest.raises(LLMError) as ei:
        _call(ReplayClient(tmp_path))
    assert ei.value.retryable is False


class _StubMessages:
    def __init__(self, outcome):
        self.outcome, self.kwargs = outcome, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _stub(outcome):
    return SimpleNamespace(messages=_StubMessages(outcome))


def _status_error(code):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(code, request=req)
    return anthropic.APIStatusError("err", response=resp, body=None)


def test_anthropic_client_maps_overloaded_to_retryable_error():
    client = AnthropicClient("k", client=_stub(_status_error(529)))
    with pytest.raises(LLMError) as ei:
        _call(client)
    assert ei.value.retryable is True


@pytest.mark.parametrize("code,retryable", [(429, True), (500, True), (400, False), (401, False)])
def test_anthropic_client_status_mapping(code, retryable):
    client = AnthropicClient("k", client=_stub(_status_error(code)))
    with pytest.raises(LLMError) as ei:
        _call(client)
    assert ei.value.retryable is retryable


def test_anthropic_client_timeout_is_retryable():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    client = AnthropicClient("k", client=_stub(anthropic.APITimeoutError(request=req)))
    with pytest.raises(LLMError) as ei:
        _call(client)
    assert ei.value.retryable is True


def _response(content, stop_reason="tool_use"):
    return SimpleNamespace(
        content=content, stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
    )


def test_anthropic_client_success_forces_tool_and_encodes_image():
    block = SimpleNamespace(type="tool_use", name="extract", input={"k": "v"})
    stub = _stub(_response([block]))
    result = _call(AnthropicClient("k", client=stub))
    assert result.data == {"k": "v"}
    assert (result.input_tokens, result.output_tokens) == (11, 7)
    kw = stub.messages.kwargs
    assert kw["tool_choice"] == {"type": "tool", "name": "extract"}
    img = kw["messages"][0]["content"][1]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/png"
    assert img["source"]["data"] == "iVBORw=="


def test_anthropic_client_no_tool_call_not_retryable():
    stub = _stub(_response([SimpleNamespace(type="text", text="hi")], "end_turn"))
    with pytest.raises(LLMError) as ei:
        _call(AnthropicClient("k", client=stub))
    assert ei.value.retryable is False


def test_anthropic_client_refusal():
    stub = _stub(_response([], "refusal"))
    with pytest.raises(LLMRefusal) as ei:
        _call(AnthropicClient("k", client=stub))
    assert ei.value.retryable is False
    assert isinstance(ei.value, LLMError)


def test_record_usage_updates_spend_day(db_session):
    doc = Document(s3_key="k", sha256="x" * 64, original_name="a.pdf")
    db_session.add(doc)
    db_session.commit()
    result = LLMResult(data={}, input_tokens=1_000_000, output_tokens=0, latency_ms=5)
    c1 = record_usage(db_session, doc.id, "classify", HAIKU, result)
    c2 = record_usage(db_session, doc.id, "extract", HAIKU, result)
    db_session.commit()
    assert c1 == c2 == PRICES[HAIKU].input
    rows = db_session.scalars(select(Usage)).all()
    assert len(rows) == 2 and rows[0].cost_usd == c1
    day = db_session.get(SpendDay, datetime.now(UTC).date())
    db_session.refresh(day)
    assert day.usd == c1 + c2


def test_default_timeouts_are_per_model_and_overridable():
    block = SimpleNamespace(type="tool_use", name="extract", input={})
    stub = _stub(_response([block]))
    client = AnthropicClient("k", client=stub)
    _call(client, model=HAIKU)
    assert stub.messages.kwargs["timeout"] == 45
    _call(client, model=SONNET)
    assert stub.messages.kwargs["timeout"] == 90
    stub2 = _stub(_response([block]))
    _call(AnthropicClient("k", timeout_s=7, client=stub2), model=SONNET)
    assert stub2.messages.kwargs["timeout"] == 7


def test_timeout_error_carries_conservative_usage_estimate():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    client = AnthropicClient("k", client=_stub(anthropic.APITimeoutError(request=req)))
    with pytest.raises(LLMError) as ei:
        _call(client, text="x" * 3000)
    inp, out = ei.value.usage_estimate
    assert inp >= 1000 + 2000 and out == 4096


def test_connect_failure_carries_no_estimate():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    exc = anthropic.APIConnectionError(request=req)
    exc.__cause__ = httpx.ConnectError("refused")
    with pytest.raises(LLMError) as ei:
        _call(AnthropicClient("k", client=_stub(exc)))
    assert ei.value.retryable and ei.value.usage_estimate is None


def test_max_tokens_stop_reason_is_marked_truncated():
    block = SimpleNamespace(type="tool_use", name="extract", input={"k": "v"})
    result = _call(AnthropicClient("k", client=_stub(_response([block], "max_tokens"))))
    assert result.truncated is True
    ok = _call(AnthropicClient("k", client=_stub(_response([block]))))
    assert ok.truncated is False
