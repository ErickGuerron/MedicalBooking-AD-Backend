"""Import WHO ICD-11 codes into catalogo_cie11, all or nothing.

Full catalog (walks the MMS linearization from its root):

    uv run python -m medicalbooking.workers.import_cie11 --dry-run
    uv run python -m medicalbooking.workers.import_cie11

Curated list (one code per line; only these codes are looked up with the WHO search):

    uv run python -m medicalbooking.workers.import_cie11 --codes-file <path> --dry-run
    uv run python -m medicalbooking.workers.import_cie11 --codes-file <path>
    uv run python -m medicalbooking.workers.import_cie11 --codes-file <path> --allow-missing \
        --missing-out <path>

Step 1 collects the codes (no writes). Step 2 writes them in one transaction: codes that are missing
are inserted as active; a title that already exists is never overwritten, because a catalog
maintainer may have changed it.

Curated mode, --review-out PATH (with --codes-file): one TSV line per resolved code,
"code<TAB>title<TAB>group", where group is the nearest "# ..." comment above the code in the file.

Curated mode: each code is looked up with WHO codeinfo (404 means missing); its stemId entity is
fetched, and the code is accepted only when that entity's "code" equals the requested code exactly.
A code that fails either check is missing. The run fails when any code is missing unless
--allow-missing is given; --missing-out writes the missing codes one per line (also on a dry run,
which is the review step).

Bounds: the walk fails (never truncates) when it passes MAX_DEPTH or MAX_ENTITIES. Requests are
spaced by REQUEST_DELAY_SECONDS; 429 and 5xx responses are retried with backoff, then the run fails.

Exit 0 on success, 1 on any failure. Only counts and the source and failure kind are printed,
never a response body, a URL with credentials, a secret or the value of a bad codes-file line.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from medicalbooking.config import Settings
from medicalbooking.modules.clinical.infrastructure.external_sources import (
    ICD_RELEASE,
    ExternalSourceError,
    Icd11,
    _strip_markup,
)
from medicalbooking.shared.infrastructure.database import create_database_engine

logger = logging.getLogger(__name__)

MAX_DEPTH = 12
MAX_ENTITIES = 100_000
REQUEST_DELAY_SECONDS = 0.2
MAX_ATTEMPTS = 4
BACKOFF_SECONDS = 2.0
BATCH_SIZE = 500  # one MERGE per batch, all batches inside the same transaction
CODE_MAX_LENGTH = 20  # catalogo_cie11.codigo varchar(20)
TITLE_MAX_LENGTH = 300  # catalogo_cie11.titulo nvarchar(300)
SEEDED_CODES = ("BA00", "5A10", "5A11", "CA23")  # always requested in curated mode
CODE_PATTERN = re.compile(r"[0-9A-Z]{1,4}(\.[0-9A-Z]{1,4})*")
ALLOWED_ROOT = Path(__file__).resolve().parents[3]  # the repository root


def _repo_path(raw: Path | str) -> Path:
    """Resolve a file the importer reads or writes; refuse any path outside the repository.

    resolve() follows symlinks and '..', so an escape cannot pass the check. The message names
    no path.
    """
    resolved = Path(raw).resolve()
    if not resolved.is_relative_to(ALLOWED_ROOT):
        raise ValueError("path must be inside the repository")
    return resolved


class CodesFileError(Exception):
    """A codes-file line is not a valid ICD-11 code. Only its line number is reported."""

    def __init__(self, line: int) -> None:
        super().__init__(f"line {line}")
        self.line = line


class WalkBoundError(Exception):
    """The walk reached MAX_DEPTH or MAX_ENTITIES. Its data would be incomplete, so it fails."""

    def __init__(self, bound: str) -> None:
        super().__init__(bound)
        self.bound = bound


class CatalogError(Exception):
    """An entity cannot be stored in catalogo_cie11 (empty or too long). Nothing is written."""


@dataclass(frozen=True)
class Cie11Code:
    code: str
    title: str


def missing_credentials(client_id: str | None, client_secret: Any) -> list[str]:
    missing: list[str] = []
    if not client_id:
        missing.append("ICD11_CLIENT_ID")
    if not _secret_value(client_secret):
        missing.append("ICD11_CLIENT_SECRET")
    return missing


def _secret_value(value: Any) -> str:
    if value is None:
        return ""
    return value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)


def _https(url: str) -> str:
    return url.replace("http://", "https://", 1) if url.startswith("http://") else url


def _retryable(kind: str) -> bool:
    return kind == "http_429" or kind.startswith("http_5")


def _with_retry[T](call: Callable[[], T], delay: float, sleep: Callable[[float], None]) -> T:
    sleep(delay)  # rate limit: every request is preceded by a short pause
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return call()
        except ExternalSourceError as error:
            if not _retryable(error.kind) or attempt == MAX_ATTEMPTS:
                raise
            sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
    raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover


def _fetch_with_retry(
    fetch: Callable[[str], dict[str, Any]],
    url: str,
    delay: float,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    return _with_retry(partial(fetch, url), delay, sleep)


def _title_text(value: Any) -> str:
    """Title text: the "@value" of a language object, or a plain string; markup stripped."""
    if isinstance(value, dict):
        value = value.get("@value")
    if isinstance(value, str):
        return _strip_markup(value)
    return ""


def _coded_entity(entity: dict[str, Any]) -> Cie11Code | None:
    code = entity.get("code")
    if not isinstance(code, str) or not code:
        return None
    title = _title_text(entity.get("title"))
    if len(code) > CODE_MAX_LENGTH or not title or len(title) > TITLE_MAX_LENGTH:
        raise CatalogError("entity does not fit catalogo_cie11")
    return Cie11Code(code=code, title=title)


def walk(
    fetch: Callable[[str], dict[str, Any]],
    root: str = ICD_RELEASE,
    *,
    delay: float = REQUEST_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Cie11Code]:
    """Collect every coded entity below root. Fails with WalkBoundError instead of truncating."""
    collected: dict[str, Cie11Code] = {}
    seen: set[str] = set()
    stack: list[tuple[str, int]] = [(_https(root), 0)]
    while stack:
        url, depth = stack.pop()
        if url in seen:
            continue
        if depth > MAX_DEPTH:
            raise WalkBoundError("depth")
        if len(seen) >= MAX_ENTITIES:
            raise WalkBoundError("entities")
        seen.add(url)
        entity = _fetch_with_retry(fetch, url, delay, sleep)
        coded = _coded_entity(entity)
        if coded is not None:
            collected.setdefault(coded.code, coded)
        for child in entity.get("child") or []:
            stack.append((_https(child), depth + 1))
    return list(collected.values())


def parse_codes_file(path: Path) -> list[str]:
    """Requested codes: one per line, blanks and # comments ignored, uppercased, de-duplicated.

    The seeded codes are always included. Raises CodesFileError with the first invalid line, and
    ValueError when the path is outside the repository (before anything is read).
    """
    requested: dict[str, None] = {}
    lines = _repo_path(path).read_text(encoding="utf-8-sig").splitlines()
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        code = line.upper()
        if len(code) > CODE_MAX_LENGTH or not CODE_PATTERN.fullmatch(code):
            raise CodesFileError(number)
        requested[code] = None
    for code in SEEDED_CODES:
        requested.setdefault(code, None)
    return list(requested)


def parse_code_groups(path: Path) -> dict[str, str]:
    """Map each requested code to the nearest "# ..." comment above it ("" when there is none).

    Blank lines do not reset the group. Seeded codes absent from the file map to "".
    """
    groups: dict[str, str] = {}
    group = ""
    for raw in _repo_path(path).read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line.startswith("#"):
            group = line.lstrip("#").strip()
        elif line:
            groups.setdefault(line.upper(), group)
    for code in SEEDED_CODES:
        groups.setdefault(code, "")
    return groups


def _review_lines(resolved: list[Cie11Code], groups: dict[str, str]) -> str:
    """One TSV line per resolved code: code, title, group. Tabs and newlines become spaces."""

    def cell(value: str) -> str:
        return re.sub(r"[\t\r\n]+", " ", value).strip()

    return "".join(
        f"{cell(c.code)}\t{cell(c.title)}\t{cell(groups.get(c.code, ''))}\n" for c in resolved
    )


def resolve_codes(
    codes: list[str],
    info: Callable[[str], dict[str, Any]],
    fetch: Callable[[str], dict[str, Any]],
    *,
    delay: float = REQUEST_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[Cie11Code], list[str]]:
    """Return (resolved, missing).

    A code is missing when WHO answers 404 for it, when codeinfo names another code, when it gives
    no stemId, or when the stemId entity's "code" is not exactly the requested code. Any other
    client error is raised: the run fails instead of calling the code missing.
    """
    resolved: list[Cie11Code] = []
    missing: list[str] = []
    for code in codes:
        try:
            answer = _with_retry(partial(info, code), delay, sleep)
        except ExternalSourceError as error:
            if error.kind != "http_404":
                raise
            missing.append(code)
            continue
        stem = answer.get("stemId")
        if answer.get("code") != code or not isinstance(stem, str) or not stem:
            missing.append(code)
            continue
        entity = _with_retry(partial(fetch, _https(stem)), delay, sleep)
        coded = _coded_entity(entity) if entity.get("code") == code else None
        if coded is None:
            missing.append(code)
        else:
            resolved.append(coded)
    return resolved, missing


def _merge_sql(size: int) -> str:
    # Only bind-parameter names are interpolated (from an integer); every value is bound.
    values = ", ".join(f"(:c{i}, :t{i})" for i in range(size))
    return (
        "MERGE [catalogo_cie11] AS target "  # noqa: S608
        f"USING (VALUES {values}) AS source ([codigo], [titulo]) "
        "ON target.[codigo] = source.[codigo] "
        "WHEN NOT MATCHED THEN INSERT ([codigo], [titulo], [activo]) "
        "VALUES (source.[codigo], source.[titulo], 1);"
    )


def _batches(items: list[Cie11Code]) -> Iterable[list[Cie11Code]]:
    for start in range(0, len(items), BATCH_SIZE):
        yield items[start : start + BATCH_SIZE]


def write_catalog(engine: Engine, codes: list[Cie11Code]) -> dict[str, int]:
    """Insert the missing codes and count the existing ones whose title would differ.

    The MERGE has only a WHEN NOT MATCHED branch, so an existing row is never updated by this run.
    Any failure raises inside the transaction and SQL Server rolls back every earlier batch.
    """
    wanted = {c.code: c.title for c in codes}
    with engine.begin() as conn:
        existing = {
            row[0]: row[1]
            for row in conn.execute(text("SELECT codigo, titulo FROM catalogo_cie11")).all()
        }
        inserted = 0
        for batch in _batches(codes):
            params: dict[str, str] = {}
            for index, item in enumerate(batch):
                params[f"c{index}"] = item.code
                params[f"t{index}"] = item.title
            conn.execute(text(_merge_sql(len(batch))), params)
        for code in wanted:
            if code not in existing:
                inserted += 1
    updated_skipped = sum(
        1 for code, title in wanted.items() if code in existing and existing[code] != title
    )
    return {"inserted": inserted, "updated_skipped": updated_skipped}


def run(
    *,
    fetch: Callable[[str], dict[str, Any]],
    write: Callable[[list[Cie11Code]], dict[str, int]],
    dry_run: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    try:
        codes = walk(fetch, sleep=sleep)
    except WalkBoundError as error:
        print(f"import aborted before any write: walk bound reached ({error.bound})")
        return 1
    except ExternalSourceError as error:
        print(f"import aborted before any write: {error.source} {error.kind}")
        return 1
    except CatalogError:
        print("import aborted before any write: an entity does not fit the catalog")
        return 1
    print(f"cie11_entities={len(codes)}")
    if dry_run:
        print("dry run: nothing written")
        return 0
    try:
        counts = write(codes)
    except Exception as error:  # any database failure: the transaction is already rolled back
        logger.error("cie11 import failed: %s", type(error).__name__)
        print(f"import rolled back, nothing kept: {type(error).__name__}")
        return 1
    print(f"inserted={counts['inserted']} updated_skipped={counts['updated_skipped']}")
    return 0


def run_codes(
    *,
    codes: list[str],
    info: Callable[[str], dict[str, Any]],
    fetch: Callable[[str], dict[str, Any]],
    write: Callable[[list[Cie11Code]], dict[str, int]],
    dry_run: bool,
    allow_missing: bool,
    missing_out: Path | None,
    sleep: Callable[[float], None] = time.sleep,
    review_out: Path | None = None,
    groups: dict[str, str] | None = None,
) -> int:
    try:
        resolved, missing = resolve_codes(codes, info, fetch, sleep=sleep)
    except ExternalSourceError as error:
        print(f"import aborted before any write: {error.source} {error.kind}")
        return 1
    except CatalogError:
        print("import aborted before any write: an entity does not fit the catalog")
        return 1
    print(f"codes_requested={len(codes)} resolved={len(resolved)} missing={len(missing)}")
    # Both output paths are checked before either file is written.
    try:
        missing_target = _repo_path(missing_out) if missing_out is not None else None
        review_target = _repo_path(review_out) if review_out is not None else None
    except ValueError as error:
        print(f"output not written: {error}")
        return 1
    if missing_target is not None:
        try:
            missing_target.write_text("".join(f"{code}\n" for code in missing), encoding="utf-8")
        except OSError as error:
            print(f"missing list not written: {type(error).__name__}")
            return 1
    if review_target is not None:
        try:
            review_target.write_text(_review_lines(resolved, groups or {}), encoding="utf-8")
        except OSError as error:
            print(f"review file not written: {type(error).__name__}")
            return 1
    if missing and not allow_missing:
        print("import aborted before any write: missing codes (see --missing-out)")
        return 1
    if dry_run:
        print("dry run: nothing written")
        return 0
    try:
        counts = write(resolved)
    except Exception as error:  # any database failure: the transaction is already rolled back
        logger.error("cie11 import failed: %s", type(error).__name__)
        print(f"import rolled back, nothing kept: {type(error).__name__}")
        return 1
    print(f"inserted={counts['inserted']} updated_skipped={counts['updated_skipped']}")
    return 0


def _real_write(settings: Settings, codes: list[Cie11Code]) -> dict[str, int]:
    engine = create_database_engine(settings)
    try:
        return write_catalog(engine, codes)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import WHO ICD-11 codes into catalogo_cie11.")
    parser.add_argument("--dry-run", action="store_true", help="resolve and count, write nothing")
    parser.add_argument(
        "--codes-file",
        type=Path,
        help="import only the codes listed here (one per line) instead of the full catalog",
    )
    parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="with --codes-file: import the resolved codes even when some are missing",
    )
    parser.add_argument(
        "--missing-out",
        type=Path,
        help="with --codes-file: write the missing codes to this file, one per line",
    )
    parser.add_argument(
        "--review-out",
        type=Path,
        help="with --codes-file: write code, title and group of each resolved code (TSV)",
    )
    args = parser.parse_args(argv)
    if args.codes_file is None and (
        args.allow_missing or args.missing_out is not None or args.review_out is not None
    ):
        parser.error("--allow-missing, --missing-out and --review-out require --codes-file")

    codes: list[str] | None = None
    groups: dict[str, str] = {}
    if args.codes_file is not None:
        # Checked before settings and any network call; the file is not echoed.
        try:
            codes = parse_codes_file(args.codes_file)
            groups = parse_code_groups(args.codes_file)
        except CodesFileError as error:
            print(f"codes file rejected: {error} is not a valid ICD-11 code")
            return 1
        except (OSError, UnicodeDecodeError) as error:
            print(f"codes file cannot be read: {type(error).__name__}")
            return 1
        except ValueError as error:  # outside the repository; the message names no path
            print(f"codes file rejected: {error}")
            return 1
        # Output paths are refused here too, so an outside path never costs a walk.
        try:
            for output in (args.missing_out, args.review_out):
                if output is not None:
                    _repo_path(output)
        except ValueError as error:
            print(f"output not written: {error}")
            return 1

    try:
        settings = Settings()
    except Exception as error:
        # Settings errors can echo the offending value; report the type only.
        print(f"worker configuration failed: {type(error).__name__}")
        return 1
    missing = missing_credentials(settings.icd11_client_id, settings.icd11_client_secret)
    if missing:
        print("import not started: missing credentials: " + ", ".join(missing))
        return 1

    icd = Icd11(settings.icd11_client_id or "", _secret_value(settings.icd11_client_secret))
    if codes is not None:
        return run_codes(
            codes=codes,
            info=icd.code_info,
            fetch=icd.linearization_entity,
            write=lambda resolved: _real_write(settings, resolved),
            dry_run=args.dry_run,
            allow_missing=args.allow_missing,
            missing_out=args.missing_out,
            review_out=args.review_out,
            groups=groups,
        )
    return run(
        fetch=icd.linearization_entity,
        write=lambda resolved: _real_write(settings, resolved),
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
