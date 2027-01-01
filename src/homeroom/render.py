"""Render one school profile as a static page, in one language.

Three rules govern this module, and each is checked by a test rather than trusted.

*A cell never lies about what it is.* Four things can appear where a number would
go: a published number, a published zero, a figure the state withheld, and nothing
at all. Each gets its own words, its own color, and its own CSS class, in both
languages. The withheld and the missing never render a digit, so no reader and no
scraper can mistake either for a zero. :class:`homeroom.measures.Measure` makes
the mistake impossible upstream; this module makes it visible downstream.

*Coverage sits beside the data.* Every measure table carries, next to this
school's cell, how many of the schools in the build publish that same figure, how
many have it withheld, and how many publish nothing. A page showing only what
exists would read as a complete picture. It is not one, and the columns say so.

*Nothing is ranked, scored, or ordered.* There is no total, no average, no
composite, and no comparison of one school against another anywhere in this file
(ADR 0002). The only arithmetic here is counting measures by status, which is what
coverage is.

The markup is written for a screen reader first: one ``h1``, sectioned headings
that never skip a level, real table headers carrying ``scope``, a caption on every
table, landmarks around every region, a skip link, and CDE's English-only school
and district names marked ``lang="en"`` when they appear on a Spanish page. The
gates that hold this true are ``tests/test_pages.py`` (structure, contrast,
counted numbers) and ``make pages`` (html-validate plus axe-core in a headless
DOM).

Determinism: no wall clock, no locale-dependent formatting, no set iteration. The
same profile renders byte-identically every time, which CI asserts by building
twice and comparing hashes.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field

from homeroom.assignments import OUTCOMES
from homeroom.context import (
    AbsenteeismAggregate,
    AbsenteeismContext,
    AggregateFigures,
    AssignmentAggregate,
    AssignmentContext,
    EnrollmentContext,
)
from homeroom.enrollment import GRADE_COLUMNS, TOTAL_CATEGORY
from homeroom.history import History, PriorYear
from homeroom.i18n import (
    LOCALE_NAMES,
    OTHER_LOCALE,
    Locale,
    absenteeism_category_name,
    category_name,
    cde_text_lang,
    family_name,
    format_number,
    grade_name,
    outcome_name,
    text,
)
from homeroom.measures import Measure, MeasureStatus, coverage
from homeroom.profiles import (
    ABSENTEEISM_SUBGROUP_FAMILIES,
    SUBGROUP_FAMILIES,
    ProfileAssembly,
    SchoolProfile,
    assignment_measure,
    assignment_total,
)

DIRECTORY_URL = "https://www.cde.ca.gov/schooldirectory/"
"""CDE's page for D1. Mirrors PROVENANCE.md; tested for agreement with it."""

ENROLLMENT_URL = "https://www.cde.ca.gov/ds/ad/filesenrcensus.asp"
"""CDE's page for D2. Mirrors PROVENANCE.md; tested for agreement with it."""

ABSENTEEISM_URL = "https://www.cde.ca.gov/ds/ad/filesabd.asp"
"""CDE's page for D3. Mirrors PROVENANCE.md; tested for agreement with it."""

ASSIGNMENTS_URL = "https://www.cde.ca.gov/ds/ad/filestamo.asp"
"""CDE's page for D5. Mirrors PROVENANCE.md; tested for agreement with it."""

REPOSITORY_URL = "https://github.com/ChelseaKR/homeroom"
"""Where the code that renders these pages, and its record, is published.

The front door links it (`homeroom.landing`), which is the one thing a reader
who wants to check this site cannot do from anything else on it: the pages name
CDE's download pages, and nothing named the code that turned those files into a
sentence about their child's school.

Declared once, so the address the site gives for its own source cannot become
two addresses. `tools/sources_check.py` puts the same URL in the User-Agent it
introduces itself to CDE with, and `tests/test_sources_check.py` holds that one
to this constant rather than to a second copy of the literal.
"""

LIGHT: dict[str, str] = {
    "surface": "#fbfbf8",
    "raised": "#ffffff",
    "note": "#f2f2ec",
    "rule": "#e0e0d6",
    "rule-strong": "#c4c4b8",
    "ink": "#191a15",
    "ink-2": "#4d4e47",
    "ink-3": "#63645c",
    "accent": "#17568f",
    "zero": "#5a3f9c",
    "withheld": "#8a4210",
    "nothing": "#55564f",
}
"""The light palette, kept as data so a test can measure it.

Contrast is arithmetic over these values, and every foreground/background pair the
pages actually put together is checked against WCAG 2.2 in ``tests/test_pages.py``.
axe-core cannot do this: jsdom paints nothing. Keeping the palette here rather than
buried in a CSS string is what makes the check possible without a browser.
"""

DARK: dict[str, str] = {
    "surface": "#16171a",
    "raised": "#1e1f22",
    "note": "#232427",
    "rule": "#35363a",
    "rule-strong": "#4c4d52",
    "ink": "#f3f3ef",
    "ink-2": "#c3c4bc",
    "ink-3": "#a3a49c",
    "accent": "#8bbcf2",
    "zero": "#c0aef5",
    "withheld": "#f0a45f",
    "nothing": "#a9aaa2",
}
"""The dark palette. Same token names, so no rule needs to know the theme."""

PRINT: dict[str, str] = {
    "surface": "#ffffff",
    "raised": "#ffffff",
    "note": "#ffffff",
    "rule": "#999999",
    "rule-strong": "#000000",
    "ink": "#000000",
    "ink-2": "#333333",
    "ink-3": "#444444",
    "accent": "#000000",
    "zero": "#000000",
    "withheld": "#000000",
    "nothing": "#000000",
}
"""The paper palette (#91): neutral grays only, so a black-and-white printer
loses nothing. The state tokens are the ink itself, so on a sheet the four cell
states are told apart by their words alone -- which they already are on screen
(SC 1.4.1) -- and never by a hue the printer may not have."""

STATE_COLORS: tuple[str, ...] = ("zero", "withheld", "nothing")
"""The tokens that carry a measure state. Color is never the only signal: each
state also carries its own words, so a reader who cannot see the difference still
reads the difference (WCAG 2.2 SC 1.4.1)."""


def tokens(palette: dict[str, str], *, indent: str = "  ") -> str:
    """One palette as custom-property declarations, in a fixed order."""
    return "".join(f"{indent}--{name}: {value};\n" for name, value in palette.items())


STYLESHEET = (
    f"""\
:root {{
  color-scheme: light;
{tokens(LIGHT)}}}
@media (prefers-color-scheme: dark) {{
  :root {{
    color-scheme: dark;
{tokens(DARK, indent="    ")}  }}
}}
"""
    + """
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--surface);
  color: var(--ink);
  font: 400 17px/1.6 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}
.wrap { max-width: 58rem; margin: 0 auto; padding: 0 1.25rem; }
a { color: var(--accent); }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
.vh {
  position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0;
  overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
.skip-link {
  position: absolute; left: -9999px; top: 0; z-index: 10;
  background: var(--raised); color: var(--accent);
  padding: .6rem 1rem; border: 1px solid var(--rule-strong);
}
.skip-link:focus { left: .5rem; top: .5rem; }
.site { border-bottom: 1px solid var(--rule); background: var(--raised); }
.bar {
  display: flex; flex-wrap: wrap; gap: .75rem 1.5rem;
  align-items: baseline; justify-content: space-between;
  padding-top: .9rem; padding-bottom: .9rem;
}
.brand { margin: 0; }
.brand-name { font-weight: 700; letter-spacing: -.01em; }
.brand-tag { color: var(--ink-2); font-size: .92rem; display: block; }
.eyebrow {
  font-size: .76rem; letter-spacing: .12em; text-transform: uppercase;
  color: var(--ink-3); margin: 2rem 0 .5rem;
}
h1 { font-size: clamp(1.8rem, 1.2rem + 2.4vw, 2.6rem); line-height: 1.15; margin: 0 0 1rem; letter-spacing: -.02em; }
h2 { font-size: 1.35rem; margin: 3rem 0 .5rem; padding-top: 1.4rem; border-top: 1px solid var(--rule); letter-spacing: -.01em; }
h3 { font-size: 1.05rem; margin: 2rem 0 .4rem; color: var(--ink-2); }
p { margin: 0 0 1rem; max-width: 44rem; }
.identity { margin: 0 0 1.5rem; display: grid; grid-template-columns: max-content 1fr; gap: .3rem 1rem; max-width: 44rem; }
.identity dt { color: var(--ink-3); font-size: .9rem; }
.identity dd { margin: 0; }
.note { background: var(--note); border: 1px solid var(--rule); padding: 1rem 1.1rem; margin: 0 0 1.5rem; }
.note h3 { margin-top: 0; color: var(--ink); }
.note p:last-child { margin-bottom: 0; }
.note-title { font-weight: 700; }
.states { margin: 1rem 0 0; display: grid; grid-template-columns: max-content 1fr; gap: .55rem 1.1rem; align-items: baseline; }
.states dt { white-space: nowrap; }
.states dd { margin: 0; color: var(--ink-2); }
.scroll { overflow-x: auto; margin: 0 0 .6rem; }
table { border-collapse: collapse; width: 100%; min-width: 32rem; }
caption {
  text-align: left; color: var(--ink-2); font-size: .95rem; padding: 0 0 .6rem;
  position: sticky; left: 0; max-width: calc(100vw - 2.5rem);
}
th, td { text-align: left; padding: .5rem .7rem; border-bottom: 1px solid var(--rule); vertical-align: baseline; }
thead th { border-bottom: 2px solid var(--rule-strong); font-size: .85rem; color: var(--ink-2); font-weight: 600; }
tbody th { font-weight: 400; }
td.count, th.count { text-align: right; font-variant-numeric: tabular-nums; }
.num { font-variant-numeric: tabular-nums; font-weight: 600; }
.state { font-size: .86rem; }
.m-number .num { color: var(--ink); }
.m-zero { border-left: 3px solid var(--zero); }
.m-zero .num, .m-zero .state { color: var(--zero); }
.m-withheld { border-left: 3px solid var(--withheld); }
.m-withheld .state { color: var(--withheld); font-style: italic; }
.m-nothing { border-left: 3px solid var(--nothing); }
.m-nothing .state { color: var(--nothing); }
/* The page is about one school, so its own column stays the loudest of the three.
   The separation is weight and a rule, never color alone: the four cell states
   already own the colors, and reusing them here would make a district's withheld
   cell and a school's withheld cell say different things in the same hue. */
td.c-district .num, td.c-state .num { font-weight: 400; color: var(--ink-2); }
td.c-district { border-left-color: var(--rule-strong); }
.s-number { font-weight: 600; }
.s-zero { color: var(--zero); }
.s-withheld { color: var(--withheld); font-style: italic; }
.s-nothing { color: var(--nothing); }
.coverage-note { color: var(--ink-2); font-size: .93rem; }
.ask { margin: 0 0 1.5rem; }
.sources dt { font-weight: 600; margin-top: .9rem; }
.sources dd { margin: 0; color: var(--ink-2); }
.lineage { background: var(--note); border: 1px solid var(--rule); padding: .8rem 1rem; margin: 1.2rem 0 0; }
.lineage summary { font-weight: 600; cursor: pointer; color: var(--ink); }
.lineage p { margin: .7rem 0; color: var(--ink-2); font-size: .93rem; }
.lineage ul { margin: 0; padding-left: 1.25rem; color: var(--ink-2); font-size: .9rem; }
.lineage li { margin: .35rem 0; }
.lineage strong { color: var(--ink); }
.lineage code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .88em; color: var(--ink); }
main { padding-bottom: 3rem; }
footer { border-top: 1px solid var(--rule); background: var(--raised); padding: 1.5rem 0 3rem; }
footer p { color: var(--ink-2); font-size: .92rem; }
@media (max-width: 34rem) {
  .identity, .states { grid-template-columns: 1fr; gap: .15rem; }
  .states dt { white-space: normal; }
  .states dd { margin-bottom: .6rem; }
}
"""
)

PRINT_HIDDEN: tuple[str, ...] = (".skip-link", ".site nav", ".ask")
"""Page chrome that is a link nobody can follow on paper: the skip link, the
language switcher and the ask link. Nothing else is hidden in print; a test
holds the print block to exactly this list."""

PRINT_STYLE = (
    f"""
@media print {{
  :root {{
    color-scheme: light;
{tokens(PRINT, indent="    ")}  }}
  {", ".join(PRINT_HIDDEN)} {{ display: none; }}
"""
    + """  body { font-size: 10.5pt; line-height: 1.35; }
  .wrap { max-width: none; padding: 0; }
  h1 { font-size: 18pt; }
  h2 { margin-top: 1.2rem; padding-top: .6rem; break-after: avoid; }
  .eyebrow { margin-top: 0; }
  .scroll { overflow: visible; }
  table { min-width: 0; }
  caption { max-width: none; }
  tr, .note, .identity, .states, .sources dd { break-inside: avoid; }
  a { text-decoration: none; }
  .sources a[href]::after { content: " (" attr(href) ")"; word-break: break-all; }
  main, footer { padding-bottom: 0; }
}
"""
)
"""Print rules (#91), shipped in the shared stylesheet and nowhere else.

They are appended last, after the dark palette, so the paper palette wins over
whichever theme the reader's screen was in. No script and no page bytes: since
#98 the school pages link `homeroom.css`, so these cost their own length once,
not once per page. The ask pages keep their stylesheet inline and do not carry
them; printing the ask page is out of scope.

What a string cannot settle is whether a page fits on a sheet: jsdom does no
layout. That is measured by a person in a real browser and recorded in
`docs/accessibility-walkthrough.md`.
"""

#: The one stylesheet the published tree carries, at the root of the site.
#:
#: It was inline on every page until 2026-09-07, which cost 5,061 bytes on each
#: of 21,068 school pages and 5,169 on each of 2,234 browse pages: 118,190,092
#: bytes, 13.62% of the published tree, measured over `site/` rather than
#: projected. `homeroom.publish_limits` describes what that share was deciding.
#:
#: One file rather than one per page kind. `BROWSE_STYLE` and `LANDING_STYLE`
#: are 108 and 189 bytes of class-scoped rules for elements no other page kind
#: carries (`.browse-list`, `.crumb`, `.langs`, `.county-list`), so folding them
#: in costs 297 bytes once and buys a reader one stylesheet for the whole site:
#: the walk a family actually makes -- front door, county, district, school --
#: fetches it on the first page and none of the three after it.
STYLESHEET_NAME = "homeroom.css"


def stylesheet_link(prefix: str = "") -> str:
    """The one element a page uses to reach the stylesheet, relative to itself.

    ``prefix`` is what the page has to climb to reach the site root: nothing for
    a school page or the landing page, ``../`` for a county or district page.
    The pages already address each other this way, and a relative href is what
    keeps the tree servable from a subpath and from `file://` both.

    This is a same-origin file the build wrote. It is not a font, a CDN, a
    tracker, or anything a reader's browser reports to anyone -- but it *is* a
    second request, and it is the first time a Homeroom page has needed one, so
    it is stated here rather than left to be inferred from the markup.
    """
    return f'<link rel="stylesheet" href="{prefix}{STYLESHEET_NAME}">'


@dataclass(frozen=True)
class SourceRef:
    """One acquired file, as the page names it.

    ``access_date`` is ``None`` for a fixture build and for any source nobody has
    downloaded. The page then says so in words rather than printing a date, which
    is the same rule ``coverage.json`` follows.
    """

    key: str
    file_name: str
    url: str
    access_date: str | None
    academic_year: str | None = None


@dataclass(frozen=True)
class SiteCoverage:
    """How many schools in this build publish each figure.

    Counted from the same assembly the pages render, with
    :func:`homeroom.measures.coverage`. Nothing here is an average or a rate; it
    is a tally of statuses, which is the only arithmetic the project permits over
    measures.
    """

    schools: int
    total_enrollment: dict[str, int]
    grades: dict[str, dict[str, int]]
    subgroups: dict[str, dict[str, int]]
    unjoined_school_totals: int
    absenteeism_supplied: bool
    absenteeism_academic_year: str | None
    absenteeism_total: dict[str, int]
    absenteeism_subgroups: dict[str, dict[str, int]]
    assignments_supplied: bool
    assignments_academic_year: str | None
    assignments_total: dict[str, int]
    assignment_counts: dict[str, dict[str, int]]
    assignment_percents: dict[str, dict[str, int]]


def site_coverage(assembly: ProfileAssembly) -> SiteCoverage:
    profiles = assembly.profiles
    absenteeism_supplied = assembly.absenteeism_academic_year is not None
    assignments_supplied = assembly.assignments_academic_year is not None
    return SiteCoverage(
        schools=len(profiles),
        total_enrollment=coverage(p.total_enrollment for p in profiles),
        grades={
            grade: coverage(p.grades[grade] for p in profiles)
            for grade in GRADE_COLUMNS
        },
        subgroups={
            code: coverage(p.subgroups[code] for p in profiles)
            for family in SUBGROUP_FAMILIES.values()
            for code in family
        },
        unjoined_school_totals=assembly.unjoined_school_totals,
        absenteeism_supplied=absenteeism_supplied,
        absenteeism_academic_year=assembly.absenteeism_academic_year,
        absenteeism_total=(
            coverage(p.chronic_absenteeism_rate for p in profiles)
            if absenteeism_supplied
            else {}
        ),
        absenteeism_subgroups=(
            {
                code: coverage(p.chronic_absenteeism_subgroups[code] for p in profiles)
                for family in ABSENTEEISM_SUBGROUP_FAMILIES.values()
                for code in family
            }
            if absenteeism_supplied
            else {}
        ),
        assignments_supplied=assignments_supplied,
        assignments_academic_year=assembly.assignments_academic_year,
        assignments_total=(
            coverage(assignment_total(p) for p in profiles)
            if assignments_supplied
            else {}
        ),
        assignment_counts=(
            {
                outcome: coverage(
                    assignment_measure(p, outcome, percent=False) for p in profiles
                )
                for outcome in OUTCOMES
            }
            if assignments_supplied
            else {}
        ),
        assignment_percents=(
            {
                outcome: coverage(
                    assignment_measure(p, outcome, percent=True) for p in profiles
                )
                for outcome in OUTCOMES
            }
            if assignments_supplied
            else {}
        ),
    )


@dataclass(frozen=True)
class Row:
    """One measure as a table row: its name, the cells to read it against, coverage.

    ``district`` and ``state`` are CDE's own published aggregates, never a sum of
    school rows (see :mod:`homeroom.context`). They are context, not a verdict:
    the page puts them beside the school's figure and says nothing about whether
    being above or below either one is good.
    """

    label: str
    measure: Measure
    counts: dict[str, int]
    district: Measure = field(default_factory=Measure.not_reported)
    state: Measure = field(default_factory=Measure.not_reported)
    unit: str = ""
    """A suffix appended to a *published* number in this row's cells (e.g. ``"%"``
    for a rate), so the figure reads unambiguously even outside its column header.
    Never applied to a withheld or not-reported cell, which carry no digit at all.
    """


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _cde(value: str, locale: Locale) -> str:
    """CDE-published text, marked with the language CDE published it in.

    School, district, county, and city names exist in English only in the source
    files. Marking them keeps a Spanish screen reader from reading English words
    with Spanish phonemes (WCAG 2.2 SC 3.1.2). On an English page the attribute
    would be redundant, so it is not emitted.
    """
    lang = cde_text_lang(locale)
    if lang is None:
        return _esc(value)
    return f'<span lang="{lang}">{_esc(value)}</span>'


def _measure_cell(
    measure: Measure, locale: Locale, scope: str = "school", *, unit: str = ""
) -> str:
    """One value, in whichever of the four states it is actually in.

    ``scope`` says whose figure this is: ``school``, ``district`` or ``state``. It
    is emitted as a class so the page can hold the school's own figure forward and
    let the context recede, and so a test can ask what this school published
    without a district's number answering.

    ``unit`` is appended after a *published* number only (e.g. ``"%"``), so the
    figure is unambiguous read aloud out of table-header context. A withheld or
    not-reported cell carries no digit and so never carries a unit either.
    """
    cell = f'<td class="m c-{scope}'
    if measure.status is MeasureStatus.REPORTED:
        digits = _esc(format_number(measure.number())) + _esc(unit)
        number = f'<span class="num">{digits}</span>'
        if measure.is_zero:
            label = _esc(text(locale, "state_zero_label"))
            return f'{cell} m-zero">{number} <span class="state">{label}</span></td>'
        return f'{cell} m-number">{number}</td>'
    if measure.status is MeasureStatus.SUPPRESSED:
        label = _esc(text(locale, "state_withheld_label"))
        return f'{cell} m-withheld"><span class="state">{label}</span></td>'
    label = _esc(text(locale, "state_nothing_label"))
    return f'{cell} m-nothing"><span class="state">{label}</span></td>'


def _measure_table(
    *,
    locale: Locale,
    caption: str,
    row_header: str,
    rows: list[Row],
) -> str:
    """A measure table: one row per figure, this school beside the coverage tally.

    Wrapped in a named, focusable ``section`` because the table can overflow a
    narrow screen, and a scrollable box that cannot be reached from the keyboard is
    a WCAG 2.2 SC 2.1.1 failure. A ``section`` with an accessible name is a region
    landmark natively, so the wrapper needs no ARIA role of its own.
    """
    head = "".join(
        f'<th scope="col" class="count">{_esc(text(locale, key))}</th>'
        for key in ("col_publishing", "col_withholding", "col_nothing")
    )
    body: list[str] = []
    for row in rows:
        counts = "".join(
            f'<td class="count">{_esc(format_number(row.counts[status]))}</td>'
            for status in ("reported", "suppressed", "not_reported")
        )
        context = _measure_cell(
            row.district, locale, "district", unit=row.unit
        ) + _measure_cell(row.state, locale, "state", unit=row.unit)
        body.append(
            f'<tr><th scope="row">{row.label}</th>'
            f"{_measure_cell(row.measure, locale, unit=row.unit)}"
            f"{context}{counts}</tr>"
        )
    rows_html = "\n".join(body)
    return (
        f'<section class="scroll" tabindex="0" aria-label="{_esc(caption)}">\n'
        "<table>\n"
        f"<caption>{_esc(caption)}</caption>\n"
        "<thead><tr>"
        f'<th scope="col">{_esc(row_header)}</th>'
        f'<th scope="col">{_esc(text(locale, "col_this_school"))}</th>'
        f'<th scope="col">{_esc(text(locale, "col_district"))}</th>'
        f'<th scope="col">{_esc(text(locale, "col_state"))}</th>'
        f"{head}</tr></thead>\n"
        f"<tbody>\n{rows_html}\n</tbody>\n"
        "</table>\n"
        "</section>"
    )


def _section(anchor: str, heading: str, body: str) -> str:
    return (
        f'<section aria-labelledby="{anchor}">\n'
        f'<h2 id="{anchor}">{_esc(heading)}</h2>\n'
        f"{body}\n"
        "</section>"
    )


def _identity(profile: SchoolProfile, locale: Locale) -> str:
    school = profile.school
    type_key = "identity_type_charter" if school.charter else "identity_type_district"
    pairs: list[tuple[str, str]] = [
        ("identity_district", _cde(school.district, locale)),
        ("identity_city", _cde(school.city, locale)),
        ("identity_county", _cde(school.county, locale)),
        ("identity_grades", _esc(school.grades_served)),
        ("identity_type", _esc(text(locale, type_key))),
        ("identity_cds", _esc(school.cds_code)),
    ]
    items = "\n".join(
        f"<dt>{_esc(text(locale, key))}</dt><dd>{value}</dd>"
        for key, value in pairs
        if value
    )
    return f'<dl class="identity">\n{items}\n</dl>'


def _states_legend(locale: Locale) -> str:
    entries = (
        ("s-number", "state_number_label", "state_number_body"),
        ("s-zero", "state_zero_label", "state_zero_body"),
        ("s-withheld", "state_withheld_label", "state_withheld_body"),
        ("s-nothing", "state_nothing_label", "state_nothing_body"),
    )
    items = "\n".join(
        f'<dt class="{css}">{_esc(text(locale, label))}</dt>'
        f"<dd>{_esc(text(locale, body))}</dd>"
        for css, label, body in entries
    )
    return f'<dl class="states">\n{items}\n</dl>'


def _how_to_read(locale: Locale) -> str:
    return _section(
        "how-to-read",
        text(locale, "how_to_read_heading"),
        f"<p>{_esc(text(locale, 'no_ranking_body'))}</p>\n"
        f"<p>{_esc(text(locale, 'context_body'))}</p>\n"
        f"<p>{_esc(text(locale, 'states_intro'))}</p>\n"
        f"<h3>{_esc(text(locale, 'states_heading'))}</h3>\n"
        f"{_states_legend(locale)}",
    )


def _coverage_note(locale: Locale, cover: SiteCoverage) -> str:
    note = text(locale, "coverage_note").format(
        schools=format_number(cover.schools),
    )
    return f'<p class="coverage-note">{_esc(note)}</p>'


def _by_year_table(
    *,
    locale: Locale,
    profile: SchoolProfile,
    figure: str,
    year: str,
    current: tuple[Measure, Measure, Measure],
    priors: tuple[PriorYear, ...],
    unit: str = "",
) -> str:
    """One total figure across years, each row copied from that year's file (#83).

    No change, arrow or average: the page states what each file says (ADR 0002).
    Empty, and so absent from the page, when the build was given no prior file.
    """
    if not priors:
        return ""
    cds = profile.school.cds_code
    rows = [(year, current)] + [
        (p.academic_year, (p.school(cds), p.district(cds), p.state)) for p in priors
    ]
    body = "\n".join(
        f'<tr><th scope="row">{_esc(row_year)}</th>'
        + "".join(
            _measure_cell(measure, locale, scope, unit=unit)
            for measure, scope in zip(
                cells, ("school", "district", "state"), strict=True
            )
        )
        + "</tr>"
        for row_year, cells in rows
    )
    caption = text(locale, "caption_by_year").format(
        figure=figure, school=profile.school.name
    )
    head = "".join(
        f'<th scope="col">{_esc(text(locale, key))}</th>'
        for key in ("col_year", "col_this_school", "col_district", "col_state")
    )
    return (
        f"\n<p>{_esc(text(locale, 'history_note'))}</p>\n"
        f'<section class="scroll" tabindex="0" aria-label="{_esc(caption)}">\n'
        "<table>\n"
        f"<caption>{_esc(caption)}</caption>\n"
        f"<thead><tr>{head}</tr></thead>\n"
        f"<tbody>\n{body}\n</tbody>\n"
        "</table>\n"
        "</section>"
    )


def _students_section(
    profile: SchoolProfile,
    locale: Locale,
    cover: SiteCoverage,
    district: AggregateFigures,
    state: AggregateFigures,
    priors: tuple[PriorYear, ...] = (),
) -> str:
    caption = text(locale, "caption_total").format(
        school=profile.school.name, year=profile.academic_year
    )
    table = _measure_table(
        locale=locale,
        caption=caption,
        row_header=text(locale, "col_figure"),
        rows=[
            Row(
                label=_esc(category_name(locale, TOTAL_CATEGORY)),
                measure=profile.total_enrollment,
                counts=cover.total_enrollment,
                district=district.total,
                state=state.total,
            )
        ],
    )
    return _section(
        "students",
        text(locale, "students_heading"),
        f"{table}"
        + _by_year_table(
            locale=locale,
            profile=profile,
            figure=category_name(locale, TOTAL_CATEGORY),
            year=profile.academic_year,
            current=(profile.total_enrollment, district.total, state.total),
            priors=priors,
        )
        + f"\n{_coverage_note(locale, cover)}",
    )


def _grades_section(
    profile: SchoolProfile,
    locale: Locale,
    cover: SiteCoverage,
    district: AggregateFigures,
    state: AggregateFigures,
) -> str:
    caption = text(locale, "caption_grades").format(
        school=profile.school.name, year=profile.academic_year
    )
    table = _measure_table(
        locale=locale,
        caption=caption,
        row_header=text(locale, "col_grade"),
        rows=[
            Row(
                label=_esc(grade_name(locale, grade)),
                measure=profile.grades[grade],
                counts=cover.grades[grade],
                district=district.grade(grade),
                state=state.grade(grade),
            )
            for grade in GRADE_COLUMNS
        ],
    )
    return _section("grades", text(locale, "grades_heading"), table)


def _groups_section(
    profile: SchoolProfile,
    locale: Locale,
    cover: SiteCoverage,
    district: AggregateFigures,
    state: AggregateFigures,
) -> str:
    blocks: list[str] = [f"<p>{_esc(text(locale, 'groups_intro'))}</p>"]
    for family, codes in SUBGROUP_FAMILIES.items():
        caption = text(locale, "caption_groups").format(
            family=family_name(locale, family),
            school=profile.school.name,
            year=profile.academic_year,
        )
        table = _measure_table(
            locale=locale,
            caption=caption,
            row_header=text(locale, "col_group"),
            rows=[
                Row(
                    label=_esc(category_name(locale, code)),
                    measure=profile.subgroups[code],
                    counts=cover.subgroups[code],
                    district=district.subgroup(code),
                    state=state.subgroup(code),
                )
                for code in codes
            ],
        )
        blocks.append(f"<h3>{_esc(family_name(locale, family))}</h3>\n{table}")
    return _section("groups", text(locale, "groups_heading"), "\n".join(blocks))


def _absenteeism_section(
    profile: SchoolProfile,
    locale: Locale,
    cover: SiteCoverage,
    district: AbsenteeismAggregate,
    state: AbsenteeismAggregate,
    priors: tuple[PriorYear, ...] = (),
) -> str:
    """The first masked-heavy measure this project publishes end to end (M3).

    Structured exactly like :func:`_students_section` and :func:`_groups_section`:
    a total row, then one table per rendered subgroup family, each cell in the
    same four states as every other measure on this page, with the same district
    and statewide context and the same coverage tally. The only difference is the
    unit -- a rate, not a count -- carried by :attr:`Row.unit` rather than by any
    special-cased rendering path.
    """
    # This section's own year, never the enrollment year: D3 and D2 report on
    # different cycles (docs/ROADMAP.md), and a caption that borrowed D2's year
    # would mislabel the data below it exactly as the code that once let one
    # source's academic year print over another's numbers.
    year = cover.absenteeism_academic_year or profile.academic_year
    total_caption = text(locale, "caption_absenteeism_total").format(
        school=profile.school.name, year=year
    )
    total_table = _measure_table(
        locale=locale,
        caption=total_caption,
        row_header=text(locale, "col_figure"),
        rows=[
            Row(
                label=_esc(absenteeism_category_name(locale, TOTAL_CATEGORY)),
                measure=profile.chronic_absenteeism_rate,
                counts=cover.absenteeism_total,
                district=district.category(TOTAL_CATEGORY),
                state=state.category(TOTAL_CATEGORY),
                unit="%",
            )
        ],
    )
    blocks: list[str] = [
        f"<p>{_esc(text(locale, 'absenteeism_intro'))}</p>",
        total_table
        + _by_year_table(
            locale=locale,
            profile=profile,
            figure=absenteeism_category_name(locale, TOTAL_CATEGORY),
            year=year,
            current=(
                profile.chronic_absenteeism_rate,
                district.category(TOTAL_CATEGORY),
                state.category(TOTAL_CATEGORY),
            ),
            priors=priors,
            unit="%",
        ),
    ]
    for family, codes in ABSENTEEISM_SUBGROUP_FAMILIES.items():
        caption = text(locale, "caption_absenteeism_groups").format(
            family=family_name(locale, family),
            school=profile.school.name,
            year=year,
        )
        table = _measure_table(
            locale=locale,
            caption=caption,
            row_header=text(locale, "col_group"),
            rows=[
                Row(
                    label=_esc(absenteeism_category_name(locale, code)),
                    measure=profile.chronic_absenteeism_subgroups[code],
                    counts=cover.absenteeism_subgroups[code],
                    district=district.category(code),
                    state=state.category(code),
                    unit="%",
                )
                for code in codes
            ],
        )
        blocks.append(f"<h3>{_esc(family_name(locale, family))}</h3>\n{table}")
    return _section(
        "absenteeism", text(locale, "absenteeism_heading"), "\n".join(blocks)
    )


def _assignments_section(
    profile: SchoolProfile,
    locale: Locale,
    cover: SiteCoverage,
    district: AssignmentAggregate,
    state: AssignmentAggregate,
    priors: tuple[PriorYear, ...] = (),
) -> str:
    """Teacher assignment monitoring (D5, ADR 0005), on this school's own terms.

    Structured exactly like the sections above it: a total, then a table per
    figure family, every cell in the same four states, the same district and
    statewide columns read from CDE's own aggregate rows, and the same coverage
    tally. Two things are specific to this measure and both are decisions ADR
    0005 records rather than rendering choices made here.

    *Counts and shares are separate tables, and both are copied.* CDE publishes
    an FTE count and a percent for each outcome. This module reads both and
    divides neither, so a school whose percent cell is withheld shows a withheld
    share even where its count is visible.

    *All seven outcomes, never one of them.* There is no headline "share on a
    clear credential" here, because one number standing for seven is the
    compression ADR 0002 refuses and the most sortable thing the file contains.
    """
    # D5 reports on its own cycle (2023-24 in the acquired file, against D2's
    # 2025-26 and D3's 2024-25), so the captions below name this section's own
    # year. Three sources, three calendars, and no caption borrowing another's.
    year = cover.assignments_academic_year or profile.academic_year
    total_table = _measure_table(
        locale=locale,
        caption=text(locale, "caption_assignments_total").format(
            school=profile.school.name, year=year
        ),
        row_header=text(locale, "col_figure"),
        rows=[
            Row(
                label=_esc(text(locale, "assignments_total_label")),
                measure=assignment_total(profile),
                counts=cover.assignments_total,
                district=district.total,
                state=state.total,
            )
        ],
    )
    blocks: list[str] = [
        f"<p>{_esc(text(locale, 'assignments_intro'))}</p>",
        total_table
        + _by_year_table(
            locale=locale,
            profile=profile,
            figure=text(locale, "assignments_total_label"),
            year=year,
            current=(assignment_total(profile), district.total, state.total),
            priors=priors,
        ),
    ]
    for caption_key, percent in (
        ("caption_assignments_counts", False),
        ("caption_assignments_shares", True),
    ):
        table = _measure_table(
            locale=locale,
            caption=text(locale, caption_key).format(
                school=profile.school.name, year=year
            ),
            row_header=text(locale, "col_outcome"),
            rows=[
                Row(
                    label=_esc(outcome_name(locale, outcome)),
                    measure=assignment_measure(profile, outcome, percent=percent),
                    counts=(
                        cover.assignment_percents[outcome]
                        if percent
                        else cover.assignment_counts[outcome]
                    ),
                    district=(
                        district.percent(outcome)
                        if percent
                        else district.count(outcome)
                    ),
                    state=state.percent(outcome) if percent else state.count(outcome),
                    unit="%" if percent else "",
                )
                for outcome in OUTCOMES
            ],
        )
        blocks.append(table)
    return _section(
        "assignments", text(locale, "assignments_heading"), "\n".join(blocks)
    )


def _coverage_section(locale: Locale, cover: SiteCoverage) -> str:
    pairs = [
        ("coverage_schools", cover.schools),
        ("coverage_total_published", cover.total_enrollment["reported"]),
        ("coverage_total_withheld", cover.total_enrollment["suppressed"]),
        ("coverage_total_nothing", cover.total_enrollment["not_reported"]),
        ("coverage_unjoined", cover.unjoined_school_totals),
    ]
    if cover.absenteeism_supplied:
        pairs.extend(
            [
                (
                    "coverage_absenteeism_published",
                    cover.absenteeism_total["reported"],
                ),
                (
                    "coverage_absenteeism_withheld",
                    cover.absenteeism_total["suppressed"],
                ),
                (
                    "coverage_absenteeism_nothing",
                    cover.absenteeism_total["not_reported"],
                ),
            ]
        )
    if cover.assignments_supplied:
        pairs.extend(
            [
                (
                    "coverage_assignments_published",
                    cover.assignments_total["reported"],
                ),
                (
                    "coverage_assignments_withheld",
                    cover.assignments_total["suppressed"],
                ),
                (
                    "coverage_assignments_nothing",
                    cover.assignments_total["not_reported"],
                ),
            ]
        )
    items = "\n".join(
        f"<dt>{_esc(text(locale, key))}</dt>"
        f'<dd class="count">{_esc(format_number(value))}</dd>'
        for key, value in pairs
    )
    return _section(
        "coverage",
        text(locale, "coverage_heading"),
        f"<p>{_esc(text(locale, 'coverage_body'))}</p>\n"
        f'<dl class="identity">\n{items}\n</dl>',
    )


def _not_yet_section(
    locale: Locale, *, assignments_supplied: bool, absenteeism_supplied: bool
) -> str:
    """What this build does not have, said in words rather than left blank.

    A source the build was not given gets a paragraph here instead of an empty
    table, because an absent section reads as a measure that does not exist. D5
    joined D3 in being conditional when ADR 0005 made it publishable: before
    that its paragraph was unconditional, since no build could be handed the
    file at all.
    """
    keys: list[str] = []
    if not assignments_supplied:
        keys.append("not_yet_assignments")
    if not absenteeism_supplied:
        keys.append("not_yet_absenteeism")
    keys.append("not_yet_measures")
    body = "\n".join(f"<p>{_esc(text(locale, key))}</p>" for key in keys)
    return _section("not-yet", text(locale, "not_yet_heading"), body)


def _source_entry(source: SourceRef, locale: Locale) -> str:
    name = text(locale, f"source_{source.key}_name")
    title = text(locale, f"source_{source.key}_title")
    parts = [f"{_esc(text(locale, 'source_file'))}: {_esc(source.file_name)}"]
    if source.academic_year:
        parts.append(
            f"{_esc(text(locale, 'source_year'))}: {_esc(source.academic_year)}"
        )
    if source.access_date is None:
        parts.append(_esc(text(locale, "source_fixture")))
    else:
        parts.append(
            f"{_esc(text(locale, 'source_downloaded'))}: {_esc(source.access_date)}"
        )
    link = f'<a href="{_esc(source.url)}">{_esc(text(locale, "source_page"))}</a>'
    return f"<dt>{_esc(name)}</dt>\n<dd>{_esc(title)}. {'. '.join(parts)}. {link}</dd>"


LINAGE_STATE_ORDER: tuple[str, ...] = ("published", "zero", "withheld", "missing")


def _cell_lineage_state(measure: Measure) -> str:
    """One measure's rendered cell-state bucket for inline provenance inspection."""
    if measure.status is MeasureStatus.REPORTED:
        return "zero" if measure.is_zero else "published"
    if measure.status is MeasureStatus.SUPPRESSED:
        return "withheld"
    return "missing"


def _lineage_extract_item(
    extract_label: str,
    pairs: list[tuple[str, Measure]],
    locale: Locale,
) -> str:
    buckets: dict[str, list[str]] = {state: [] for state in LINAGE_STATE_ORDER}
    for code, measure in pairs:
        buckets[_cell_lineage_state(measure)].append(code)
    parts = [
        f"{_esc(text(locale, f'lineage_state_{state}'))} "
        f"({format_number(len(codes))}): <code>{_esc(', '.join(codes))}</code>"
        for state in LINAGE_STATE_ORDER
        if (codes := buckets[state])
    ]
    return f"<li><strong>{_esc(extract_label)}</strong>: {'; '.join(parts)}.</li>"


def _lineage_details(
    profile: SchoolProfile,
    cover: SiteCoverage,
    locale: Locale,
    history: History,
) -> str:
    """Expandable zero-JS cell-state and CDE source lineage inspector."""
    cds = profile.school.cds_code
    summary = text(locale, "lineage_summary").format(cds=cds)
    spine = _esc(text(locale, "lineage_spine")).replace(
        "{cds}", f"<code>{_esc(cds)}</code>"
    )
    enrollment_pairs: list[tuple[str, Measure]] = [
        (TOTAL_CATEGORY, profile.total_enrollment),
        *((grade, profile.grades[grade]) for grade in GRADE_COLUMNS),
        *(
            (code, profile.subgroups[code])
            for family in SUBGROUP_FAMILIES.values()
            for code in family
        ),
    ]
    items = [
        f"<li><strong>pubschls</strong>: {spine}.</li>",
        _lineage_extract_item(
            f"cdenroll {profile.academic_year}", enrollment_pairs, locale
        ),
    ]
    if cover.absenteeism_supplied:
        absenteeism_year = cover.absenteeism_academic_year or profile.academic_year
        absenteeism_pairs: list[tuple[str, Measure]] = [
            (TOTAL_CATEGORY, profile.chronic_absenteeism_rate),
            *(
                (code, profile.chronic_absenteeism_subgroups[code])
                for family in ABSENTEEISM_SUBGROUP_FAMILIES.values()
                for code in family
            ),
        ]
        items.append(
            _lineage_extract_item(
                f"chronicabsenteeism {absenteeism_year}", absenteeism_pairs, locale
            )
        )
    if cover.assignments_supplied:
        assignments_year = cover.assignments_academic_year or profile.academic_year
        assignment_pairs: list[tuple[str, Measure]] = [
            ("total_assignments", assignment_total(profile)),
            *(
                (
                    f"{outcome}.count",
                    assignment_measure(profile, outcome, percent=False),
                )
                for outcome in OUTCOMES
            ),
            *(
                (
                    f"{outcome}.percent",
                    assignment_measure(profile, outcome, percent=True),
                )
                for outcome in OUTCOMES
            ),
        ]
        items.append(
            _lineage_extract_item(f"tamo {assignments_year}", assignment_pairs, locale)
        )
    for extract, code, priors in (
        ("cdenroll", TOTAL_CATEGORY, history.enrollment),
        ("chronicabsenteeism", TOTAL_CATEGORY, history.absenteeism),
        ("tamo", "total_assignments", history.assignments),
    ):
        items.extend(
            _lineage_extract_item(
                f"{extract} {p.academic_year}", [(code, p.school(cds))], locale
            )
            for p in priors
        )
    items_html = "\n".join(items)
    return (
        '<details class="lineage">\n'
        f"<summary>{_esc(summary)}</summary>\n"
        f"<p>{_esc(text(locale, 'lineage_intro'))}</p>\n"
        f"<ul>\n{items_html}\n</ul>\n"
        "</details>"
    )


def _sources_section(
    sources: tuple[SourceRef, ...],
    locale: Locale,
    *,
    profile: SchoolProfile,
    cover: SiteCoverage,
    history: History,
) -> str:
    entries = "\n".join(_source_entry(source, locale) for source in sources)
    return _section(
        "sources",
        text(locale, "sources_heading"),
        f"<p>{_esc(text(locale, 'sources_body'))}</p>\n"
        f'<dl class="sources">\n{entries}\n</dl>\n'
        f"{_lineage_details(profile, cover, locale, history)}",
    )


def _fixture_banner(locale: Locale) -> str:
    return (
        '<div class="note">\n'
        f'<p><span class="note-title">{_esc(text(locale, "fixture_banner_title"))}</span> '
        f"{_esc(text(locale, 'fixture_banner_body'))}</p>\n"
        "</div>"
    )


def page_name(cds_code: str, locale: Locale) -> str:
    """The file one school's page lands in, for one locale."""
    return f"{cds_code}.{locale}.html"


#: The territory forms of the two locales this site renders. ``lang`` and
#: ``hreflang`` take the bare code the pages already use; ``og:locale`` is
#: defined against a language_TERRITORY form, so it needs its own map. Neither
#: is user-visible text, so neither belongs in ``i18n.py``.
OG_LOCALES: dict[Locale, str] = {"en": "en_US", "es": "es_ES"}


def canonical_url(site_url: str, path: str) -> str:
    """The absolute address of one published file, for a canonical or a sitemap.

    ``site_url`` is an origin with no trailing slash (``site.py`` normalizes it);
    ``path`` is a published file name relative to the site root. The root page is
    addressed as the bare origin with a trailing slash, because that is the
    address a reader is given and the address the server answers on; a canonical
    naming ``index.html`` would publish a second address for the same page.
    """
    if path in ("", "index.html"):
        return f"{site_url}/"
    return f"{site_url}/{path}"


def social_card_name(locale: Locale) -> str:
    """The preview card published for one locale.

    There are two files, not one, for the reason there are two of every page:
    Spanish here is a launch requirement rather than a translation phase, and a
    card is the only surface a reader sees before deciding whether to open the
    page. An English card above a Spanish page would be the first thing a
    Spanish-reading family is shown, and it would tell them this site is not
    quite for them.
    """
    return f"social-card.{locale}.png"


def social_card_alt(locale: Locale) -> str:
    """What the card says, for a client that announces the alt text instead.

    Composed from the strings already on the card rather than written again, so
    there is nothing here for a translator to keep in sync and nothing to drift.
    """
    return (
        f"{text(locale, 'site_name')}: {text(locale, 'site_tagline')} "
        f"{text(locale, 'footer_no_ranking')}"
    )


def _social_meta(
    *, title: str, description: str, url: str, locale: Locale, image: str
) -> str:
    """The OpenGraph and Twitter tags shared by every indexable page.

    The title and description are the page's own, not a second set written for a
    social card: a card saying something the page does not is a claim this
    project has no basis for. The card image is held to the same rule -- it is
    drawn from ``i18n.py`` by ``tools/make_social_card.py``, so it can only ever
    repeat the site's own name, tagline and no-ranking rule.

    ``image`` is absolute, and it is the only URL here that has to be for a
    reason other than tidiness: a crawler reads ``og:image`` with no document to
    resolve it against, so a relative value yields no card at all, silently, and
    the only symptom is a bare link in somebody else's window. ``site.py`` builds
    it with ``canonical_url`` and copies the file it names into the output, so
    the tag cannot name a file the build did not publish. That was the objection
    to ``og:image`` recorded here until now -- the site shipped no image asset,
    and a tag naming a missing file is worse than no tag. It is answered by
    publishing the file, not by dropping the requirement.
    """
    other = OTHER_LOCALE[locale]
    return "\n".join(
        (
            '<meta property="og:type" content="website">',
            f'<meta property="og:site_name" content="{_esc(text(locale, "site_name"))}">',
            f'<meta property="og:locale" content="{OG_LOCALES[locale]}">',
            f'<meta property="og:locale:alternate" content="{OG_LOCALES[other]}">',
            f'<meta property="og:title" content="{_esc(title)}">',
            f'<meta property="og:description" content="{_esc(description)}">',
            f'<meta property="og:url" content="{_esc(url)}">',
            f'<meta property="og:image" content="{_esc(image)}">',
            f'<meta property="og:image:alt" content="{_esc(social_card_alt(locale))}">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{_esc(title)}">',
            f'<meta name="twitter:description" content="{_esc(description)}">',
            f'<meta name="twitter:image" content="{_esc(image)}">',
        )
    )


def school_title(profile: SchoolProfile, locale: Locale) -> str:
    """A school page's title, before the site name: name, city, year (ADR 0006).

    Many California schools share a name, so the title says where the school is
    and what the page holds. A directory row with no city (CDE's "No Data") keeps
    the wording the page carried before, rather than a title with a hole in it.
    """
    school = profile.school
    if school.city:
        return text(locale, "page_title_with_city").format(
            school=school.name, city=school.city, year=profile.academic_year
        )
    return text(locale, "page_title").format(
        school=school.name, year=profile.academic_year
    )


def school_description(profile: SchoolProfile, locale: Locale) -> str:
    """A school page's meta description (ADR 0006), with the same fallback."""
    school = profile.school
    if school.city and school.county:
        return text(locale, "meta_description_with_city").format(
            school=school.name,
            city=school.city,
            county=school.county,
            year=profile.academic_year,
        )
    return text(locale, "meta_description").format(
        school=school.name, district=school.district
    )


def hreflang_links(pages: dict[Locale, str], site_url: str | None) -> str:
    """The ``<link rel="alternate" hreflang>`` lines for one page's language pair.

    ``pages`` maps each locale to its published file name, this page's own locale
    first. Search engines ignore hreflang that is not a fully qualified URL, so a
    hosted build (``site_url`` given) writes absolute addresses and an
    ``x-default`` naming the English page. A build given no origin claims no
    address, so it keeps the sibling file names it always wrote and no
    ``x-default`` (ADR 0006).
    """
    if site_url is None:
        return "\n".join(
            f'<link rel="alternate" hreflang="{loc}" href="{_esc(name)}">'
            for loc, name in pages.items()
        )
    lines = [
        f'<link rel="alternate" hreflang="{loc}" '
        f'href="{_esc(canonical_url(site_url, name))}">'
        for loc, name in pages.items()
    ]
    lines.append(
        '<link rel="alternate" hreflang="x-default" '
        f'href="{_esc(canonical_url(site_url, pages["en"]))}">'
    )
    return "\n".join(lines)


def _head(
    profile: SchoolProfile,
    locale: Locale,
    title: str,
    site_url: str | None = None,
) -> str:
    school = profile.school
    description = school_description(profile, locale)
    alternates = hreflang_links(
        {
            other: page_name(school.cds_code, other)
            for other in (locale, OTHER_LOCALE[locale])
        },
        site_url,
    )
    if site_url is None:
        addressed = ""
    else:
        url = canonical_url(site_url, page_name(school.cds_code, locale))
        addressed = (
            f'<link rel="canonical" href="{_esc(url)}">\n'
            + _social_meta(
                title=title,
                description=description,
                url=url,
                locale=locale,
                image=canonical_url(site_url, social_card_name(locale)),
            )
            + "\n"
        )
    return (
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title)}</title>\n"
        f'<meta name="description" content="{_esc(description)}">\n'
        f"{addressed}"
        f"{alternates}\n"
        f"{stylesheet_link()}\n"
        "</head>"
    )


def language_switch(locale: Locale, href: str) -> str:
    """The one link to this page in the other language, as a named ``nav``.

    Two phrases, in two languages, inside one link. The visible one is the other
    language's own name ("Español", "English"), which is how a reader who cannot
    read this page finds the way out of it, so the link carries that language.
    The hidden one tells a screen reader what the link does, in the language of
    the page it is on, so it is marked back: without its own ``lang`` it
    inherits the link's, and "Read this page in Spanish" is pronounced with
    Spanish phonemes (WCAG 2.2 SC 3.1.2). The name comes first, so the
    accessible name still starts with the words a sighted reader sees (SC
    2.5.3). ``tests/test_language_switch.py`` reads which words each ``lang``
    covers, on every page kind that carries this.
    """
    other = OTHER_LOCALE[locale]
    return (
        f'<nav aria-label="{_esc(text(locale, "language_nav"))}">\n'
        f'<a lang="{other}" hreflang="{other}" rel="alternate" href="{_esc(href)}">'
        f"{_esc(LOCALE_NAMES[other])}"
        f'<span class="vh" lang="{locale}"> '
        f"{_esc(text(locale, 'switch_language_hint'))}</span></a>\n"
        "</nav>"
    )


def _header(profile: SchoolProfile, locale: Locale) -> str:
    other = OTHER_LOCALE[locale]
    href = page_name(profile.school.cds_code, other)
    return (
        '<header class="site">\n'
        '<div class="wrap bar">\n'
        '<p class="brand">'
        f'<span class="brand-name">{_esc(text(locale, "site_name"))}</span>'
        f'<span class="brand-tag">{_esc(text(locale, "site_tagline"))}</span>'
        "</p>\n"
        f"{language_switch(locale, href)}\n"
        "</div>\n"
        "</header>"
    )


def _ask_link(locale: Locale, href: str) -> str:
    """The opt-in (ADR 0003): one plain link to the school's ask page.

    No script, no form, no request. The page it points at is the only page in
    the build that carries a script, and it makes no request until a question
    is submitted. A build not given an endpoint never calls this.
    """
    return f'<p class="ask"><a href="{_esc(href)}">{_esc(text(locale, "ask_link"))}</a></p>'


def render_school(
    profile: SchoolProfile,
    *,
    locale: Locale,
    cover: SiteCoverage,
    sources: tuple[SourceRef, ...],
    is_fixture: bool,
    context: EnrollmentContext | None = None,
    absenteeism_context: AbsenteeismContext | None = None,
    assignment_context: AssignmentContext | None = None,
    ask_href: str | None = None,
    site_url: str | None = None,
    history: History | None = None,
) -> str:
    """One school, one language, as a complete standalone HTML document.

    ``context`` carries CDE's own district and statewide enrollment rows.
    ``absenteeism_context`` and ``assignment_context`` carry the same for D3 and
    D5. When any of them is absent every context cell in that section renders as
    nothing published, which is the honest state for a build that did not load
    that aggregate, and never a zero. The chronic absenteeism and teaching
    assignment sections themselves only appear when
    ``cover.absenteeism_supplied`` and ``cover.assignments_supplied``: a build
    with no D3 or no D5 source says so in words in the "not yet" section instead
    of rendering an empty table.

    ``ask_href`` adds the one link to the school's ask page (ADR 0003). Left
    ``None``, the page is byte-identical to one rendered before that ADR.

    ``site_url`` is the origin the build will be served from. Given, the page
    gains a canonical address and the social tags derived from it; left ``None``,
    the page is byte-identical to one rendered before there was an origin to
    name, which is the honest output for a build nobody has said where to host.
    """
    history = history if history is not None else History()
    school = profile.school
    district = (
        context.for_district(school.cds_code)
        if context is not None
        else AggregateFigures(cds_code=school.cds_code)
    )
    state = context.state if context is not None else AggregateFigures(cds_code="")
    absenteeism_district = (
        absenteeism_context.for_district(school.cds_code)
        if absenteeism_context is not None
        else AbsenteeismAggregate(cds_code=school.cds_code)
    )
    absenteeism_state = (
        absenteeism_context.state
        if absenteeism_context is not None
        else AbsenteeismAggregate(cds_code="")
    )
    assignment_district = (
        assignment_context.for_district(school.cds_code)
        if assignment_context is not None
        else AssignmentAggregate(cds_code=school.cds_code)
    )
    assignment_state = (
        assignment_context.state
        if assignment_context is not None
        else AssignmentAggregate(cds_code="")
    )
    title = school_title(profile, locale) + " · " + text(locale, "site_name")
    body_parts = [
        f'<a class="skip-link" href="#main">{_esc(text(locale, "skip_to_content"))}</a>',
        _header(profile, locale),
        '<main id="main" class="wrap">',
        f'<p class="eyebrow">{_esc(text(locale, "eyebrow"))}</p>',
        f"<h1>{_cde(school.name, locale)}</h1>",
        *([_fixture_banner(locale)] if is_fixture else []),
        _identity(profile, locale),
        *([_ask_link(locale, ask_href)] if ask_href else []),
        _how_to_read(locale),
        _students_section(profile, locale, cover, district, state, history.enrollment),
        _grades_section(profile, locale, cover, district, state),
        _groups_section(profile, locale, cover, district, state),
        *(
            [
                _absenteeism_section(
                    profile,
                    locale,
                    cover,
                    absenteeism_district,
                    absenteeism_state,
                    history.absenteeism,
                )
            ]
            if cover.absenteeism_supplied
            else []
        ),
        *(
            [
                _assignments_section(
                    profile,
                    locale,
                    cover,
                    assignment_district,
                    assignment_state,
                    history.assignments,
                )
            ]
            if cover.assignments_supplied
            else []
        ),
        _coverage_section(locale, cover),
        _not_yet_section(
            locale,
            assignments_supplied=cover.assignments_supplied,
            absenteeism_supplied=cover.absenteeism_supplied,
        ),
        _sources_section(
            sources, locale, profile=profile, cover=cover, history=history
        ),
        "</main>",
        '<footer>\n<div class="wrap">\n'
        f"<p>{_esc(text(locale, 'footer_no_ranking'))}</p>\n"
        f"<p>{_esc(text(locale, 'footer_unaffiliated'))}</p>\n"
        "</div>\n</footer>",
    ]
    body = "\n".join(body_parts)
    return (
        "<!doctype html>\n"
        f'<html lang="{locale}">\n'
        f"{_head(profile, locale, title, site_url)}\n"
        "<body>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )
