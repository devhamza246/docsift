"""Guided walkthrough: a state machine over session state plus a thin renderer.

The state machine is pure (works on any mutable mapping, e.g. st.session_state). All text is a constant or built
from constants and our own state keys; no API or document text ever goes into the guide."""

import re
from dataclasses import dataclass

MEASURED_ACCURACY = "99.7%"
SOURCE_URL = "https://github.com/devhamza246/docsift"
SOURCE_LINK_TEXT = "Source and full results"
PROMPT_TITLE = "New here? Take the 1-minute guided walkthrough"

# Events recorded by app code.
SUBMITTED = "sample_or_upload_submitted"
RESULT_SHOWN = "result_shown"
REVIEW_SAVED = "review_item_saved"
HISTORY_OPENED = "history_opened"

# mode: "prompt" (first visit), "active", "dismissed", "done"
MODES = ("prompt", "active", "dismissed", "done")

WHAT_IT_DOES = (
    "Docsift turns messy documents (invoices, receipts, service agreements) into validated database rows. "
    "Every value comes with a confidence score and the quote it was read from; fields the system is unsure "
    "about go to a person, and accuracy is measured, not claimed."
)
PRIVACY = (
    "Uploads are visible to other visitors and wiped periodically. Documents are processed by a third-party "
    "model API (Anthropic). Do not upload sensitive documents."
)

STATUS_EXPLAIN = {
    "saved": "Saved: every required field was confident, so the rows went straight to the database.",
    "reviewed": "Reviewed: a person already checked and corrected the uncertain fields.",
    "needs_review": "Needs review: some fields were not confident enough, so they wait for a person.",
    "unsupported": "Unsupported: this is not an invoice, receipt or service agreement.",
    "failed": "Failed: the document could not be processed.",
}
COLOURS = "Confidence colours: green is 0.8 and above, amber is 0.5 to 0.8, red is below 0.5."
_NUM = re.compile(r"^\d+(\.\d+)?$")


@dataclass(frozen=True)
class GuideStep:
    title: str
    event: str | None  # the event that completes this step; None means manual Next only


STEPS = [
    GuideStep("Welcome", None),
    GuideStep("Pick a document", SUBMITTED),
    GuideStep("Watch it work", RESULT_SHOWN),
    GuideStep("Read your result", None),
    GuideStep("Review what the system was unsure about", REVIEW_SAVED),
    GuideStep("See the numbers", None),
]
N = len(STEPS)


def clamp(i: int, n: int = N) -> int:
    return max(0, min(int(i), n - 1)) if n > 0 else 0


def auto_advance(events, step: int) -> int:
    """The step after applying events: advances one step only if the CURRENT step's event happened."""
    step = clamp(step)
    ev = STEPS[step].event
    if ev is not None and ev in events and step < N - 1:
        return step + 1
    return step


# State machine ----------------------------------------------------------------------------------

def init(state) -> None:
    state.setdefault("guide_mode", "prompt")
    state.setdefault("guide_step", 0)
    state.setdefault("guide_events", set())


def current_step(state) -> int:
    init(state)
    return clamp(state["guide_step"])


def _reset(state, step: int) -> None:
    state["guide_mode"] = "active"
    state["guide_step"] = step
    state["guide_events"] = set()  # earlier events must not complete later steps


def start(state) -> None:
    """Start from the first-visit prompt: step 1 (welcome) was just read, so begin at step 2."""
    _reset(state, 1)


def restart(state) -> None:
    """Header button: back to step 1."""
    _reset(state, 0)


def skip(state) -> None:
    init(state)
    state["guide_mode"] = "dismissed"


def finish(state) -> None:
    init(state)
    state["guide_mode"] = "done"
    state["guide_done"] = True


def back(state) -> None:
    state["guide_step"] = clamp(current_step(state) - 1)


def next(state) -> None:  # noqa: A001
    state["guide_step"] = clamp(current_step(state) + 1)


def record_event(state, event: str) -> None:
    init(state)
    state["guide_events"] = set(state["guide_events"]) | {event}
    if state["guide_mode"] == "active":
        state["guide_step"] = auto_advance({event}, state["guide_step"])


def record_result(state, status: str, review_count: int, cost, latency_ms) -> None:
    state["guide_result"] = {
        "status": status if status in STATUS_EXPLAIN else "",
        "review_count": int(review_count) if isinstance(review_count, int) and review_count >= 0 else 0,
        "cost": str(cost) if _NUM.match(str(cost or "")) else "",
        "latency_ms": int(latency_ms) if isinstance(latency_ms, int) and latency_ms >= 0 else None,
    }


def should_show(state) -> bool:
    init(state)
    return state["guide_mode"] in ("prompt", "active")


# Step content -----------------------------------------------------------------------------------

def step_text(step: int, result: dict | None) -> tuple[str, str]:
    """(instruction, why this matters) for a step."""
    if step == 0:
        return f"{WHAT_IT_DOES}\n\n{PRIVACY}", "Knowing what the demo does and where your file goes keeps you in control."
    if step == 1:
        return (
            "Choose a built-in sample below and press Use this sample. Or upload your own PDF, PNG or JPG "
            "(max 5 MB, max 5 pages).",
            "The samples are synthetic, so you can see a full run without sharing anything of your own.",
        )
    if step == 2:
        return (
            "Nothing to do here: it reads the text (scans are read by a vision model), asks the model for the "
            "fields, checks totals and dates, and scores each field.",
            "Checks and scores are what let the system say which values to trust.",
        )
    if step == 3:
        if not result or not result.get("status"):
            return ("No result yet. Go back to step 2 and run a sample.", "The result is where the evidence lives.")
        parts = [STATUS_EXPLAIN[result["status"]]]
        n = result.get("review_count", 0)
        parts.append(f"{n} field{'s' if n != 1 else ''} sent to review.")
        parts.append(COLOURS)
        parts.append("The evidence column shows the quote each value was read from.")
        bits = []
        if result.get("cost"):
            bits.append(f"cost ${result['cost']}")
        if result.get("latency_ms") is not None:
            bits.append(f"time {result['latency_ms']} ms")
        if bits:
            parts.append("This document: " + ", ".join(bits) + ".")
        return " ".join(parts), "A value with a quote and a confidence can be checked in seconds."
    if step == 4:
        n = (result or {}).get("review_count", 0)
        if result and result.get("status") and n > 0:
            return (
                f"{n} field{'s' if n != 1 else ''} need{'' if n != 1 else 's'} a person. Open the Review queue "
                "tab, compare with the document preview, correct one value and press Save.",
                "Corrections are stored and can be exported to grow the test set.",
            )
        return (
            "Nothing needed review this time. That is the goal: confident fields are saved without a person. "
            "To see the review queue in action, try the scanned receipt sample, which usually produces fields "
            "to review.",
            "The system prefers sending a field to review over saving a wrong value.",
        )
    return (
        "Open the History tab to see every recent document with its cost. "
        f"Measured on 40 synthetic documents: {MEASURED_ACCURACY} field accuracy.",
        "See the project README for how it was measured and the caveats.",
    )


def pick_receipt(state) -> None:
    state["sample_pick"] = "receipt"


# Rendering --------------------------------------------------------------------------------------

def render_guide(slot, interactive: bool = True) -> None:
    """Draw the guide into `slot` (an st.empty). With interactive=False no buttons are drawn, so it can be
    called mid-run (while polling) and then replaced by the interactive render at the end of the run."""
    import streamlit as st

    state = st.session_state
    init(state)
    if not should_show(state):
        slot.empty()
        return
    mode, step = state["guide_mode"], current_step(state)
    with slot.container(border=True):
        if mode == "prompt":
            st.markdown(f"**{PROMPT_TITLE}**")
            instruction, why = step_text(0, None)
            st.write(instruction)
            if interactive:
                a, b, _ = st.columns([1, 1, 4])
                a.button("Start", key="guide_start", type="primary", on_click=start, args=(state,))
                b.button("No thanks", key="guide_nothanks", on_click=skip, args=(state,))
            return
        st.caption(f"Guided walkthrough: step {step + 1} of {N}")
        st.progress((step + 1) / N)
        st.markdown(f"**{STEPS[step].title}**")
        instruction, why = step_text(step, state.get("guide_result"))
        st.write(instruction)
        st.caption(f"Why this matters: {why}")
        ev = STEPS[step].event
        if ev and ev in state["guide_events"] and step < N - 1:
            st.caption("Done: this step is complete.")
        if not interactive:
            return
        if step == 5:
            st.link_button(SOURCE_LINK_TEXT, SOURCE_URL)
        if step == 4 and not (state.get("guide_result") or {}).get("review_count"):
            st.button("Switch to the scanned receipt sample", key="guide_receipt", on_click=pick_receipt, args=(state,))
        cols = st.columns([1, 1, 1, 3])
        cols[0].button("Back", key="guide_back", disabled=step == 0, on_click=back, args=(state,))
        if step == N - 1:
            cols[1].button("Done", key="guide_done_btn", type="primary", on_click=finish, args=(state,))
        else:
            cols[1].button("Next", key="guide_next", type="primary", on_click=next, args=(state,))
        cols[2].button("Skip", key="guide_skip", on_click=skip, args=(state,), help="Skip the walkthrough")
