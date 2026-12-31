"""The landing page: the site's front door, and the claims it is allowed to make.

A hosted site needs a root. The risk a root page carries is not a rendering bug,
it is a claim: a front door that says "California school data" over a list of
three schools tells a family the state is covered when it is not. So these tests
check the structure the accessibility gates assume, and then they check that the
page names both languages, carries the non-affiliation and no-ranking notices,
reaches nowhere, and states what has been published -- every active school, with
the count this build rendered, or "published so far" for a build of fewer
(ADR 0007).

It linked every published school directly until 2026-09-05. At 10,534 schools
that made the front door a wall of 21,069 names, so it lists counties now and
`browse.py` carries the district and school steps. The invariant did not move
with the markup: a school is published for a family only if that family can
reach it from the root, so it is walked here rather than pattern-matched --
index, county, district, school -- in both languages.

``--landing`` is off by default, and a build without it is byte-identical to one
from before this module existed; that is asserted here too, because the fixture
gates compare against exactly that.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

import pytest

from homeroom.i18n import LOCALE_NAMES, LOCALES, text
from homeroom.landing import render_landing
from homeroom.missing import MISSING_PAGE_NAME
from homeroom.profiles import assemble_profiles
from homeroom.render import REPOSITORY_URL, page_name
from homeroom.site import build_site
from tests.test_pages import (
    ABSENTEEISM,
    DIRECTORY,
    ENROLLMENT,
    FETCHING_ATTRIBUTES,
    LINK_RELATIONS,
    NUMBER,
    SCHOOLS,
    SUBRESOURCE_TAGS,
    assert_one_resolvable_stylesheet,
    parse,
    parse_markup,
)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("landing")
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
        landing=True,
    )
    return out


@pytest.fixture(scope="module")
def index(built: Path) -> Path:
    return built / "index.html"


def test_the_landing_page_is_written_only_when_it_is_asked_for(
    tmp_path: Path,
) -> None:
    """Off by default: a build without ``--landing`` has no root page at all."""
    without = tmp_path / "without"
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=without,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
    )
    assert not (without / "index.html").exists()


def test_a_landing_build_leaves_every_school_page_byte_identical(
    tmp_path: Path,
) -> None:
    """The front door must not change a single byte of a school page."""
    kwargs = dict(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
    )
    without = tmp_path / "without"
    with_landing = tmp_path / "with"
    build_site(out_dir=without, **kwargs)  # type: ignore[arg-type]
    build_site(out_dir=with_landing, landing=True, **kwargs)  # type: ignore[arg-type]
    for school_page in sorted(without.glob("*.html")):
        twin = with_landing / school_page.name
        assert twin.read_bytes() == school_page.read_bytes(), school_page.name


def test_the_landing_page_has_the_landmarks_and_head_a_reader_needs(
    index: Path,
) -> None:
    document = parse(index)
    assert document.title
    assert len(document.title) <= 110
    assert document.metas["charset"] == "utf-8"
    assert document.metas["viewport"].startswith("width=device-width")
    assert document.metas["description"]
    assert document.landmarks["main"] == 1
    assert document.landmarks["header"] == 1
    levels = [int(tag[1]) for tag, _ in document.headings]
    assert levels.count(1) == 1, levels
    assert levels[0] == 1, levels
    for previous, current in pairwise(levels):
        assert current - previous <= 1, levels
    assert document.ids.count("main") == 1
    assert len(document.ids) == len(set(document.ids))
    assert "#main" in document.hrefs


def test_the_landing_page_carries_both_languages_each_marked(index: Path) -> None:
    """Two sections, each with its own ``lang``, so a screen reader switches voice."""
    markup = index.read_text(encoding="utf-8")
    for locale in LOCALES:
        assert f'<section lang="{locale}"' in markup, locale
        status = text(locale, "landing_status").format(count=len(SCHOOLS))
        assert status in markup, locale
        assert text(locale, "landing_counties_heading") in markup, locale


def test_the_front_door_has_a_way_to_its_spanish_half_from_the_header(
    index: Path,
) -> None:
    """PROPOSED wording (2026-11-17 sweep): the word "Español" on the front door.

    The Spanish half of this page starts after the whole English half: 58
    county links, the notices and the analytics paragraphs, which is about two
    screens down and 60 Tab stops in. Every other page offers the other
    language from its header; this one offered nothing, because the other
    language is the same page. The header now carries a link to the Spanish
    section's own heading, named in Spanish and marked as Spanish, in the same
    place the other pages put their language link.
    """
    markup = index.read_text(encoding="utf-8")
    header = markup[markup.index('<header class="site">') : markup.index("</header>")]
    links = re.findall(r"<a\b([^>]*)>(.*?)</a>", header, re.S)
    assert len(links) == 1, links
    attributes, label = links[0]
    assert label == LOCALE_NAMES["es"]
    assert 'lang="es"' in attributes
    assert 'href="#h-es"' in attributes
    # One in-page link is not a navigation region; the header stays as it was
    # for a landmark list, which is also what the published tree carries.
    assert "<nav" not in header
    # The link lands on the Spanish section's heading, and only one thing is it.
    assert markup.count('id="h-es"') == 1
    section = markup[markup.index('<section lang="es"') :]
    assert section.index('id="h-es"') < section.index("</section>")
    # It is the first thing after the skip link, so it is two Tab presses in.
    document = parse(index)
    assert document.hrefs[:2] == ["#main", "#h-es"], document.hrefs[:3]


def reachable_schools(built: Path, locale: str) -> set[str]:
    """Every school page a reader can get to from the front door, in one locale.

    Walked rather than asserted against the markup, because the walk is the
    claim: three pages now stand between the root and a school, and a broken
    step anywhere in them takes a school off the site for a family without
    taking its file out of the build.
    """
    index = parse(built / "index.html")
    counties = [
        href
        for href in index.hrefs
        if href.startswith("county/") and href.endswith(f".{locale}.html")
    ]
    assert counties, f"the front door reaches no county in {locale}"
    reached: set[str] = set()
    for county_href in counties:
        county_page = built / county_href
        county = parse(county_page)
        districts = [h for h in county.hrefs if "district/" in h]
        assert districts, f"{county_href} reaches no district"
        for district_href in districts:
            district_page = (county_page.parent / district_href).resolve()
            for href in parse(district_page).hrefs:
                school = (district_page.parent / href).resolve()
                if school.parent == built and school.name.endswith(f".{locale}.html"):
                    reached.add(school.name)
    return reached


def test_every_published_school_is_reachable_from_the_front_door(built: Path) -> None:
    """Published and unreachable is not published, so the whole walk is checked."""
    for locale in LOCALES:
        assert reachable_schools(built, locale) == {
            page_name(cds, locale) for cds in SCHOOLS
        }, locale


def test_the_landing_page_links_nothing_it_did_not_publish(
    tmp_path: Path,
) -> None:
    """A link to a page this build did not write is a 404 with a school's name on it."""
    out = tmp_path / "one"
    only = SCHOOLS[0]
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        absenteeism=ABSENTEEISM,
        cds_codes=(only,),
        landing=True,
    )
    for locale in LOCALES:
        assert reachable_schools(out, locale) == {page_name(only, locale)}, locale
    written = {p.name for p in out.glob("*.html")}
    for locale in LOCALES:
        assert page_name(only, locale) in written


def test_the_landing_page_carries_the_two_notices_every_page_carries(
    index: Path,
) -> None:
    markup = index.read_text(encoding="utf-8")
    for locale in LOCALES:
        assert text(locale, "footer_unaffiliated") in markup, locale
        assert text(locale, "footer_no_ranking") in markup, locale


def test_the_landing_page_carries_no_script_and_reaches_nowhere(
    built: Path, index: Path
) -> None:
    """The front door reaches exactly one file, and this build wrote it.

    It stopped carrying its stylesheet inline on 2026-09-07. What replaced the
    "exactly one `<style>`" assertion is stricter about the thing that matters:
    the one resource this page names has to resolve to a file in the tree, so a
    front door pointing at a stylesheet that is not published fails here rather
    than rendering unstyled for every reader who arrives first at the site.
    """
    source = index.read_text(encoding="utf-8")
    document = parse_markup(source)
    assert not [tag for tag, _ in document.elements if tag == "style"]
    assert_one_resolvable_stylesheet(built, index, document)
    for tag, attr in document.elements:
        assert tag not in SUBRESOURCE_TAGS, tag
        for name in attr:
            assert name not in FETCHING_ATTRIBUTES, (tag, name)
            assert not name.startswith("on"), (tag, name)
        if tag == "link":
            assert attr.get("rel") in LINK_RELATIONS, attr
    for smell in ("@import", "url(", "javascript:", "<script"):
        assert smell not in source.lower(), smell


def test_the_landing_page_publishes_no_figure(index: Path) -> None:
    """The front door lists counties; it carries no uncontextualized school figure.

    Every figure on this site sits beside its suppression state, its year, and its
    source. None of that fits in a list of links, so the list carries no digits at
    all rather than digits without their context.

    Two statewide blocks are allowed, and neither is about any individual school:
    the build's school-count status line (ADR 0007) and the statewide field-findings
    callout naming each CDE extract, academic year, and suppression count. Both are
    taken out by their exact reviewed strings, so a digit anywhere else on the page
    still fails.
    """
    body = parse(index).body_text
    for locale in LOCALES:
        status = text(locale, "landing_status").format(count=len(SCHOOLS))
        findings = text(locale, "landing_findings_body")
        assert status in body, locale
        assert findings in body, locale
        body = body.replace(status, "").replace(findings, "")
    assert not NUMBER.findall(body), body


def test_the_landing_page_carries_verified_bilingual_field_findings(
    index: Path,
) -> None:
    """Both locales carry the statewide field-findings callout matching the showcase."""
    from tests.test_suppression_claims import showcase_table

    rows = showcase_table()
    gx_total, _, gx_withheld, gx_pct = rows["GX"]
    ri_total, _, ri_withheld, ri_pct = rows["RI"]
    ta_total, ta_pub, ta_withheld, _ = rows["TA"]
    body = parse(index).body_text
    for locale in LOCALES:
        heading = text(locale, "landing_findings_heading")
        findings = text(locale, "landing_findings_body")
        assert heading in body, locale
        assert findings in body, locale
        for expected in (
            "10,534",
            "9,860",
            "674",
            f"{ta_pub:,}",
            f"{ta_withheld:,}",
            f"{10_534 - ta_total:,}",
            f"{gx_pct}%",
            f"{gx_withheld:,}",
            f"{gx_total:,}",
            f"{ri_pct}%",
            f"{ri_withheld:,}",
            f"{ri_total:,}",
            "779,516",
            "65,167",
            "134,755",
            "154,383",
        ):
            assert expected in findings, (locale, expected)


def test_a_fixture_landing_page_says_the_data_is_not_real(index: Path) -> None:
    markup = index.read_text(encoding="utf-8")
    assert text("en", "fixture_banner_title") in markup
    assert text("es", "fixture_banner_body") in markup


def test_an_acquired_landing_page_carries_no_fixture_banner() -> None:
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT)
    markup = render_landing(list(assembly.profiles), is_fixture=False)
    assert text("en", "fixture_banner_title") not in markup
    levels = [int(tag[1]) for tag, _ in parse_markup(markup).headings]
    assert levels.count(1) == 1, levels


def test_the_landing_page_is_deterministic() -> None:
    assembly = assemble_profiles(DIRECTORY, ENROLLMENT)
    profiles = list(assembly.profiles)
    first = render_landing(profiles, is_fixture=True)
    assert first == render_landing(profiles, is_fixture=True)


def test_the_front_door_links_the_repository_it_is_built_from(index: Path) -> None:
    """DISC-02: the one published page that says where this site's code lives.

    `DISCOVERY-AND-ADOPTION-STANDARD.md` §1 asks that the homepage named in the
    GitHub About link back to `github.com/<owner>/<repo>`, and its reasoning is
    the one that matters here: a site that neither links its repository nor
    carries the owner's name in its host cannot be told apart from an unrelated
    site. Measured on `origin/main` on 2026-09-13, `site/index.html` contained
    no occurrence of the string `github` at all.

    Both halves are asserted, and the second is the one that would rot quietly.
    The URL comes from `REPOSITORY_URL`, so a rename that moved the constant
    without moving this page fails here. The link *text* is asserted per locale
    from the same catalog the renderer reads, because a Spanish reader reaching
    an English label is how this site would first tell them it is not for them
    -- and a single shared label would pass a URL-only check for ever.
    """
    document = parse(index)
    assert REPOSITORY_URL in document.hrefs, document.hrefs
    markup = index.read_text(encoding="utf-8")
    for locale in LOCALES:
        expected = text(locale, "landing_source_link")
        assert f'<a href="{REPOSITORY_URL}">{expected}</a>' in markup, (
            locale,
            expected,
        )
        assert text(locale, "landing_source_body") in markup, locale


def test_no_school_page_gained_the_repository_link(built: Path) -> None:
    """It is the front door's line, and deliberately only the front door's.

    Not a style preference: `site/` is committed and republished by hand, the
    published tree is at 86.8% of the ceiling its deploy is subject to
    (`homeroom.publish_limits`, issue #82), and 21,069 school pages times two
    locales is the multiplier that turns any per-page addition into megabytes.
    This asserts the scope rather than leaving it to be re-litigated: if the
    link is ever wanted on every page, that is a size decision and this test is
    where it is recorded as having been taken.
    """
    school_pages = [
        p
        for p in built.glob("*.html")
        if p.name not in ("index.html", MISSING_PAGE_NAME)
    ]
    assert school_pages, "no school page was built, so this checked nothing"
    for page in school_pages:
        assert REPOSITORY_URL not in page.read_text(encoding="utf-8"), page.name
