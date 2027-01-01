"""Earlier years of the three total figures, one copied column per year (#83).

Only totals: total enrollment, the all-students chronic absenteeism rate and
total teaching FTE. Each prior file is read by the same parser as the current
one, with the same drift refusals, and every cell keeps its own state. Nothing
here subtracts, averages or compares one year with another (ADR 0002).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from homeroom.absenteeism import TOTAL_CATEGORY as ABSENTEEISM_TOTAL
from homeroom.context import (
    district_key,
    load_absenteeism_context,
    load_assignment_context,
    load_context,
)
from homeroom.enrollment import TOTAL_CATEGORY
from homeroom.measures import Measure
from homeroom.profiles import _absenteeism_rows, _assignment_rows, _school_rows

#: Decided 2027-01-01: two years earlier than the current one, no more.
MAX_PRIOR_YEARS = 2


#: Codes earlier D3 files carry that the current one does not, each defined on
#: CDE's file structure page (corpus/fsabd.txt). Only the ``TA`` total is read
#: from an earlier year, so these are accepted and never shown.
EARLIER_ABSENTEEISM_CODES = frozenset({"GZ", "GRK", "GRKN", "GRK8"})


class HistoryError(ValueError):
    """A prior-year file that cannot honestly sit beside the current one."""


@dataclass(frozen=True)
class PriorYear:
    """One earlier file's total figures. A missing entry is nothing published."""

    academic_year: str
    path: Path
    schools: Mapping[str, Measure]
    districts: Mapping[str, Measure]
    state: Measure

    def school(self, cds_code: str) -> Measure:
        return self.schools.get(cds_code, Measure.not_reported())

    def district(self, cds_code: str) -> Measure:
        return self.districts.get(district_key(cds_code), Measure.not_reported())


@dataclass(frozen=True)
class History:
    """The earlier years of each measure, newest first."""

    enrollment: tuple[PriorYear, ...] = field(default=())
    absenteeism: tuple[PriorYear, ...] = field(default=())
    assignments: tuple[PriorYear, ...] = field(default=())


def _enrollment_year(path: Path) -> PriorYear:
    year, schools = _school_rows(path)
    context = load_context(path)
    return PriorYear(
        academic_year=year,
        path=path,
        schools={
            cds: rows[TOTAL_CATEGORY].total
            for cds, rows in schools.items()
            if TOTAL_CATEGORY in rows
        },
        districts={key: one.total for key, one in context.districts.items()},
        state=context.state.total,
    )


def _absenteeism_year(path: Path) -> PriorYear:
    year, schools = _absenteeism_rows(path, EARLIER_ABSENTEEISM_CODES)
    context = load_absenteeism_context(path)
    return PriorYear(
        academic_year=year,
        path=path,
        schools={
            cds: rows[ABSENTEEISM_TOTAL].rate
            for cds, rows in schools.items()
            if ABSENTEEISM_TOTAL in rows
        },
        districts={
            key: one.category(ABSENTEEISM_TOTAL)
            for key, one in context.districts.items()
        },
        state=context.state.category(ABSENTEEISM_TOTAL),
    )


def _assignments_year(path: Path) -> PriorYear:
    year, schools = _assignment_rows(path)
    context = load_assignment_context(path)
    return PriorYear(
        academic_year=year,
        path=path,
        schools={cds: row.total for cds, row in schools.items()},
        districts={key: one.total for key, one in context.districts.items()},
        state=context.state.total,
    )


def _years(
    measure: str,
    paths: tuple[Path, ...],
    current: str | None,
    load: Callable[[Path], PriorYear],
) -> tuple[PriorYear, ...]:
    if not paths:
        return ()
    if current is None:
        raise HistoryError(f"prior {measure} files given without the current one")
    if len(paths) > MAX_PRIOR_YEARS:
        raise HistoryError(
            f"{measure}: {len(paths)} prior files, at most {MAX_PRIOR_YEARS}"
        )
    found = sorted(
        (load(path) for path in paths), key=lambda p: p.academic_year, reverse=True
    )
    years = [p.academic_year for p in found]
    if len(set(years)) != len(years) or any(year >= current for year in years):
        raise HistoryError(
            f"{measure}: prior years {years} must differ and be before {current}"
        )
    return tuple(found)


def load_history(
    *,
    enrollment: tuple[Path, ...] = (),
    enrollment_year: str,
    absenteeism: tuple[Path, ...] = (),
    absenteeism_year: str | None = None,
    assignments: tuple[Path, ...] = (),
    assignments_year: str | None = None,
) -> History:
    return History(
        enrollment=_years("enrollment", enrollment, enrollment_year, _enrollment_year),
        absenteeism=_years(
            "absenteeism", absenteeism, absenteeism_year, _absenteeism_year
        ),
        assignments=_years(
            "teacher assignment", assignments, assignments_year, _assignments_year
        ),
    )
