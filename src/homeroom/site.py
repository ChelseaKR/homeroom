"""Build the static bilingual pages: one file per school per language.

The build takes the directory and the enrollment file, and optionally the D3
chronic absenteeism and D5 teacher assignment files. Every optional source works
the same way: given, it renders its own section; left out, the page says in
words, in both languages, that the data is not here, rather than leaving a
silent gap or an empty table.

D5 was the exception until 2026-09-05. This module accepted no argument for it
at all, because the strongest form of "no D5 number is published about a real
school" was a build that could not be handed the file. ADR 0005 is the owner's
decision to publish it, so the argument exists now and `make site` passes it.

Two modes, mirroring ``make data`` and ``make data-offline``:

* acquired files, with ``--cds`` naming the schools to render, and PROVENANCE.md
  access dates stamped into each page's sources section;
* ``--fixture``, which renders every school in the committed fixtures, stamps no
  access date anywhere, and puts a banner at the top of each page saying the data
  is not real. That is what the accessibility and HTML-conformance gates run
  against, so they run with no acquired file present and no network.

Output is deterministic: schools in CDS order, locales in a fixed order, no wall
clock. CI builds twice and compares hashes.
"""

from __future__ import annotations

import argparse
import shutil
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from homeroom.artifacts import (
    ABSENTEEISM_ACCESS_DATE,
    ASSIGNMENTS_ACCESS_DATE,
    DIRECTORY_ACCESS_DATE,
    ENROLLMENT_ACCESS_DATE,
    PRIOR_ACCESS_DATES,
)
from homeroom.askpage import ask_page_name, render_ask_page
from homeroom.browse import (
    BROWSE_STYLE,
    INDEX,
    LOCATION_KINDS,
    counties,
    county_code,
    county_page_name,
    district_page_name,
    districts_in,
    location_page_name,
    locations,
    render_county,
    render_district,
    render_location,
    render_location_index,
)
from homeroom.context import (
    AbsenteeismContext,
    AbsenteeismContextDriftError,
    AssignmentContext,
    AssignmentContextDriftError,
    ContextDriftError,
    EnrollmentContext,
    load_absenteeism_context,
    load_assignment_context,
    load_context,
)
from homeroom.history import History, HistoryError, load_history
from homeroom.i18n import LOCALES
from homeroom.landing import LANDING_STYLE, render_landing
from homeroom.missing import MISSING_PAGE_NAME, render_missing
from homeroom.profiles import ProfileAssembly, SchoolProfile, assemble_profiles
from homeroom.render import (
    ABSENTEEISM_URL,
    ASSIGNMENTS_URL,
    DIRECTORY_URL,
    ENROLLMENT_URL,
    PRINT_STYLE,
    STYLESHEET,
    STYLESHEET_NAME,
    SiteCoverage,
    SourceRef,
    canonical_url,
    page_name,
    render_school,
    site_coverage,
    social_card_name,
)

#: Where the preview cards live. Inside the package rather than beside it, so an
#: installed wheel carries them the same way a checkout does. They are the only
#: bytes this project publishes that no build step produces: rasterizing text
#: needs a font renderer and ``dependencies = []`` is a property this package
#: keeps, so ``tools/make_social_card.py`` draws them out-of-band from the same
#: ``i18n.py`` table the pages are rendered from, and the result is committed.
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


class MissingAssetError(FileNotFoundError):
    """A page's ``og:image`` would name a file this build cannot publish.

    Raised rather than warned, and rather than skipped, because the two quiet
    outcomes are both worse. Emitting the tag anyway publishes a card pointing
    at a 404, which renders worse than the ``summary`` card this site carried
    before there was an image. Dropping the tag instead would leave a hosted
    build silently without a card and nothing to notice it, which is exactly the
    failure the deployment checks in this repository exist to refuse.
    """


def _publish_social_cards(out_dir: Path) -> list[Path]:
    """Copy one preview card per locale into the build.

    Only ever called for a build that was given an origin: without one no page
    carries social markup at all, and a build that names no address must stay
    byte-identical to a build made before any of this existed.
    """
    written: list[Path] = []
    for locale in LOCALES:
        name = social_card_name(locale)
        source = ASSETS_DIR / name
        if not source.is_file():
            raise MissingAssetError(
                f"{source} is missing, but every {locale} page in a hosted build "
                f"names it as its og:image. Redraw the cards with "
                f"`uv run --with pillow python tools/make_social_card.py`."
            )
        destination = out_dir / name
        shutil.copyfile(source, destination)
        written.append(destination)
    return written


def published_stylesheet() -> str:
    """The bytes of the one stylesheet the build writes.

    The base sheet plus the two page-kind blocks, in the order the pages used to
    concatenate them inline, so the cascade is the one that was already there
    and no rule changes precedence. `BROWSE_STYLE` and `LANDING_STYLE` are
    class-scoped to elements only those page kinds carry, so a school page
    reading them is 297 bytes it never applies -- against 5,017 bytes a page
    saved by not carrying the base sheet at all. `PRINT_STYLE` (#91) comes
    last, after the dark palette, so paper gets the paper palette whatever
    theme the screen was in.

    The ask pages are not here. They keep their stylesheet inline, and README's
    reason is theirs alone: `tools/ask-optin.mjs` asserts an ask page issues no
    request until a question is submitted, and a linked stylesheet is a request.
    """
    return STYLESHEET + BROWSE_STYLE + LANDING_STYLE + PRINT_STYLE


def _publish_stylesheet(out_dir: Path) -> Path:
    """Write the stylesheet every page but the ask pages links.

    First, and unconditionally -- not under ``site_url`` the way the social
    cards are. A card is only named by a build that was given an origin; the
    stylesheet is named by every page in every build, including a fixture build
    and a one-school build, so a build that skipped it would publish pages
    reaching for a file that is not there.
    """
    path = out_dir / STYLESHEET_NAME
    path.write_text(published_stylesheet(), encoding="utf-8")
    return path


class UnknownSchoolError(ValueError):
    """A CDS code was asked for that no active school in the build carries."""


@dataclass(frozen=True)
class SiteBuild:
    assembly: ProfileAssembly
    coverage: SiteCoverage
    schools: list[SchoolProfile]
    pages: list[Path]
    stylesheet: Path
    """The one file every page but the ask pages links.

    Kept out of ``pages`` deliberately. ``main`` prints ``len(pages)`` under the
    label "N schools x 2 locales", and a stylesheet counted there would make
    that arithmetic wrong by one in a line whose whole job is to let a reader
    check it.
    """


def sources(
    *,
    directory: Path,
    enrollment: Path,
    academic_year: str,
    is_fixture: bool,
    absenteeism: Path | None = None,
    absenteeism_academic_year: str | None = None,
    assignments: Path | None = None,
    assignments_academic_year: str | None = None,
) -> tuple[SourceRef, ...]:
    """The files this build read, with the dates PROVENANCE.md records.

    A fixture build stamps no date, because nobody downloaded a fixture. The same
    rule governs ``coverage.json``; the two are tested to agree. ``absenteeism``
    and ``assignments`` are optional, the same way the D3 and D5 sources are
    everywhere else in this module: a build with neither names only D1 and D2,
    and a source that published nothing on these pages is never listed as one
    they came from.
    """
    refs = [
        SourceRef(
            key="d2",
            file_name=enrollment.name,
            url=ENROLLMENT_URL,
            access_date=None if is_fixture else ENROLLMENT_ACCESS_DATE,
            academic_year=academic_year,
        ),
        SourceRef(
            key="d1",
            file_name=directory.name,
            url=DIRECTORY_URL,
            access_date=None if is_fixture else DIRECTORY_ACCESS_DATE,
        ),
    ]
    if absenteeism is not None:
        refs.append(
            SourceRef(
                key="d3",
                file_name=absenteeism.name,
                url=ABSENTEEISM_URL,
                access_date=None if is_fixture else ABSENTEEISM_ACCESS_DATE,
                academic_year=absenteeism_academic_year,
            )
        )
    if assignments is not None:
        refs.append(
            SourceRef(
                key="d5",
                file_name=assignments.name,
                url=ASSIGNMENTS_URL,
                access_date=None if is_fixture else ASSIGNMENTS_ACCESS_DATE,
                academic_year=assignments_academic_year,
            )
        )
    return tuple(refs)


def prior_sources(history: History, *, is_fixture: bool) -> tuple[SourceRef, ...]:
    """One source entry per prior-year file, dated from PROVENANCE.md like the rest."""
    refs = []
    for key, url, priors in (
        ("d2", ENROLLMENT_URL, history.enrollment),
        ("d3", ABSENTEEISM_URL, history.absenteeism),
        ("d5", ASSIGNMENTS_URL, history.assignments),
    ):
        for prior in priors:
            name = prior.path.name
            if not is_fixture and name not in PRIOR_ACCESS_DATES:
                raise HistoryError(
                    f"{name} has no download date; add its PROVENANCE.md row and "
                    "its PRIOR_ACCESS_DATES entry before publishing it"
                )
            refs.append(
                SourceRef(
                    key=key,
                    file_name=name,
                    url=url,
                    access_date=None if is_fixture else PRIOR_ACCESS_DATES[name],
                    academic_year=prior.academic_year,
                )
            )
    return tuple(refs)


def _selected(
    assembly: ProfileAssembly, cds_codes: tuple[str, ...]
) -> list[SchoolProfile]:
    """The schools to render, in CDS order. An unknown code is a hard error.

    Rendering nothing for a code somebody asked for would look like a school with
    no data, which is a claim about a real school this build is not entitled to
    make.
    """
    if not cds_codes:
        return list(assembly.profiles)
    by_code = {profile.school.cds_code: profile for profile in assembly.profiles}
    missing = sorted(code for code in cds_codes if code not in by_code)
    if missing:
        raise UnknownSchoolError(
            f"no active school in this build carries CDS code(s) {missing}; "
            "refusing to render a page for a school the directory does not list"
        )
    return [by_code[code] for code in sorted(set(cds_codes))]


class SiteUrlError(ValueError):
    """``--site-url`` was given something that is not an https origin."""


def normalize_site_url(site_url: str) -> str:
    """The origin, without its trailing slash, or a hard error.

    A canonical link and a sitemap both publish absolute addresses, so a
    mistyped origin does not fail loudly; it publishes a page that points a
    crawler somewhere else. The only accepted shape is an ``https`` scheme, a
    host, and no path, query or fragment. ``http`` is refused because the site
    is served over TLS and a canonical naming the plaintext address invites a
    crawler to prefer it.
    """
    parsed = urlsplit(site_url)
    if parsed.scheme != "https":
        raise SiteUrlError(f"site url must be https, got {site_url!r}")
    if not parsed.netloc:
        raise SiteUrlError(f"site url names no host: {site_url!r}")
    if parsed.path.strip("/") or parsed.query or parsed.fragment:
        raise SiteUrlError(
            f"site url must be a bare origin with no path, query or fragment, "
            f"got {site_url!r}"
        )
    return f"https://{parsed.netloc}"


def robots_txt(site_url: str) -> str:
    """What a crawler is told at ``/robots.txt``.

    Nothing here is disallowed. The ask pages are the one part of the site kept
    out of an index, and they carry ``<meta name="robots" content="noindex">``
    to say so; a ``Disallow`` on top of that would stop a crawler fetching the
    page and so stop it ever reading the noindex, which is the opposite of what
    it is for.
    """
    return f"User-agent: *\nAllow: /\n\nSitemap: {site_url}/sitemap.xml\n"


def sitemap_xml(site_url: str, paths: list[str]) -> str:
    """The indexable pages, as a sitemap.

    ``paths`` are published file names, already in build order, so the file is
    deterministic for the same reason every page is. The ask pages are not here:
    they are ``noindex``, and listing a page in a sitemap while telling a crawler
    not to index it asks for two different things at once.
    """
    locs = "\n".join(
        f"  <url><loc>{escape(canonical_url(site_url, path))}</loc></url>"
        for path in paths
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{locs}\n"
        "</urlset>\n"
    )


def _write_browse_pages(
    out_dir: Path,
    schools: list[SchoolProfile],
    *,
    is_fixture: bool,
    site_url: str | None,
) -> tuple[list[Path], list[str]]:
    """The county and district pages, and the addresses the sitemap lists them at.

    These exist for the reason the landing page stopped listing schools: 10,534
    of them is not a list a reader can use (`browse.py`). They are written with
    the landing page rather than always, because they are its own two steps down
    and a build with no front door has nothing to reach them from.
    """
    written: list[Path] = []
    names: list[str] = []
    found_counties = counties(schools)
    all_districts = districts_in(schools)
    for locale in LOCALES:
        for code, name in found_counties.items():
            name_at = county_page_name(code, locale)
            rendered = render_county(
                schools,
                code,
                name,
                locale=locale,
                is_fixture=is_fixture,
                site_url=site_url,
            )
            written.append(_write_page(out_dir, name_at, rendered))
            names.append(name_at)
        for code, name in all_districts.items():
            name_at = district_page_name(code, locale)
            rendered = render_district(
                schools,
                code,
                name,
                found_counties[county_code(code)],
                locale=locale,
                is_fixture=is_fixture,
                site_url=site_url,
            )
            written.append(_write_page(out_dir, name_at, rendered))
            names.append(name_at)
        for kind in LOCATION_KINDS:
            found = locations(schools, kind)
            name_at = location_page_name(kind, INDEX, locale)
            rendered = render_location_index(
                kind, found, locale=locale, is_fixture=is_fixture, site_url=site_url
            )
            written.append(_write_page(out_dir, name_at, rendered))
            names.append(name_at)
            for at in found:
                name_at = location_page_name(kind, at.slug, locale)
                rendered = render_location(
                    kind, at, locale=locale, is_fixture=is_fixture, site_url=site_url
                )
                written.append(_write_page(out_dir, name_at, rendered))
                names.append(name_at)
    return written, names


def _write_page(out_dir: Path, name: str, markup: str) -> Path:
    """Write one page, creating the directory it sits in if it is a new one."""
    path = out_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markup, encoding="utf-8")
    return path


def _aggregate_contexts(
    assembly: ProfileAssembly,
    *,
    enrollment: Path,
    absenteeism: Path | None,
    assignments: Path | None,
) -> tuple[EnrollmentContext, AbsenteeismContext | None, AssignmentContext | None]:
    """CDE's own district and statewide rows for each source this build read.

    Every one is checked against the year the profiles carry for that source
    before a page is rendered. The check is per source and not once for the
    build because the three report on three different cycles -- 2025-26,
    2024-25 and 2023-24 in the acquired files -- so "the year" is not a property
    a build has. What must never happen is a page reading one year's school
    figures against another year's district and statewide figures, and that is
    what each of these refusals prevents for its own measure.
    """
    context = load_context(enrollment)
    if context.academic_year != assembly.academic_year:
        raise ContextDriftError(
            f"context covers {context.academic_year} but the profiles cover "
            f"{assembly.academic_year}; a page must not read one year's school "
            f"figures against another year's district and statewide figures"
        )
    absenteeism_context = (
        load_absenteeism_context(absenteeism) if absenteeism is not None else None
    )
    if (
        absenteeism_context is not None
        and absenteeism_context.academic_year != assembly.absenteeism_academic_year
    ):
        raise AbsenteeismContextDriftError(
            f"absenteeism context covers {absenteeism_context.academic_year} but "
            f"the profiles cover {assembly.absenteeism_academic_year}; a page must "
            "not read one year's school figures against another year's district "
            "and statewide figures"
        )
    assignment_context = (
        load_assignment_context(assignments) if assignments is not None else None
    )
    if (
        assignment_context is not None
        and assignment_context.academic_year != assembly.assignments_academic_year
    ):
        raise AssignmentContextDriftError(
            f"assignment context covers {assignment_context.academic_year} but "
            f"the profiles cover {assembly.assignments_academic_year}; a page must "
            "not read one year's school figures against another year's district "
            "and statewide figures"
        )
    return context, absenteeism_context, assignment_context


def build_site(
    *,
    directory: Path,
    enrollment: Path,
    out_dir: Path,
    is_fixture: bool,
    cds_codes: tuple[str, ...] = (),
    absenteeism: Path | None = None,
    assignments: Path | None = None,
    ask_endpoint: str | None = None,
    landing: bool = False,
    site_url: str | None = None,
    prior_enrollment: tuple[Path, ...] = (),
    prior_absenteeism: tuple[Path, ...] = (),
    prior_assignments: tuple[Path, ...] = (),
) -> SiteBuild:
    """Render every selected school in every locale. Returns what was written.

    ``absenteeism`` (D3) and ``assignments`` (D5) are optional, mirroring how
    every other optional source in this project works: left out, that section is
    replaced by the "not yet published" copy rather than an empty table, and no
    page implies the measure is zero or that Homeroom looked and found nothing.

    ``ask_endpoint`` (ADR 0003) is the URL of a running ask service. Given, each
    school page gains one link to an ask page written under ``ask/``; left out,
    no ask page exists and the school pages are byte-identical to a build before
    ADR 0003. Deployment is a separate decision, so the default is out.

    ``landing`` writes ``index.html``, the one bilingual front door listing the
    schools this build published. A hosted site needs a root; a build without it
    is byte-identical to one before there was a landing page, which is what the
    fixture gates compare against.

    ``site_url`` is the origin the output will be served from. Given, every
    indexable page gains a canonical address and its social tags, and the build
    also writes ``robots.txt``, ``sitemap.xml`` and one preview card per locale.
    Left out, no page names an address, no crawler file is written, no card is
    copied, and the output is byte-identical to a build before any of this: a
    page cannot honestly claim a canonical address on a build that has not been
    told where it will be served.

    The cards are copied under the same condition that emits the tag naming
    them, in the same function, so a hosted build cannot publish an ``og:image``
    pointing at a file it did not also publish.
    """
    if site_url is not None:
        site_url = normalize_site_url(site_url)
    assembly = assemble_profiles(
        directory, enrollment, assignments, absenteeism_path=absenteeism
    )
    cover = site_coverage(assembly)
    context, absenteeism_context, assignment_context = _aggregate_contexts(
        assembly,
        enrollment=enrollment,
        absenteeism=absenteeism,
        assignments=assignments,
    )
    refs = sources(
        directory=directory,
        enrollment=enrollment,
        academic_year=assembly.academic_year,
        is_fixture=is_fixture,
        absenteeism=absenteeism,
        absenteeism_academic_year=assembly.absenteeism_academic_year,
        assignments=assignments,
        assignments_academic_year=assembly.assignments_academic_year,
    )
    history = load_history(
        enrollment=prior_enrollment,
        enrollment_year=assembly.academic_year,
        absenteeism=prior_absenteeism,
        absenteeism_year=assembly.absenteeism_academic_year,
        assignments=prior_assignments,
        assignments_year=assembly.assignments_academic_year,
    )
    refs += prior_sources(history, is_fixture=is_fixture)
    schools = _selected(assembly, cds_codes)
    out_dir.mkdir(parents=True, exist_ok=True)
    if ask_endpoint:
        (out_dir / "ask").mkdir(parents=True, exist_ok=True)
    stylesheet = _publish_stylesheet(out_dir)
    pages: list[Path] = []
    indexable: list[str] = []
    for profile in schools:
        for locale in LOCALES:
            cds = profile.school.cds_code
            path = out_dir / page_name(cds, locale)
            path.write_text(
                render_school(
                    profile,
                    locale=locale,
                    cover=cover,
                    sources=refs,
                    is_fixture=is_fixture,
                    context=context,
                    absenteeism_context=absenteeism_context,
                    assignment_context=assignment_context,
                    ask_href=ask_page_name(cds, locale) if ask_endpoint else None,
                    site_url=site_url,
                    history=history,
                ),
                encoding="utf-8",
            )
            pages.append(path)
            indexable.append(page_name(cds, locale))
            if ask_endpoint:
                ask_path = out_dir / ask_page_name(cds, locale)
                ask_path.write_text(
                    render_ask_page(
                        profile,
                        locale=locale,
                        endpoint=ask_endpoint,
                        is_fixture=is_fixture,
                    ),
                    encoding="utf-8",
                )
                pages.append(ask_path)
    if landing:
        browsed, browsed_names = _write_browse_pages(
            out_dir, schools, is_fixture=is_fixture, site_url=site_url
        )
        pages.extend(browsed)
        indexable.extend(browsed_names)
        index = out_dir / "index.html"
        index.write_text(
            render_landing(
                schools,
                is_fixture=is_fixture,
                site_url=site_url,
                complete=not cds_codes,
            ),
            encoding="utf-8",
        )
        pages.append(index)
        indexable.insert(0, "index.html")
        # A site with a front door has addresses that are not there. The page
        # for them is written beside it and is deliberately not `indexable`: it
        # has no address of its own, so it is in no sitemap (`homeroom.missing`).
        missing = out_dir / MISSING_PAGE_NAME
        missing.write_text(render_missing(is_fixture=is_fixture), encoding="utf-8")
        pages.append(missing)
    if site_url is not None:
        pages.extend(_publish_social_cards(out_dir))
        robots = out_dir / "robots.txt"
        robots.write_text(robots_txt(site_url), encoding="utf-8")
        pages.append(robots)
        sitemap = out_dir / "sitemap.xml"
        sitemap.write_text(sitemap_xml(site_url, indexable), encoding="utf-8")
        pages.append(sitemap)
    return SiteBuild(
        assembly=assembly,
        coverage=cover,
        schools=schools,
        pages=pages,
        stylesheet=stylesheet,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="homeroom-site",
        description="Render bilingual school pages from acquired CDE files.",
    )
    parser.add_argument(
        "--directory", type=Path, required=True, help="path to the D1 directory file"
    )
    parser.add_argument(
        "--enrollment", type=Path, required=True, help="path to the D2 enrollment file"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="output directory for the pages"
    )
    parser.add_argument(
        "--cds",
        action="append",
        default=[],
        metavar="CODE",
        help="14-digit CDS code to render; repeatable. Omit to render every school",
    )
    parser.add_argument(
        "--absenteeism",
        type=Path,
        default=None,
        help="path to the D3 chronic absenteeism file (optional)",
    )
    parser.add_argument(
        "--assignments",
        type=Path,
        default=None,
        help=(
            "path to the D5 teacher assignment monitoring file (optional; "
            "ADR 0005). Omit and every page says so in words instead"
        ),
    )
    for measure, source in (
        ("enrollment", "D2"),
        ("absenteeism", "D3"),
        ("assignments", "D5"),
    ):
        parser.add_argument(
            f"--prior-{measure}",
            type=Path,
            action="append",
            default=[],
            metavar="PATH",
            help=f"an earlier year's {source} file; repeatable, at most two",
        )
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="mark output as built from committed fixtures, not acquired files",
    )
    parser.add_argument(
        "--ask-endpoint",
        default=None,
        metavar="URL",
        help=(
            "URL of a running ask service (ADR 0003); adds one link per school "
            "page and writes the ask pages under ask/. Omit for none"
        ),
    )
    parser.add_argument(
        "--landing",
        action="store_true",
        help=(
            "also write index.html, the bilingual front door listing the schools "
            "this build published. Needed by a hosted site; omit for none"
        ),
    )
    parser.add_argument(
        "--site-url",
        default=None,
        metavar="ORIGIN",
        help=(
            "https origin this build will be served from, with no path. Given, "
            "every indexable page carries a canonical address and its social "
            "tags, and robots.txt and sitemap.xml are written. Omit for none"
        ),
    )
    args = parser.parse_args(argv)
    build = build_site(
        directory=args.directory,
        enrollment=args.enrollment,
        out_dir=args.out,
        is_fixture=args.fixture,
        cds_codes=tuple(args.cds),
        absenteeism=args.absenteeism,
        assignments=args.assignments,
        ask_endpoint=args.ask_endpoint,
        landing=args.landing,
        site_url=args.site_url,
        prior_enrollment=tuple(args.prior_enrollment),
        prior_absenteeism=tuple(args.prior_absenteeism),
        prior_assignments=tuple(args.prior_assignments),
    )
    counts = build.coverage.total_enrollment
    print(
        f"pages: {len(build.pages)} "
        f"({len(build.schools)} schools x {len(LOCALES)} locales"
        + (", plus an ask page for each" if args.ask_endpoint else "")
        + f") in {args.out}"
    )
    print(f"academic year: {build.assembly.academic_year}")
    print(
        "total-enrollment coverage across "
        f"{build.coverage.schools} active schools: "
        + ", ".join(f"{status}={count}" for status, count in counts.items())
    )
    if build.coverage.assignments_supplied:
        tamo_counts = build.coverage.assignments_total
        print(
            "teaching assignment coverage across "
            f"{build.coverage.schools} active schools: "
            + ", ".join(f"{status}={count}" for status, count in tamo_counts.items())
        )
    else:
        print("teaching assignments: no D5 file given, no page carries one")
    if build.coverage.absenteeism_supplied:
        abd_counts = build.coverage.absenteeism_total
        print(
            "chronic absenteeism coverage across "
            f"{build.coverage.schools} active schools: "
            + ", ".join(f"{status}={count}" for status, count in abd_counts.items())
        )
    else:
        print("chronic absenteeism: no D3 file given, no page carries one")
    print(f"stylesheet: {build.stylesheet}")
    for page in build.pages[:4]:
        print(f"wrote {page}")
    if len(build.pages) > 4:
        print(f"...and {len(build.pages) - 4} more")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
