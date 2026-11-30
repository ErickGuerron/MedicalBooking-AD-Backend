"""Import the full WHO ICD-11 catalog (MMS linearization) into catalogo_cie11, all or nothing.

    uv run python -m medicalbooking.workers.import_cie11 --dry-run
    uv run python -m medicalbooking.workers.import_cie11

Step 1 walks the linearization from its root and collects every entity with a theCode (no writes).
Step 2 writes them in one transaction: codes that are missing are inserted as active; a title that
already exists is never overwritten, because a catalog maintainer may have changed it.

Bounds: the walk fails (never truncates) when it passes MAX_DEPTH or MAX_ENTITIES. Requests are
spaced by REQUEST_DELAY_SECONDS; 429 and 5xx responses are retried with backoff, then the run fails.

Exit 0 on success, 1 on any failure. Only counts and the source and failure kind are printed,
never a response body, a URL with credentials or a secret.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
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


def _fetch_with_retry(
    fetch: Callable[[str], dict[str, Any]],
    url: str,
    delay: float,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    sleep(delay)  # rate limit: every request is preceded by a short pause
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return fetch(url)
        except ExternalSourceError as error:
            if not _retryable(error.kind) or attempt == MAX_ATTEMPTS:
                raise
            sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
    raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover


def _coded_entity(entity: dict[str, Any]) -> Cie11Code | None:
    code = entity.get("theCode")
    if not code:
        return None
    title = _strip_markup(entity.get("title") or "")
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


def _real_write(settings: Settings, codes: list[Cie11Code]) -> dict[str, int]:
    engine = create_database_engine(settings)
    try:
        return write_catalog(engine, codes)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import the full WHO ICD-11 catalog.")
    parser.add_argument("--dry-run", action="store_true", help="fetch and count, write nothing")
    args = parser.parse_args(argv)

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
    return run(
        fetch=icd.linearization_entity,
        write=lambda codes: _real_write(settings, codes),
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
