import base64
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anthropic
import httpx2  # what the SDK raises from; httpx classes never match

from app.service_status import report, state_of


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ImageBlock:
    data: bytes  # PNG or JPEG


Block = TextBlock | ImageBlock


@dataclass(frozen=True)
class ToolSpec:
    name: str
    schema: dict


@dataclass(frozen=True)
class LLMResult:
    data: dict
    input_tokens: int
    output_tokens: int
    latency_ms: int
    truncated: bool = False  # stop_reason == "max_tokens": the tool call may be incomplete


class LLMError(Exception):
    def __init__(
        self, message: str, retryable: bool = False, *, usage_estimate: tuple[int, int] | None = None,
        usage: tuple[int, int] | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        # (input_tokens, output_tokens) upper-bound guess when the request was sent but no usage came back
        self.usage_estimate = usage_estimate
        # (input_tokens, output_tokens) reported with a reply we could not use: it is billed all the same
        self.usage = usage


class LLMRefusal(LLMError):
    def __init__(self, message: str = "model refused the request", *, usage: tuple[int, int] | None = None):
        super().__init__(message, retryable=False, usage=usage)


class LLMClient(Protocol):
    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult: ...


def _content_blocks(content: list[Block]) -> list[dict]:
    out = []
    for block in content:
        if isinstance(block, ImageBlock):
            out.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg" if block.data.startswith(b"\xff\xd8\xff") else "image/png",
                    "data": base64.b64encode(block.data).decode("ascii"),
                },
            })
        else:
            out.append({"type": "text", "text": block.text})
    return out


CLASSIFY_MAX_TOKENS = 4096
MAX_TOKENS = 12_000  # a long line-item table, each cell with its quote
CLASSIFY_TIMEOUT_S = 45.0
HAIKU_TIMEOUT_S = 90.0  # tasks.SOFT_TIME_LIMIT_S must cover classify + both extraction passes
SONNET_TIMEOUT_S = 180.0
CHARS_PER_TOKEN = 3  # conservative: real text averages ~4 chars per token
IMAGE_TOKENS = 4800  # the most the API bills for one image (4,784); a 110 dpi page is ~1.5k


def max_tokens(stage: str) -> int:
    return CLASSIFY_MAX_TOKENS if stage == "classify" else MAX_TOKENS


def default_timeout_s(model: str, stage: str) -> float:
    if stage == "classify":
        return CLASSIFY_TIMEOUT_S
    return HAIKU_TIMEOUT_S if "haiku" in model.lower() else SONNET_TIMEOUT_S


def estimate_tokens(system: str, content: list[Block], tool: ToolSpec) -> int:
    """Rough upper bound on the input tokens of a request, for cost accounting of calls with no usage."""
    chars = len(system) + len(json.dumps(tool.schema))
    images = 0
    for b in content:
        if isinstance(b, ImageBlock):
            images += 1
        else:
            chars += len(b.text)
    return chars // CHARS_PER_TOKEN + images * IMAGE_TOKENS


def _request_was_sent(exc: Exception) -> bool:
    """False only for connect-phase failures, where the provider cannot have started billing."""
    cause = exc.__cause__
    return not isinstance(cause, (httpx2.ConnectError, httpx2.ConnectTimeout))


# Model-id prefixes whose API rejects tool_choice type "tool"/"any" (only "auto" is accepted).
NO_FORCED_TOOL_CHOICE_PREFIXES = ("claude-sonnet-5",)
# How much a model thinks, set explicitly where we do not rely on its default. Thinking cannot be turned off
# on Sonnet 5.6 and counts toward max_tokens.
EFFORT = {"claude-sonnet-5-6": "medium"}
# Models learned at runtime (from a tool_choice 400) to need "auto"; process-level.
_AUTO_TOOL_CHOICE_MODELS: set[str] = set()
AUTO_TOOL_SUFFIX = "You must respond by calling the provided tool exactly once; do not answer in plain text."


def _supports_forced_tool_choice(model: str) -> bool:
    return model not in _AUTO_TOOL_CHOICE_MODELS and not model.startswith(NO_FORCED_TOOL_CHOICE_PREFIXES)


def _is_tool_choice_error(exc: anthropic.APIStatusError) -> bool:
    text = f"{getattr(exc, 'message', '')} {exc} {getattr(exc, 'body', '')}"
    return "tool_choice" in text


class AnthropicClient:
    def __init__(self, api_key: str, timeout_s: float | None = None, client=None):
        """`timeout_s` overrides the per-stage, per-model defaults for every call."""
        self._timeout_s = timeout_s
        self.output_limit: int | None = None  # a lower limit than max_tokens(stage), for a run with a budget
        self._client = client or anthropic.Anthropic(
            api_key=api_key, timeout=timeout_s or SONNET_TIMEOUT_S, max_retries=0
        )

    def _create(self, *, model, system, content, tool, stage, forced: bool):
        extra = {"output_config": {"effort": EFFORT[model]}} if model in EFFORT else {}
        return self._client.messages.create(
            **extra,
            model=model,
            max_tokens=min(max_tokens(stage), self.output_limit or MAX_TOKENS),
            timeout=self._timeout_s or default_timeout_s(model, stage),
            # Appended here, after the caller computed any recording key, so replay keys stay stable.
            system=system if forced else f"{system}\n\n{AUTO_TOOL_SUFFIX}",
            messages=[{"role": "user", "content": _content_blocks(content)}],
            tools=[{
                "name": tool.name,
                "description": f"Return the {stage} result.",
                "input_schema": tool.schema,
            }],
            tool_choice={"type": "tool", "name": tool.name} if forced else {"type": "auto"},
        )

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        start = time.monotonic()
        forced = _supports_forced_tool_choice(model)
        try:
            try:
                resp = self._create(
                    model=model, system=system, content=content, tool=tool, stage=stage, forced=forced
                )
            except anthropic.APIStatusError as exc:
                if not (forced and exc.status_code == 400 and _is_tool_choice_error(exc)):
                    raise
                # A rejected 400 request is not billed: remember the model and retry once with auto.
                _AUTO_TOOL_CHOICE_MODELS.add(model)
                resp = self._create(
                    model=model, system=system, content=content, tool=tool, stage=stage, forced=False
                )
        except (anthropic.APITimeoutError, anthropic.APIConnectionError) as exc:
            # The provider may still bill a request it received: hand the caller a conservative estimate.
            est = (estimate_tokens(system, content, tool), max_tokens(stage)) if _request_was_sent(exc) else None
            raise LLMError(f"{type(exc).__name__} during {stage}", retryable=True, usage_estimate=est) from exc
        except anthropic.APIStatusError as exc:
            code = exc.status_code
            report("claude", state_of(code, str(exc)))
            retryable = code == 429 or code >= 500
            raise LLMError(f"HTTP {code} during {stage}", retryable=retryable) from exc
        report("claude", "ok")
        latency_ms = int((time.monotonic() - start) * 1000)
        if resp.stop_reason == "refusal":
            raise LLMRefusal(usage=(resp.usage.input_tokens, resp.usage.output_tokens))
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool.name:
                return LLMResult(
                    data=dict(block.input),
                    input_tokens=resp.usage.input_tokens,
                    output_tokens=resp.usage.output_tokens,
                    latency_ms=latency_ms,
                    truncated=resp.stop_reason == "max_tokens",
                )
        raise LLMError(f"response had no {tool.name} tool call", retryable=False,
                       usage=(resp.usage.input_tokens, resp.usage.output_tokens))


class FakeClient:
    """Scripted client for tests: returns dicts in order, raises exceptions in order."""

    def __init__(self, responses: list[dict | Exception | LLMResult]):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        self.calls.append({"model": model, "stage": stage, "system": system, "content": content})
        if not self._responses:
            raise LLMError("FakeClient exhausted", retryable=False)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, LLMResult):
            return item
        return LLMResult(data=item, input_tokens=100, output_tokens=50, latency_ms=1)


def recording_key(model: str, stage: str, system: str, content: list[Block], tool: ToolSpec) -> str:
    """Everything the model sees, tool schema included: changing any of it needs a new recording."""
    blocks = [
        {"image_sha256": hashlib.sha256(b.data).hexdigest()}
        if isinstance(b, ImageBlock) else {"text": b.text}
        for b in content
    ]
    canonical = json.dumps(
        [model, stage, system, blocks, tool.name, tool.schema], sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RecordingClient:
    def __init__(self, inner: LLMClient, dir: str | Path):
        self._inner, self._dir = inner, Path(dir)

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        result = self._inner.complete(
            model=model, system=system, content=content, tool=tool, stage=stage
        )
        self._dir.mkdir(parents=True, exist_ok=True)
        key = recording_key(model, stage, system, content, tool)
        payload = {
            "data": result.data,  # in the order of the reply: it shows what a cut reply had finished
            "input_tokens": result.input_tokens, "latency_ms": result.latency_ms, "output_tokens": result.output_tokens,
        }
        if result.truncated:
            payload["truncated"] = True
        tmp = self._dir / f"{key}.tmp"  # renamed when whole, so a killed run leaves no half recording
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(self._dir / f"{key}.json")
        return result


class ReplayClient:
    def __init__(self, dir: str | Path):
        self._dir = Path(dir)

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        key = recording_key(model, stage, system, content, tool)
        path = self._dir / f"{key}.json"
        if not path.exists():
            raise LLMError(f"no recording for key {key} (stage={stage})", retryable=False)
        return LLMResult(**json.loads(path.read_text()))
