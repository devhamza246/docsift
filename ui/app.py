"""Docsift demo UI: upload and review queue. Layout only; rules live in the API."""

import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import json  # noqa: E402

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

import api  # noqa: E402
import guide  # noqa: E402
import render  # noqa: E402
import scroll  # noqa: E402
import seo  # noqa: E402
import style  # noqa: E402
from tour import run_tour, tour_button  # noqa: E402
import views  # noqa: E402

NOTICE = (
    "Your documents are not shown to other visitors. They are deleted about 30 minutes after processing; "
    "one that is waiting for your review is kept for up to 6 hours. "
    "Do not upload sensitive or real personal documents. "
    "Documents are processed by a third-party model API (Anthropic)."
)


def show_error(e: api.ApiError) -> None:
    if isinstance(e, api.QueueFull):
        st.warning("The queue is full right now. Please try again in a minute.")
    elif isinstance(e, api.DemoPaused):
        st.error("The demo is paused: today's spending cap has been reached.")
    elif isinstance(e, api.RateLimited):
        if (e.retry_after or 0) > 600:
            st.warning(views.safe_md(e.message) + " Please come back tomorrow.")
            return
        wait = f" Try again in {e.retry_after} seconds." if e.retry_after else ""
        st.warning("Too many requests." + wait)
    elif isinstance(e, api.Rejected):
        st.error(views.safe_md(e.message or "That request was rejected."))
    else:
        st.error(views.safe_md(e.message or "Something went wrong. Please try again."))


def status_banner() -> None:
    try:
        s = api.get_status()
    except api.ApiError:
        return
    if s.get("status") == "demo_paused":
        st.error(
            "The demo is paused: today's spending cap has been reached. "
            f"It resets at {views.safe_md(str(s.get('resets_at', 'midnight UTC')))}."
        )


def show_result(doc: dict) -> None:
    status = doc.get("status", "")
    st.html(style.stamp(views.STATUS_LABEL.get(status, status), views.STATUS_COLOR.get(status, "gray")))
    st.text(f"File: {doc.get('original_name') or ''}")
    parts = doc.get("extractions") or []
    several = bool(doc.get("page_report"))  # a file with more than one page: say what happened to each
    if several:
        st.html(views.page_list_html(doc))
    else:
        st.text(f"Type: {doc.get('type') or 'unknown'}   Pages: {doc.get('pages') or '-'}")
    if status in ("unsupported", "failed"):
        st.warning("This document could not be processed.")
        st.text(doc.get("status_reason") or "")
    for ex in parts:
        if several:
            st.subheader(views.part_title(ex.get("type"), ex.get("pages")), anchor=False)
        rows = views.field_rows(ex.get("fields"))
        if rows:
            st.html(views.fields_table_html(rows))
        items = views.line_item_rows(ex.get("fields"))
        if items:
            st.text("Line items")
            st.dataframe(pd.DataFrame(items), hide_index=True, width="stretch")
        for issue in ex.get("issues") or []:
            st.text(f"Issue: {issue if isinstance(issue, str) else views.fmt_value(issue)}")
    if status in views.TERMINAL:
        st.text(f"Cost: ${doc.get('total_cost_usd', '0')}   Latency: {doc.get('total_latency_ms', 0)} ms")


def record_result(doc: dict) -> None:
    rows = [r for ex in doc.get("extractions") or [] for r in views.field_rows(ex.get("fields"))]
    guide.record_result(
        st.session_state, doc.get("status", ""), sum(1 for r in rows if r["Review"]),
        doc.get("total_cost_usd"), doc.get("total_latency_ms"),
    )
    guide.record_event(st.session_state, guide.RESULT_SHOWN)


def wait_for(doc_id: str) -> dict | None:
    """Poll every POLL_EVERY s up to POLL_MAX s; returns the document once terminal, else None.

    Up to 3 consecutive transient errors are tolerated; the start time survives reruns."""
    scan = st.empty()
    scan.html(style.scan_html("Reading the document"))
    bar = st.progress(0.0, text="Processing...")
    start = st.session_state.setdefault("poll_started", time.monotonic())
    failures = 0
    while True:
        try:
            doc = api.get_document(doc_id)
            failures = 0
        except (api.Unavailable, api.RateLimited):
            failures += 1
            if failures >= 3:
                bar.empty()
                scan.empty()
                raise
            doc = None
        if doc is not None and doc["status"] in views.TERMINAL:
            bar.empty()
            scan.empty()
            return doc
        elapsed = time.monotonic() - start
        if elapsed >= views.POLL_MAX:
            bar.empty()
            scan.empty()
            return None
        label = views.STATUS_LABEL.get(doc["status"], "Processing") if doc else "Retrying"
        bar.progress(min(elapsed / views.POLL_MAX, 1.0), text=f"Processing ({label})...")
        time.sleep(views.POLL_EVERY)


def submit_upload(name: str, data: bytes, mime: str | None) -> None:
    """Shared by user uploads and bundled samples: POST, then arm polling for the result."""
    guide.clear_result(st.session_state)
    try:
        visitor = st.session_state.setdefault("visitor", secrets.token_urlsafe(24))
        res = api.upload(name, data, mime, visitor)
    except api.ApiError as e:
        st.session_state.pop("doc_id", None)
        show_error(e)
    else:
        st.session_state["doc_id"] = res["id"]
        mine = st.session_state.setdefault("my_docs", [])
        if res["id"] not in mine:
            mine.append(res["id"])
        st.session_state["pending_poll"] = True
        st.session_state.pop("poll_started", None)
        guide.record_event(st.session_state, guide.SUBMITTED)
        if res.get("duplicate"):
            st.info("This document was already processed, showing the result.")


def sample_row() -> None:
    st.subheader("Try a sample")
    key = st.radio(
        "Sample document", list(views.SAMPLES), key="sample_pick", horizontal=True,
        format_func=lambda k: views.SAMPLES[k][1], label_visibility="collapsed",
    )
    st.caption(views.SAMPLES[key][2])
    st.caption("Sample documents are synthetic (generated, no real people or companies).")
    if st.button("Use this sample", key="use_sample"):
        try:
            name, data = views.load_sample(key)
        except OSError:
            st.error("That sample file is not available.")
            return
        submit_upload(name, data, "application/pdf")


def upload_tab(slot) -> None:
    st.info(NOTICE)
    status_banner()
    sample_row()
    f = st.file_uploader("Or upload your own document", type=["pdf", "png", "jpg", "jpeg"], key="uploader")
    st.caption("A file can hold several documents. Docsift checks every page, reads the invoices, receipts and "
               "service agreements, and tells you which pages it skipped.")
    if st.button("Upload", key="upload_btn", disabled=f is None) and f is not None:
        submit_upload(f.name, f.getvalue(), f.type)
    doc_id = st.session_state.get("doc_id")
    if doc_id:
        fresh = False
        try:
            if st.session_state.get("pending_poll"):
                guide.render_guide(slot, interactive=False)
                doc = wait_for(doc_id)
                st.session_state.pop("pending_poll", None)
                st.session_state.pop("poll_started", None)
                if doc is None:
                    st.info("Still processing. Press the button to check again in a moment.")
                    st.button("Check again", key="check_again")
                    return
                record_result(doc)
                fresh = True
            else:
                doc = api.get_document(doc_id)
        except api.NotFound:
            for k in ("pending_poll", "poll_started", "doc_id"):
                st.session_state.pop(k, None)
            st.info("This result has expired: documents are not kept. Upload it again to see it.")
            return
        except api.ApiError as e:
            st.session_state.pop("pending_poll", None)
            st.session_state.pop("poll_started", None)
            show_error(e)
            return
        with st.container(key="result"):
            show_result(doc)
        if fresh:
            scroll.scroll_to_result()


def review_tab() -> None:
    if st.button("Refresh", key="review_refresh"):
        st.rerun()
    if msg := st.session_state.pop("review_flash", None):
        st.success(msg)
    try:
        items = api.list_review(st.session_state.get("my_docs", []))
    except api.ApiError as e:
        show_error(e)
        return
    if not items:
        st.info("No open review items. Documents you upload in this visit appear here when a value needs checking.")
        return
    cache = st.session_state.setdefault("page_cache", {})
    groups = {doc_id: (name, group) for doc_id, name, group in views.group_review(items)}
    doc_id = next(iter(groups))
    if len(groups) > 1:  # one document at a time: only the opened one is downloaded and rendered
        doc_id = st.selectbox(
            "Document to review", list(groups), key="review_pick",
            format_func=lambda d: f"{list(groups).index(d) + 1}. {groups[d][0]}",
        )
    name, group = groups[doc_id]
    with st.container(border=True, key=f"sheet_{doc_id}"):
        st.text(name)
        preview, edits = st.columns([4, 5], gap="large")
        with preview:
            try:
                if doc_id not in cache:
                    cache[doc_id] = render.pages(api.get_file(doc_id))
                    while len(cache) > views.PAGE_CACHE_DOCS:
                        cache.pop(next(iter(cache)))
                pages = cache[doc_id]
                for n, png in enumerate(pages, 1):
                    st.image(png, caption=f"Page {n}" if len(pages) > 1 else None)
            except Exception:
                st.caption("Preview unavailable.")
        with edits:
            several = len({it.get("extraction_id") for it in group}) > 1 or len(cache.get(doc_id) or []) > 1
            shown = None
            for it in group:
                if several and it.get("extraction_id") != shown:
                    shown = it.get("extraction_id")
                    st.subheader(views.part_title(it.get("doc_type"), it.get("pages")), anchor=False)
                review_item(it)


def review_item(it: dict) -> None:
    iid = it["id"]
    st.text(f"Field: {it['field']}  (confidence {views.fmt_conf(it.get('confidence')) or 'n/a'})")
    if it.get("evidence"):
        st.text(f"Evidence: {it['evidence']}")
    text, is_json = views.review_prefill(it.get("value"))
    label = f"Corrected value for {views.safe_md(str(it['field']))}"
    if is_json:
        entry = st.text_area(label, value=text, key=f"in_{iid}", height=200)
    else:
        entry = st.text_input(label, value=text, key=f"in_{iid}")
    if st.button("Save", key=f"save_{iid}"):
        try:
            value = json.loads(entry) if is_json else entry
        except ValueError:
            st.error("That is not valid JSON.")
            return
        try:
            api.submit_review(iid, value)
        except api.AlreadyReviewed:
            st.warning("Already reviewed.")
        except api.Rejected as e:
            st.error(views.safe_md(e.message))
        except api.ApiError as e:
            show_error(e)
        else:
            guide.record_event(st.session_state, guide.REVIEW_SAVED)
            st.session_state["review_flash"] = f"Saved {views.safe_md(str(it['field']))}."
            st.rerun()


def main() -> None:
    st.set_page_config(page_title=seo.TITLE, page_icon=str(Path(__file__).parent / style.PAGE_ICON_PNG), layout="wide")
    style.inject()
    style.inject_icons()
    with st.container(key="masthead"):
        head, tourbtn, btn = st.columns([6, 1.3, 1], vertical_alignment="bottom")
        head.html(style.masthead_brand())
        with tourbtn:
            tour_button("Take the tour")
        btn.button("Guide", key="guide_open", on_click=guide.restart, args=(st.session_state,))
    slot = st.empty()
    up, rev = st.tabs(["Upload", "Review queue"])
    with up:
        upload_tab(slot)
    with rev:
        review_tab()
    guide.render_guide(slot)  # last, so events recorded during this run are reflected

main()

run_tour("docsift", [
    {"title": "Welcome to Docsift", "body": "Docsift reads messy documents (invoices, receipts, agreements) and turns them into clean database rows, "
     "with a confidence score and the exact quote behind every value. Use Next, or press Esc to skip."},
    {"sel": '[data-testid="stRadio"]', "wait": True, "title": "1. Pick a sample document",
     "body": "These are synthetic documents, so you can try it without uploading anything private."},
    {"sel": 'button', "text": "Use this sample", "wait": True, "title": "2. Run it",
     "body": "Click to extract the data. A progress bar shows what the system is doing, then the result scrolls into view below: "
     "each field with its confidence and the quote it was read from."},
    {"sel": '[data-testid="stFileUploader"]', "wait": True, "title": "Or upload your own",
     "body": "PDF, PNG or JPG, up to 5 pages. Docsift checks every page and tells you which ones it could read. Other visitors cannot see your files, and they are deleted on a schedule, but this is a public demo, so avoid anything sensitive."},
    {"sel": '[role="tab"]', "text": "Review queue", "wait": True, "title": "3. People handle the doubtful fields",
     "body": "When a value is not confident enough, the document waits here for a person to check and correct it instead of silently entering bad data."},
    {"sel": ".st-key-guide_open button", "wait": True, "title": "4. Want more detail?",
     "body": "Guide opens a short step-by-step walkthrough with measured accuracy. Take the tour replays this one."},
], guard=".st-key-result")
