"""Prior-year totals (#83): copied cells, three states, no arithmetic."""

from __future__ import annotations

from pathlib import Path

import pytest

from homeroom.assignments import parse_assignments
from homeroom.history import HistoryError, load_history
from homeroom.i18n import LOCALES, Locale, format_number, text
from homeroom.site import build_site

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
DIRECTORY = FIXTURES / "pubschls.sample.txt"
ENROLLMENT = FIXTURES / "cdenroll.sample.txt"
SHOWN = "0112345"
ABSENT = "0154321"


def _prior(tmp_path: Path, year: str, name: str, *, drop: str | None = None) -> Path:
    """The enrollment fixture re-dated, optionally without one school's rows."""
    current = ENROLLMENT.read_text(encoding="utf-8")
    lines = current.replace("2025-26", year).split("\n")
    path = tmp_path / name
    path.write_text(
        "\n".join(x for x in lines if drop is None or f"\t{drop}\t" not in x),
        encoding="utf-8",
    )
    return path


def _build(out: Path, **priors: tuple[Path, ...]) -> None:
    build_site(
        directory=DIRECTORY,
        enrollment=ENROLLMENT,
        out_dir=out,
        is_fixture=True,
        **priors,
    )


def _by_year(page: str, locale: Locale = "en") -> str:
    note = text(locale, "history_note")[:20]
    return page.split(note, 1)[1].split("</table>", 1)[0]


def test_a_school_absent_from_a_year_reads_no_figure_and_never_zero(
    tmp_path: Path,
) -> None:
    older = _prior(tmp_path, "2023-24", "cdenroll2324.txt", drop=ABSENT)
    newer = _prior(tmp_path, "2024-25", "cdenroll2425.txt")
    _build(tmp_path / "out", prior_enrollment=(older, newer))
    page = (tmp_path / "out" / f"0110017{ABSENT}.en.html").read_text("utf-8")
    table = _by_year(page)
    assert table.index("2025-26") < table.index("2024-25") < table.index("2023-24")
    row = table.split('<th scope="row">2023-24</th>', 1)[1].split("</td>", 1)[0]
    assert text("en", "state_nothing_label") in row
    assert 'class="num"' not in row


def _cells(page: str, year: str, locale: Locale = "en") -> list[str]:
    row = _by_year(page, locale).split(f'<th scope="row">{year}</th>', 1)[1]
    return row.split("</tr>", 1)[0].split("</td>")[:3]


def test_every_year_copies_the_cells_its_own_file_holds(tmp_path: Path) -> None:
    older = _prior(tmp_path, "2024-25", "cdenroll2425.txt")
    history = load_history(enrollment=(older,), enrollment_year="2025-26")
    (year,) = history.enrollment
    cds = f"0110017{SHOWN}"
    held = (year.school(cds), year.district(cds), year.state)
    _build(tmp_path / "out", prior_enrollment=(older,))
    for locale in LOCALES:
        page = (tmp_path / "out" / f"{cds}.{locale}.html").read_text("utf-8")
        for cell, measure in zip(_cells(page, "2024-25", locale), held, strict=True):
            assert f'<span class="num">{format_number(measure.number())}</span>' in cell


def test_a_withheld_year_stays_withheld_beside_a_published_one(tmp_path: Path) -> None:
    older = _prior(tmp_path, "2024-25", "cdenroll2425.txt")
    lines = older.read_text(encoding="utf-8").split("\n")
    header = lines[0].split("\t")
    for index, line in enumerate(lines[1:], start=1):
        cells = line.split("\t")
        if f"\t{SHOWN}\t" in line and cells[header.index("ReportingCategory")] == "TA":
            cells[header.index("TOTAL_ENR")] = "*"
            lines[index] = "\t".join(cells)
    older.write_text("\n".join(lines), encoding="utf-8")
    _build(tmp_path / "out", prior_enrollment=(older,))
    page = (tmp_path / "out" / f"0110017{SHOWN}.en.html").read_text("utf-8")
    withheld, published = _cells(page, "2024-25")[0], _cells(page, "2025-26")[0]
    assert text("en", "state_withheld_label") in withheld
    assert 'class="num"' not in withheld
    assert 'class="num"' in published


def test_a_build_given_no_prior_file_has_no_by_year_table(tmp_path: Path) -> None:
    _build(tmp_path / "out")
    page = (tmp_path / "out" / f"0110017{SHOWN}.en.html").read_text("utf-8")
    assert "by school year" not in page


@pytest.mark.parametrize("year", ["2025-26", "2026-27"])
def test_a_prior_file_must_be_earlier_than_the_current_one(
    tmp_path: Path, year: str
) -> None:
    with pytest.raises(HistoryError, match="before 2025-26"):
        _build(
            tmp_path / "out",
            prior_enrollment=(_prior(tmp_path, year, "cdenroll.txt"),),
        )


def test_a_real_build_refuses_a_file_with_no_download_date(tmp_path: Path) -> None:
    with pytest.raises(HistoryError, match="no download date"):
        build_site(
            directory=DIRECTORY,
            enrollment=ENROLLMENT,
            out_dir=tmp_path / "out",
            is_fixture=False,
            prior_enrollment=(_prior(tmp_path, "2024-25", "not-recorded.txt"),),
        )


def test_the_earlier_assignment_layout_reads_as_the_same_figures(
    tmp_path: Path,
) -> None:
    """2022-23 has a byte-order mark, D2-style flags and "NULL" on district rows."""
    current = (FIXTURES / "tamo.sample.txt").read_text(encoding="utf-8")
    lines = current.split("\n")
    header = lines[0].split("\t")
    level, school = header.index("Aggregate Level"), header.index("School Code")
    flags = [header.index("Charter School"), header.index("DASS")]
    spelled = {"All": "ALL", "Yes": "Y", "No": "N"}
    for index, line in enumerate(lines[1:], start=1):
        if not line:
            continue
        cells = line.split("\t")
        for at in flags:
            cells[at] = spelled[cells[at]]
        if cells[level] == "D":
            cells[school] = "NULL"
        lines[index] = "\t".join(cells)
    earlier = tmp_path / "tamo.txt"
    earlier.write_text("\ufeff" + "\n".join(lines), encoding="utf-8")
    old = list(parse_assignments(earlier))
    new = list(parse_assignments(FIXTURES / "tamo.sample.txt"))
    assert old == new
