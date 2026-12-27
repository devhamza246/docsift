"""The HTML Streamlit sends before any JavaScript runs, which is what search engines and link previews read first."""
import re
from pathlib import Path

import pytest
import streamlit

import seo
import style

PORTFOLIO = "https://hamzacodes.dev"


@pytest.fixture
def original():
    return (Path(streamlit.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def page(original):
    return seo.rewrite(original)


def test_page_has_one_descriptive_title(page):
    titles = re.findall(r"<title>(.*?)</title>", page)
    assert titles == [seo.TITLE]
    assert "Docsift" in titles[0] and "invoices" in titles[0] and len(titles[0]) <= 60


def test_head_has_one_plain_description_of_search_result_length(page):
    head = page.split("</head>")[0]
    found = re.findall(r'<meta name="description" content="([^"]*)"', head)
    assert len(found) == 1 and 70 <= len(found[0]) <= 160


def test_visitors_without_javascript_read_about_docsift_and_get_the_portfolio_link(page):
    noscript = re.search(r"<body>\s*<noscript>(.*?)</noscript>", page, re.S).group(1)
    assert seo.DESCRIPTION in noscript
    assert f'<a href="{PORTFOLIO}">Hamza Hameed</a>' in noscript
    assert "Streamlit" not in noscript


def test_streamlit_still_starts_and_the_ingress_loading_screen_still_fits(original, page):
    # homelab's nginx (streamlit-boot.inc) inserts its loading screen after </title> and after the empty root div.
    assert page.count("</title>") == 1 and page.count('<div id="root"></div>') == 1
    scripts = re.findall(r"<script.*?</script>", original, re.S)
    assert scripts and re.findall(r"<script.*?</script>", page, re.S) == scripts


def test_a_changed_streamlit_page_stops_the_build(original):
    with pytest.raises(SystemExit, match="title"):
        seo.rewrite(original.replace("<title>Streamlit</title>", "<title>Other</title>"))
    with pytest.raises(SystemExit, match="noscript"):
        seo.rewrite(original.replace("noscript", "template"))


def test_masthead_links_to_the_portfolio():
    assert f'href="{PORTFOLIO}"' in style.masthead_brand()


def test_browser_tab_keeps_the_title_the_server_sent():
    # Streamlit replaces the title once the app runs, and Google indexes the page after that.
    app = (Path(seo.__file__).parent / "app.py").read_text(encoding="utf-8")
    assert "page_title=seo.TITLE" in app
