import json
import socket
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx2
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
SONNET = "claude-sonnet-5-6"
OLD_SONNET = "claude-sonnet-5-5"
TOOL = ToolSpec(name="extract", schema={"type": "object", "properties": {}})


def _call(client, text="hello", model=HAIKU):
    return client.complete(
        model=model, system="sys", content=[TextBlock(text), ImageBlock(b"\x89PNG")],
        tool=TOOL, stage="classify",
    )


def test_cost_usd_haiku_example():
    assert cost_usd(HAIKU, 100_000, 0) == PRICES[HAIKU].input / 10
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


def test_a_recording_remembers_that_the_reply_was_cut(tmp_path):
    from app.llm.client import LLMResult

    for name, cut in (("cut", True), ("whole", False)):
        reply = LLMResult(data={"x": 1}, input_tokens=1, output_tokens=2, latency_ms=3, truncated=cut)
        _call(RecordingClient(FakeClient([reply]), tmp_path), text=name)
        assert _call(ReplayClient(tmp_path), text=name).truncated is cut
    assert sorted("truncated" in json.loads(p.read_text()) for p in tmp_path.iterdir()) == [False, True]


def test_a_recording_keeps_the_order_of_the_reply(tmp_path):
    _call(RecordingClient(FakeClient([{"z": 1, "a": 2}]), tmp_path))
    assert list(_call(ReplayClient(tmp_path)).data) == ["z", "a"]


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
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(code, request=req)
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
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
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
    result = LLMResult(data={}, input_tokens=100_000, output_tokens=0, latency_ms=5)
    c1 = record_usage(db_session, doc.id, "classify", HAIKU, result)
    c2 = record_usage(db_session, doc.id, "extract", HAIKU, result)
    db_session.commit()
    assert c1 == c2 == PRICES[HAIKU].input / 10
    rows = db_session.scalars(select(Usage)).all()
    assert len(rows) == 2 and rows[0].cost_usd == c1
    day = db_session.get(SpendDay, datetime.now(UTC).date())
    db_session.refresh(day)
    assert day.usd == c1 + c2


def test_default_timeouts_are_per_model_and_overridable():
    block = SimpleNamespace(type="tool_use", name="extract", input={})
    stub = _stub(_response([block]))
    client = AnthropicClient("k", client=stub)
    def extract(client, model):
        client.complete(model=model, system="s", content=[TextBlock("t")], tool=TOOL, stage="extract")

    extract(client, HAIKU)
    assert stub.messages.kwargs["timeout"] == 90
    extract(client, SONNET)
    assert stub.messages.kwargs["timeout"] == 180
    client.complete(model=HAIKU, system="s", content=[TextBlock("t")], tool=TOOL, stage="classify")
    assert stub.messages.kwargs["timeout"] == 45
    stub2 = _stub(_response([block]))
    _call(AnthropicClient("k", timeout_s=7, client=stub2), model=SONNET)
    assert stub2.messages.kwargs["timeout"] == 7


def test_timeout_error_carries_conservative_usage_estimate():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    client = AnthropicClient("k", client=_stub(anthropic.APITimeoutError(request=req)))
    with pytest.raises(LLMError) as ei:
        _call(client, text="x" * 3000)
    inp, out = ei.value.usage_estimate
    assert inp >= 1000 + 2000 and out == 4096


def test_connect_failure_carries_no_estimate():
    # A real refused connection through the real SDK: a hand-built exception hid that the SDK had moved to httpx2.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))  # bound but not listening, so connecting is refused
        sdk = anthropic.Anthropic(
            api_key="k", base_url=f"http://127.0.0.1:{s.getsockname()[1]}", max_retries=0,
            http_client=httpx2.Client(trust_env=False),
        )
        with pytest.raises(LLMError) as ei:
            _call(AnthropicClient("k", client=sdk))
    assert ei.value.retryable and ei.value.usage_estimate is None


def test_max_tokens_stop_reason_is_marked_truncated():
    block = SimpleNamespace(type="tool_use", name="extract", input={"k": "v"})
    result = _call(AnthropicClient("k", client=_stub(_response([block], "max_tokens"))))
    assert result.truncated is True
    ok = _call(AnthropicClient("k", client=_stub(_response([block]))))
    assert ok.truncated is False


# --- tool_choice: forced where supported, auto elsewhere -------------------------------------------

from app.llm import client as llm_client  # noqa: E402
from app.llm.client import AUTO_TOOL_SUFFIX, recording_key  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_auto_models():
    llm_client._AUTO_TOOL_CHOICE_MODELS.clear()
    yield
    llm_client._AUTO_TOOL_CHOICE_MODELS.clear()


class _SeqMessages:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def _seq(*outcomes):
    return SimpleNamespace(messages=_SeqMessages(outcomes))


def _tool_block():
    return SimpleNamespace(type="tool_use", name="extract", input={"k": "v"})


def _status_error_msg(code, message):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(code, request=req)
    return anthropic.APIStatusError(message, response=resp, body={"error": {"message": message}})


TC_MSG = 'tool_choice: type "tool" and "any" are not supported for this model.'


def test_forced_tool_choice_for_haiku():
    stub = _seq(_response([_tool_block()]))
    _call(AnthropicClient("k", client=stub), model=HAIKU)
    kw = stub.messages.calls[0]
    assert kw["tool_choice"] == {"type": "tool", "name": "extract"}
    assert kw["system"] == "sys"


def test_sonnet_5_6_request_sends_only_settings_the_model_accepts():
    stub = _seq(_response([_tool_block()]))
    _call(AnthropicClient("k", client=stub), model=SONNET)
    kw = stub.messages.calls[0]
    assert kw["output_config"] == {"effort": "medium"}
    assert not {"thinking", "temperature", "top_p", "top_k"} & kw.keys()  # all rejected or limited on 5.6
    assert kw["tool_choice"] == {"type": "auto"}


@pytest.mark.parametrize("model", [HAIKU, OLD_SONNET])
def test_other_models_keep_their_default_effort(model):
    stub = _seq(_response([_tool_block()]))
    _call(AnthropicClient("k", client=stub), model=model)
    assert "output_config" not in stub.messages.calls[0]


def test_auto_tool_choice_for_sonnet_with_system_suffix():
    stub = _seq(_response([_tool_block()]))
    _call(AnthropicClient("k", client=stub), model=SONNET)
    kw = stub.messages.calls[0]
    assert kw["tool_choice"] == {"type": "auto"}
    assert kw["system"] == "sys\n\n" + AUTO_TOOL_SUFFIX
    assert AUTO_TOOL_SUFFIX == (
        "You must respond by calling the provided tool exactly once; do not answer in plain text."
    )


def test_tool_choice_400_retries_once_with_auto_and_remembers_model():
    stub = _seq(_status_error_msg(400, TC_MSG), _response([_tool_block()]), _response([_tool_block()]))
    client = AnthropicClient("k", client=stub)
    first = _call(client, model=HAIKU)
    calls = stub.messages.calls
    assert len(calls) == 2
    assert calls[0]["tool_choice"]["type"] == "tool" and calls[0]["system"] == "sys"
    assert calls[1]["tool_choice"] == {"type": "auto"}
    assert calls[1]["system"].endswith(AUTO_TOOL_SUFFIX)
    # usage comes only from the accepted request
    assert (first.input_tokens, first.output_tokens) == (11, 7)
    _call(client, model=HAIKU)
    assert len(calls) == 3 and calls[2]["tool_choice"] == {"type": "auto"}


def test_tool_choice_400_retry_happens_only_once():
    stub = _seq(_status_error_msg(400, TC_MSG), _status_error_msg(400, TC_MSG))
    with pytest.raises(LLMError) as ei:
        _call(AnthropicClient("k", client=stub), model=HAIKU)
    assert ei.value.retryable is False
    assert len(stub.messages.calls) == 2


def test_unrelated_400_does_not_retry():
    stub = _seq(_status_error_msg(400, "messages: invalid image"))
    with pytest.raises(LLMError) as ei:
        _call(AnthropicClient("k", client=stub), model=HAIKU)
    assert ei.value.retryable is False
    assert len(stub.messages.calls) == 1
    assert HAIKU not in llm_client._AUTO_TOOL_CHOICE_MODELS


def test_leading_text_block_then_tool_use_returns_tool_input():
    stub = _seq(_response([SimpleNamespace(type="text", text="Sure."), _tool_block()]))
    assert _call(AnthropicClient("k", client=stub), model=SONNET).data == {"k": "v"}


def test_text_only_response_in_auto_mode_is_non_retryable():
    stub = _seq(_response([SimpleNamespace(type="text", text="hi")], "end_turn"))
    with pytest.raises(LLMError) as ei:
        _call(AnthropicClient("k", client=stub), model=SONNET)
    assert ei.value.retryable is False
    assert len(stub.messages.calls) == 1


def test_recording_key_unaffected_by_auto_suffix(tmp_path):
    content = [TextBlock("hello"), ImageBlock(b"\x89PNG")]
    stub = _seq(_response([_tool_block()]))
    rec = RecordingClient(AnthropicClient("k", client=stub), tmp_path)
    rec.complete(model=SONNET, system="sys", content=content, tool=TOOL, stage="classify")
    assert stub.messages.calls[0]["system"].endswith(AUTO_TOOL_SUFFIX)
    key = recording_key(SONNET, "classify", "sys", content, TOOL)
    assert [p.stem for p in tmp_path.glob("*.json")] == [key]


# ---- billed replies that end in an error -------------------------------------


@pytest.mark.parametrize("stop_reason", ["refusal", "end_turn"])
def test_error_after_a_billed_reply_carries_its_usage(stop_reason):
    from types import SimpleNamespace as NS

    resp = NS(content=[NS(type="text", text="No.")], stop_reason=stop_reason, usage=NS(input_tokens=900, output_tokens=40))
    stub = NS(messages=NS(create=lambda **kw: resp))
    with pytest.raises(LLMError) as e:
        _call(AnthropicClient("k", client=stub))
    assert e.value.usage == (900, 40) and e.value.retryable is False


def test_long_prompt_tier_is_priced():
    from decimal import Decimal

    from app.llm.pricing import cost_usd

    assert cost_usd("claude-haiku-5-5", 100_000, 1000) == Decimal("0.0105")
    assert cost_usd("claude-haiku-5-5", 100_001, 1000) == Decimal("0.0525005")
    assert cost_usd("claude-sonnet-5-5", 200_000, 0) == Decimal("0.4")
    assert cost_usd("claude-sonnet-5-6", 200_000, 10_000) == Decimal("0.5")


def test_long_line_item_tables_fit_the_output_limit():
    stub = _seq(_response([_tool_block()]), _response([_tool_block()]))
    client = AnthropicClient("k", client=stub)
    client.complete(model=HAIKU, system="s", content=[TextBlock("t")], tool=TOOL, stage="extract")
    client.complete(model=HAIKU, system="s", content=[TextBlock("t")], tool=TOOL, stage="classify")
    assert [c["max_tokens"] for c in stub.messages.calls] == [12000, 4096]


def test_jpeg_pages_are_sent_as_jpeg():
    stub = _seq(_response([_tool_block()]))
    AnthropicClient("k", client=stub).complete(
        model=HAIKU, system="s", content=[ImageBlock(b"\xff\xd8\xffx")], tool=TOOL, stage="extract")
    assert stub.messages.calls[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"


def test_recording_key_changes_with_the_tool_schema():
    from app.llm.client import ToolSpec

    def key(tool):
        return recording_key(HAIKU, "extract", "s", [TextBlock("t")], tool)

    assert key(ToolSpec("a", {"x": 1})) == key(ToolSpec("a", {"x": 1}))
    assert len({key(ToolSpec("a", {"x": 1})), key(ToolSpec("a", {"x": 2})), key(ToolSpec("b", {"x": 1}))}) == 3


# --- What the home server is told (app/service_status.py) ---------------------------------------------


def _alert(state):
    return f'HOMELAB_ALERT {{"service": "claude", "state": "{state}"}}\n'


@pytest.mark.parametrize("code,message,state", [
    (401, "invalid x-api-key", "key"),
    (400, "Your credit balance is too low to access the Anthropic API.", "credit"),
    (404, "model: claude-haiku-5-5", "model"),
])
def test_a_refused_account_is_reported_without_the_message(capfd, code, message, state):
    client = AnthropicClient(api_key="x", client=_seq(_status_error_msg(code, message)))
    with pytest.raises(LLMError):
        _call(client)
    assert capfd.readouterr().err == _alert(state)


@pytest.mark.parametrize("outcome", [
    _status_error_msg(429, "rate limit"),
    _status_error_msg(529, "Overloaded"),
    anthropic.APITimeoutError(request=httpx2.Request("POST", "http://x")),
])
def test_problems_that_pass_by_themselves_are_not_reported(capfd, outcome):
    client = AnthropicClient(api_key="x", client=_seq(outcome))
    with pytest.raises(LLMError):
        _call(client)
    assert capfd.readouterr().err == ""


def test_any_answer_is_reported_as_ok_even_a_refusal(capfd):
    client = AnthropicClient(api_key="x", client=_seq(_response([], stop_reason="refusal")))
    with pytest.raises(LLMRefusal):
        _call(client)
    assert capfd.readouterr().err == _alert("ok")


def test_a_tool_choice_retry_reports_only_the_final_answer(capfd):
    client = AnthropicClient(api_key="x", client=_seq(_status_error_msg(400, TC_MSG), _response([_tool_block()])))
    _call(client)
    assert capfd.readouterr().err == _alert("ok")
