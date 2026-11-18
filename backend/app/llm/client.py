import base64
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anthropic


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ImageBlock:
    png: bytes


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


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class LLMRefusal(LLMError):
    def __init__(self, message: str = "model refused the request"):
        super().__init__(message, retryable=False)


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
                    "type": "base64", "media_type": "image/png",
                    "data": base64.b64encode(block.png).decode("ascii"),
                },
            })
        else:
            out.append({"type": "text", "text": block.text})
    return out


class AnthropicClient:
    def __init__(self, api_key: str, timeout_s: float = 30, client=None):
        self._client = client or anthropic.Anthropic(
            api_key=api_key, timeout=timeout_s, max_retries=0
        )

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        start = time.monotonic()
        try:
            resp = self._client.messages.create(
                model=model,
                max_tokens=4096,
                system=system,
                messages=[{"role": "user", "content": _content_blocks(content)}],
                tools=[{
                    "name": tool.name,
                    "description": f"Return the {stage} result.",
                    "input_schema": tool.schema,
                }],
                tool_choice={"type": "tool", "name": tool.name},
            )
        except (anthropic.APITimeoutError, anthropic.APIConnectionError) as exc:
            raise LLMError(f"{type(exc).__name__} during {stage}", retryable=True) from exc
        except anthropic.APIStatusError as exc:
            code = exc.status_code
            retryable = code == 429 or code >= 500
            raise LLMError(f"HTTP {code} during {stage}", retryable=retryable) from exc
        latency_ms = int((time.monotonic() - start) * 1000)
        if resp.stop_reason == "refusal":
            raise LLMRefusal()
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool.name:
                return LLMResult(
                    data=dict(block.input),
                    input_tokens=resp.usage.input_tokens,
                    output_tokens=resp.usage.output_tokens,
                    latency_ms=latency_ms,
                )
        raise LLMError(f"response had no {tool.name} tool call", retryable=False)


class FakeClient:
    """Scripted client for tests: returns dicts in order, raises exceptions in order."""

    def __init__(self, responses: list[dict | Exception]):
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
        return LLMResult(data=item, input_tokens=100, output_tokens=50, latency_ms=1)


def recording_key(model: str, stage: str, system: str, content: list[Block]) -> str:
    blocks = [
        {"image_sha256": hashlib.sha256(b.png).hexdigest()}
        if isinstance(b, ImageBlock) else {"text": b.text}
        for b in content
    ]
    canonical = json.dumps(
        [model, stage, system, blocks], sort_keys=True, separators=(",", ":"), ensure_ascii=False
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
        key = recording_key(model, stage, system, content)
        payload = {
            "data": result.data, "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens, "latency_ms": result.latency_ms,
        }
        (self._dir / f"{key}.json").write_text(json.dumps(payload, indent=2, sort_keys=True))
        return result


class ReplayClient:
    def __init__(self, dir: str | Path):
        self._dir = Path(dir)

    def complete(
        self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str
    ) -> LLMResult:
        key = recording_key(model, stage, system, content)
        path = self._dir / f"{key}.json"
        if not path.exists():
            raise LLMError(f"no recording for key {key} (stage={stage})", retryable=False)
        return LLMResult(**json.loads(path.read_text()))
