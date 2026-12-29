"""Docsift look: a proofing desk. Ink-navy type on a cool grey desk, white sheets, and a highlighter-yellow
marker that is only ever used where the system points at evidence or at what you should do next.

Everything here is static text we wrote (no API or document text), so injecting it is safe."""

import streamlit as st

import seo

# The sanitiser in st.html drops inline <svg>, so the mark is a CSS background image (see .ds-brand h1::before).
MARK_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<path d='M6 3h14l7 7v19H6z' fill='#fff'/>"
    "<rect x='10' y='13' width='14' height='5' fill='#FFE14D'/>"
    "<path d='M10 9h6M10 22h12M10 26h8' stroke='#14213D' stroke-width='1.6' fill='none'/>"
    "<path d='M6 3h14l7 7v19H6z' fill='none' stroke='#14213D' stroke-width='1.6'/>"
    "<path d='M20 3v7h7' fill='none' stroke='#14213D' stroke-width='1.6'/></svg>"
)

# Browser tab / home-screen icon: the same mark as the header logo, on the masthead's navy so it reads on light tabs.
FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='7' fill='#14213D'/>"
    "<g transform='translate(2.8 3.2) scale(.8)'>" + MARK_SVG.split(">", 1)[1].rsplit("</svg>", 1)[0] + "</g></svg>"
)

# (rel, type, sizes, href): the files live in ui/static/icons and are served at /app/static (see .streamlit/config.toml).
ICON_LINKS = [
    ("icon", "image/svg+xml", "any", "app/static/icons/favicon.svg"),
    ("icon", "image/png", "32x32", "app/static/icons/favicon-32.png"),
    ("icon", "image/png", "16x16", "app/static/icons/favicon-16.png"),
    ("apple-touch-icon", "image/png", "180x180", "app/static/icons/apple-touch-icon.png"),
]
PAGE_ICON_PNG = "static/icons/favicon-64.png"  # first-paint icon from Streamlit itself; the links above take over

TAGLINE = "Document backlogs in, database rows out, with the quote and the accuracy behind every value."

CSS = """
.ds-brand h1::before{ content:""; display:inline-block; width:.85em; height:.85em; margin-right:.5rem; vertical-align:-.04em; background:url("data:image/svg+xml,__MARK__") center/contain no-repeat; }
:root{
  --ink:#14213D; --desk:#E8ECEE; --sheet:#fff; --mark:#FFE14D; --stamp:#B8261B; --ok:#1F6F4A; --amber:#8A5A00;
  --muted:#4F5B6F; --rule:#BFC8D0;
}
html, body, .stApp{ background:var(--desk); }
[data-testid="stHeader"]{background:var(--desk);}
@media (max-width:1024px),(pointer:coarse){html .stApp button[data-testid^="stBaseButton"],html .stApp button[role="tab"],html .stApp button[data-testid="stExpandSidebarButton"],html .stApp button[data-testid="stMainMenuButton"]{min-height:44px;min-width:44px;}}
[data-testid="stMainBlockContainer"]{ max-width:1120px; padding:4.5rem 1.5rem 4rem; }  /* top: clears the 3.75rem opaque header with a small gap */
*:focus-visible{ outline:3px solid var(--ink)!important; outline-offset:2px; box-shadow:0 0 0 5px var(--mark)!important; }
@media (prefers-reduced-motion:no-preference){ html{ scroll-behavior:smooth; } }

.st-key-result{ scroll-margin-top:84px; outline:none; }

/* Masthead */
.st-key-masthead{ background:var(--ink); color:#fff; padding:1.4rem 1.6rem 1.5rem; border-radius:3px; gap:.25rem; }
.st-key-masthead [data-testid="stHorizontalBlock"]{ align-items:flex-end; }
.ds-brand{ display:flex; align-items:center; gap:.7rem; margin:0; }
.ds-brand h1{ font-weight:900; font-size:clamp(2rem,5vw,2.9rem); letter-spacing:-.035em; line-height:1; margin:0; padding:0; color:#fff; }
.ds-tag{ margin:.65rem 0 0; max-width:36rem; color:#C9D2E3; font-size:1.02rem; line-height:1.45; }
.ds-by{ margin:.5rem 0 0; color:#C9D2E3; font-size:.92rem; line-height:1.45; }
.ds-by a, .ds-by a:visited{ color:#fff; text-decoration:underline; text-underline-offset:3px; }
.ds-by a:hover{ color:var(--mark); }
.st-key-masthead button{ background:transparent; color:#fff; border:1.5px solid #fff; border-radius:3px; min-height:2.5rem; }
.st-key-masthead button:hover{ background:var(--mark); color:var(--ink); border-color:var(--mark); }
.st-key-masthead button p{ font-weight:600; }

/* Tabs: the active tab is struck through with the marker */
[role="tablist"]{ gap:.25rem; }
[data-testid="stTab"]{ padding:.7rem 1.1rem; position:relative; }
[data-testid="stTab"] p{ font-size:1.05rem; font-weight:500; color:var(--muted); }
[data-testid="stTab"][aria-selected="true"] p{ font-weight:800; color:var(--ink); }
[data-testid="stTab"] .react-aria-SelectionIndicator{ background:var(--mark)!important; height:7px!important; bottom:-2px!important; border-radius:0!important; }

/* Headings */
h2, h3, [data-testid="stHeading"] h2, [data-testid="stHeading"] h3{ font-weight:800; letter-spacing:-.02em; color:var(--ink); }
[data-testid="stHeading"] h3{ font-size:1.5rem; padding-top:1rem; }

/* Notices: a perforated slip, not a blue alert bar */
[data-testid="stAlert"] p{ font-size:.95rem; color:var(--ink)!important; }
[data-testid="stAlertContainer"]{ background:var(--sheet)!important; color:var(--ink)!important; border:1.5px dashed var(--ink)!important; border-radius:3px!important; }
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]){ border:2px solid var(--stamp)!important; }
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]){ border:2px solid var(--amber)!important; }
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]){ border:2px solid var(--ok)!important; }

/* Buttons */
.stButton>button, .stDownloadButton>button, [data-testid="stLinkButton"] a{
  border:1.5px solid var(--ink); border-radius:3px; background:var(--sheet); color:var(--ink); font-weight:700; min-height:2.6rem; }
.stButton>button:hover, [data-testid="stLinkButton"] a:hover{ background:var(--ink); color:#fff; border-color:var(--ink); }
.stButton>button[kind="primary"]{ background:var(--ink); color:#fff; }
.stButton>button[kind="primary"]:hover{ background:var(--mark); color:var(--ink); }
.stButton>button:disabled{ border-color:var(--rule); color:#7C8797; background:transparent; }
.st-key-use_sample button{ background:var(--mark); border-color:var(--ink); padding:.35rem 1.4rem; }
.st-key-use_sample button:hover{ background:var(--ink); color:var(--mark); }

/* Sample picker: three trays */
[data-testid="stRadioGroup"]{ gap:.6rem; flex-wrap:wrap; }
[data-testid="stRadioOption"]{ background:var(--sheet); border:1.5px solid var(--ink); border-radius:3px; padding:.65rem 1rem .65rem .8rem; margin:0; cursor:pointer; }
[data-testid="stRadioOption"][data-selected="true"]{ background:var(--mark); }
[data-testid="stRadioOption"] p{ font-weight:700; color:var(--ink); }
[data-testid="stCaptionContainer"]{ opacity:1!important; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p{ color:var(--muted)!important; font-size:.92rem; }

/* Upload dropzone */
[data-testid="stFileUploaderDropzone"]{ background:var(--sheet); border:1.5px dashed var(--ink); border-radius:3px; }
[data-testid="stFileUploaderDropzone"] button{ background:var(--ink); color:#fff; }
[data-testid="stFileUploader"] label p{ font-weight:700; }

/* Plain text lines (file, type, cost) read like a stamped header on the sheet */
[data-testid="stText"]{ font-family:"Spline Sans Mono",monospace; font-size:.88rem; color:var(--ink); }
[data-testid="stText"] pre, [data-testid="stText"] div{ white-space:pre-wrap; }

/* Bordered containers: sheets laid on the desk */
[class*="st-key-sheet_"], [class*="st-key-guide_card"]{ background:var(--sheet); border:1.5px solid var(--ink)!important; border-radius:3px!important; padding:1.1rem 1.3rem; }
[class*="st-key-guide_card"]{ border-left:10px solid var(--mark)!important; margin:1rem 0 .5rem; }
[class*="st-key-guide_card"] [data-testid="stHorizontalBlock"]{ justify-content:flex-start; gap:.6rem; }
[class*="st-key-guide_card"] [data-testid="stColumn"]{ flex:0 0 auto; width:auto; min-width:0; }
[class*="st-key-guide_card"] [data-testid="stMarkdownContainer"] strong{ font-size:1.15rem; font-weight:800; }
[class*="st-key-sheet_"] [data-testid="stImage"] img{ border:1px solid var(--ink); }
[data-testid="stExpander"], [data-testid="stDataFrame"]{ border-radius:3px; }
[data-testid="stDataFrame"]{ border:1.5px solid var(--ink); }

/* Inputs */
[data-testid="stTextInputRootElement"], [data-testid="stTextArea"] textarea, [data-baseweb="select"] > div{ border:1.5px solid var(--ink)!important; border-radius:3px; background:var(--sheet)!important; }
[data-testid="stTextInputField"], [data-testid="stTextArea"] textarea{ font-family:"Spline Sans Mono",monospace; font-size:.95rem; }
[data-testid="stWidgetLabel"] p{ font-weight:700; }

/* Status stamp */
.ds-stamp{ display:inline-block; margin:.9rem 0 .2rem; padding:.28rem .9rem .3rem; border:3px double currentColor; border-radius:3px;
  font-weight:900; font-size:1.15rem; letter-spacing:.01em; transform:rotate(-1.6deg); background:transparent; }
.ds-stamp.ds-s-green{ color:var(--ok); } .ds-stamp.ds-s-orange{ color:var(--stamp); }
.ds-stamp.ds-s-red{ color:var(--stamp); } .ds-stamp.ds-s-gray, .ds-stamp.ds-s-blue{ color:var(--muted); }

/* What happened to each page of a file with several */
.ds-pages-sum{ margin:.6rem 0 .4rem; font-weight:700; }
ul.ds-pages{ list-style:none; margin:0 0 1rem; padding:0; background:var(--sheet); border:1.5px solid var(--ink); border-radius:3px; font-size:.95rem; }
.ds-pages li{ display:grid; grid-template-columns:4.5rem 5rem 1fr; gap:.2rem .8rem; margin:0; padding:.6rem .9rem; border-bottom:1px solid var(--rule); }
.ds-pages li:last-child{ border-bottom:0; }
.ds-p-what{ font-weight:700; color:var(--muted); }
.ds-p-ok .ds-p-what{ color:var(--ok); } .ds-p-bad .ds-p-what{ color:var(--stamp); }
@media (max-width:720px){ .ds-pages li{ grid-template-columns:4.5rem 1fr; } .ds-pages li > span:last-child{ grid-column:1 / -1; } }

/* Extracted fields sheet */
.ds-sheet{ background:var(--sheet); border:1.5px solid var(--ink); border-radius:3px; overflow-x:auto; margin:.5rem 0 1rem; }
table.ds-fields{ width:100%; border-collapse:collapse; font-size:.95rem; }
.ds-fields th, .ds-fields td{ padding:.7rem .9rem; text-align:left; vertical-align:top; border-bottom:1px solid var(--rule); }
.ds-fields thead th{ background:var(--ink); color:#fff; font-weight:700; font-size:.9rem; white-space:nowrap; }
.ds-fields tbody th{ font-weight:700; white-space:nowrap; }
.ds-fields tbody tr:last-child > *{ border-bottom:0; }
.ds-fields .ds-val{ font-family:"Spline Sans Mono",monospace; font-weight:500; overflow-wrap:anywhere; }
.ds-fields .ds-ev{ font-family:"Spline Sans Mono",monospace; font-size:.85rem; line-height:1.55; color:#2B3750; overflow-wrap:anywhere; }
.ds-fields mark{ background:var(--mark); color:var(--ink); padding:.05em .2em; box-decoration-break:clone; -webkit-box-decoration-break:clone; font-weight:500; }
.ds-fields tr.ds-review > th:first-child{ box-shadow:inset 6px 0 0 var(--stamp); padding-left:1.15rem; }
.ds-fields tr.ds-review{ background:#FBF1EF; }
.ds-items-title{ margin:1rem 0 .2rem; font-size:1.05rem; font-weight:700; }
.ds-items-none{ margin:.2rem 0 1rem; }
.ds-missing{ font-weight:700; color:var(--stamp); }
.ds-items tbody th{ white-space:normal; overflow-wrap:anywhere; min-width:12rem; }
.ds-details tbody th{ white-space:normal; overflow-wrap:anywhere; width:32%; }
.ds-items .ds-val{ white-space:nowrap; }
.ds-conf{ display:flex; align-items:center; gap:.6rem; }
.ds-meter{ display:block; width:4.2rem; height:.55rem; background:#DCE2E8; border-radius:1px; overflow:hidden; flex:none; }
.ds-meter i{ display:block; height:100%; }
.ds-hi i{ background:var(--ok); } .ds-mid i{ background:#C98A00; } .ds-lo i{ background:var(--stamp); } .ds-na i{ background:var(--muted); }
.ds-num{ font-family:"Spline Sans Mono",monospace; font-weight:500; }
.ds-flag{ display:inline-block; margin-top:.35rem; color:var(--stamp); font-weight:700; font-size:.85rem; }
.ds-flags{ display:block; margin-top:.3rem; color:var(--muted); font-family:"Schibsted Grotesk",sans-serif; font-size:.82rem; }
@media (max-width:720px){
  .ds-fields thead{ position:absolute; left:-9999px; }
  .ds-fields, .ds-fields tbody, .ds-fields tr, .ds-fields th, .ds-fields td{ display:block; }
  .ds-fields tbody tr{ border-bottom:1.5px solid var(--ink); padding:.4rem 0; }
  .ds-fields th, .ds-fields td{ border:0; padding:.25rem .9rem; }
  .ds-details tbody th{ width:auto; }
  .ds-fields td::before{ content:attr(data-label); display:block; color:var(--muted); font-family:"Schibsted Grotesk",sans-serif; font-size:.8rem; }
  .ds-fields tr.ds-review > th:first-child{ box-shadow:none; padding-left:.9rem; }
  .ds-fields tr.ds-review{ box-shadow:inset 6px 0 0 var(--stamp); }
  .st-key-masthead{ padding:1.1rem 1rem; }
}

/* Document scan: shown while a document is processed. The marker sweeps down the sheet like a proofing pass. */
.ds-scan{ display:flex; align-items:center; gap:1rem; margin:.5rem 0 .75rem; color:var(--ink); }
.ds-scan-sheet{ position:relative; display:block; flex:none; width:2.9rem; height:3.6rem; background:var(--sheet); border:1.5px solid var(--ink); border-radius:2px; overflow:hidden; padding:.5rem .45rem; box-sizing:border-box; }
.ds-scan-sheet i{ display:block; height:.2rem; background:var(--ink); opacity:.55; margin-bottom:.38rem; }
.ds-scan-sheet i:nth-child(2){ width:70%; } .ds-scan-sheet i:nth-child(3){ width:85%; } .ds-scan-sheet i:nth-child(4){ width:50%; }
.ds-scan-sheet b{ position:absolute; left:0; right:0; top:0; height:.9rem; background:var(--mark); opacity:.8; mix-blend-mode:multiply; transform:translateY(1.2rem); }
.ds-scan-label{ font-weight:700; font-size:1.02rem; }
.ds-scan-label em{ font-style:normal; }

/* Motion. Everything below sits inside the no-preference gate, so visitors who ask for reduced motion get a
   still page. Only transform and opacity move (no layout shift); colour changes are paint-only. */
@media (prefers-reduced-motion:no-preference){
  :root{ --ease:cubic-bezier(.22,1,.36,1); }
  @keyframes ds-rise{ from{ opacity:0; transform:translateY(10px); } to{ opacity:1; transform:none; } }
  @keyframes ds-pop{ from{ opacity:0; transform:scale(.6) rotate(-12deg); } to{ opacity:1; transform:none; } }
  @keyframes ds-stamp{ 0%{ opacity:0; transform:rotate(-1.6deg) scale(1.8); } 55%{ opacity:1; transform:rotate(-1.6deg) scale(.95); } 100%{ opacity:1; transform:rotate(-1.6deg) scale(1); } }
  @keyframes ds-grow{ from{ transform:scaleX(0); } to{ transform:scaleX(1); } }
  @keyframes ds-shake{ 0%,100%{ transform:none; } 20%{ transform:translateX(-4px); } 45%{ transform:translateX(4px); } 70%{ transform:translateX(-2px); } }
  @keyframes ds-sweep{ 0%{ transform:translateY(-1rem); } 100%{ transform:translateY(3.7rem); } }
  @keyframes ds-dot{ 0%,80%,100%{ opacity:.2; } 40%{ opacity:1; } }

  /* Arrival */
  .st-key-masthead{ animation:ds-rise .5s var(--ease) both; }
  .ds-brand h1::before{ animation:ds-pop .6s var(--ease) .15s both; }
  [role="tabpanel"]:not([hidden]){ animation:ds-rise .35s var(--ease) both; }
  [data-testid="stAlert"]{ animation:ds-rise .35s var(--ease) both; }
  [data-testid="stAlert"]:has([data-testid="stAlertContentError"]){ animation:ds-rise .35s var(--ease) both, ds-shake .4s ease-out .3s; }
  [class*="st-key-guide_card"]{ animation:ds-rise .4s var(--ease) both; }
  [class*="st-key-sheet_"]{ animation:ds-rise .4s var(--ease) both; }

  /* Result: the stamp lands, rows file in one by one, confidence meters fill */
  .ds-stamp{ animation:ds-stamp .5s var(--ease) .05s both; }
  .ds-fields tbody tr{ animation:ds-rise .4s var(--ease) calc(var(--i,0) * 60ms + 150ms) both; }
  .ds-meter i{ transform-origin:left center; animation:ds-grow .7s var(--ease) calc(var(--i,0) * 60ms + 350ms) both; }
  .ds-flag{ animation:ds-pop .35s var(--ease) calc(var(--i,0) * 60ms + 700ms) both; }

  /* Processing */
  .ds-scan-sheet b{ animation:ds-sweep 1.5s ease-in-out infinite; }
  .ds-scan-label em{ animation:ds-dot 1.2s ease-in-out infinite; }
  .ds-scan-label em:nth-child(2){ animation-delay:.2s; } .ds-scan-label em:nth-child(3){ animation-delay:.4s; }

  /* Press feedback */
  .stButton>button, .stDownloadButton>button, [data-testid="stLinkButton"] a, [data-testid="stRadioOption"], [data-testid="stFileUploaderDropzone"]{
    transition:transform .15s var(--ease), background-color .15s ease, color .15s ease, border-color .15s ease; }
  .stButton>button:active, .stDownloadButton>button:active, [data-testid="stLinkButton"] a:active, [data-testid="stRadioOption"]:active{ transform:scale(.97); }
  @media (hover:hover){
    .stButton>button:not(:disabled):hover, [data-testid="stLinkButton"] a:hover, [data-testid="stRadioOption"]:hover{ transform:translateY(-1px); }
  }
  [data-testid="stRadioOption"][data-selected="true"]{ animation:ds-pop .25s var(--ease) both; }
  [data-testid="stTab"] p{ transition:color .15s ease; }
}
"""


def inject() -> None:
    from urllib.parse import quote
    st.html("<style>" + CSS.replace("__MARK__", quote(MARK_SVG)) + "</style>")


def masthead_brand() -> str:
    return f'<div class="ds-brand"><h1>Docsift</h1></div><p class="ds-tag">{TAGLINE}</p><p class="ds-by">{seo.BYLINE}</p>'


def stamp(label: str, tone: str) -> str:
    from html import escape
    return f'<span class="ds-stamp ds-s-{escape(tone)}">{escape(label)}</span>'


def scan_html(label: str) -> str:
    """The processing indicator: a small sheet with the marker sweeping over it. Decorative, so hidden from screen readers
    (the progress bar beside it carries the accessible text)."""
    from html import escape
    return (
        '<div class="ds-scan" aria-hidden="true"><span class="ds-scan-sheet"><i></i><i></i><i></i><i></i><b></b></span>'
        f'<span class="ds-scan-label">{escape(label)}<em>.</em><em>.</em><em>.</em></span></div>'
    )


def inject_icons() -> None:
    """Replace Streamlit's default tab icon with the logo mark (svg, png sizes, apple-touch). Runs in the visitor's browser."""
    import json

    import streamlit.components.v1 as components

    js = (
        "<script>(function(){try{var D=window.parent.document;"
        "D.querySelectorAll('link[rel~=icon],link[rel=apple-touch-icon]').forEach(function(e){e.remove()});"
        "JSON.parse(%s).forEach(function(l){var e=D.createElement('link');e.rel=l[0];e.type=l[1];e.sizes=l[2];"
        "e.href='/'+l[3];D.head.appendChild(e)})}catch(e){}})();</script>"
    ) % json.dumps(json.dumps(ICON_LINKS))
    components.html(js, height=0)
