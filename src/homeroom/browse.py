"""County and district pages: how a family reaches one school out of 10,534.

Until 2026-09-05 the site published one school and the front door listed it.
Publishing all 10,534 made that same front door a flat list of 21,069 links in
2.45MB of markup -- every school, twice, once per locale -- which is not a front
door but a wall of names. A reader looking for their own school had no way in
that was not scrolling, or their browser's find.

So the site is walked the way a family already knows where it lives: county,
then district, then school. Each step is its own page rather than a control the
reader operates, because these pages carry no script and are gated on carrying
none (ADR 0001; `test_no_school_page_carries_a_script_or_reaches_off_the_page`
covers the landing page by name). A filter box is the obvious answer and the one
thing this site cannot ship.

The hierarchy is the CDS code's own. A school's CDS is 14 digits: two of county,
five of district, seven of school, and `context.district_key` already reads the
first seven as the district a school belongs to. Nothing is invented here and no
name becomes a slug: the pages are addressed by the same digits the data joins
on, so two districts that share a name stay two districts.

Same rules as every other page: stdlib rendering, the one shared stylesheet, no
script, nothing fetched off this origin, deterministic output, both locales as
peers. These are the only pages that sit a directory below the site root, so
they are the only ones that reach the stylesheet as `../homeroom.css`; a prefix
that was right at the root and wrong here would leave 2,234 published pages
unstyled, which is what `tests/test_browse.py` resolves rather than matches.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from homeroom.i18n import OTHER_LOCALE, Locale, text
from homeroom.profiles import SchoolProfile
from homeroom.render import (
    _cde,
    _esc,
    _social_meta,
    canonical_url,
    hreflang_links,
    language_switch,
    page_name,
    social_card_name,
    stylesheet_link,
)

BROWSE_STYLE = """
.browse-list { padding-left: 1.3rem; }
.browse-list li { margin: 0 0 .5rem; }
.crumb { margin: 0 0 1rem; }
"""


def county_code(cds_code: str) -> str:
    """The two digits of a CDS code that name its county."""
    return cds_code[:2]


def district_code(cds_code: str) -> str:
    """The seven digits of a CDS code that name its district, county included."""
    return cds_code[:7]


def county_page_name(code: str, locale: Locale) -> str:
    """The file one county's page lands in, for one locale."""
    return f"county/{code}.{locale}.html"


def district_page_name(code: str, locale: Locale) -> str:
    """The file one district's page lands in, for one locale."""
    return f"district/{code}.{locale}.html"


def counties(profiles: list[SchoolProfile]) -> dict[str, str]:
    """County code to county name, ordered by code, for the given schools."""
    found: dict[str, str] = {}
    for profile in sorted(profiles, key=lambda p: p.school.cds_code):
        found.setdefault(county_code(profile.school.cds_code), profile.school.county)
    return found


def districts_in(
    profiles: list[SchoolProfile], code: str | None = None
) -> dict[str, str]:
    """District code to district name, ordered by code.

    ``code`` narrows to one county; left out, every district is returned.
    """
    found: dict[str, str] = {}
    for profile in sorted(profiles, key=lambda p: p.school.cds_code):
        cds = profile.school.cds_code
        if code is not None and county_code(cds) != code:
            continue
        found.setdefault(district_code(cds), profile.school.district)
    return found


def schools_in(profiles: list[SchoolProfile], code: str) -> list[SchoolProfile]:
    """The schools of one district, ordered by name then CDS code.

    Two schools in one district can share a name, so the code breaks the tie and
    the order is total: the same input always renders the same page.
    """
    return sorted(
        (p for p in profiles if district_code(p.school.cds_code) == code),
        key=lambda p: (p.school.name, p.school.cds_code),
    )


def _sibling(path: str, locale: Locale) -> str:
    """One browse page's file name in a given locale, as its neighbors see it.

    The browse pages sit in their own directory, so a language link between two
    of them is a bare file name rather than the `county/…` the sitemap needs.
    """
    return f"{path.rsplit('/', 1)[-1].rsplit('.', 2)[0]}.{locale}.html"


def _named(locale: Locale, key: str, **names: str) -> str:
    """A translated phrase with CDE's own names marked as English inside it.

    The phrase belongs to this locale; the names inside it are CDE's, published
    in English only. Marking the whole phrase instead of the name is one span
    written too wide, and it says the opposite of what `_cde` exists to say: it
    told a Spanish screen reader to read "Condado de Alameda" -- article,
    preposition and all -- with English phonemes, which is the WCAG 2.2 SC 3.1.2
    failure the marking is there to prevent. Published that way from the browse
    pages' first deploy on 2026-09-05 until this.

    The template is escaped first and the marked-up names go in after, so a name
    carrying an ampersand is escaped exactly once.
    """
    template = _esc(text(locale, key))
    return template.format(**{key: _cde(value, locale) for key, value in names.items()})


def _fixture_note(locale: Locale, is_fixture: bool) -> str:
    if not is_fixture:
        return ""
    return (
        '<div class="note">\n'
        f'<p><span class="note-title">{_esc(text(locale, "fixture_banner_title"))}</span> '
        f"{_esc(text(locale, 'fixture_banner_body'))}</p>\n</div>\n"
    )


def _shell(
    *,
    locale: Locale,
    title: str,
    heading: str,
    description: str,
    depth: str,
    crumb: str,
    listing: str,
    path: str,
    alternate: str,
    is_fixture: bool,
    site_url: str | None,
) -> str:
    """One browse page. ``depth`` is the relative prefix back to the site root.

    ``alternate`` is this page in the other language, as a sibling file name.
    Every school page carries that link and these did not, so a reader who
    reached a county in the wrong language had no way across but the URL bar --
    on a site where Spanish is a launch requirement rather than a later phase.
    """
    other = OTHER_LOCALE[locale]
    # Both languages' files, from the site root; hosted, they become absolute
    # hreflang addresses, and unhosted, the sibling names this page always wrote.
    pair = {loc: f"{path.rsplit('.', 2)[0]}.{loc}.html" for loc in (locale, other)}
    alternates = hreflang_links(
        pair
        if site_url is not None
        else {loc: _sibling(name, loc) for loc, name in pair.items()},
        site_url,
    )
    if site_url is None:
        addressed = ""
    else:
        url = canonical_url(site_url, path)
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
        "<!doctype html>\n"
        f'<html lang="{locale}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title)}</title>\n"
        f'<meta name="description" content="{_esc(description)}">\n'
        f"{alternates}\n"
        f"{addressed}"
        f"{stylesheet_link('../')}\n"
        "</head>\n"
        "<body>\n"
        f'<a class="skip-link" href="#main">{_esc(text(locale, "skip_to_content"))}</a>\n'
        '<header class="site">\n<div class="wrap bar">\n'
        '<p class="brand">'
        f'<span class="brand-name">{_esc(text(locale, "site_name"))}</span>'
        f'<span class="brand-tag">{_esc(text(locale, "site_tagline"))}</span>'
        "</p>\n"
        f"{language_switch(locale, alternate)}\n"
        "</div>\n</header>\n"
        '<main id="main" class="wrap">\n'
        f"{_fixture_note(locale, is_fixture)}"
        f'<p class="crumb">{crumb}</p>\n'
        f"<h1>{heading}</h1>\n"
        f"{listing}"
        f"<p>{_esc(text(locale, 'footer_no_ranking'))}</p>\n"
        f"<p>{_esc(text(locale, 'footer_unaffiliated'))}</p>\n"
        "</main>\n"
        "</body>\n"
        "</html>\n"
    )


def render_county(
    profiles: list[SchoolProfile],
    code: str,
    name: str,
    *,
    locale: Locale,
    is_fixture: bool,
    site_url: str | None = None,
) -> str:
    """One county's page: the districts in it that have a published school."""
    found = districts_in(profiles, code)
    items = "\n".join(
        f'<li><a href="../{_esc(district_page_name(dcode, locale))}">'
        f"{_cde(dname, locale)}</a></li>"
        for dcode, dname in found.items()
    )
    heading = _named(locale, "browse_county_heading", county=name)
    plain = text(locale, "browse_county_heading").format(county=name)
    return _shell(
        locale=locale,
        title=(
            text(locale, "browse_county_title").format(county=name)
            + f" · {text(locale, 'site_name')}"
        ),
        heading=heading,
        description=f"{plain}. {text(locale, 'site_tagline')}",
        depth="../",
        crumb=f'<a href="../index.html">{_esc(text(locale, "browse_all_counties"))}</a>',
        listing=(
            f"<h2>{_esc(text(locale, 'browse_districts_label'))}</h2>\n"
            f'<ul class="browse-list">\n{items}\n</ul>\n'
        ),
        path=county_page_name(code, locale),
        alternate=_sibling(county_page_name(code, locale), OTHER_LOCALE[locale]),
        is_fixture=is_fixture,
        site_url=site_url,
    )


def render_district(
    profiles: list[SchoolProfile],
    code: str,
    name: str,
    county_name: str,
    *,
    locale: Locale,
    is_fixture: bool,
    site_url: str | None = None,
) -> str:
    """One district's page: its published schools, each linked in this locale."""
    published = schools_in(profiles, code)
    items = "\n".join(
        f'<li><a href="../{_esc(page_name(p.school.cds_code, locale))}">'
        f"{_cde(p.school.name, locale)}</a></li>"
        for p in published
    )
    back = _named(locale, "browse_in_county", county=county_name)
    # Every school in one build carries the same academic year; the district page
    # names the year its schools' figures are for, and has no other source of one.
    years = {p.academic_year for p in published}
    if len(years) != 1:
        raise ValueError(f"district {code}: schools carry years {sorted(years)}")
    (year,) = years
    return _shell(
        locale=locale,
        title=(
            text(locale, "browse_district_title").format(
                district=name, county=county_name
            )
            + f" · {text(locale, 'site_name')}"
        ),
        heading=_cde(name, locale),
        description=text(locale, "browse_district_description").format(
            district=name, county=county_name, year=year
        ),
        depth="../",
        crumb=(
            f'<a href="../{_esc(county_page_name(county_code(code), locale))}">'
            f"{back}</a>"
        ),
        listing=(
            f"<h2>{_esc(text(locale, 'browse_schools_label'))}</h2>\n"
            f'<ul class="browse-list">\n{items}\n</ul>\n'
        ),
        path=district_page_name(code, locale),
        alternate=_sibling(district_page_name(code, locale), OTHER_LOCALE[locale]),
        is_fixture=is_fixture,
        site_url=site_url,
    )


# ---------------------------------------------------------------------------
# City and ZIP pages (#86): the same schools, grouped by the address CDE
# publishes. No distance, no map and no neighboring places: this build knows
# which schools share an address field and nothing more about where they are.
# ---------------------------------------------------------------------------

LOCATION_KINDS = ("city", "zip")

INDEX = "index"
NOT_PUBLISHED = "not-published"

#: CDE's virtual-instruction codes worth saying beside an address: a school with
#: no building, or one that teaches mostly online (corpus/fspubschls.txt).
VIRTUAL_NOTES = {"F": "location_virtual_full", "V": "location_virtual_primary"}


def location_page_name(kind: str, slug: str, locale: Locale) -> str:
    """The published file name of one city or ZIP page, or of that kind's index."""
    return f"{kind}/{slug}.{locale}.html"


def city_slug(name: str) -> str:
    """A city's file name. CDE's case variants of one name share it."""
    ascii_name = (
        unicodedata.normalize("NFKD", name.casefold())
        .encode("ascii", "ignore")
        .decode()
    )
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")


@dataclass(frozen=True)
class Location:
    slug: str
    name: str
    """The city as CDE most often writes it, or the five-digit ZIP."""
    schools: tuple[SchoolProfile, ...]


def locations(profiles: list[SchoolProfile], kind: str) -> list[Location]:
    """Every city or ZIP with a published school, then the schools with neither.

    Each school is in exactly one entry. Two different names that would share a
    file name stop the build rather than merging two places.
    """
    grouped: dict[str, list[SchoolProfile]] = {}
    for profile in profiles:
        school = profile.school
        key = school.city.casefold() if kind == "city" else school.zip_code
        grouped.setdefault(key, []).append(profile)
    found: dict[str, Location] = {}
    for key, members in grouped.items():
        if not key:
            slug, name = NOT_PUBLISHED, ""
        elif kind == "zip":
            slug, name = key, key
        else:
            spellings = Counter(p.school.city for p in members)
            name = min(spellings, key=lambda s: (-spellings[s], s))
            slug = city_slug(name)
            if slug in ("", INDEX, NOT_PUBLISHED):
                raise ValueError(f"city {name!r} has no usable file name")
        if slug in found:
            raise ValueError(
                f"{kind} names {found[slug].name!r} and {name!r} share a file name"
            )
        found[slug] = Location(
            slug=slug,
            name=name,
            schools=tuple(
                sorted(members, key=lambda p: (p.school.name, p.school.cds_code))
            ),
        )
    return sorted(found.values(), key=lambda at: (not at.name, at.name, at.slug))


def _location_label(kind: str, at: Location, locale: Locale) -> str:
    if not at.name:
        return _esc(text(locale, f"{kind}_not_published"))
    return _cde(at.name, locale) if kind == "city" else _esc(at.name)


def _school_item(kind: str, profile: SchoolProfile, locale: Locale) -> str:
    """One school in a city or ZIP list, with what tells two of them apart."""
    school = profile.school
    details = [_named(locale, "browse_county_heading", county=school.county)]
    if kind == "city" and school.zip_code:
        details.append(_esc(school.zip_code))
    if kind == "zip" and school.city:
        details.append(_cde(school.city, locale))
    note = VIRTUAL_NOTES.get(school.virtual_code)
    if note is not None:
        details.append(_esc(text(locale, note)))
    return (
        f'<li><a href="../{_esc(page_name(school.cds_code, locale))}">'
        f"{_cde(school.name, locale)}</a> ({', '.join(details)})</li>"
    )


def render_location(
    kind: str,
    at: Location,
    *,
    locale: Locale,
    is_fixture: bool,
    site_url: str | None = None,
) -> str:
    """One city's or ZIP's page: the published schools listed at that address."""
    if at.name:
        plain = text(locale, f"{kind}_heading").format(place=at.name)
        heading = (
            _named(locale, "city_heading", place=at.name)
            if kind == "city"
            else _esc(plain)
        )
    else:
        plain = text(locale, f"{kind}_not_published")
        heading = _esc(plain)
    items = "\n".join(_school_item(kind, p, locale) for p in at.schools)
    path = location_page_name(kind, at.slug, locale)
    return _shell(
        locale=locale,
        title=f"{plain} · {text(locale, 'site_name')}",
        heading=heading,
        description=f"{plain}. {text(locale, 'location_address_note')}",
        depth="../",
        crumb=f'<a href="{INDEX}.{locale}.html">{_esc(text(locale, f"{kind}_all"))}</a>',
        listing=(
            f"<p>{_esc(text(locale, 'location_address_note'))}</p>\n"
            f"<h2>{_esc(text(locale, 'browse_schools_label'))}</h2>\n"
            f'<ul class="browse-list">\n{items}\n</ul>\n'
        ),
        path=path,
        alternate=_sibling(path, OTHER_LOCALE[locale]),
        is_fixture=is_fixture,
        site_url=site_url,
    )


def render_location_index(
    kind: str,
    found: list[Location],
    *,
    locale: Locale,
    is_fixture: bool,
    site_url: str | None = None,
) -> str:
    """Every city, or every ZIP, that has a published school."""
    items = "\n".join(
        f'<li><a href="{_esc(at.slug)}.{locale}.html">'
        f"{_location_label(kind, at, locale)}</a></li>"
        for at in found
    )
    plain = text(locale, f"{kind}_index_heading")
    path = location_page_name(kind, INDEX, locale)
    return _shell(
        locale=locale,
        title=f"{plain} · {text(locale, 'site_name')}",
        heading=_esc(plain),
        description=f"{plain}. {text(locale, 'location_address_note')}",
        depth="../",
        crumb=f'<a href="../index.html">{_esc(text(locale, "browse_all_counties"))}</a>',
        listing=f'<ul class="browse-list">\n{items}\n</ul>\n',
        path=path,
        alternate=_sibling(path, OTHER_LOCALE[locale]),
        is_fixture=is_fixture,
        site_url=site_url,
    )
