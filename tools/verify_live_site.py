#!/usr/bin/env python3
"""Fail when homeroom.chelseakr.com is not the site this checkout publishes.

These pages carry absenteeism and enrollment numbers about a named public
school, so a stale one is not a cosmetic defect: it is a wrong number in front
of a parent. `make pages` grades the markup, `make determinism` grades the
build, and pages.yml refuses to publish without `site/index.html` and
`site/CNAME`. All of that grades the checkout. Nothing has ever graded the
bytes a reader receives, so a pages run that failed, never fired, or published
an older commit would leave every gate green while the served page said
something else, and nothing in this repository could tell.

This is the check for the deployment. It reads the committed `site/` tree,
which is exactly what pages.yml uploads, fetches from it over HTTPS, and fails
naming every byte-level difference.

    python3 tools/verify_live_site.py

It fetched every published file until 2026-09-05, when the site went from one
school to all 10,534 and that became 21,076 requests and 836MB pulled from the
origin, daily. So the comparison is split by what the two halves can go wrong.

Everything that is not a school page -- index, sitemap, robots, CNAME, the
cards, every ask page -- is compared on every run. That is the half a stale or
failed deploy shows up in first: the index and the sitemap change whenever the
site does, so a deployment behind the checkout cannot hide there.

The school pages rotate. Each run compares a bounded window of them, chosen by
the UTC date, so a run is cheap, consecutive runs walk the corpus, and every
page is reached in time. `--sample 0` compares all of them, which is the right
thing to do by hand after a publish and the wrong thing to do to the origin
every morning.

There is no rebuild step here, and that is deliberate rather than an omission.
`make site` reads the acquired CDE extracts under `data/raw/`, which are not
committed, so the page cannot be regenerated from a bare checkout. The
committed `site/` tree is therefore the published artifact itself, and it is
what `make pages` and the determinism gate already hold to the code. What was
missing was any check that the deployment carries it.

Vacuity is the failure mode a check like this is most exposed to, so three
things are refused outright instead of being reported as a pass:

  * an empty or short comparison set, because a sentinel that compares nothing
    and prints OK is worse than no sentinel at all (`--minimum`);
  * any fetch that does not return HTTP 200, an unreachable host included;
  * an origin that answers a guaranteed-missing path with anything but 404,
    which is how a catch-all would make every matching comparison meaningless.

Exit codes: 0 the live surface is the published surface, 1 it is not, 4 the
check could not run.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import secrets
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[1]

# The published origin, and the tree the deploy uploads to it.
LIVE_URL = "https://homeroom.chelseakr.com/"
PUBLISHED_DIR = REPO / "site"

# Every file under site/ is uploaded, and the host serves all of them, CNAME
# included (it is an ordinary object to the CDN, and a deploy that dropped it
# would unset the custom domain).
NOT_PUBLISHED: frozenset[str] = frozenset()

# The floor under the comparison set. A sentinel that finds nothing to compare
# and prints OK is worse than no sentinel, so a set smaller than this is a
# failure and not a pass. Eight files are published today: index, robots,
# sitemap, CNAME, and a school page and an ask page in each of two languages.
# The floor is the four that are structural rather than per-school, so removing
# a school does not trip it and emptying the tree does.
MINIMUM_FILES = 4

# Regenerating the published tree before comparing it, so the bytes checked
# against the deployment are bytes the code still produces. None where the
# published tree cannot be regenerated offline; see the note above.
REBUILD_COMMAND: tuple[str, ...] | None = None

# How many school pages one run compares, and the knob that turns rotation off.
# At 21,069 published school pages a full sweep is 836MB from the origin, so the
# daily run takes a window and the windows advance. 200 is ~8MB a run and walks
# the corpus in about fifteen weeks.
SAMPLE_SCHOOL_PAGES = 200

# The page a missing address answers with (src/homeroom/missing.py). Named here
# rather than imported: this file runs from a bare checkout with nothing
# installed. tests/test_live_sentinel.py holds the two names to each other.
MISSING_PAGE = "404.html"

MAXIMUM_FILE_BYTES = 16 * 1024 * 1024
EXIT_DIFFERS = 1
EXIT_CANNOT_RUN = 4


class LiveSiteError(RuntimeError):
    """The live surface could not be verified against this checkout."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


class Origin:
    """Bounded HTTPS reads from one fixed public origin. Redirects are not followed."""

    def __init__(self, url: str, *, timeout_seconds: float) -> None:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.query
            or parts.fragment
        ):
            raise LiveSiteError(f"live URL {url!r} is not a canonical HTTPS origin")
        if not 1.0 <= timeout_seconds <= 60.0:
            raise LiveSiteError("timeout must be between 1 and 60 seconds")
        self.host = parts.hostname
        self.base = parts.path.rstrip("/")
        self.url = url
        self._timeout = timeout_seconds

    def target(self, relative: str, nonce: str) -> str:
        if relative.startswith("/") or "?" in relative or "#" in relative:
            raise LiveSiteError(f"relative path {relative!r} is not canonical")
        return f"{self.base}/{relative}?live-integrity={nonce}"

    def get(
        self,
        relative: str,
        *,
        nonce: str,
        maximum_bytes: int = MAXIMUM_FILE_BYTES,
    ) -> Response:
        target = self.target(relative, nonce)
        # The audit rule below is about HTTPSConnection used without certificate
        # verification: Python before 3.4.3 did not verify by default. This call
        # passes ssl.create_default_context(), which verifies both the chain and
        # the hostname, and is the condition the rule exists to require.
        # nosemgrep: httpsconnection-detected
        connection = http.client.HTTPSConnection(
            self.host, timeout=self._timeout, context=ssl.create_default_context()
        )
        try:
            connection.request(
                "GET",
                target,
                headers={
                    "Accept-Encoding": "identity",
                    "Cache-Control": "no-cache, no-store, max-age=0",
                    "Pragma": "no-cache",
                    "User-Agent": "homeroom-live-integrity/1",
                },
            )
            response = connection.getresponse()
            encoding = response.getheader("Content-Encoding")
            if encoding not in {None, "identity"}:
                raise LiveSiteError(
                    f"{target} came back {encoding}-encoded, not identity"
                )
            body = response.read(maximum_bytes + 1)
            if len(body) > maximum_bytes:
                raise LiveSiteError(
                    f"{target} exceeds the {maximum_bytes} byte read limit"
                )
            return Response(status=response.status, body=body)
        except (OSError, http.client.HTTPException) as exc:
            raise LiveSiteError(
                f"GET https://{self.host}{target} failed: {exc}"
            ) from exc
        finally:
            connection.close()


def short(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()[:16]


def regenerate_from_the_checkout() -> None:
    """Refuse to compare against a committed tree the code no longer produces."""
    if REBUILD_COMMAND is None:
        return
    # REBUILD_COMMAND is a literal constant declared at the top of this file, never
    # an argument and never read from the environment, and the call takes no shell.
    result = subprocess.run(  # noqa: S603
        list(REBUILD_COMMAND),
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise LiveSiteError(
            f"`{' '.join(REBUILD_COMMAND)}` failed, so the committed tree is not what "
            f"the code produces and there is nothing trustworthy to compare the live "
            f"surface with:\n{result.stdout}{result.stderr}"
        )


def published_paths() -> list[str]:
    """Every path the deploy publishes, served-relative, in a stable order."""
    if not PUBLISHED_DIR.is_dir():
        raise LiveSiteError(f"{PUBLISHED_DIR} is not a directory")
    relatives: list[str] = []
    for path in sorted(PUBLISHED_DIR.rglob("*")):
        if path.is_symlink():
            raise LiveSiteError(f"{path} is a symlink; refusing to publish-compare it")
        if not path.is_file():
            continue
        relative = path.relative_to(PUBLISHED_DIR).as_posix()
        if relative in NOT_PUBLISHED:
            continue
        relatives.append(relative)
    return relatives


#: Directories holding a page per county, district, city or ZIP (`homeroom/browse.py`).
BROWSE_DIRECTORIES = ("county/", "district/", "city/", "zip/")


def is_school_page(relative: str) -> bool:
    """A per-school page: `<cds>.<locale>.html` at the root, so not index or ask.

    And not the missing page. `404.html` sits at the root beside the school
    pages and is no school: it is one file, what every missing address answers
    with, so it belongs in the spine and is compared on every run rather than
    on the one day in fifteen weeks its turn would come round.
    """
    return (
        "/" not in relative
        and relative.endswith(".html")
        and relative not in ("index.html", MISSING_PAGE)
    )


def rotates(relative: str) -> bool:
    """A page there are too many of to fetch every morning.

    The school pages, and since 2026-09-05 the county and district pages that
    reach them -- 2,234 of those, which would otherwise have sat in the spine
    and been fetched in full on every run, undoing the bound this file exists to
    keep. What stays in the spine is the handful of site-level files plus the
    ask pages, which are published for the schools in `ASK_SCHOOLS` and are two.
    """
    return is_school_page(relative) or relative.startswith(BROWSE_DIRECTORIES)


def comparison_set(relatives: list[str], sample: int, offset: int) -> list[str]:
    """The spine every run compares, plus this run's window of school pages.

    The spine is everything a stale deploy shows up in immediately and there is
    little of it. The school and browse pages are the bulk, they change together
    or not at all, and comparing all of them daily is most of a gigabyte from
    the origin for a fact the index and the sitemap already carry. So they
    rotate, and `sample <= 0` turns that off and compares every one.
    """
    spine = [r for r in relatives if not rotates(r)]
    schools = [r for r in relatives if rotates(r)]
    if sample <= 0 or sample >= len(schools):
        return sorted(spine + schools)
    start = (offset * sample) % len(schools)
    window = [schools[(start + i) % len(schools)] for i in range(sample)]
    return sorted(spine + window)


def read_inventory(relatives: list[str]) -> dict[str, bytes]:
    """The bytes for exactly the paths being compared, keyed by served path."""
    inventory: dict[str, bytes] = {}
    for relative in relatives:
        path = PUBLISHED_DIR / relative
        payload = path.read_bytes()
        if not payload:
            raise LiveSiteError(
                f"{path} is empty; that is not an artifact worth comparing"
            )
        inventory[relative] = payload
    return inventory


def prove_the_origin_discriminates(origin: Origin, nonce: str) -> None:
    """A host that answers everything with 200 makes every comparison vacuous."""
    missing = f".live-integrity-guaranteed-missing-{nonce}"
    response = origin.get(missing, nonce=nonce, maximum_bytes=1024 * 1024)
    if response.status != 404:
        raise LiveSiteError(
            f"the origin answered a guaranteed-missing path with HTTP {response.status} "
            f"instead of 404, so a matching fetch would prove nothing: /{missing}"
        )


def compare(origin: Origin, inventory: dict[str, bytes], nonce: str) -> list[str]:
    differences: list[str] = []
    for relative, expected in sorted(inventory.items()):
        response = origin.get(relative, nonce=nonce)
        if response.status != 200:
            differences.append(
                f"{relative}: the live origin returned HTTP {response.status}; "
                f"this checkout publishes {len(expected)} bytes"
            )
            continue
        if response.body != expected:
            differences.append(
                f"{relative}: live sha256 {short(response.body)} "
                f"({len(response.body)} bytes) is not the published "
                f"{short(expected)} ({len(expected)} bytes)"
            )
    # The base path has to serve the index document too: a deploy that uploads the
    # file but stops serving the directory is still a broken publication.
    index = inventory.get("index.html")
    if index is not None:
        root = origin.get("", nonce=nonce)
        if root.status != 200:
            differences.append(f"/: the live origin returned HTTP {root.status}")
        elif root.body != index:
            differences.append(
                f"/: live sha256 {short(root.body)} is not the published "
                f"index.html {short(index)}"
            )
    return differences


def refuse_an_empty_comparison(count: int, minimum: int, what: str) -> None:
    """A check that compares nothing must fail, not pass."""
    if count < minimum:
        raise LiveSiteError(
            f"{what} holds {count} file(s), below the floor of {minimum}. "
            f"A check that compares nothing must fail, not pass."
        )


def refuse_unbounded_options(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Bounds on the knobs, so a typo cannot quietly turn the check into nothing."""
    if not 1 <= args.attempts <= 10:
        parser.error("--attempts must be between 1 and 10")
    if not 0 <= args.retry_seconds <= 120:
        parser.error("--retry-seconds must be between 0 and 120")
    if not 0 <= args.sample <= 25000:
        parser.error("--sample must be between 0 and 25000")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url", default=LIVE_URL, help=f"live site root (default {LIVE_URL})"
    )
    parser.add_argument("--timeout-seconds", type=float, default=20.0)
    parser.add_argument(
        "--minimum",
        type=int,
        default=MINIMUM_FILES,
        help="refuse to pass on fewer published files than this",
    )
    parser.add_argument(
        "--skip-rebuild",
        action="store_true",
        help="compare the committed tree without first regenerating it",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        default=3,
        help="how many times to look before reporting a difference (default 3)",
    )
    parser.add_argument(
        "--retry-seconds",
        type=float,
        default=20.0,
        help="seconds to wait between attempts, for a deploy to settle (default 20)",
    )
    parser.add_argument(
        "--sample",
        type=int,
        default=SAMPLE_SCHOOL_PAGES,
        help=(
            f"school pages to compare this run (default {SAMPLE_SCHOOL_PAGES}); "
            "0 compares every one of them"
        ),
    )
    parser.add_argument(
        "--sample-offset",
        type=int,
        default=None,
        help=(
            "which window of school pages to take; defaults to the UTC date, so "
            "consecutive days walk the corpus and a same-day re-run repeats"
        ),
    )
    args = parser.parse_args(argv)
    refuse_unbounded_options(parser, args)

    last_error: LiveSiteError | None = None
    differences: list[str] = []
    for attempt in range(1, args.attempts + 1):
        last_error = None
        try:
            if not args.skip_rebuild:
                regenerate_from_the_checkout()
            relatives = published_paths()
            refuse_an_empty_comparison(
                len(relatives), args.minimum, "the published tree"
            )
            offset = (
                args.sample_offset
                if args.sample_offset is not None
                else datetime.now(UTC).date().toordinal()
            )
            selected = comparison_set(relatives, args.sample, offset)
            refuse_an_empty_comparison(
                len(selected), args.minimum, "the comparison set"
            )
            inventory = read_inventory(selected)
            origin = Origin(args.url, timeout_seconds=args.timeout_seconds)
            nonce = secrets.token_hex(16)
            prove_the_origin_discriminates(origin, nonce)
            differences = compare(origin, inventory, nonce)
        except LiveSiteError as exc:
            last_error = exc
            differences = []
        if last_error is None and not differences:
            break
        if attempt < args.attempts:
            reason = last_error if last_error else f"{len(differences)} difference(s)"
            print(
                f"attempt {attempt}/{args.attempts}: {reason}; waiting "
                f"{args.retry_seconds:.0f}s in case a deploy is still settling",
                file=sys.stderr,
            )
            time.sleep(args.retry_seconds)
    if last_error is not None:
        print(f"live integrity check could not run: {last_error}", file=sys.stderr)
        return EXIT_CANNOT_RUN

    if differences:
        print(
            f"The live surface at {origin.url} is not what this checkout publishes.",
            file=sys.stderr,
        )
        for difference in differences:
            print(f"  {difference}", file=sys.stderr)
        print(
            "\nRe-run the pages workflow to publish the committed site/, or find out why the deployment is behind it.",
            file=sys.stderr,
        )
        return EXIT_DIFFERS

    total = sum(len(payload) for payload in inventory.values())
    schools = sum(1 for relative in inventory if is_school_page(relative))
    published = len(published_paths())
    print(
        f"{origin.url} serves exactly what this checkout publishes: "
        f"{len(inventory)} of {published} file(s) compared, {total} bytes, "
        f"{schools} of them school pages."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
