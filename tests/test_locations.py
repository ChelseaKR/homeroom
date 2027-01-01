"""City and ZIP pages (#86): every school listed once under each, by CDE's address."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from homeroom.browse import LOCATION_KINDS, locations
from homeroom.directory import DirectoryDriftError, active_schools
from homeroom.i18n import LOCALES
from homeroom.profiles import SchoolProfile, assemble_profiles
from homeroom.site import build_site

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
DIRECTORY = FIXTURES / "pubschls.sample.txt"
ENROLLMENT = FIXTURES / "cdenroll.sample.txt"


def _profiles() -> list[SchoolProfile]:
    return assemble_profiles(DIRECTORY, ENROLLMENT).profiles


def _at(profile: SchoolProfile, city: str, zip_code: str) -> SchoolProfile:
    return replace(
        profile, school=replace(profile.school, city=city, zip_code=zip_code)
    )


@pytest.mark.parametrize("kind", LOCATION_KINDS)
def test_every_school_is_listed_exactly_once(kind: str) -> None:
    profiles = _profiles()
    listed = [p.school.cds_code for at in locations(profiles, kind) for p in at.schools]
    assert sorted(listed) == sorted(p.school.cds_code for p in profiles)


def test_case_variants_of_a_city_share_one_page() -> None:
    first, second = _profiles()[:2]
    found = locations(
        [_at(first, "McCloud", "96057"), _at(second, "Mccloud", "96057")], "city"
    )
    assert [(at.slug, len(at.schools)) for at in found] == [("mccloud", 2)]


def test_two_different_names_never_share_a_file() -> None:
    first, second = _profiles()[:2]
    with pytest.raises(ValueError, match="share a file name"):
        locations([_at(first, "O Neals", ""), _at(second, "O'Neals", "")], "city")


@pytest.mark.parametrize("kind", LOCATION_KINDS)
def test_a_school_with_no_address_field_is_listed_as_not_published(kind: str) -> None:
    (found,) = locations([_at(_profiles()[0], "", "")], kind)
    assert (found.slug, found.name) == ("not-published", "")


def test_the_zip_is_the_first_five_digits_and_anything_else_is_drift(
    tmp_path: Path,
) -> None:
    assert {s.zip_code for s in active_schools(DIRECTORY)} == {"95616"}
    changed = tmp_path / "pubschls.txt"
    changed.write_text(
        DIRECTORY.read_text(encoding="utf-8").replace("95616-1234", "9561"),
        encoding="utf-8",
    )
    with pytest.raises(DirectoryDriftError, match="not a ZIP code"):
        active_schools(changed)


def test_the_build_links_city_and_zip_pages_from_the_front_door(tmp_path: Path) -> None:
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=tmp_path,
        is_fixture=True,
        landing=True,
        site_url="https://homeroom.example",
    )
    index = (tmp_path / "index.html").read_text(encoding="utf-8")
    sitemap = (tmp_path / "sitemap.xml").read_text(encoding="utf-8")
    for locale in LOCALES:
        for kind, slug in (("city", "davis"), ("zip", "95616")):
            assert f'href="{kind}/index.{locale}.html"' in index
            listing = (tmp_path / kind / f"index.{locale}.html").read_text("utf-8")
            assert f'href="{slug}.{locale}.html"' in listing
            page = (tmp_path / kind / f"{slug}.{locale}.html").read_text("utf-8")
            assert page.count('<li><a href="../0110017') == len(_profiles())
            assert f"{kind}/{slug}.{locale}.html</loc>" in sitemap
