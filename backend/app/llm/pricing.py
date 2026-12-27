import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import SpendDay, Usage


class Price(NamedTuple):
    input: Decimal  # USD per million input tokens
    output: Decimal  # USD per million output tokens
    long_input: Decimal | None = None  # both rates when the prompt is above LONG_PROMPT_TOKENS, if they differ
    long_output: Decimal | None = None


LONG_PROMPT_TOKENS = 100_000


# USD per million tokens, base (non-cached, global-routing) prices.
# Retrieved 2026-12-27 from https://platform.claude.com/docs/en/about-claude/pricing
#   Claude Sonnet 5.6 and 5.5: $2 in / $10 out
#   Claude Haiku 5.5:  $0.10 in / $0.50 out for prompts up to 100k tokens
#                      $0.50 / $2.50 above that
PRICES_VERIFIED = True
PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(Decimal("0.10"), Decimal("0.50"), Decimal("0.50"), Decimal("2.50")),
    "claude-sonnet-5-6": Price(Decimal("2"), Decimal("10")),
    "claude-sonnet-5-5": Price(Decimal("2"), Decimal("10")),
}


def _apply_override(raw: str | None) -> None:
    """PRICES_JSON='{"model": ["in", "out"]}' overrides/extends PRICES without a code change."""
    if not raw:
        return
    for model, (inp, out) in json.loads(raw).items():
        PRICES[model] = Price(Decimal(str(inp)), Decimal(str(out)))


_apply_override(os.environ.get("PRICES_JSON"))

_MILLION = Decimal(1_000_000)

MSG_PRICING = "Pricing is not configured for the selected model."


def unpriced_models(settings) -> list[str]:
    """Configured models with no entry in PRICES (a paid call to one could not be costed)."""
    return [m for m in (settings.haiku_model, settings.sonnet_model) if m not in PRICES]


def check_pricing(settings, log) -> bool:
    """Log an error naming each unpriced model; True when every configured model is priced."""
    missing = unpriced_models(settings)
    for m in missing:
        log.error("no price for configured model %r: documents will be refused (add it to PRICES or PRICES_JSON)", m)
    return not missing


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    price = PRICES[model]
    inp, out = price.input, price.output
    if input_tokens > LONG_PROMPT_TOKENS:
        inp, out = price.long_input or inp, price.long_output or out
    return (inp * input_tokens + out * output_tokens) / _MILLION


def record_usage(session: Session, document_id, stage: str, model: str, result) -> Decimal:
    """Write a Usage row and atomically add its cost to today's (UTC) SpendDay."""
    cost = cost_usd(model, result.input_tokens, result.output_tokens)
    session.add(
        Usage(
            document_id=document_id, stage=stage, model=model,
            input_tokens=result.input_tokens, output_tokens=result.output_tokens,
            cost_usd=cost, latency_ms=result.latency_ms,
        )
    )
    stmt = insert(SpendDay).values(day=datetime.now(UTC).date(), usd=cost)
    session.execute(
        stmt.on_conflict_do_update(index_elements=[SpendDay.day], set_={"usd": SpendDay.usd + cost})
    )
    session.flush()
    return cost
