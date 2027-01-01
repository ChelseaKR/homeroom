"""The bytes actually served at homeroom.chelseakr.com.

`site/` is committed rather than built in CI, because it cannot be built in CI:
the pages are rendered from CDE files acquired by hand into `data/raw/`, which
is never in git and which CI never fetches. That is a deliberate trade, and it
has one obvious hazard -- committed output can drift from the code that made it,
or from the truth, and nothing would notice.

So these tests read the published files themselves. They cannot re-derive the
figures (that needs the acquired files), and they do not pretend to. What they
can check is every claim the published bytes make that does not require the
source data: that the site says what it is, that nothing on it is fixture data
presented as real, that every link resolves to a file that exists, that no page
reaches off-origin except the ask page's one configured endpoint, and that the
notices this project promises on every page are on every page.

`make verify` runs this on a machine with no acquired file present, which is the
whole point.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

from homeroom import analytics
from homeroom.i18n import LOCALES, text
from homeroom.missing import FRONT_DOOR, MISSING_PAGE_NAME, published_missing
from homeroom.render import REPOSITORY_URL, STYLESHEET_NAME
from tests.test_pages import FETCHING_ATTRIBUTES, SUBRESOURCE_TAGS, parse_markup

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
DOMAIN = "homeroom.chelseakr.com"

#: The page a missing address answers with (`homeroom.missing`). It is the one
#: published page that is none of the kinds below: not a school, not indexable,
#: and addressed from the site root rather than relative to itself, because it
#: is served at whatever address was missing. So it is left out of each kind's
#: list by name and held to its own checks at the end of this file.
MISSING = SITE / MISSING_PAGE_NAME


def test_the_published_directory_is_here_at_all() -> None:
    """Everything below reads `site/`, so this is the floor under all of it.

    This module used to open with
    `pytestmark = pytest.mark.skipif(not SITE.is_dir(), ...)`, on the reading
    that a checkout with nothing published has nothing to check. That is not
    what this repository is: `site/` is committed, it is the bytes served at
    homeroom.chelseakr.com, and `make publish` begins with `rm -rf`. So a
    missing `site/` is a half-finished publish or a bad merge, and the skip
    turned every test in this file green for exactly the tree that most needed
    them -- fourteen checks reporting success having read nothing.
    """
    assert SITE.is_dir(), (
        "site/ is missing. It is committed, and it is what GitHub Pages "
        "serves; if `make publish` was interrupted after its `rm -rf`, restore "
        "it with `git checkout -- site` rather than publishing from here."
    )
    assert (SITE / "index.html").is_file(), "site/ exists but holds no index"


@cache
def published() -> tuple[Path, ...]:
    return tuple(sorted(SITE.rglob("*.html")))


def school_pages() -> list[Path]:
    return [
        p
        for p in published()
        if p.parent == SITE and p.name not in ("index.html", MISSING_PAGE_NAME)
    ]


def ask_pages() -> list[Path]:
    return [p for p in published() if p.parent.name == "ask"]


# ----------------------------------------------------------------------------------
# One pass over the published bytes
#
# Each check below used to re-read and re-parse the whole site, which cost about
# eight full parses of the corpus. That was free while one school was published
# and became the slowest thing in `make verify` the moment all 10,534 were:
# 14m18s over 21,074 files, against 103s for a single parse pass.
#
# So the facts the checks need are gathered here once per page. What is kept is
# small and fixed -- no page's source is retained, because holding 836MB of
# markup to save re-reading it trades one cost for a worse one. Substring checks
# are answered by `present`, which records which of a fixed set of needles the
# source contained.
# ----------------------------------------------------------------------------------

ASK_STRINGS = re.compile(
    r'<script type="application/json" id="ask-strings">(.*?)</script>', re.S
)


@cache
def needles() -> tuple[str, ...]:
    """Every fixed string a check below looks for in a page's source.

    The Function URL is one of them, so `DEPLOY_RECORD` is read here rather than
    in the check that needs it. That check still fails on its own terms if the
    record stops naming a host; this only decides what to look for while the
    pages are open.
    """
    found = ["github.io", f"http://{DOMAIN}", '<details class="lineage">']
    for locale in LOCALES:
        found.append(text(locale, "fixture_banner_title"))
        found.append(text(locale, "footer_unaffiliated"))
        found.append(text(locale, "footer_no_ranking"))
        found.append(text(locale, "analytics_note"))
        found.append(f'id="privacy-{locale}"')
    host = re.search(
        r"https://([a-z0-9]+\.lambda-url\.[a-z0-9-]+\.on\.aws)",
        DEPLOY_RECORD.read_text(encoding="utf-8"),
    )
    if host:
        found.append(host.group(1))
    return tuple(found)


@dataclass(frozen=True)
class PageFacts:
    """What the checks below need from one published page."""

    path: Path
    hrefs: tuple[str, ...]
    canonical: str | None
    metas: Mapping[str, str]
    properties: Mapping[str, str]
    present: frozenset[str]
    subresource_tags: frozenset[str]
    fetching_attrs: frozenset[tuple[str, str]]
    event_attrs: frozenset[tuple[str, str]]
    scripts: int
    script_srcs: frozenset[str]
    script_integrity: frozenset[str]
    ask_blob: str | None
    styles: int
    stylesheet_hrefs: tuple[str, ...]

    @property
    def name(self) -> str:
        return self.path.name


def read_facts(path: Path) -> PageFacts:
    source = path.read_text(encoding="utf-8")
    document = parse_markup(source)
    blob = ASK_STRINGS.search(source)
    return PageFacts(
        path=path,
        hrefs=tuple(document.hrefs),
        canonical=document.canonical,
        metas=dict(document.metas),
        properties=dict(document.properties),
        present=frozenset(needle for needle in needles() if needle in source),
        subresource_tags=frozenset(
            tag for tag, _ in document.elements if tag in SUBRESOURCE_TAGS
        ),
        fetching_attrs=frozenset(
            (tag, name)
            for tag, attr in document.elements
            for name in attr
            if name in FETCHING_ATTRIBUTES
        ),
        event_attrs=frozenset(
            (tag, name)
            for tag, attr in document.elements
            for name in attr
            if name.startswith("on")
        ),
        scripts=sum(1 for tag, _ in document.elements if tag == "script"),
        script_srcs=frozenset(
            attr["src"]
            for tag, attr in document.elements
            if tag == "script" and "src" in attr
        ),
        script_integrity=frozenset(
            attr.get("integrity") or ""
            for tag, attr in document.elements
            if tag == "script" and "src" in attr
        ),
        ask_blob=blob.group(1) if blob else None,
        styles=sum(1 for tag, _ in document.elements if tag == "style"),
        stylesheet_hrefs=tuple(
            attr.get("href", "")
            for tag, attr in document.elements
            if tag == "link" and attr.get("rel") == "stylesheet"
        ),
    )


#: Below this many pages a pool costs more to start than it saves. The fixture
#: builds and a one-school publish are far under it and stay single-process.
PARALLEL_FLOOR = 500

#: More workers than this stops helping and starts competing with whatever else
#: the suite is running beside this file.
MAX_WORKERS = 8


@cache
def pages() -> tuple[PageFacts, ...]:
    """Every published page's facts, gathered once and in parallel.

    Reading each page once got this gate from 14m18s to 114s, and then all
    10,534 schools gained a county and a district page and the corpus reached
    23,310 files. What is left is the parse itself, which is `html.parser`
    tokenizing in pure Python -- measured at 5.9ms a page, and a leaner parser
    collecting only the fields below is no faster, because the cost is the
    tokenizer rather than the bookkeeping.

    So it is spread across processes instead. Measured over the published tree:

        serial      140s
        4 workers    33s
        10 workers   17s

    The work is pure per file and `PageFacts` holds nothing but strings, so the
    only thing crossing between processes is the result. `make test` runs xdist
    with `--dist loadfile`, which keeps this module on one worker: exactly one
    pool is built, while the workers holding the short files are already done.
    """
    paths = published()
    workers = min(os.cpu_count() or 1, MAX_WORKERS)
    if len(paths) < PARALLEL_FLOOR or workers < 2:
        return tuple(read_facts(path) for path in paths)
    # A spawned worker imports this module by name to unpickle `read_facts`, and
    # it builds its path from the parent's `sys.path`, which under pytest holds
    # `src/` but not the repo root -- so `tests` is importable here and was not
    # there. Putting the root on this process's path puts it on theirs.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return tuple(pool.map(read_facts, paths, chunksize=64))


def school_facts() -> list[PageFacts]:
    return [
        f
        for f in pages()
        if f.path.parent == SITE and f.name not in ("index.html", MISSING_PAGE_NAME)
    ]


def ask_facts() -> list[PageFacts]:
    return [f for f in pages() if f.path.parent.name == "ask"]


def indexable_facts() -> list[PageFacts]:
    """Every published page that is not noindex: not an ask page, not the missing page."""
    return [f for f in pages() if f.path.parent.name != "ask" and f.path != MISSING]


def missing_facts() -> PageFacts:
    """The one page a missing address answers with."""
    found = [f for f in pages() if f.path == MISSING]
    assert len(found) == 1, (
        f"site/{MISSING_PAGE_NAME} is not published. Without it a missing address "
        "answers with S3's XML error (or GitHub Pages' stock page on the rollback "
        "copy). Write it with `uv run python -m homeroom.missing site`."
    )
    return found[0]


# ----------------------------------------------------------------------------------
# What the site is
# ----------------------------------------------------------------------------------


def test_the_site_names_its_own_domain_for_pages() -> None:
    """Without CNAME in the artifact, a deploy silently unsets the custom domain."""
    assert (SITE / "CNAME").read_text(encoding="utf-8").strip() == DOMAIN


def test_the_site_has_a_root_page() -> None:
    """A domain with no index answers 404 at the address people are given."""
    assert (SITE / "index.html").is_file()


def test_something_was_actually_published() -> None:
    assert school_pages(), "no school page is published"
    assert ask_pages(), "the ask link would point at nothing"


# ----------------------------------------------------------------------------------
# What it must never be
# ----------------------------------------------------------------------------------


def test_no_published_page_was_built_from_fixtures() -> None:
    """Fixture data on a public site is a synthetic school presented as a real one.

    The renderer marks a fixture build with a banner in both languages. Its
    presence here means somebody published `make site-offline`'s output.
    """
    for facts in pages():
        for locale in LOCALES:
            banner = text(locale, "fixture_banner_title")
            assert banner not in facts.present, (facts.name, locale)


def test_every_published_page_carries_the_notices_this_project_promises() -> None:
    for facts in pages():
        assert any(
            text(locale, "footer_unaffiliated") in facts.present for locale in LOCALES
        ), facts.name
        assert any(
            text(locale, "footer_no_ranking") in facts.present for locale in LOCALES
        ), facts.name


def test_no_published_link_points_at_a_page_that_was_not_published() -> None:
    """A dead internal link on a school site is a claim that something is there."""
    for facts in pages():
        for href in facts.hrefs:
            if href.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if href.startswith("/"):
                # Only the missing page may address the site from its root, and
                # its links are resolved there, in its own checks below.
                assert facts.path == MISSING, (facts.name, href)
                continue
            target = (facts.path.parent / href.split("#", 1)[0]).resolve()
            assert target.is_file(), (facts.name, href)


# ----------------------------------------------------------------------------------
# What it is allowed to reach
# ----------------------------------------------------------------------------------


def loader_src(facts: PageFacts) -> str:
    """The relative path from a page to the one loader at the site root."""
    depth = len(facts.path.relative_to(SITE).parts) - 1
    return "../" * depth + analytics.SCRIPT_NAME


def test_no_page_carries_any_script_but_the_pinned_analytics_loader() -> None:
    """The promise is per-page, and the published pages are where it is kept.

    Until 2026-09-17 the promise was no script at all. The owner's decision that
    day put Google Analytics 4 on every public site, so the promise is now
    exactly one script: the same-origin ``analytics.js`` that
    `homeroom.analytics` adds, pinned by its hash, and nothing else -- no other
    script, no inline code, no subresource, no handler. What that loader may do
    is `tools/analytics.mjs`'s to prove.

    Every indexable page, rather than the school pages and the index by name.
    The ask page carries its own inline script too and is checked below;
    anything else published now or later is held to this without a list.
    """
    for facts in indexable_facts():
        assert facts.subresource_tags <= {"script"}, (
            facts.name,
            sorted(facts.subresource_tags),
        )
        assert facts.scripts == 1, (facts.name, facts.scripts)
        assert facts.script_srcs == {loader_src(facts)}, (
            facts.name,
            sorted(facts.script_srcs),
        )
        assert facts.fetching_attrs == {("script", "src")}, (
            facts.name,
            sorted(facts.fetching_attrs),
        )
        assert not facts.event_attrs, (facts.name, sorted(facts.event_attrs))


def test_the_published_loader_is_the_one_the_module_writes_and_every_page_pins_it() -> (
    None
):
    """A hand edit to ``site/analytics.js`` would be served to every page.

    So the committed loader has to be byte-for-byte what `homeroom.analytics`
    writes for the configured ID, and every page's ``integrity`` has to be its
    hash -- which also means a browser refuses any other file at that path.
    """
    measurement = analytics.measurement_id()
    assert measurement is not None, "GA4 is configured off; site/ should carry none"
    served = (SITE / analytics.SCRIPT_NAME).read_text(encoding="utf-8")
    assert served == analytics.loader(measurement)
    pinned = analytics.integrity(served)
    for facts in pages():
        assert facts.script_integrity == {pinned}, (facts.name, facts.script_integrity)


def test_every_page_says_it_uses_google_analytics_and_where_to_read_more() -> None:
    """The note (or, on the landing page, the whole disclosure) is on every page."""
    for facts in pages():
        if facts.path == SITE / "index.html":
            for locale in LOCALES:
                assert f'id="privacy-{locale}"' in facts.present, locale
            continue
        assert any(
            text(locale, "analytics_note") in facts.present for locale in LOCALES
        ), facts.name


def test_every_published_page_has_exactly_one_stylesheet_and_it_arrives() -> None:
    """Either shape, but one of them, and the same one across the whole tree.

    `site/` is committed and republished by hand, so a change to the renderer
    reaches it only when the owner runs `make publish`. Between those two events
    the code emits `<link rel="stylesheet">` (2026-09-07, issue #95) and the
    served tree still inlines `<style>`. A gate that demanded either shape would
    be red for one of those trees, and the tree it would be red for is the one
    families are actually being served.

    So what is checked is the property that has to hold of both:

    * exactly one stylesheet per page, inline or linked, never none and never
      two -- a page with none renders as unstyled markup, and a page with two
      is a half-applied publish;
    * a linked one resolves to a file that was published, because a stylesheet
      that 404s is silent in every browser and in every other check here;
    * every indexable page in the tree is the *same* shape, which is what a
      publish interrupted partway through would break and nothing else would.

    The ask pages are excluded and checked separately: they are the one page
    kind that must stay inline.
    """
    shapes = set()
    for facts in indexable_facts():
        linked = facts.stylesheet_hrefs
        assert facts.styles + len(linked) == 1, (
            facts.name,
            facts.styles,
            linked,
        )
        for href in linked:
            assert not href.startswith(("http://", "https://", "//", "/")), (
                facts.name,
                href,
            )
            target = (facts.path.parent / href).resolve()
            assert target.is_file(), (facts.name, href)
            assert target.is_relative_to(SITE.resolve()), (facts.name, target)
        shapes.add("linked" if linked else "inline")
    assert len(shapes) == 1, sorted(shapes)


def test_every_published_ask_page_still_carries_its_stylesheet_inline() -> None:
    """The exception `tools/ask-optin.mjs` depends on, checked where it is served.

    An ask page fetches nothing until a question is submitted. A linked
    stylesheet is a fetch on load, so these pages keep theirs inline whatever
    the rest of the tree does -- and that is a property of the published bytes,
    not only of the renderer, because these two pages are deployed.
    """
    assert ask_facts(), "no ask page published"
    for facts in ask_facts():
        assert facts.styles == 1, (facts.name, facts.styles)
        assert not facts.stylesheet_hrefs, (facts.name, facts.stylesheet_hrefs)


def test_each_ask_page_names_exactly_one_endpoint_and_it_is_https() -> None:
    """The ask page is the only page that reaches anywhere, and only on submit.

    A published ask page pointed at an unreachable placeholder would put a form
    on a family's screen that can only ever fail, so the endpoint is checked for
    being a real https origin rather than merely present.
    """
    assert ask_facts(), "no ask page published"
    endpoints = set()
    for facts in ask_facts():
        assert facts.ask_blob, facts.name
        endpoint = json.loads(facts.ask_blob)["endpoint"]
        assert endpoint.startswith("https://"), (facts.name, endpoint)
        assert endpoint.endswith("/ask"), (facts.name, endpoint)
        assert ".invalid" not in endpoint, (facts.name, endpoint)
        endpoints.add(endpoint)
    assert len(endpoints) == 1, endpoints


def test_every_ask_page_script_is_inline_and_nothing_else_is_fetched() -> None:
    """The ask page is allowed its own script. It is not allowed to load one.

    A `src` here would mean a family's browser fetching code from somewhere
    else to read about their own child's school. The one exception is the
    same-origin, hash-pinned analytics loader every page carries since
    2026-09-17; the ask page's own code stays inline.
    """
    for facts in ask_facts():
        assert facts.scripts >= 2, facts.name
        assert facts.script_srcs == {loader_src(facts)}, (
            facts.name,
            sorted(facts.script_srcs),
        )
        fetched = facts.subresource_tags - {"script"}
        assert not fetched, (facts.name, sorted(fetched))
        assert facts.fetching_attrs == {("script", "src")}, (
            facts.name,
            sorted(facts.fetching_attrs),
        )
        assert not facts.event_attrs, (facts.name, sorted(facts.event_attrs))


def test_every_school_page_is_published_in_both_languages() -> None:
    """A Spanish family arriving at an English-only site is the failure this avoids."""
    for path in school_pages():
        stem = path.name.rsplit(".", 2)[0]
        for locale in LOCALES:
            assert (SITE / f"{stem}.{locale}.html").is_file(), (stem, locale)


# ----------------------------------------------------------------------------------
# Whether a family can get to what was published
# ----------------------------------------------------------------------------------


def links_into(facts: PageFacts, directory: Path, locale: str) -> list[Path]:
    """Where one page's own links land, kept to one directory and one language.

    Resolved against the linking page rather than read as text, because the
    steps of the walk are written relative: the front door names
    `county/01.en.html`, a county page names `../district/0110017.en.html`, and
    a district page names `../01100170130229.en.html`. Normalized rather than
    `resolve()`d, so the result is comparable to the paths `published()`
    collected under `site/` and no symlink between here and the checkout can
    make the two spellings of the same file look like different files.

    The directory filter is what keeps the walk a walk. A county page also links
    back up to `index.html` and a district page back to its county, and
    following those would report every step reaching every other one.
    """
    found = []
    for href in facts.hrefs:
        if href.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target = Path(os.path.normpath(facts.path.parent / href.split("#", 1)[0]))
        if target.parent == directory and target.name.endswith(f".{locale}.html"):
            found.append(target)
    return found


def reachable_school_pages(locale: str) -> set[Path]:
    """Every school page a reader can actually get to from the root, in one locale.

    Three pages stand between the front door and a school -- index, county,
    district -- so this walks them in that order rather than pattern-matching
    the markup: a county page that lists 57 of 58 districts, or a district page
    that lists no school, is well-formed, links only to pages that exist, and
    is checked by nothing else here.

    It costs one pass over facts `pages()` has already gathered. `hrefs` is on
    `PageFacts` because the dead-link check needs it, so nothing is parsed twice
    and the walk is dictionary lookups over strings.
    """
    by_path = {facts.path: facts for facts in pages()}
    index = by_path.get(SITE / "index.html")
    assert index is not None, "site/index.html is not published; there is no front door"
    counties = links_into(index, SITE / "county", locale)
    assert counties, f"the front door reaches no county page in {locale}"
    reached: set[Path] = set()
    for county in counties:
        county_facts = by_path.get(county)
        assert county_facts is not None, (
            f"index.html links {county.name}, which is not published"
        )
        districts = links_into(county_facts, SITE / "district", locale)
        assert districts, f"county/{county.name} reaches no district page"
        for district in districts:
            district_facts = by_path.get(district)
            assert district_facts is not None, (
                f"county/{county.name} links {district.name}, which is not published"
            )
            reached.update(links_into(district_facts, SITE, locale))
    return reached


def test_every_published_school_page_is_reachable_from_the_front_door() -> None:
    """A school that is published and unreachable is not published for a family.

    `tests/test_landing.py` walks index to county to district to school, and
    walks it over a fixture build of three schools. That proves the renderer can
    build a reachable hierarchy; it says nothing about the one that was actually
    published, which is 10,534 schools over 23,310 files and is written by a
    `make publish` run by hand on a machine holding the acquired files. Between
    those two facts sits the failure this exists for: a county or district page
    generated from the wrong slice of schools orphans thousands of pages at
    once, and every gate in this file passes on the result. The pages are all
    there, each is valid, each carries its notices and its canonical, no link is
    dead -- and nobody can get to them, because being linked from somewhere is
    not the property that was ever checked. Only being linked from the root is.

    Both directions are compared. Missing means orphaned pages; extra means the
    hierarchy names a school page that was not published, which is the same
    404 the dead-link check finds, arriving here first because this walk is
    what a reader does.
    """
    for locale in LOCALES:
        published_here = {
            facts.path
            for facts in school_facts()
            if facts.name.endswith(f".{locale}.html")
        }
        assert published_here, f"no {locale} school page is published"
        reached = reachable_school_pages(locale)
        orphaned = sorted(path.name for path in published_here - reached)
        assert not orphaned, (
            f"{len(orphaned)} of {len(published_here)} published {locale} school "
            "pages cannot be reached from index.html by county and district, so "
            f"a family has no way to them: {orphaned[:5]}"
        )
        unpublished = sorted(path.name for path in reached - published_here)
        assert not unpublished, (
            f"the {locale} browse hierarchy names {len(unpublished)} school "
            f"page(s) that were not published: {unpublished[:5]}"
        )


# ----------------------------------------------------------------------------------
# The addresses the published bytes claim
#
# `make publish` is run by hand, on a machine holding the acquired files, so the
# published bytes can fall behind the renderer with nothing noticing. These read
# the published files and check the absolute addresses in them against the
# domain the site answers on -- which, unlike the figures, is checkable with no
# acquired file and no network.
# ----------------------------------------------------------------------------------

ORIGIN = f"https://{DOMAIN}"


def indexable() -> list[Path]:
    """Every published page that is not noindex: not an ask page, not the missing page."""
    return [
        path for path in published() if path.parent.name != "ask" and path != MISSING
    ]


def published_url(path: Path) -> str:
    """The address a published file answers on. The root is the bare origin.

    Built from the path relative to `site/` rather than the file's own name. The
    browse pages added on 2026-09-05 live in `county/` and `district/`, and a
    name-only address would compare their canonicals against `/01.en.html`,
    which nothing serves -- passing or failing for the wrong reason either way.
    """
    relative = path.relative_to(SITE).as_posix()
    return ORIGIN + ("/" if relative == "index.html" else f"/{relative}")


def test_every_published_page_carries_a_canonical_pointing_at_itself() -> None:
    """A canonical naming another page hands a crawler the wrong address."""
    assert indexable_facts(), "nothing indexable is published"
    for facts in indexable_facts():
        assert facts.canonical == published_url(facts.path), (
            facts.name,
            facts.canonical,
        )


def test_every_published_page_carries_the_social_tags_a_shared_link_needs() -> None:
    """Shared anywhere, these pages have to arrive as more than a bare URL.

    `make publish` is run by hand and the output is committed, so the published
    bytes can fall behind the renderer with nothing noticing -- which is the
    hazard this whole module exists for. `tests/test_pages.py` checks that the
    renderer emits these tags; this checks that the bytes actually served carry
    them, because those are two different facts about two different trees.
    """
    assert indexable_facts(), "nothing indexable is published"
    for facts in indexable_facts():
        for tag in ("og:title", "og:description", "og:image"):
            assert facts.properties.get(tag), (facts.name, tag)
        assert facts.properties["og:url"] == published_url(facts.path), facts.name
        assert facts.properties["og:type"] == "website", facts.name
        assert facts.metas.get("twitter:card") == "summary_large_image", facts.name
        assert facts.metas.get("twitter:image") == facts.properties["og:image"], (
            facts.name
        )


def test_every_published_card_is_a_file_that_was_actually_published() -> None:
    """`og:image` is the one address here a reader never sees fail.

    A canonical or an internal link that 404s is visible to somebody. A preview
    card that 404s renders as a bare link in a window nobody involved is
    looking at, so nothing but a check like this one would ever report it -- and
    a card type of `summary_large_image` over a missing image is worse than the
    `summary` card these pages carried before there was an image to promise.
    """
    checked: set[Path] = set()
    for facts in indexable_facts():
        image = facts.properties["og:image"]
        assert image.startswith(f"{ORIGIN}/"), (facts.name, image)
        card = SITE / image.removeprefix(f"{ORIGIN}/")
        assert card.is_file(), (facts.name, image)
        # Every page names one of a handful of cards. Read each one once.
        if card not in checked:
            assert card.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", card.name
            checked.add(card)


def test_each_published_language_carries_its_own_card() -> None:
    """Spanish here is a launch requirement, not a later translation phase.

    A preview is what a family sees before deciding whether to open the page, so
    an English card over the Spanish page would be the first thing a
    Spanish-reading parent is shown and the first thing telling them this site
    is not quite for them.
    """
    for facts in indexable_facts():
        if facts.name == "index.html":
            continue
        locale = facts.name.rsplit(".", 2)[1]
        assert facts.properties["og:image"].endswith(f"social-card.{locale}.png"), (
            facts.name,
            facts.properties["og:image"],
        )
        alt = facts.properties.get("og:image:alt", "")
        assert text(locale, "site_tagline") in alt, facts.name


def test_no_published_address_points_at_the_old_project_path_or_plain_http() -> None:
    """The site used to answer on a github.io project path. It answers on TLS now."""
    for facts in pages():
        assert "github.io" not in facts.present, facts.name
        assert f"http://{DOMAIN}" not in facts.present, facts.name


def test_the_published_ask_pages_are_still_noindex() -> None:
    assert ask_facts(), "no ask page published"
    for facts in ask_facts():
        assert facts.metas.get("robots") == "noindex", facts.name


def test_robots_txt_is_published_and_advertises_the_sitemap() -> None:
    """Without it that address is a 404 and the sitemap is never found."""
    robots = SITE / "robots.txt"
    assert robots.is_file(), "robots.txt is not published"
    lines = [line for line in robots.read_text(encoding="utf-8").split("\n") if line]
    assert lines == [
        "User-agent: *",
        "Allow: /",
        f"Sitemap: {ORIGIN}/sitemap.xml",
    ], lines


def test_the_published_sitemap_lists_exactly_the_indexable_pages() -> None:
    sitemap = SITE / "sitemap.xml"
    assert sitemap.is_file(), "sitemap.xml is not published"
    listed = set(re.findall(r"<loc>(.*?)</loc>", sitemap.read_text(encoding="utf-8")))
    assert listed == {published_url(path) for path in indexable()}


def test_every_sitemap_url_resolves_to_a_file_that_was_published() -> None:
    """A sitemap entry for a page that is not there is a 404 handed to a crawler."""
    listed = re.findall(
        r"<loc>(.*?)</loc>", (SITE / "sitemap.xml").read_text(encoding="utf-8")
    )
    assert listed, "the sitemap lists nothing"
    for url in listed:
        assert url.startswith(f"{ORIGIN}/"), url
        assert (SITE / (url[len(ORIGIN) + 1 :] or "index.html")).is_file(), url


# ----------------------------------------------------------------------------------
# Whether a service is deployed, and whether the documents agree
#
# The ask service went live on 2026-08-22. On 2026-08-29, four documents still
# said it had not: SECURITY.md's scope ("There is no deployed service"),
# `docs/audits/threat-model.md` in three places ("no inbound network surface",
# "If deployed", "no deployment exists"), `docs/RESPONSIBLE-TECH-AUDITS.md` §F
# ("No hosted service ... no inbound network surface"), and the register's RR-07
# ("no deployment until ..."). Two of those had been edited on 2026-08-28, six
# days after the deploy, and the denials survived the edit.
#
# A security document that understates the attack surface is wrong in the
# dangerous direction: it tells a reporter there is nothing there to look at.
# So the deployment state is derived from the published bytes and the applied
# stack record, and every document that describes the surface is held to it.
# ----------------------------------------------------------------------------------

DEPLOY_RECORD = ROOT / "deploy" / "ask" / "README.md"

# Every file that tells a reader what surface this project exposes.
DOCS_DESCRIBING_THE_SURFACE = (
    "README.md",
    "SECURITY.md",
    "Makefile",
    "docs/audits/threat-model.md",
    "docs/RESPONSIBLE-TECH-AUDITS.md",
    "docs/audits/residual-risk-register.md",
)

# Ways of saying nothing is running. Each was in one of those files after the
# service was.
DENIALS = (
    "no deployed service",
    "is not deployed",
    "nothing is deployed",
    "no deployment exists",
    "no hosted service",
    "no inbound network surface",
    "before any deployment",
    "no deployment until",
    "if deployed",
    "not yet deployed",
)

QUOTED = re.compile(r'"[^"\n]*"')


def deployment_date() -> str:
    """The date the applied stack record carries, which is the deploy's own date."""
    match = re.search(r"applied (\d{4}-\d{2}-\d{2})", DEPLOY_RECORD.read_text("utf-8"))
    assert match, "deploy/ask/README.md no longer records when the stack was applied"
    return match.group(1)


def unquoted(body: str) -> str:
    """A document's prose, with quoted spans blanked.

    This repository corrects a wrong sentence by quoting it and saying what it
    said, which is the right convention and would otherwise make every
    correction look like the error it describes. So a denial inside quotation
    marks is history, and a denial outside them is a claim.
    """
    return QUOTED.sub('""', body)


def test_the_published_bytes_show_a_deployed_service() -> None:
    """The premise under the two checks below, derived rather than asserted.

    An ask page is only published with an endpoint, the endpoint is only a real
    host if a stack is answering on it, and `deploy/ask/README.md` records which
    stack. If this project is ever rolled back the way that file describes, the
    ask pages stop existing and this test says so first.
    """
    assert ask_facts(), "no ask page is published, so there is nothing to be deployed"
    record = DEPLOY_RECORD.read_text(encoding="utf-8")
    host = re.search(r"https://([a-z0-9]+\.lambda-url\.[a-z0-9-]+\.on\.aws)", record)
    assert host, "deploy/ask/README.md no longer records a Function URL"
    for facts in ask_facts():
        assert host.group(1) in facts.present, facts.name


def test_no_document_describing_the_surface_denies_the_deployment() -> None:
    """The check that was missing while four documents denied a running service."""
    for name in DOCS_DESCRIBING_THE_SURFACE:
        body = unquoted((ROOT / name).read_text(encoding="utf-8")).lower()
        found = sorted(phrase for phrase in DENIALS if phrase in body)
        assert not found, (
            f"{name} says the service is not deployed, and the published bytes "
            f"say it is (see deploy/ask/README.md): {found}"
        )


def test_every_document_describing_the_surface_states_the_deployment() -> None:
    """A document going quiet about it fails here, rather than passing on silence."""
    date = deployment_date()
    for name in DOCS_DESCRIBING_THE_SURFACE:
        body = (ROOT / name).read_text(encoding="utf-8")
        assert date in body, f"{name} no longer states the deployment date {date}"
        assert "deployed" in body.lower(), f"{name} no longer says it is deployed"


def test_the_unmet_precondition_for_deploying_is_still_written_down() -> None:
    """RR-07 required a person to read real answers in each language first.

    Nobody had, and the service was deployed anyway. Recording that is the
    point; deleting the precondition to make the register consistent would be
    the failure this test exists to prevent. Both halves stay named: the
    evaluation half that was met, and the reading half that was not.
    """
    register = (ROOT / "docs" / "audits" / "residual-risk-register.md").read_text(
        "utf-8"
    )
    row = next(line for line in register.splitlines() if line.startswith("| RR-07 "))
    assert "read a sample of real answers in each language" in row, (
        "RR-07 no longer carries the reading commitment it was deployed without"
    )
    assert "not met" in row, "RR-07 no longer says the commitment is unmet"
    audits = (ROOT / "docs" / "RESPONSIBLE-TECH-AUDITS.md").read_text("utf-8")
    assert "Nobody has." in audits, (
        "the AI-EVAL REVIEW item no longer admits nobody has read a sample"
    )


# ----------------------------------------------------------------------------------
# Whether the bytes being served say where they came from
#
# `tests/test_landing.py` checks that the renderer emits the backlink. This
# checks that the front door GitHub Pages is uploading carries it, which is a
# different fact about a different tree: `site/` is committed and republished by
# hand, so a renderer change reaches families only when the owner runs
# `make publish`. That gap is the hazard this whole module exists for, and on
# 2026-09-13 it was the live state -- `site/index.html` on `origin/main` held no
# occurrence of the string `github`.
# ----------------------------------------------------------------------------------


def test_the_published_front_door_links_the_repository_it_was_built_from() -> None:
    """DISC-02, over the bytes rather than over the renderer.

    The site's own address is `homeroom.chelseakr.com`, which carries no
    owner's name a stranger could resolve to a repository, so this link is the
    only thing on the published tree that connects the pages to the code that
    made them and to the record of the decisions behind them.

    Both locales are asserted for the reason the renderer test gives: the front
    door is one page in two languages, and a single English label would pass a
    URL-only check for ever. The strings come from the catalog the renderer
    reads, so this fails when the published tree falls behind a wording change
    -- which is the same coupling
    `test_every_published_page_carries_the_notices_this_project_promises`
    already accepts for the two notices beside it.
    """
    index = next((f for f in pages() if f.path == SITE / "index.html"), None)
    assert index is not None, "site/index.html is not published; there is no front door"
    assert REPOSITORY_URL in index.hrefs, (
        "the published front door links no repository, so nothing served at "
        f"{DOMAIN} says where these pages come from: {sorted(index.hrefs)[:5]}"
    )
    markup = (SITE / "index.html").read_text(encoding="utf-8")
    for locale in LOCALES:
        assert text(locale, "landing_source_link") in markup, locale
        assert text(locale, "landing_source_body") in markup, locale


def test_every_published_school_page_carries_inline_lineage_and_landing_has_findings() -> (
    None
):
    """The published tree carries inline cell-state provenance and front-door findings."""
    for facts in school_facts():
        assert '<details class="lineage">' in facts.present, facts.name
    body = parse_markup((SITE / "index.html").read_text(encoding="utf-8")).body_text
    for locale in LOCALES:
        assert text(locale, "landing_findings_heading") in body, locale
        assert text(locale, "landing_findings_body") in body, locale


# ----------------------------------------------------------------------------------
# The page a missing address answers with
#
# Until 2026-11-17 the published tree held none. GitHub Pages answered a missing
# address with its own stock page; from the day CloudFront took the domain, S3
# answered with an XML error document, the right status and nothing a person can
# read. `site/404.html` is that page now, on both origins: the distribution's
# custom error response names it (`tests/test_deploy_site_template.py` holds the
# status to 404), and GitHub Pages serves a root `404.html` without being asked.
#
# It is the one page served at an address that is not its own, which is what
# every check here is about.
# ----------------------------------------------------------------------------------


def root_target(href: str) -> Path:
    """The published file a root-relative address names. `/` is the front door."""
    assert href.startswith("/") and not href.startswith("//"), href
    path = href.split("#", 1)[0].lstrip("/")
    return SITE / (path or "index.html")


def test_the_missing_page_is_published_and_is_the_one_the_renderer_writes() -> None:
    """Byte for byte, so the committed page cannot drift from the code or the words.

    Every other published page needs the acquired CDE files to re-render, so
    its bytes are checked by what they claim. This one names no school and
    publishes no figure: `homeroom.missing.published_missing` is the render and
    the analytics step `make publish` runs, and needs nothing else. So the
    committed file is held to exactly that. A change to its wording, to a
    notice it carries or to the analytics note fails here until the page is
    written again: `uv run python -m homeroom.missing site`.
    """
    assert MISSING.is_file(), f"site/{MISSING_PAGE_NAME} is not published"
    assert MISSING.read_text(encoding="utf-8") == published_missing(), (
        f"site/{MISSING_PAGE_NAME} is not what the renderer writes today; "
        "re-write it with `uv run python -m homeroom.missing site`"
    )


def test_the_missing_page_addresses_everything_from_the_site_root() -> None:
    """It is shown at `/county/no-such.en.html` as readily as at `/no-such`.

    A relative `homeroom.css` there is asked for at `/county/homeroom.css`,
    which is itself missing: the page arrives unstyled, its loader does not
    arrive at all, and its way back leads to a second missing page. Every
    address it carries therefore starts at the root, and every one of them is a
    file this tree publishes -- with the fragment, where it names one, present
    in that file.
    """
    facts = missing_facts()
    assert facts.styles == 0
    assert facts.stylesheet_hrefs == (f"/{STYLESHEET_NAME}",)
    assert facts.script_srcs == {f"/{analytics.SCRIPT_NAME}"}
    addresses = [*facts.stylesheet_hrefs, *facts.script_srcs]
    for href in facts.hrefs:
        if href.startswith("#"):
            continue
        assert href.startswith("/"), (
            f"the missing page carries a relative or off-site address: {href}"
        )
        addresses.append(href)
    assert set(FRONT_DOOR.values()) <= set(addresses), sorted(addresses)
    for href in addresses:
        target = root_target(href)
        assert target.is_file(), (href, target)
        if "#" in href:
            fragment = href.split("#", 1)[1]
            assert f'id="{fragment}"' in target.read_text(encoding="utf-8"), href


def test_the_missing_page_claims_no_address_and_is_in_no_index() -> None:
    """It has no address of its own, so it may not hand a crawler one."""
    facts = missing_facts()
    assert facts.metas.get("robots") == "noindex"
    assert facts.canonical is None
    assert not [name for name in facts.properties if name.startswith("og:")]
    assert not [name for name in facts.metas if name.startswith("twitter:")]
    sitemap = (SITE / "sitemap.xml").read_text(encoding="utf-8")
    assert MISSING_PAGE_NAME not in sitemap


def test_the_missing_page_speaks_both_languages_and_names_no_school() -> None:
    """A missing address has no language, so the page that answers it has both.

    And it has no school: it is the same bytes whatever was asked for, so a
    digit on it could only be a figure about nobody.
    """
    source = MISSING.read_text(encoding="utf-8")
    assert '<html lang="en">' in source
    for locale in LOCALES:
        opening = f'<section lang="{locale}"'
        assert source.count(opening) == 1, locale
        half = source[source.index(opening) :].split("</section>", 1)[0]
        for key in (
            "missing_heading",
            "missing_body",
            "missing_where",
            "landing_counties_heading",
            "footer_no_ranking",
            "footer_unaffiliated",
            "analytics_note",
        ):
            assert text(locale, key) in half, (locale, key)
        assert f'href="{FRONT_DOOR[locale]}"' in half, locale
    document = parse_markup(source)
    assert text("en", "missing_heading") in document.title
    assert text("es", "missing_heading") in document.title
    visible = re.sub(r"<[^>]+>", " ", source.split("<body>", 1)[1])
    assert not re.search(r"\d", visible), "the missing page carries a digit"


def test_the_missing_page_carries_the_pinned_loader_and_nothing_else() -> None:
    """The same one script as every other page, at the one address that works here."""
    facts = missing_facts()
    assert facts.subresource_tags <= {"script"}, sorted(facts.subresource_tags)
    assert facts.scripts == 1, facts.scripts
    assert facts.fetching_attrs == {("script", "src")}, sorted(facts.fetching_attrs)
    assert not facts.event_attrs, sorted(facts.event_attrs)


@pytest.mark.parametrize("kind", ["city", "zip"])
@pytest.mark.parametrize("locale", LOCALES)
def test_every_school_page_is_reachable_by_city_and_by_zip(
    kind: str, locale: str
) -> None:
    """#86: each school sits on exactly one page of each kind."""
    index = (SITE / kind / f"index.{locale}.html").read_text(encoding="utf-8")
    listed: list[str] = []
    for name in re.findall(rf'href="([^"/]+\.{locale}\.html)"', index):
        if name == f"index.{locale}.html":
            continue
        page = (SITE / kind / name).read_text(encoding="utf-8")
        listed += re.findall(r'<li><a href="\.\./(\d{14})\.', page)
    published = [p.name.split(".")[0] for p in SITE.glob(f"*.{locale}.html")]
    assert sorted(listed) == sorted(c for c in published if c.isdigit())
