"""What can be checked about the school pages without a browser, checked.

Four things are gated here, none of them needing a renderer:

* **Structure.** Each page is parsed and the document facts a screen reader
  depends on are asserted: one ``h1``, no skipped heading level, a scope on every
  table header, a caption on every table, no repeated id, one main landmark, the
  right language on the root element, and CDE's English-only school names marked
  ``lang="en"`` when they appear on a Spanish page. ``html-validate`` and
  ``axe-core`` cover the same ground more thoroughly in ``make pages``; these run
  inside ``make verify``, so the floor holds even with no node toolchain.
* **The three unpublished states.** A withheld figure and a missing figure must
  never render a digit, and a genuine zero must render as one. This is the whole
  project in one assertion, so it is asserted from several directions.
* **Contrast.** WCAG 2.2 contrast is arithmetic over two palettes, and both
  palettes are data in :mod:`homeroom.render`. Every pair the pages put together
  is measured here, in both themes. It is the one criterion a headless check can
  settle completely and axe cannot: jsdom paints nothing.
* **Counted numbers.** Every number in a data cell must be a number the pipeline
  read out of a source file or counted as coverage. A page that can print a figure
  nothing counted is the failure this project exists to avoid.

What is deliberately not claimed: none of this looks at the pages. Layout, reflow
at small widths, focus visibility in practice, and a screen-reader walkthrough in
both languages need a person, and README.md says so.
"""

from __future__ import annotations

import re
from collections import Counter
from html import escape
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path

import pytest

from homeroom import site as site_module
from homeroom.artifacts import (
    ABSENTEEISM_ACCESS_DATE,
    ASSIGNMENTS_ACCESS_DATE,
    DIRECTORY_ACCESS_DATE,
    ENROLLMENT_ACCESS_DATE,
)
from homeroom.assignments import OUTCOME_NAMES, OUTCOMES
from homeroom.browse import (
    BROWSE_STYLE,
    county_page_name,
    district_page_name,
    location_page_name,
)
from homeroom.context import (
    AbsenteeismAggregate,
    AggregateFigures,
    AssignmentAggregate,
    load_absenteeism_context,
    load_assignment_context,
    load_context,
)
from homeroom.directory import active_schools
from homeroom.i18n import LOCALES, Locale, format_number, outcome_name, text
from homeroom.landing import LANDING_STYLE
from homeroom.measures import Measure, MeasureStatus
from homeroom.missing import MISSING_PAGE_NAME
from homeroom.profiles import SchoolProfile, assemble_profiles
from homeroom.render import (
    ABSENTEEISM_URL,
    ASSIGNMENTS_URL,
    DARK,
    DIRECTORY_URL,
    ENROLLMENT_URL,
    LIGHT,
    OTHER_LOCALE,
    PRINT_STYLE,
    STATE_COLORS,
    STYLESHEET,
    STYLESHEET_NAME,
    SiteCoverage,
    page_name,
    render_school,
    site_coverage,
)
from homeroom.site import (
    SiteUrlError,
    UnknownSchoolError,
    build_site,
    main,
    sources,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
DIRECTORY = FIXTURES / "pubschls.sample.txt"
ENROLLMENT = FIXTURES / "cdenroll.sample.txt"
ASSIGNMENTS = FIXTURES / "tamo.sample.txt"
ABSENTEEISM = FIXTURES / "chronicabsenteeism.sample.txt"

EXAMPLE = "01100170112345"  # reported figures, a genuine zero, and withheld cells
CHARTER = "01100170154321"  # every figure withheld
ABSENT = "01100170176543"  # active school the enrollment file never mentions
SCHOOLS = (EXAMPLE, CHARTER, ABSENT)

HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


# ----------------------------------------------------------------------------------
# A parser that records the document facts these checks are about
# ----------------------------------------------------------------------------------


class Document(HTMLParser):
    """Structural facts, gathered in one pass over the markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.headings: list[tuple[str, str]] = []
        self.ids: list[str] = []
        self.landmarks: Counter[str] = Counter()
        self.tables: list[dict[str, int]] = []
        self.th_scopes: list[str | None] = []
        self.regions: list[str] = []
        self.cells: list[tuple[frozenset[str], str]] = []
        self.lang_spans: list[tuple[str, str]] = []
        self.elements: list[tuple[str, dict[str, str]]] = []
        self.hrefs: list[str] = []
        self.alternates: list[tuple[str, str]] = []
        self.lang: str | None = None
        self.title: str = ""
        self.metas: dict[str, str] = {}
        # `property=` metas (OpenGraph) are a separate namespace from `name=`
        # metas. Collapsing the two into one dict would let an og tag stand in
        # for a missing `name` tag, or the reverse.
        self.properties: dict[str, str] = {}
        self.canonical: str | None = None
        self.text: list[str] = []
        self._capture: list[list[str]] = []
        self._heading: str | None = None
        self._td_classes: frozenset[str] | None = None
        self._lang_span: str | None = None
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: (value or "") for key, value in attrs}
        self.elements.append((tag, attr))
        if tag == "style":
            self._in_style = True
        if "id" in attr:
            self.ids.append(attr["id"])
        if tag == "html":
            self.lang = attr.get("lang")
        elif tag == "meta":
            key = attr.get("name") or ("charset" if "charset" in attr else "")
            if key:
                self.metas[key] = attr.get("content", attr.get("charset", ""))
            if "property" in attr:
                self.properties[attr["property"]] = attr.get("content", "")
        elif tag == "link" and attr.get("rel") == "alternate":
            self.alternates.append((attr.get("hreflang", ""), attr.get("href", "")))
        elif tag == "link" and attr.get("rel") == "canonical":
            self.canonical = attr.get("href", "")
        elif tag == "a" and "href" in attr:
            self.hrefs.append(attr["href"])
        self._note_structure(tag, attr)

    def _note_structure(self, tag: str, attr: dict[str, str]) -> None:
        classes = frozenset(attr.get("class", "").split())
        if tag in HEADINGS:
            self._heading = tag
            self._capture.append([])
        elif tag in ("main", "header", "footer", "nav"):
            self.landmarks[tag] += 1
        elif tag == "section" and "scroll" in classes:
            self.regions.append(attr.get("aria-label", ""))
            assert attr.get("tabindex") == "0"
        elif tag == "table":
            self.tables.append({"caption": 0, "th": 0, "scoped": 0})
        elif tag == "caption" and self.tables:
            self.tables[-1]["caption"] += 1
        elif tag == "th" and self.tables:
            self.tables[-1]["th"] += 1
            scope = attr.get("scope")
            self.th_scopes.append(scope)
            if scope in ("row", "col", "rowgroup", "colgroup"):
                self.tables[-1]["scoped"] += 1
        elif tag == "td":
            self._td_classes = classes
            self._capture.append([])
        if tag == "span" and "lang" in attr:
            self._lang_span = attr["lang"]
            self._capture.append([])

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False
        elif tag in HEADINGS and self._heading:
            self.headings.append((self._heading, "".join(self._capture.pop()).strip()))
            self._heading = None
        elif tag == "td" and self._td_classes is not None:
            self.cells.append((self._td_classes, "".join(self._capture.pop()).strip()))
            self._td_classes = None
        elif tag == "span" and self._lang_span is not None:
            self.lang_spans.append(
                (self._lang_span, "".join(self._capture.pop()).strip())
            )
            self._lang_span = None

    def handle_data(self, data: str) -> None:
        # The stylesheet is not something a reader reads, and it is full of
        # incidental numbers (font weights, sizes) that would otherwise look like
        # published figures to the checks below.
        if self._in_style:
            return
        self.text.append(data)
        for buffer in self._capture:
            buffer.append(data)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    @property
    def body_text(self) -> str:
        return " ".join("".join(self.text).split())


def parse_markup(source: str) -> Document:
    document = Document()
    document.feed(source)
    match = re.search(r"<title>(.*?)</title>", source, re.S)
    document.title = match.group(1) if match else ""
    return document


def parse(path: Path) -> Document:
    return parse_markup(path.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------------
# Builds
# ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("pages")
    build_site(directory=DIRECTORY, enrollment=ENROLLMENT, out_dir=out, is_fixture=True)
    return out


@pytest.fixture(scope="module")
def built_with_absenteeism(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same build as ``built``, plus D3 (M3): every page carries a chronic
    absenteeism section instead of the "not yet published" copy."""
    out = tmp_path_factory.mktemp("pages-absenteeism")
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
    )
    return out


def page(built: Path, cds: str, locale: Locale) -> Path:
    return built / page_name(cds, locale)


def every_page(built: Path) -> list[tuple[str, Locale, Path]]:
    return [
        (cds, locale, page(built, cds, locale)) for cds in SCHOOLS for locale in LOCALES
    ]


# ----------------------------------------------------------------------------------
# Structure
# ----------------------------------------------------------------------------------


def test_a_page_is_written_for_every_school_in_every_locale(built: Path) -> None:
    written = sorted(p.name for p in built.glob("*.html"))
    assert written == sorted(
        page_name(cds, locale) for cds in SCHOOLS for locale in LOCALES
    )


def test_every_page_has_one_h1_and_no_skipped_heading_level(built: Path) -> None:
    for _, _, path in every_page(built):
        document = parse(path)
        levels = [int(tag[1]) for tag, _ in document.headings]
        assert levels.count(1) == 1, path.name
        assert levels[0] == 1, path.name
        for previous, current in pairwise(levels):
            assert current - previous <= 1, (path.name, previous, current)


def test_every_page_has_the_landmarks_and_head_a_reader_needs(built: Path) -> None:
    for _, locale, path in every_page(built):
        document = parse(path)
        assert document.lang == locale, path.name
        assert document.landmarks["main"] == 1
        assert document.landmarks["header"] == 1
        assert document.landmarks["footer"] == 1
        assert document.landmarks["nav"] == 1
        assert document.metas["charset"] == "utf-8"
        assert document.metas["viewport"].startswith("width=device-width")
        assert document.metas["description"]
        assert document.title
        assert len(document.title) <= 110
        assert document.ids.count("main") == 1
        assert len(document.ids) == len(set(document.ids))
        assert "#main" in document.hrefs


def test_every_table_is_captioned_and_every_header_scoped(built: Path) -> None:
    for _, _, path in every_page(built):
        document = parse(path)
        assert document.tables, path.name
        for table in document.tables:
            assert table["caption"] == 1
            assert table["th"] > 0
            assert table["scoped"] == table["th"]
        assert all(scope in ("row", "col") for scope in document.th_scopes)


def test_every_scrollable_table_is_a_named_reachable_region(built: Path) -> None:
    """A box that scrolls but cannot be focused is unreachable from a keyboard."""
    for _, _, path in every_page(built):
        document = parse(path)
        assert document.regions, path.name
        assert all(label.strip() for label in document.regions)
        assert len(document.regions) == len(set(document.regions))
        assert len(document.regions) == len(document.tables)


SUBRESOURCE_TAGS = frozenset(
    {
        "applet",
        "audio",
        "canvas",
        "embed",
        "frame",
        "iframe",
        "image",
        "img",
        "object",
        "picture",
        "portal",
        "script",
        "source",
        "svg",
        "track",
        "video",
    }
)
"""Tags that can execute code or fetch something the page did not ship with."""

FETCHING_ATTRIBUTES = frozenset(
    {
        "background",
        "codebase",
        "data",
        "formaction",
        "imagesrcset",
        "manifest",
        "ping",
        "poster",
        "src",
        "srcset",
    }
)
"""Attributes that name a resource the browser goes and gets."""


def test_no_page_carries_a_script_or_reaches_off_the_page_for_an_asset(
    built: Path,
) -> None:
    """The renderer's "no script, nothing off-origin", checked.

    This is the renderer's output. Since 2026-09-17 the *published* pages also
    carry one hash-pinned Google Analytics loader, added after rendering by
    `homeroom.analytics`; `tests/test_published_site.py` holds them to exactly
    that, and `tools/analytics.mjs` to what it does.

    Neither html-validate nor axe-core has an opinion about this: a page that
    loads a font from a CDN, an analytics beacon, or a tracking pixel is
    perfectly conformant and perfectly accessible. The claim is a privacy
    promise to families reading about their own children's schools, so it needs
    a gate of its own, and this is it.

    Until 2026-09-07 the stylesheet was inline and this asserted exactly one
    ``<style>`` per page. It is now one file the same build wrote, so what is
    asserted instead is that the page names exactly one stylesheet, that it is
    ``homeroom.css`` by a relative href, and that the href resolves to a file
    inside the tree this build produced. That last clause is the one doing the
    new work: a stylesheet that 404s is silent in a browser, and a check that
    only counted ``<link>`` elements would pass on a site with no CSS at all.
    """
    for _, _, path in every_page(built):
        source = path.read_text(encoding="utf-8")
        document = parse_markup(source)
        assert not [tag for tag, _ in document.elements if tag == "style"], path.name
        assert_one_resolvable_stylesheet(built, path, document)
        for tag, attr in document.elements:
            assert tag not in SUBRESOURCE_TAGS, (path.name, tag)
            for name in attr:
                assert name not in FETCHING_ATTRIBUTES, (path.name, tag, name)
                assert not name.startswith("on"), (path.name, tag, name)
            if tag == "link":
                assert attr.get("rel") in LINK_RELATIONS, (path.name, attr)
        lowered = source.lower()
        for smell in ("@import", "url(", "javascript:", "<script"):
            assert smell not in lowered, (path.name, smell)


#: What a ``<link>`` on a page that is not the ask page may say it is for.
#: ``canonical`` and ``alternate`` name addresses; ``stylesheet`` is the only
#: one that makes the browser fetch anything, and the check below is what keeps
#: it from being joined by ``preconnect``, ``prefetch`` or an icon from a CDN.
LINK_RELATIONS = frozenset({"alternate", "canonical", "stylesheet"})


def assert_one_resolvable_stylesheet(
    built: Path, path: Path, document: Document
) -> None:
    """The page names one stylesheet, relatively, and the file is really there."""
    sheets = [
        attr.get("href", "")
        for tag, attr in document.elements
        if tag == "link" and attr.get("rel") == "stylesheet"
    ]
    assert len(sheets) == 1, (path.name, sheets)
    href = sheets[0]
    assert not href.startswith(("http://", "https://", "//", "/")), (path.name, href)
    assert href.endswith(STYLESHEET_NAME), (path.name, href)
    target = (path.parent / href).resolve()
    assert target.is_file(), (path.name, href)
    assert target == (built.resolve() / STYLESHEET_NAME), (path.name, target)


def test_the_stylesheet_the_pages_link_is_written_by_every_build(
    tmp_path: Path,
) -> None:
    """Not under ``site_url``, the way the social cards are.

    A card is only ever named by a build that was given an origin. The
    stylesheet is named by every page in every build, so a build that wrote it
    conditionally would emit pages reaching for a file that is not there --
    which is exactly the shape `MissingAssetError` exists to refuse for cards.
    Both of these builds name no origin, and the second renders one school with
    no landing page, which is the smallest tree `build_site` can produce.
    """
    for out, kwargs in (
        (tmp_path / "full", {"landing": True}),
        (tmp_path / "one", {"cds_codes": [EXAMPLE], "landing": False}),
    ):
        build_site(
            directory=DIRECTORY,
            enrollment=ENROLLMENT,
            out_dir=out,
            is_fixture=True,
            **kwargs,  # type: ignore[arg-type]
        )
        sheet = out / STYLESHEET_NAME
        assert sheet.is_file(), out
        assert "--surface" in sheet.read_text(encoding="utf-8"), out


def test_the_published_stylesheet_reaches_nowhere_of_its_own(built: Path) -> None:
    """The privacy promise moved into a file, so the check has to move with it.

    A stylesheet may fetch: `@import` pulls in another sheet, and `url()` pulls
    in a font or an image, either of them from anywhere. Those used to be
    covered because the CSS was part of the page and the page was checked for
    them. Nothing checked the file until this did, and a font from a CDN in
    here would be exactly the tracking beacon the README says these pages do
    not carry, with no page-level evidence of it at all.
    """
    css = (built / STYLESHEET_NAME).read_text(encoding="utf-8")
    for smell in ("@import", "url(", "//", "http:", "https:"):
        assert smell not in css, smell


def test_the_stylesheet_carries_every_rule_the_pages_used_to_inline(
    built: Path,
) -> None:
    """One file for four page kinds, so all four kinds' rules have to be in it.

    The browse and landing blocks are 297 bytes of class-scoped rules that used
    to be concatenated onto the base sheet at render time. Folding them into one
    file is what lets a family's walk from the front door to a school page fetch
    one stylesheet rather than three; dropping either on the way would leave a
    county list unstyled with nothing to notice it.
    """
    css = (built / STYLESHEET_NAME).read_text(encoding="utf-8")
    assert css == STYLESHEET + BROWSE_STYLE + LANDING_STYLE + PRINT_STYLE
    for selector in (".browse-list", ".crumb", ".langs", ".county-list"):
        assert selector in css, selector


def test_a_page_whose_stylesheet_never_arrives_still_tells_the_truth(
    built: Path,
) -> None:
    """The property that makes linking the stylesheet safe, asserted not believed.

    A linked stylesheet can fail to arrive; an inline one cannot. So the trade
    is only sound if a page with no styling at all still says the same thing,
    and it does, because the four cell states are separated by words as well as
    color (WCAG 2.2 SC 1.4.1). What a reader loses without the sheet is the
    visual separation. What they keep is the factual one: a withheld figure
    reads "withheld to protect privacy" and never a digit, so an unstyled page
    can be read as under-informative but never as wrong.

    The markup below is literally what a browser has before it fetches the
    sheet, because after 2026-09-07 the page carries no styling of its own.
    """
    for locale in LOCALES:
        document = parse(page(built, CHARTER, locale))
        withheld = cells_with(document, "m-withheld")
        assert withheld, locale
        for body in withheld + cells_with(document, "m-nothing"):
            assert not any(character.isdigit() for character in body), (locale, body)
        assert text(locale, "state_withheld_label") in document.body_text


# ----------------------------------------------------------------------------------
# The three states a number can fail to be
# ----------------------------------------------------------------------------------


def cells_with(document: Document, state: str, scope: str = "c-school") -> list[str]:
    """Cells in one state, from one column scope.

    Scope defaults to this school's own column. The district and statewide columns
    carry published numbers of their own, so a question like "does this school show
    any number at all" has to exclude them, or a district's figure answers for the
    school and the test passes while the page says something else.
    """
    return [
        body
        for classes, body in document.cells
        if state in classes and scope in classes
    ]


def test_all_four_cell_states_appear_on_the_page_that_has_all_four(
    built: Path,
) -> None:
    for locale in LOCALES:
        document = parse(page(built, EXAMPLE, locale))
        for state in ("m-number", "m-zero", "m-withheld", "m-nothing"):
            assert cells_with(document, state), (locale, state)


def test_a_withheld_or_missing_figure_never_renders_a_digit(built: Path) -> None:
    """The founding rule, at the last place it could be broken.

    A masked cell is unreadable as a number all the way through the pipeline
    (``Measure.number()`` raises). This asserts the page keeps that promise
    visually: no digit is printed where the state published nothing readable, so
    nothing on the page can be scraped or skimmed as a zero.
    """
    for _, _, path in every_page(built):
        document = parse(path)
        for state in ("m-withheld", "m-nothing"):
            for body in cells_with(document, state):
                assert not NUMBER.search(body), (path.name, state, body)


def test_a_genuine_zero_renders_as_a_zero_and_says_it_is_one(built: Path) -> None:
    for locale in LOCALES:
        document = parse(page(built, EXAMPLE, locale))
        zeros = cells_with(document, "m-zero")
        assert zeros
        label = text(locale, "state_zero_label")
        for body in zeros:
            assert body.startswith("0")
            assert label in body


def test_the_three_states_are_worded_differently_in_both_languages(
    built: Path,
) -> None:
    """Color is never the only signal (WCAG 2.2 SC 1.4.1), so the words carry it."""
    for locale in LOCALES:
        labels = [
            text(locale, key)
            for key in (
                "state_zero_label",
                "state_withheld_label",
                "state_nothing_label",
            )
        ]
        assert len(set(labels)) == 3
        body = parse(page(built, EXAMPLE, locale)).body_text
        for label in labels:
            assert label in body


def test_a_school_with_everything_withheld_shows_no_number_at_all(
    built: Path,
) -> None:
    """Withheld everywhere in this school's column, even though context has numbers.

    The second half is what keeps the first half honest. This school's district
    does publish figures, so the page is not simply empty; the scoping is doing
    real work, and a regression that let a district number render in the school's
    column would fail here rather than pass quietly.
    """
    for locale in LOCALES:
        document = parse(page(built, CHARTER, locale))
        assert not cells_with(document, "m-number")
        assert not cells_with(document, "m-zero")
        assert cells_with(document, "m-withheld")
        assert cells_with(document, "m-number", "c-district")
        assert cells_with(document, "m-number", "c-state")


def test_a_school_the_file_never_mentions_says_nothing_was_published(
    built: Path,
) -> None:
    for locale in LOCALES:
        document = parse(page(built, ABSENT, locale))
        assert not cells_with(document, "m-number")
        assert not cells_with(document, "m-zero")
        assert not cells_with(document, "m-withheld")
        assert cells_with(document, "m-nothing")


# ----------------------------------------------------------------------------------
# District and statewide context
# ----------------------------------------------------------------------------------


def test_every_measure_table_offers_district_and_state_columns(built: Path) -> None:
    for _cds, locale, path in every_page(built):
        body = path.read_text(encoding="utf-8")
        for key in ("col_this_school", "col_district", "col_state"):
            header = escape(text(locale, key), quote=True)
            assert f'<th scope="col">{header}</th>' in body, (path.name, key)


def test_a_withheld_or_missing_context_cell_never_renders_a_digit(
    built: Path,
) -> None:
    """The null-never-zero rule applies to context exactly as it does to schools."""
    for _cds, _locale, path in every_page(built):
        document = parse(path)
        for scope in ("c-district", "c-state"):
            for state in ("m-withheld", "m-nothing"):
                for body in cells_with(document, state, scope):
                    assert not NUMBER.search(body), (path.name, scope, state, body)


def test_the_district_column_shows_the_all_charter_row(built: Path) -> None:
    """The fixture carries the trap the acquired file contains.

    Its district publishes three rows for the same category: 55 charter, 545
    non-charter, 600 both. Only 600 describes the district, and the two decoys
    must not appear anywhere on the page.
    """
    context = load_context(ENROLLMENT)
    district = context.for_district(EXAMPLE)
    assert district.total.number() == 600
    for _locale, path in [(loc, page(built, EXAMPLE, loc)) for loc in LOCALES]:
        body = path.read_text(encoding="utf-8")
        assert "600" in body
        for decoy in ("55", "545"):
            assert f'<span class="num">{decoy}</span>' not in body, (path.name, decoy)


def test_every_page_says_the_context_is_not_a_verdict(built: Path) -> None:
    """Context invites comparison, so the page has to disclaim ranking near it."""
    for _cds, locale, path in every_page(built):
        body = path.read_text(encoding="utf-8")
        assert escape(text(locale, "context_body"), quote=True) in body


# ----------------------------------------------------------------------------------
# Every number was counted
# ----------------------------------------------------------------------------------


def reported_values(profile: SchoolProfile) -> set[str]:
    measures = [profile.total_enrollment, *profile.grades.values()]
    measures.extend(profile.subgroups.values())
    return {
        format_number(measure.number())
        for measure in measures
        if measure.status is MeasureStatus.REPORTED
    }


def context_values(figures: AggregateFigures) -> set[str]:
    """Every number CDE published for one entity, formatted as the page prints it."""
    measures = [figures.total, *figures.grades.values(), *figures.subgroups.values()]
    return {
        format_number(measure.number())
        for measure in measures
        if measure.status is MeasureStatus.REPORTED
    }


def coverage_numbers(cover: SiteCoverage) -> set[str]:
    groups = [cover.total_enrollment, *cover.grades.values(), *cover.subgroups.values()]
    numbers = {format_number(value) for group in groups for value in group.values()}
    return numbers | {
        format_number(cover.schools),
        format_number(cover.unjoined_school_totals),
    }


def test_every_number_in_a_data_cell_was_counted(built: Path) -> None:
    """No digit reaches a data cell that the pipeline did not read or count.

    The allowed set is built per school from three sources and nothing else: what
    this school published, what its district and California published, and the
    coverage tallies. A number Homeroom computed for itself would not be in any of
    them, which is the point.
    """
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT)
    counts = coverage_numbers(site_coverage(assembly))
    context = load_context(ENROLLMENT)
    state_values = context_values(context.state)
    for profile in assembly.profiles:
        allowed = (
            counts
            | reported_values(profile)
            | state_values
            | context_values(context.for_district(profile.school.cds_code))
        )
        for locale in LOCALES:
            document = parse(page(built, profile.school.cds_code, locale))
            for _, body in document.cells:
                for found in NUMBER.findall(body):
                    assert found in allowed, (profile.school.cds_code, locale, found)


def test_coverage_is_published_on_every_page(built: Path) -> None:
    """Coverage is a first-class output, which means it is on the page."""
    cover = site_coverage(assemble_profiles(DIRECTORY, ENROLLMENT))
    for _, locale, path in every_page(built):
        body = parse(path).body_text
        assert text(locale, "coverage_heading") in body
        assert text(locale, "col_publishing") in body
        assert text(locale, "col_withholding") in body
        assert text(locale, "col_nothing") in body
        assert format_number(cover.schools) in body


def test_every_page_states_that_it_refuses_to_rank(built: Path) -> None:
    for _, locale, path in every_page(built):
        assert text(locale, "no_ranking_body") in parse(path).body_text
        assert text(locale, "footer_no_ranking") in parse(path).body_text


# ----------------------------------------------------------------------------------
# D5: teacher assignment monitoring, published (ADR 0005)
#
# This section used to assert the opposite, and the change is the point. Until
# 2026-09-05 `homeroom.site` accepted no argument for the D5 file, and one test
# proved that a profile carrying parsed assignment outcomes rendered none of
# them. The owner decided to publish it (`docs/adr/0005-*.md`), so what has to
# hold now is the harder thing: that a measure which is league-table bait, which
# a family could read as a verdict on their child's teacher, and whose obvious
# summary would be a value this project computed, went onto the page without
# costing the four cell states, the three kinds of absence, or the rule that no
# number on a page is one the renderer worked out for itself.
# ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built_with_assignments(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same build as ``built``, plus D5: every page carries the section."""
    out = tmp_path_factory.mktemp("pages-assignments")
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        assignments=ASSIGNMENTS,
    )
    return out


def named_section(source: str, anchor: str) -> str:
    """One top-level page section, as raw markup, up to the next one.

    The sections a page is built from are siblings under ``main`` and are the
    only elements carrying ``aria-labelledby``; the scrollable table wrappers
    inside them are labeled by ``aria-label`` instead. So the next
    ``aria-labelledby`` after this one is where this one ends, and a nested
    ``</section>`` cannot be mistaken for the closing tag.
    """
    start = source.index(f'<section aria-labelledby="{anchor}">')
    following = source.find('<section aria-labelledby="', start + 1)
    return source[start:] if following == -1 else source[start:following]


def assignment_section(path: Path) -> Document:
    """Just the teaching-assignment section of one page, parsed on its own.

    Scoping matters more here than anywhere else on the page. The enrollment
    tables above carry published numbers, published zeros and this school's own
    district figures, so a question like "does this school publish any
    assignment figure at all" has to be asked of this section alone -- otherwise
    an enrollment count answers for it and the test passes while the page says
    something else.
    """
    section = named_section(path.read_text(encoding="utf-8"), "assignments")
    return parse_markup(section)


def assignment_measure(
    profile: SchoolProfile, outcome: str, *, percent: bool
) -> Measure:
    """This school's own cell for one outcome, read from the profile.

    Deliberately re-derived from the profile here rather than imported from the
    renderer: a test that asks the renderer what the renderer should have shown
    checks nothing.
    """
    row = profile.teacher_assignments
    if row is None:
        return Measure.not_reported()
    return row.percents[outcome] if percent else row.counts[outcome]


def expected_assignment_cells(profile: SchoolProfile) -> list[tuple[str, str]]:
    """Every school-column cell the section must show, from the profile alone.

    ``(state class, the digits printed)`` in the order the renderer emits them:
    the total, then the seven outcome counts, then the seven outcome shares. A
    cell the state withheld or never published prints no digits at all, which is
    the empty string here and is asserted rather than assumed.
    """
    row = profile.teacher_assignments
    measures = [row.total if row is not None else Measure.not_reported()]
    measures += [assignment_measure(profile, o, percent=False) for o in OUTCOMES]
    measures += [assignment_measure(profile, o, percent=True) for o in OUTCOMES]
    cells: list[tuple[str, str]] = []
    for measure in measures:
        if measure.status is not MeasureStatus.REPORTED:
            state = (
                "m-withheld"
                if measure.status is MeasureStatus.SUPPRESSED
                else "m-nothing"
            )
            cells.append((state, ""))
            continue
        state = "m-zero" if measure.is_zero else "m-number"
        cells.append((state, format_number(measure.number())))
    return cells


def rendered_cells(
    document: Document, scope: str = "c-school"
) -> list[tuple[str, str]]:
    """``(state class, the digits printed)`` for one column of a parsed section."""
    found: list[tuple[str, str]] = []
    for classes, body in document.cells:
        if scope not in classes:
            continue
        state = next(name for name in classes if name.startswith("m-"))
        digits = NUMBER.search(body)
        found.append((state, digits.group(0) if digits else ""))
    return found


def test_without_the_d5_file_pages_say_so_and_publish_nothing(built: Path) -> None:
    """A build given no D5 file still renders, and implies nothing by rendering.

    Three ways this could go wrong and each is checked: crashing, which the
    build not raising rules out; a section of empty or zeroed rows, which the
    absent heading rules out; and a silent gap, which is what the "not yet" copy
    exists to prevent. The coverage rows are checked too, because three counts of
    zero beside "schools publishing a teaching assignment total" would be a
    statement about California that this build has no file to support.
    """
    for _, locale, path in every_page(built):
        body = parse(path).body_text
        assert text(locale, "not_yet_assignments") in body
        assert text(locale, "assignments_heading") not in body
        assert text(locale, "assignments_intro") not in body
        assert text(locale, "coverage_assignments_published") not in body
        assert ASSIGNMENTS.name not in body
        for outcome in OUTCOMES:
            assert outcome_name(locale, outcome) not in body, (locale, outcome)


def test_with_the_d5_file_pages_carry_the_section_not_the_not_yet_copy(
    built_with_assignments: Path,
) -> None:
    for _, locale, path in every_page(built_with_assignments):
        body = parse(path).body_text
        assert text(locale, "assignments_heading") in body
        assert text(locale, "assignments_intro") in body
        assert text(locale, "not_yet_assignments") not in body
        # The other "not yet" facts (D3, D4/D6) still apply and still appear.
        assert text(locale, "not_yet_absenteeism") in body
        assert text(locale, "not_yet_measures") in body


def test_every_assignment_cell_is_exactly_what_the_pipeline_holds(
    built_with_assignments: Path,
) -> None:
    """The renderer copies; it does not compute. Cell by cell, in order.

    This is the strongest form of the no-derived-values rule for D5, and the one
    that would catch the tempting mistake: dividing a count by the total to fill
    in a share. CDE publishes both, the pipeline reads both, and the fifteen
    cells in this school's column have to be those fifteen measures in that
    order -- same state, same digits, no digits where the measure has none. A
    share worked out here would differ from the published one on some school and
    fail here, and on the school where the arithmetic happens to agree it would
    still show a number where the state published a mask.
    """
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT, ASSIGNMENTS)
    for profile in assembly.profiles:
        expected = expected_assignment_cells(profile)
        assert len(expected) == 1 + 2 * len(OUTCOMES)
        for locale in LOCALES:
            path = page(built_with_assignments, profile.school.cds_code, locale)
            assert rendered_cells(assignment_section(path)) == expected, (
                profile.school.cds_code,
                locale,
            )


def test_a_withheld_or_unpublished_assignment_cell_never_renders_a_digit(
    built_with_assignments: Path,
) -> None:
    """The founding rule, on the measure most likely to be scraped for a table."""
    for _, _, path in every_page(built_with_assignments):
        for scope in ("c-school", "c-district", "c-state"):
            document = assignment_section(path)
            for classes, body in document.cells:
                if scope not in classes:
                    continue
                if "m-withheld" in classes or "m-nothing" in classes:
                    assert not NUMBER.search(body), (path.name, scope, body)


def test_a_school_with_every_assignment_cell_withheld_shows_no_number(
    built_with_assignments: Path,
) -> None:
    """A masked D5 row is masked on the page, and the context stays visible.

    The second half keeps the first half honest, the same way the enrollment
    version of this test does: this school's district and California both
    publish assignment figures, so the section is not simply empty and a
    regression that let a district's number render in the school's column would
    fail here rather than pass quietly.
    """
    for locale in LOCALES:
        document = assignment_section(page(built_with_assignments, CHARTER, locale))
        assert not cells_with(document, "m-number")
        assert not cells_with(document, "m-zero")
        assert not cells_with(document, "m-nothing")
        assert len(cells_with(document, "m-withheld")) == 1 + 2 * len(OUTCOMES)
        assert cells_with(document, "m-number", "c-district")
        assert cells_with(document, "m-number", "c-state")


def test_a_school_the_d5_file_never_mentions_says_nothing_rather_than_zero(
    built_with_assignments: Path,
) -> None:
    """Sin Datos Middle is active and absent from the D5 fixture.

    Its profile carries ``teacher_assignments is None``, which is also what a
    build with no D5 source at all carries, and the two must not read the same
    on a page: this build has the file, so the honest sentence is "the state
    published nothing about this school", not "Homeroom has no source" and never
    a zero. A zero would say the school has no teaching assignments.
    """
    for locale in LOCALES:
        document = assignment_section(page(built_with_assignments, ABSENT, locale))
        assert not cells_with(document, "m-number")
        assert not cells_with(document, "m-zero")
        assert not cells_with(document, "m-withheld")
        assert len(cells_with(document, "m-nothing")) == 1 + 2 * len(OUTCOMES)
        assert text(locale, "state_nothing_label") in document.body_text
        # And the page still says the file was read, so "nothing published" is
        # about the school rather than about the build.
        assert (
            text(locale, "assignments_heading")
            in parse(page(built_with_assignments, ABSENT, locale)).body_text
        )


def assignment_reported_values(profile: SchoolProfile) -> set[str]:
    row = profile.teacher_assignments
    if row is None:
        return set()
    measures = [row.total, *row.counts.values(), *row.percents.values()]
    return {
        format_number(measure.number())
        for measure in measures
        if measure.status is MeasureStatus.REPORTED
    }


def assignment_context_values(figures: AssignmentAggregate) -> set[str]:
    measures = [figures.total, *figures.counts.values(), *figures.percents.values()]
    return {
        format_number(measure.number())
        for measure in measures
        if measure.status is MeasureStatus.REPORTED
    }


def assignment_coverage_numbers(cover: SiteCoverage) -> set[str]:
    groups = [
        cover.assignments_total,
        *cover.assignment_counts.values(),
        *cover.assignment_percents.values(),
    ]
    return {format_number(value) for group in groups for value in group.values()}


def test_every_assignment_number_was_counted(built_with_assignments: Path) -> None:
    """The D5 analog of ``test_every_number_in_a_data_cell_was_counted``.

    Every digit on a page carrying assignment outcomes is a cell the pipeline
    read out of a source file or a coverage status it tallied. A figure Homeroom
    worked out for itself would be in none of those sets, which is the point.
    """
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT, ASSIGNMENTS)
    cover = site_coverage(assembly)
    counts = coverage_numbers(cover) | assignment_coverage_numbers(cover)
    context = load_context(ENROLLMENT)
    assignment_context = load_assignment_context(ASSIGNMENTS)
    for profile in assembly.profiles:
        allowed = (
            counts
            | reported_values(profile)
            | assignment_reported_values(profile)
            | context_values(context.state)
            | context_values(context.for_district(profile.school.cds_code))
            | assignment_context_values(assignment_context.state)
            | assignment_context_values(
                assignment_context.for_district(profile.school.cds_code)
            )
        )
        for locale in LOCALES:
            document = parse(
                page(built_with_assignments, profile.school.cds_code, locale)
            )
            for _, body in document.cells:
                for found in NUMBER.findall(body):
                    assert found in allowed, (profile.school.cds_code, locale, found)


def test_assignment_shares_carry_a_percent_sign_and_counts_do_not(
    built_with_assignments: Path,
) -> None:
    """Both tables are copied cells, and a reader has to be able to tell which.

    An FTE count and a percent of that count are different quantities in the
    same section, and the sign rides in the cell rather than only in the caption
    so a screen reader announcing one row out of context still says which.
    """
    document = assignment_section(page(built_with_assignments, EXAMPLE, "en"))
    numbers = [body for classes, body in document.cells if "m-number" in classes]
    assert [body for body in numbers if body.rstrip().endswith("%")]
    assert [body for body in numbers if not body.rstrip().endswith("%")]


def test_assignment_coverage_is_published_on_every_page(
    built_with_assignments: Path,
) -> None:
    """Coverage beside the data, for D5 as for everything else."""
    cover = site_coverage(assemble_profiles(DIRECTORY, ENROLLMENT, ASSIGNMENTS))
    for _, locale, path in every_page(built_with_assignments):
        body = parse(path).body_text
        assert text(locale, "coverage_assignments_published") in body
        assert text(locale, "coverage_assignments_withheld") in body
        assert text(locale, "coverage_assignments_nothing") in body
    # One school of the three publishes, one withholds, one publishes nothing:
    # all three coverage states are live on this build rather than theoretical.
    assert cover.assignments_total == {
        "reported": 1,
        "suppressed": 1,
        "not_reported": 1,
    }


def test_assignments_name_their_source_file_and_the_states_page(
    built_with_assignments: Path,
) -> None:
    for _, locale, path in every_page(built_with_assignments):
        document = parse(path)
        assert ASSIGNMENTS.name in document.body_text
        assert text(locale, "source_d5_name") in document.body_text
        assert ASSIGNMENTS_URL in document.hrefs


def test_assignment_captions_name_d5s_own_year_not_enrollments(
    built_with_assignments: Path,
) -> None:
    """Three sources, three calendars: D2 is 2025-26, D3 2024-25, D5 2023-24.

    A caption that borrowed another source's year would mislabel the data under
    it, which is the failure `homeroom.profiles` keeps two academic years apart
    to prevent in the first place.
    """
    section = assignment_section(page(built_with_assignments, EXAMPLE, "en")).body_text
    assert "2023-24" in section
    assert "2025-26" not in section
    assert "2024-25" not in section


def test_the_assignment_section_names_no_other_school(
    built_with_assignments: Path,
) -> None:
    """ADR 0002 at the place it is most tempting to break.

    Teacher-assignment outcomes are the most sortable thing this project
    publishes, and the way a page starts ranking is by putting a second school's
    figure next to the first one's. The only names allowed in this section are
    this school's own and the district and California columns, which are CDE's
    own aggregates and not schools.
    """
    active = {school.cds_code: school.name for school in active_schools(DIRECTORY)}
    for cds, locale, path in every_page(built_with_assignments):
        section = assignment_section(path).body_text
        for other_cds, name in active.items():
            if other_cds == cds:
                continue
            assert name not in section, (path.name, name)
            assert other_cds not in section, (path.name, other_cds)
        assert active[cds] in section, (path.name, locale)


def test_both_locales_carry_every_assignment_string(
    built_with_assignments: Path,
) -> None:
    """Spanish is a peer here, so the new section exists in it or it does not ship."""
    keys = (
        "assignments_heading",
        "assignments_intro",
        "assignments_total_label",
        "col_outcome",
        "coverage_assignments_published",
        "coverage_assignments_withheld",
        "coverage_assignments_nothing",
        "source_d5_name",
        "source_d5_title",
    )
    for _, locale, path in every_page(built_with_assignments):
        body = parse(path).body_text
        for key in keys:
            assert text(locale, key) in body, (path.name, key)
        for outcome in OUTCOMES:
            assert outcome_name(locale, outcome) in body, (path.name, outcome)
        other = OTHER_LOCALE[locale]
        assert text(other, "assignments_heading") not in body, path.name


def test_assignment_reruns_are_byte_identical(tmp_path: Path) -> None:
    """`site/` is rendered here and committed, so a build that wobbles run to
    run makes the diff that reviews it unreadable."""
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        assignments=ASSIGNMENTS,
    )
    first = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        assignments=ASSIGNMENTS,
    )
    again = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    assert first == again


def test_a_real_build_stamps_the_assignment_date_provenance_records(
    tmp_path: Path,
) -> None:
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=False,
        cds_codes=(EXAMPLE,),
        assignments=ASSIGNMENTS,
    )
    for locale in LOCALES:
        body = parse(out / page_name(EXAMPLE, locale)).body_text
        assert ASSIGNMENTS_ACCESS_DATE is not None
        assert ASSIGNMENTS_ACCESS_DATE in body


def test_assignment_source_url_matches_the_provenance_record() -> None:
    provenance = (ROOT / "PROVENANCE.md").read_text(encoding="utf-8")
    d5_row = next(line for line in provenance.splitlines() if line.startswith("| D5 |"))
    assert ASSIGNMENTS_URL in d5_row


def test_a_renderer_given_no_assignment_context_shows_nothing_not_zero() -> None:
    """The context columns are optional, and absent context is not a zero.

    `render_school` takes each aggregate context separately from the coverage
    that decides whether a section appears, so a caller can hand it the D5
    figures and no D5 context. Every district and statewide cell then has to say
    nothing was published -- which is true, because this build did not read the
    aggregate rows -- while the school's own column is unaffected. A zero there
    would claim California employs no teachers.
    """
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT, ASSIGNMENTS)
    profile = next(p for p in assembly.profiles if p.school.cds_code == EXAMPLE)
    cover = site_coverage(assembly)
    assert cover.assignments_supplied
    for locale in LOCALES:
        markup = render_school(
            profile,
            locale=locale,
            cover=cover,
            sources=sources(
                directory=DIRECTORY,
                enrollment=ENROLLMENT,
                academic_year=assembly.academic_year,
                is_fixture=True,
                assignments=ASSIGNMENTS,
                assignments_academic_year=assembly.assignments_academic_year,
            ),
            is_fixture=True,
        )
        document = parse_markup(named_section(markup, "assignments"))
        for scope in ("c-district", "c-state"):
            cells = [body for classes, body in document.cells if scope in classes]
            assert len(cells) == 1 + 2 * len(OUTCOMES), (locale, scope)
            assert cells_with(document, "m-nothing", scope) == cells, (locale, scope)
            for body in cells:
                assert not NUMBER.search(body), (locale, scope, body)
        assert rendered_cells(document) == expected_assignment_cells(profile), locale


def test_the_english_outcome_names_are_the_parsers_own(
    built_with_assignments: Path,
) -> None:
    """The row labels are the catalog `assignments.py` reads the file with.

    Not a second list written for the page: a display name that drifted from the
    outcome it names would put a label on a column of somebody else's numbers.
    """
    body = parse(page(built_with_assignments, EXAMPLE, "en")).body_text
    for outcome, label in OUTCOME_NAMES.items():
        assert label in body, outcome


# ----------------------------------------------------------------------------------
# D3: the first masked-heavy measure, end to end (M3)
# ----------------------------------------------------------------------------------


def test_without_the_d3_file_pages_say_so(built: Path) -> None:
    for _, locale, path in every_page(built):
        assert text(locale, "not_yet_absenteeism") in parse(path).body_text


def test_with_the_d3_file_pages_carry_the_section_not_the_not_yet_copy(
    built_with_absenteeism: Path,
) -> None:
    for _, locale, path in every_page(built_with_absenteeism):
        body = parse(path).body_text
        assert text(locale, "absenteeism_heading") in body
        assert text(locale, "absenteeism_intro") in body
        assert text(locale, "not_yet_absenteeism") not in body
        # The other "not yet" facts (D5, D4/D6) still apply and still appear.
        assert text(locale, "not_yet_assignments") in body
        assert text(locale, "not_yet_measures") in body


def test_absenteeism_rates_carry_a_percent_sign(built_with_absenteeism: Path) -> None:
    """A rate is not a count; the unit rides in the cell text itself so a reader
    (or a screen reader) never has to infer it from the column header alone."""
    document = parse(page(built_with_absenteeism, EXAMPLE, "en"))
    numbers = [body for classes, body in document.cells if "m-number" in classes]
    percentages = [body for body in numbers if body.rstrip().endswith("%")]
    assert percentages
    # And no enrollment count (this school's own m-number cells outside the
    # absenteeism section) was accidentally given a percent sign.
    assert any(not body.rstrip().endswith("%") for body in numbers)


def test_absenteeism_withheld_and_nothing_cells_still_carry_no_digit(
    built_with_absenteeism: Path,
) -> None:
    for _, _, path in every_page(built_with_absenteeism):
        document = parse(path)
        for state in ("m-withheld", "m-nothing"):
            for body in cells_with(document, state):
                assert not NUMBER.search(body), (path.name, state, body)


def test_absenteeism_coverage_is_published_on_every_page(
    built_with_absenteeism: Path,
) -> None:
    for _, locale, path in every_page(built_with_absenteeism):
        body = parse(path).body_text
        assert text(locale, "coverage_absenteeism_published") in body
        assert text(locale, "coverage_absenteeism_withheld") in body
        assert text(locale, "coverage_absenteeism_nothing") in body


def test_absenteeism_names_its_source_file(built_with_absenteeism: Path) -> None:
    for _, locale, path in every_page(built_with_absenteeism):
        document = parse(path)
        body = document.body_text
        assert ABSENTEEISM.name in body
        assert text(locale, "source_d3_name") in body
        assert ABSENTEEISM_URL in document.hrefs


def absenteeism_reported_values(profile: SchoolProfile) -> set[str]:
    measures = [
        profile.chronic_absenteeism_rate,
        *profile.chronic_absenteeism_subgroups.values(),
    ]
    return {
        format_number(measure.number())
        for measure in measures
        if measure.status is MeasureStatus.REPORTED
    }


def absenteeism_context_values(figures: AbsenteeismAggregate) -> set[str]:
    return {
        format_number(measure.number())
        for measure in figures.categories.values()
        if measure.status is MeasureStatus.REPORTED
    }


def absenteeism_coverage_numbers(cover: SiteCoverage) -> set[str]:
    groups = [cover.absenteeism_total, *cover.absenteeism_subgroups.values()]
    return {format_number(value) for group in groups for value in group.values()}


def test_every_absenteeism_number_was_counted(built_with_absenteeism: Path) -> None:
    """The D3 analog of ``test_every_number_in_a_data_cell_was_counted``: every
    digit on a page with chronic absenteeism data is a rate the pipeline read or a
    coverage tally it counted, never a value Homeroom computed."""
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT, absenteeism_path=ABSENTEEISM)
    cover = site_coverage(assembly)
    enrollment_counts = coverage_numbers(cover)
    absenteeism_counts = absenteeism_coverage_numbers(cover)
    context = load_context(ENROLLMENT)
    absenteeism_context = load_absenteeism_context(ABSENTEEISM)
    for profile in assembly.profiles:
        allowed = (
            enrollment_counts
            | absenteeism_counts
            | reported_values(profile)
            | absenteeism_reported_values(profile)
            | context_values(context.state)
            | context_values(context.for_district(profile.school.cds_code))
            | absenteeism_context_values(absenteeism_context.state)
            | absenteeism_context_values(
                absenteeism_context.for_district(profile.school.cds_code)
            )
        )
        for locale in LOCALES:
            document = parse(
                page(built_with_absenteeism, profile.school.cds_code, locale)
            )
            for _, body in document.cells:
                for found in NUMBER.findall(body):
                    assert found in allowed, (profile.school.cds_code, locale, found)


def test_absenteeism_reruns_are_byte_identical(tmp_path: Path) -> None:
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
    )
    first = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
    )
    again = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    assert first == again


def test_a_real_build_stamps_the_absenteeism_date_provenance_records(
    tmp_path: Path,
) -> None:
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=False,
        cds_codes=(EXAMPLE,),
        absenteeism=ABSENTEEISM,
    )
    for locale in LOCALES:
        body = parse(out / page_name(EXAMPLE, locale)).body_text
        assert ABSENTEEISM_ACCESS_DATE in body


def test_absenteeism_source_url_matches_the_provenance_record() -> None:
    provenance = (ROOT / "PROVENANCE.md").read_text(encoding="utf-8")
    d3_row = next(line for line in provenance.splitlines() if line.startswith("| D3 |"))
    assert ABSENTEEISM_URL in d3_row


def test_absenteeism_context_year_never_borrows_enrollments_year(
    built_with_absenteeism: Path,
) -> None:
    """D2 and D3 report on different cycles (2025-26 and 2024-25 in the
    fixtures); the chronic-absenteeism captions must name D3's own year, never
    D2's, the same way :mod:`homeroom.profiles` keeps the two years apart.
    """
    body = parse(page(built_with_absenteeism, EXAMPLE, "en")).body_text
    assert "2024-25" in body
    assert "chronic absenteeism at Example Elementary, 2025-26" not in body.lower()


# ----------------------------------------------------------------------------------
# Two languages, both real
# ----------------------------------------------------------------------------------


def test_each_page_links_to_its_counterpart_in_the_other_language(
    built: Path,
) -> None:
    for cds, locale, path in every_page(built):
        document = parse(path)
        other: Locale = "es" if locale == "en" else "en"
        assert page_name(cds, other) in document.hrefs
        assert sorted(document.alternates) == sorted(
            (loc, page_name(cds, loc)) for loc in LOCALES
        )


def test_spanish_pages_mark_cde_english_text_and_english_pages_do_not(
    built: Path,
) -> None:
    """WCAG 2.2 SC 3.1.2. CDE publishes school and district names in English only.

    An English page marks no CDE text, because the attribute would be redundant
    there. The one span it does mark is the language switch's hidden hint, which
    is not redundant: it sits inside a link marked Spanish for the word
    "Español", and without its own ``lang`` the English hint is read with
    Spanish phonemes (``tests/test_language_switch.py``). So the rule held here
    is that exact one: nothing else on an English page carries a language.
    """
    for cds, locale, path in every_page(built):
        document = parse(path)
        marked = [value for lang, value in document.lang_spans if lang == "en"]
        hint = text(locale, "switch_language_hint")
        if locale == "es":
            assert "Davis Joint Unified" in marked, cds
            assert hint not in marked, cds
        else:
            assert document.lang_spans == [("en", hint)], (cds, document.lang_spans)


def test_the_two_languages_are_different_documents(built: Path) -> None:
    for cds in SCHOOLS:
        english = page(built, cds, "en").read_bytes()
        spanish = page(built, cds, "es").read_bytes()
        assert english != spanish
        assert b'lang="es"' in spanish
        assert "Cómo leer esta página".encode() in spanish
        assert b"How to read this page" in english


# ----------------------------------------------------------------------------------
# Where the pages say they live
#
# A hosted build publishes absolute addresses: a canonical link, the OpenGraph
# url, and a sitemap. Every one of those is a claim about where a page is, and a
# wrong one sends a reader somewhere the page is not. So they are checked here,
# against the fixture build, which is the build that runs with no acquired file
# and no network.
# ----------------------------------------------------------------------------------

HOSTED_ORIGIN = "https://homeroom.example"


@pytest.fixture(scope="module")
def hosted(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The fixture build as it is published: an origin, a landing page, ask pages."""
    out = tmp_path_factory.mktemp("hosted")
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        ask_endpoint="https://ask.example.invalid",
        landing=True,
        site_url=HOSTED_ORIGIN,
    )
    return out


def test_a_build_given_no_origin_claims_no_address(built: Path) -> None:
    """The `built` fixture names no origin, so nothing may say where it is hosted."""
    for _, _, path in every_page(built):
        document = parse(path)
        assert document.canonical is None, path.name
        assert document.properties == {}, path.name
    assert not (built / "robots.txt").exists()
    assert not (built / "sitemap.xml").exists()


def test_every_indexable_page_carries_a_canonical_pointing_at_itself(
    hosted: Path,
) -> None:
    for cds, locale, path in every_page(hosted):
        document = parse(path)
        assert document.canonical == f"{HOSTED_ORIGIN}/{page_name(cds, locale)}", path
    index = parse(hosted / "index.html")
    assert index.canonical == f"{HOSTED_ORIGIN}/", "the root is addressed as the root"


def test_the_social_tags_repeat_the_pages_own_title_and_description(
    hosted: Path,
) -> None:
    """A card that says something the page does not is a claim with no page behind it."""
    landing: tuple[str, Locale, Path] = ("", "en", hosted / "index.html")
    for _, locale, path in [*every_page(hosted), landing]:
        document = parse(path)
        assert document.properties["og:title"] == document.title, path.name
        assert document.properties["og:description"] == document.metas["description"], (
            path.name
        )
        assert document.properties["og:url"] == document.canonical, path.name
        assert document.properties["og:type"] == "website", path.name
        assert document.metas["twitter:card"] == "summary_large_image", path.name
        assert document.metas["twitter:title"] == document.title, path.name
        assert document.properties["og:locale"] == (
            "es_ES" if locale == "es" else "en_US"
        ), path.name


def test_no_page_promises_a_social_image_the_site_does_not_ship(hosted: Path) -> None:
    """An og:image naming a file that is not there is worse than none at all.

    This test used to assert the site shipped no image and no page named one.
    It does now, so the claim it holds is the one that mattered all along: the
    tag names a file this build actually wrote. `_publish_social_cards` copies
    the cards inside the same `site_url is not None` branch that emits the tag,
    so the two cannot come apart -- and this is what says so, by resolving every
    `og:image` on every page back to a file in the output directory.
    """
    published = {path.name for path in hosted.rglob("*") if path.is_file()}
    assert any(name.endswith(".png") for name in published), "no card was published"
    for path in hosted.rglob("*.html"):
        document = parse(path)
        image = document.properties.get("og:image")
        if image is None:
            # The ask pages are noindex and carry no social markup at all, and
            # neither does the missing page: it is served at an address that
            # is not its own, so it has no address to put on a card.
            assert path.parent.name == "ask" or path.name == MISSING_PAGE_NAME, (
                path.name
            )
            continue
        assert image.startswith(f"{HOSTED_ORIGIN}/"), (path.name, image)
        assert image.rsplit("/", 1)[-1] in published, (path.name, image)
        assert document.metas["twitter:image"] == image, path.name


def test_each_language_gets_its_own_card_and_the_alt_text_is_in_that_language(
    hosted: Path,
) -> None:
    """A Spanish page above an English card tells a family this is not for them.

    Spanish is a launch requirement in this repository rather than a later
    translation phase, and a preview is the one surface a reader sees *before*
    deciding whether to open the page -- so it is the last place the Spanish
    should thin out. The cards are drawn from the same `i18n.py` table the pages
    are rendered from, which is why this can check the pairing rather than the
    wording.
    """
    for _, locale, path in every_page(hosted):
        document = parse(path)
        assert document.properties["og:image"].endswith(f"social-card.{locale}.png"), (
            path.name,
            document.properties["og:image"],
        )
        alt = document.properties["og:image:alt"]
        assert alt, path.name
        assert text(locale, "site_tagline") in alt, path.name
        assert text(OTHER_LOCALE[locale], "site_tagline") not in alt, path.name


def test_a_hosted_build_refuses_to_name_a_card_it_cannot_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure mode a missing asset would otherwise have: a card 404.

    Every page in a hosted build names its card, so the copy is not optional and
    a build that cannot make it has to stop. Skipping the copy would publish
    pages pointing at nothing; skipping the tag instead would quietly drop the
    card from a hosted site with nothing to notice.
    """
    monkeypatch.setattr(site_module, "ASSETS_DIR", tmp_path / "not-here")
    with pytest.raises(site_module.MissingAssetError, match="make_social_card"):
        build_site(
            directory=DIRECTORY,
            enrollment=ENROLLMENT,
            out_dir=tmp_path / "out",
            is_fixture=True,
            landing=True,
            site_url=HOSTED_ORIGIN,
        )


def test_the_ask_pages_stay_out_of_the_index_and_out_of_the_sitemap(
    hosted: Path,
) -> None:
    """They are noindex, so listing them would ask a crawler for two things at once."""
    sitemap = (hosted / "sitemap.xml").read_text(encoding="utf-8")
    asked = sorted((hosted / "ask").glob("*.html"))
    assert asked, "no ask page was built, so this checked nothing"
    for path in asked:
        assert parse(path).metas["robots"] == "noindex", path.name
        assert f"/ask/{path.name}" not in sitemap, path.name
    assert "/ask/" not in sitemap


def test_the_sitemap_lists_every_indexable_page_and_nothing_else(hosted: Path) -> None:
    """Every indexable page, which since 2026-09-05 includes the browse pages.

    A county or district page missing here is a page a crawler is never told
    about, and those two are now the only way into a school page from the root.
    """
    listed = set(re.findall(r"<loc>(.*?)</loc>", (hosted / "sitemap.xml").read_text()))
    codes = {cds[:2] for cds in SCHOOLS}
    district_codes = {cds[:7] for cds in SCHOOLS}
    expected = (
        {f"{HOSTED_ORIGIN}/"}
        | {
            f"{HOSTED_ORIGIN}/{page_name(cds, locale)}"
            for cds in SCHOOLS
            for locale in LOCALES
        }
        | {
            f"{HOSTED_ORIGIN}/{county_page_name(code, locale)}"
            for code in codes
            for locale in LOCALES
        }
        | {
            f"{HOSTED_ORIGIN}/{district_page_name(code, locale)}"
            for code in district_codes
            for locale in LOCALES
        }
        # The fixture schools share one city and one ZIP (#86).
        | {
            f"{HOSTED_ORIGIN}/{location_page_name(kind, slug, locale)}"
            for kind, slug in (("city", "davis"), ("zip", "95616"))
            for slug in (slug, "index")
            for locale in LOCALES
        }
    )
    assert listed == expected


def test_robots_allows_everything_and_points_at_the_sitemap(hosted: Path) -> None:
    """The one page kept out of an index is kept out by its own meta, not by here.

    A `Disallow` on the ask pages would stop a crawler fetching them, and so
    stop it ever reading the `noindex` those pages carry.
    """
    lines = (hosted / "robots.txt").read_text(encoding="utf-8").split("\n")
    assert [line for line in lines if line] == [
        "User-agent: *",
        "Allow: /",
        f"Sitemap: {HOSTED_ORIGIN}/sitemap.xml",
    ]


@pytest.mark.parametrize(
    "origin",
    [
        "http://homeroom.chelseakr.com",  # a canonical must not name the plaintext address
        "https://homeroom.chelseakr.com/homeroom",  # a leftover project path
        "https://",  # no host
        "homeroom.chelseakr.com",  # no scheme
        "https://homeroom.chelseakr.com/?utm_source=x",
    ],
)
def test_an_origin_that_is_not_a_bare_https_origin_is_refused(
    tmp_path: Path, origin: str
) -> None:
    """A mistyped origin does not fail loudly; it publishes a wrong address."""
    with pytest.raises(SiteUrlError):
        build_site(
            directory=DIRECTORY,
            enrollment=ENROLLMENT,
            out_dir=tmp_path / "site",
            is_fixture=True,
            landing=True,
            site_url=origin,
        )


def test_a_trailing_slash_on_the_origin_does_not_double_up(tmp_path: Path) -> None:
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        landing=True,
        site_url=f"{HOSTED_ORIGIN}/",
    )
    assert parse(out / "index.html").canonical == f"{HOSTED_ORIGIN}/"
    assert "//index.html" not in (out / "sitemap.xml").read_text(encoding="utf-8")


# ----------------------------------------------------------------------------------
# Provenance and determinism
# ----------------------------------------------------------------------------------


def test_reruns_are_byte_identical(tmp_path: Path) -> None:
    out = tmp_path / "site"
    build_site(directory=DIRECTORY, enrollment=ENROLLMENT, out_dir=out, is_fixture=True)
    first = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    build_site(directory=DIRECTORY, enrollment=ENROLLMENT, out_dir=out, is_fixture=True)
    again = {p.name: p.read_bytes() for p in sorted(out.glob("*.html"))}
    assert first == again


def test_fixture_pages_stamp_no_access_date_and_say_they_are_not_real(
    built: Path,
) -> None:
    for _, locale, path in every_page(built):
        body = parse(path).body_text
        assert text(locale, "fixture_banner_title") in body
        assert text(locale, "source_fixture") in body
        assert DIRECTORY_ACCESS_DATE not in body


def test_a_real_build_stamps_the_dates_provenance_records(tmp_path: Path) -> None:
    out = tmp_path / "site"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=False,
        cds_codes=(EXAMPLE,),
    )
    for locale in LOCALES:
        body = parse(out / page_name(EXAMPLE, locale)).body_text
        assert DIRECTORY_ACCESS_DATE in body
        assert ENROLLMENT_ACCESS_DATE in body
        assert text(locale, "fixture_banner_title") not in body
        assert text(locale, "source_fixture") not in body


def test_every_page_names_its_source_files_and_the_states_pages(built: Path) -> None:
    for _, locale, path in every_page(built):
        document = parse(path)
        body = document.body_text
        assert ENROLLMENT.name in body
        assert DIRECTORY.name in body
        assert text(locale, "sources_heading") in body
        assert DIRECTORY_URL in document.hrefs
        assert ENROLLMENT_URL in document.hrefs


def test_source_urls_match_the_provenance_record() -> None:
    provenance = (ROOT / "PROVENANCE.md").read_text(encoding="utf-8")
    d1_row = next(line for line in provenance.splitlines() if line.startswith("| D1 |"))
    d2_row = next(line for line in provenance.splitlines() if line.startswith("| D2 |"))
    assert DIRECTORY_URL in d1_row
    assert ENROLLMENT_URL in d2_row


# ----------------------------------------------------------------------------------
# Contrast, which axe cannot measure in a DOM that paints nothing
# ----------------------------------------------------------------------------------


def luminance(color: str) -> float:
    raw = color.lstrip("#")
    channels = [int(raw[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(foreground: str, background: str) -> float:
    first, second = luminance(foreground), luminance(background)
    high, low = max(first, second), min(first, second)
    return (high + 0.05) / (low + 0.05)


FOREGROUNDS = ("ink", "ink-2", "ink-3", "accent", *STATE_COLORS)
BACKGROUNDS = ("surface", "raised", "note")


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_every_text_pair_the_pages_use_meets_wcag_aa(palette: dict[str, str]) -> None:
    for foreground in FOREGROUNDS:
        for background in BACKGROUNDS:
            ratio = contrast(palette[foreground], palette[background])
            assert ratio >= 4.5, (foreground, background, round(ratio, 2))


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_the_focus_ring_meets_non_text_contrast(palette: dict[str, str]) -> None:
    """SC 1.4.11: the focus indicator has to be visible against what it sits on."""
    for background in BACKGROUNDS:
        assert contrast(palette["accent"], palette[background]) >= 3.0


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_each_state_color_reads_differently_from_a_plain_number(
    palette: dict[str, str],
) -> None:
    """A state cell has to look unlike an ordinary published figure.

    Color is not the only signal, and by itself it would not be enough (SC
    1.4.1): each state also carries its own words, tested above, and its own left
    border. What this checks is that the colors are three distinct values and
    that none of them reads as the ink a plain number is printed in.
    """
    colors = [palette[token] for token in STATE_COLORS]
    assert len(set(colors)) == len(colors)
    for color in colors:
        assert contrast(color, palette["ink"]) >= 1.5


def test_both_palettes_define_the_same_tokens() -> None:
    assert set(LIGHT) == set(DARK)


# ----------------------------------------------------------------------------------
# Print (#91): what survives a school page going to paper
# ----------------------------------------------------------------------------------
#
# jsdom does no layout, so nothing here can say whether a page fits on a sheet;
# that is a person with a real browser, recorded in
# docs/accessibility-walkthrough.md. What a string can settle is settled here.

HEX_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b")


def print_block(css: str) -> str:
    """The body of the stylesheet's one `@media print` block, braces matched."""
    start = css.find("@media print")
    assert start != -1, "the published stylesheet carries no print rules"
    assert css.count("@media print") == 1, "more than one print block"
    opening = css.index("{", start)
    depth = 0
    for index in range(opening, len(css)):
        depth += {"{": 1, "}": -1}.get(css[index], 0)
        if depth == 0:
            return css[opening + 1 : index]
    raise AssertionError("the print block never closes")


def print_rules(css: str) -> list[tuple[str, str]]:
    """The print block's innermost rules as (selector, declarations)."""
    return [
        (selector.strip(), body.strip())
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", print_block(css))
    ]


def test_the_print_palette_meets_wcag_aa_on_paper() -> None:
    """The contrast test, run a second time with the print rules applied."""
    from homeroom import render

    palette = render.PRINT
    assert set(palette) == set(LIGHT)
    for foreground in FOREGROUNDS:
        for background in BACKGROUNDS:
            ratio = contrast(palette[foreground], palette[background])
            assert ratio >= 4.5, (foreground, background, round(ratio, 2))


def test_the_print_rules_carry_no_color_only_signal(built: Path) -> None:
    """Monochrome-safe, asserted over the stylesheet the build writes.

    Every print token is a neutral gray, so a black-and-white printer loses
    nothing a color printer keeps. The three state tokens are the ink itself:
    on paper a withheld or unpublished cell is told apart by its words alone,
    which is the rule (SC 1.4.1) the screen already keeps, not a new one.
    """
    from homeroom import render

    for name, value in render.PRINT.items():
        raw = value.lstrip("#")
        assert len(raw) == 6 and raw[0:2] == raw[2:4] == raw[4:6], (name, value)
    for token in STATE_COLORS:
        assert render.PRINT[token] == render.PRINT["ink"], token

    css = (built / STYLESHEET_NAME).read_text(encoding="utf-8")
    block = print_block(css)
    assert css.index("@media print") > css.index("prefers-color-scheme: dark"), (
        "the print block has to come after the dark palette to override it"
    )
    assert set(HEX_COLOR.findall(block)) <= set(render.PRINT.values())
    for smell in ("rgb(", "hsl(", "color-mix(", "filter:"):
        assert smell not in block, smell


def test_print_hides_only_page_chrome_and_writes_no_cell_text(built: Path) -> None:
    """What may vanish on paper, and what may be added there, both pinned.

    The language switcher, the ask link and the skip link are chrome: on a
    sheet they are links nobody can follow. Nothing else may be hidden, and no
    rule may generate text except the source link's own address, so a cell's
    printed words are exactly its screen words.
    """
    from homeroom import render

    css = (built / STYLESHEET_NAME).read_text(encoding="utf-8")
    rules = print_rules(css)
    assert rules, "the print block has no rules"
    hidden = {
        part.strip()
        for selector, body in rules
        if "display: none" in body
        for part in selector.split(",")
    }
    # Pinned here rather than read back from `PRINT_HIDDEN`, so widening the
    # list to a cell or a section fails this test instead of moving it.
    assert hidden == {".skip-link", ".site nav", ".ask"}, hidden
    assert set(render.PRINT_HIDDEN) == hidden
    for selector, body in rules:
        if "content:" in body:
            assert selector == ".sources a[href]::after", selector
        for smell in ("visibility", "opacity", "font-size: 0", "transparent"):
            assert smell not in body, (selector, smell)

    for locale in LOCALES:
        markup = page(built, EXAMPLE, locale).read_text(encoding="utf-8")
        for chrome in (
            re.search(r"<nav\b.*?</nav>", markup, re.S),
            re.search(r'<p class="ask">.*?</p>', markup, re.S),
            re.search(r'<a class="skip-link".*?</a>', markup, re.S),
        ):
            if chrome is not None:
                assert "<td" not in chrome.group(0), (locale, chrome.group(0))


def test_a_withheld_cell_prints_its_words_and_no_digit(built: Path) -> None:
    """The issue's own line: a withheld cell prints the words, never a dash.

    The print rules hide no cell and generate no cell text (asserted above), so
    a cell's printed text is its markup text. Here that text is held to the
    state's label in each language, with no digit and no dash standing in for
    the figure.
    """
    print_block((built / STYLESHEET_NAME).read_text(encoding="utf-8"))
    for locale in LOCALES:
        label = text(locale, "state_withheld_label")
        cells = cells_with(parse(page(built, CHARTER, locale)), "m-withheld")
        assert cells, locale
        for body in cells:
            assert label in body, (locale, body)
            assert not any(character.isdigit() for character in body), (locale, body)
            for dash in ("-", chr(0x2013), chr(0x2014)):  # hyphen, en, em
                assert dash not in body, (locale, body)


# ----------------------------------------------------------------------------------
# The build itself
# ----------------------------------------------------------------------------------


def test_naming_a_school_renders_only_that_school(tmp_path: Path) -> None:
    out = tmp_path / "site"
    build = build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        cds_codes=(EXAMPLE,),
    )
    assert [p.school.cds_code for p in build.schools] == [EXAMPLE]
    assert sorted(p.name for p in out.glob("*.html")) == sorted(
        page_name(EXAMPLE, locale) for locale in LOCALES
    )


def test_a_cds_code_no_active_school_carries_is_refused(tmp_path: Path) -> None:
    """Rendering an empty page for it would be a claim about a real school."""
    with pytest.raises(UnknownSchoolError, match="99999999999999"):
        build_site(
            directory=DIRECTORY,
            enrollment=ENROLLMENT,
            out_dir=tmp_path / "site",
            is_fixture=True,
            cds_codes=("99999999999999",),
        )


def test_cli_builds_pages_and_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "site"
    code = main(
        [
            "--directory",
            str(DIRECTORY),
            "--enrollment",
            str(ENROLLMENT),
            "--out",
            str(out),
            "--fixture",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "pages: 6 (3 schools x 2 locales)" in printed
    assert "reported=1, suppressed=1, not_reported=1" in printed
    assert "no D5 file given, no page carries one" in printed
    assert "...and 2 more" in printed


def test_cli_reports_the_assignment_coverage_when_given_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the CLI says has to change with what the build did.

    It said "no D5 file is read here, so no page carries one" unconditionally
    until ADR 0005, because no invocation could read one. Now the line reports
    coverage when the file is given and says so plainly when it is not, and both
    branches are checked so neither can go stale the way the first one did.
    """
    code = main(
        [
            "--directory",
            str(DIRECTORY),
            "--enrollment",
            str(ENROLLMENT),
            "--assignments",
            str(ASSIGNMENTS),
            "--out",
            str(tmp_path / "site"),
            "--fixture",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "teaching assignment coverage across 3 active schools" in printed
    assert "no D5 file given" not in printed


def test_cli_can_name_one_school(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "--directory",
            str(DIRECTORY),
            "--enrollment",
            str(ENROLLMENT),
            "--out",
            str(tmp_path / "site"),
            "--cds",
            EXAMPLE,
            "--fixture",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "pages: 2 (1 schools x 2 locales)" in printed
    assert "...and" not in printed


# ----------------------------------------------------------------------------------
# How many pages the accessibility gate actually reads
# ----------------------------------------------------------------------------------

A11Y_RUN = re.compile(r"^\tnode tools/a11y\.mjs (\S+)$", re.M)
A11Y_ROW = re.compile(r"^\| Pages the accessibility gate checks \| (\d+)\b", re.M)


def test_the_roadmap_states_how_many_pages_the_accessibility_gate_reads() -> None:
    """The ledger said 6, meaning three fixture schools in two languages.

    `make a11y` runs `tools/a11y.mjs` over one directory per run, and the
    checker reads that directory with `readdirSync` and does not recurse, so
    the count is every run's own files: the school pages plus the landing page
    in `build/site-offline`, the ask pages, and since 2026-09-05 the county and
    district pages the browse hierarchy added. The landing page and all six ask
    pages were being checked and not counted.

    Listing the directories here is the point rather than a detail. A page type
    that gets its own directory and not its own `node tools/a11y.mjs` line is a
    page type this gate quietly stops covering, and nothing else would say so.
    """
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    runs = A11Y_RUN.findall(makefile)
    # `analytics-gate` repeats the same runs over the fixture build with Google
    # Analytics added (2026-09-17); the count below is the original build's.
    analytics_copy = "build/site-offline-analytics"
    directories = [run for run in runs if not run.startswith(analytics_copy)]
    assert directories == [
        "build/site-offline",
        "build/site-offline/ask",
        "build/site-offline/county",
        "build/site-offline/district",
        "build/site-offline/city",
        "build/site-offline/zip",
    ], directories
    assert [run for run in runs if run.startswith(analytics_copy)] == [
        run.replace("build/site-offline", analytics_copy, 1) for run in directories
    ], runs

    checker = (ROOT / "tools" / "a11y.mjs").read_text(encoding="utf-8")
    assert "recursive" not in checker, (
        "tools/a11y.mjs now recurses, so the two runs overlap and this count is wrong"
    )

    recipe = next(
        line for line in makefile.splitlines() if "homeroom.site --fixture" in line
    )
    active = active_schools(DIRECTORY)
    schools = len(active)
    counties = len({school.cds_code[:2] for school in active})
    districts = len({school.cds_code[:7] for school in active})
    assert "--landing" in recipe and "--ask-endpoint" in recipe, recipe
    pages = (
        schools * len(LOCALES)  # the school pages
        + 1  # the landing page
        + 1  # the missing page, 404.html, written beside it since 2026-11-17
        + schools * len(LOCALES)  # the ask pages
        + counties * len(LOCALES)  # one county page per language
        + districts * len(LOCALES)  # one district page per language
        # One index, and one page per city and per ZIP, in each language (#86).
        + (1 + len({school.city.casefold() for school in active})) * len(LOCALES)
        + (1 + len({school.zip_code for school in active})) * len(LOCALES)
    )

    row = A11Y_ROW.search((ROOT / "docs" / "ROADMAP.md").read_text(encoding="utf-8"))
    assert row, "docs/ROADMAP.md no longer states how many pages the gate checks"
    assert int(row.group(1)) == pages, (row.group(1), pages)


# ----------------------------------------------------------------------------------
# What the accessibility gate is allowed to suppress
# ----------------------------------------------------------------------------------


def test_the_a11y_gate_does_not_suppress_a_violation_it_declared_undecidable() -> None:
    """A declaration about what axe CANNOT decide must not filter what it DID decide.

    `UNDETERMINED_UNDER_JSDOM` names the rules jsdom cannot run, so that an unrunnable
    rule is reported rather than counted as a pass. Until 2026-09-08 the same map was
    also applied to `results.violations`, so a real, decided violation of
    `color-contrast`, `target-size`, `landmark-one-main` or `page-has-heading-one`
    would have been dropped and the page printed `ok`.

    Asserted on the source rather than by running the gate, because `make test` runs
    before `make pages` in `verify-ci` and therefore before `npm ci`: a test that shelled
    out to node would be a test that could not run in CI. The gate's own four-case
    self-test (`selfTest()` below) is the check that executes the logic, and it runs on
    every invocation.
    """
    checker = (ROOT / "tools" / "a11y.mjs").read_text(encoding="utf-8")
    assert "results.violations.filter" not in checker, (
        "tools/a11y.mjs filters the violations list again. A rule that returned a "
        "violation is a rule that ran; only `incomplete` may be measured against "
        "UNDETERMINED_UNDER_JSDOM."
    )
    assert "function classify(results)" in checker, (
        "the single classification seam is gone, so the two result lists can be "
        "treated differently at two call sites again"
    )
    assert "\nselfTest();\n" in checker, (
        "tools/a11y.mjs no longer runs its classification self-test on every "
        "invocation, so a suppression that widens prints the same green line"
    )
    # The self-test has to cover the case this defect was, or it is decoration.
    assert "a violation of a DECLARED rule still fails" in checker


# ----------------------------------------------------------------------------------
# Inline browser cell-state and CDE source lineage inspector
# ----------------------------------------------------------------------------------

LINEAGE_PANEL = re.compile(r'<details class="lineage">(.*?)</details>', re.S)
LINEAGE_ITEM = re.compile(r"<li><strong>(.*?)</strong>:\s*(.*?)\.</li>", re.S)
LINEAGE_BUCKET = re.compile(r"([^:;]+?)\s*\(([\d,]+)\):\s*<code>(.*?)</code>")


@pytest.fixture(scope="module")
def built_all_extracts(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Fixture build with all four CDE extracts (D1, D2, D3, D5) present."""
    out = tmp_path_factory.mktemp("pages-all-extracts")
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
        assignments=ASSIGNMENTS,
    )
    return out


def parse_lineage_panel(
    source: str,
) -> tuple[str, dict[str, list[tuple[str, int, list[str]]]]]:
    match = LINEAGE_PANEL.search(source)
    assert match is not None, 'page is missing <details class="lineage">'
    panel = match.group(1)
    extracts: dict[str, list[tuple[str, int, list[str]]]] = {}
    for extract, rest in LINEAGE_ITEM.findall(panel):
        if extract == "pubschls":
            extracts[extract] = []
            continue
        buckets = []
        for label, raw_count, raw_codes in LINEAGE_BUCKET.findall(rest):
            codes = [code.strip() for code in raw_codes.split(",") if code.strip()]
            buckets.append((label.strip(), int(raw_count.replace(",", "")), codes))
        extracts[extract] = buckets
    return panel, extracts


def test_every_school_page_carries_bilingual_inline_lineage_with_zero_scripts(
    built_all_extracts: Path,
) -> None:
    """Every school page carries <details class="lineage"> in EN and ES with no JS."""
    for cds, locale, path in every_page(built_all_extracts):
        source = path.read_text(encoding="utf-8")
        assert "<script" not in source.lower(), path.name
        panel, extracts = parse_lineage_panel(source)
        assert text(locale, "lineage_summary").format(cds=cds) in panel, path.name
        assert escape(text(locale, "lineage_intro"), quote=True) in panel, path.name
        assert f"<code>{cds}</code>" in panel, path.name
        assert list(extracts) == [
            "pubschls",
            "cdenroll 2025-26",
            "chronicabsenteeism 2024-25",
            "tamo 2023-24",
        ], (path.name, list(extracts))


def test_inline_lineage_counts_and_states_match_rendered_table_cells_across_fixtures(
    built_all_extracts: Path,
) -> None:
    """Published, genuine-zero, withheld, and missing counts in lineage match the tables."""
    state_map = {
        loc: {
            text(loc, "lineage_state_published"): "m-number",
            text(loc, "lineage_state_zero"): "m-zero",
            text(loc, "lineage_state_withheld"): "m-withheld",
            text(loc, "lineage_state_missing"): "m-nothing",
        }
        for loc in LOCALES
    }
    for cds, locale, path in every_page(built_all_extracts):
        source = path.read_text(encoding="utf-8")
        document = parse_markup(source)
        _, extracts = parse_lineage_panel(source)
        tallied: Counter[str] = Counter()
        seen_per_extract: dict[str, list[str]] = {}
        for extract, buckets in extracts.items():
            if extract == "pubschls":
                continue
            seen_per_extract[extract] = []
            for label, stated_count, codes in buckets:
                assert stated_count == len(codes), (path.name, extract, label)
                css_state = state_map[locale][label]
                tallied[css_state] += len(codes)
                seen_per_extract[extract].extend(codes)
            # No measure code is listed twice within one extract.
            assert len(seen_per_extract[extract]) == len(set(seen_per_extract[extract]))
        assert len(seen_per_extract["cdenroll 2025-26"]) == 40
        assert len(seen_per_extract["chronicabsenteeism 2024-25"]) == 19
        assert len(seen_per_extract["tamo 2023-24"]) == 15
        for css_state in ("m-number", "m-zero", "m-withheld", "m-nothing"):
            assert tallied[css_state] == len(cells_with(document, css_state)), (
                cds,
                locale,
                css_state,
            )


def test_inline_lineage_exercises_all_four_states_and_unsupplied_extracts(
    built: Path, built_all_extracts: Path
) -> None:
    """Example has all 4 states; Charter has no published/zero; Absent is all missing."""
    for locale in LOCALES:
        # Enrollment-only build omits unsupplied D3 and D5 extracts from lineage.
        _, enrollment_only = parse_lineage_panel(
            page(built, EXAMPLE, locale).read_text(encoding="utf-8")
        )
        assert list(enrollment_only) == ["pubschls", "cdenroll 2025-26"], locale

        # Example Elementary exercises published, zero, withheld, and missing in all 3 measure extracts.
        _, example_extracts = parse_lineage_panel(
            page(built_all_extracts, EXAMPLE, locale).read_text(encoding="utf-8")
        )
        expected_labels = {
            text(locale, key)
            for key in (
                "lineage_state_published",
                "lineage_state_zero",
                "lineage_state_withheld",
                "lineage_state_missing",
            )
        }
        for extract in (
            "cdenroll 2025-26",
            "chronicabsenteeism 2024-25",
            "tamo 2023-24",
        ):
            labels = {label for label, _, _ in example_extracts[extract]}
            assert labels == expected_labels, (locale, extract, labels)

        # Ejemplo Charter Academy has zero published or genuine-zero school cells.
        _, charter_extracts = parse_lineage_panel(
            page(built_all_extracts, CHARTER, locale).read_text(encoding="utf-8")
        )
        charter_labels = {
            label
            for extract, buckets in charter_extracts.items()
            if extract != "pubschls"
            for label, _, _ in buckets
        }
        assert text(locale, "lineage_state_published") not in charter_labels
        assert text(locale, "lineage_state_zero") not in charter_labels
        assert text(locale, "lineage_state_withheld") in charter_labels

        # Sin Datos Middle is absent from every measure file: all 74 cells are missing.
        _, absent_extracts = parse_lineage_panel(
            page(built_all_extracts, ABSENT, locale).read_text(encoding="utf-8")
        )
        for extract in (
            "cdenroll 2025-26",
            "chronicabsenteeism 2024-25",
            "tamo 2023-24",
        ):
            assert [label for label, _, _ in absent_extracts[extract]] == [
                text(locale, "lineage_state_missing")
            ]


@pytest.mark.parametrize("palette", [LIGHT, DARK], ids=["light", "dark"])
def test_inline_lineage_palette_pairs_exceed_seven_to_one_contrast(
    palette: dict[str, str],
) -> None:
    """Every text token used inside .lineage on --note meets >= 7:1 contrast."""
    for fg in ("ink", "ink-2"):
        ratio = contrast(palette[fg], palette["note"])
        assert ratio >= 7.0, (fg, round(ratio, 2))
