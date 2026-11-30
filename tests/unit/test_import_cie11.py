"""One-shot ICD-11 catalog importer: walk, bounds, retries, credentials, dry run and transaction.

No network and no database: the HTTP side is a fake tree and the engine is a recording fake.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr

from medicalbooking.modules.clinical.infrastructure.external_sources import (
    ICD_RELEASE,
    ExternalSourceError,
)
from medicalbooking.workers import import_cie11
from medicalbooking.workers.import_cie11 import (
    Cie11Code,
    WalkBoundError,
    missing_credentials,
    run,
    walk,
    write_catalog,
)

ROOT = ICD_RELEASE
CHAPTER = ROOT + "1"
BLOCK = ROOT + "2"
CATEGORY = ROOT + "3"


def _tree() -> dict[str, dict[str, Any]]:
    return {
        ROOT: {"title": "MMS", "child": [CHAPTER, BLOCK]},
        CHAPTER: {
            "theCode": "BA00",
            "title": "Hipertensión <em class='x'>esencial</em>",
            # A child link may still come as http://; the walk must request it over https.
            "child": [CATEGORY.replace("https://", "http://")],
        },
        CATEGORY: {"theCode": "BA01", "title": "Otra forma", "child": []},
        BLOCK: {"title": "Capítulo sin código", "child": []},
    }


class FakeTree:
    """Serves entity JSON by URL, recording every request and raising scripted errors first."""

    def __init__(self, nodes: dict[str, dict[str, Any]], failures=None) -> None:
        self.nodes = nodes
        self.failures: dict[str, list[Exception]] = failures or {}
        self.requested: list[str] = []

    def __call__(self, url: str) -> dict[str, Any]:
        self.requested.append(url)
        if self.failures.get(url):
            raise self.failures[url].pop(0)
        return self.nodes[url]


class FakeResult:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    def all(self) -> list[tuple]:
        return self._rows


class FakeConn:
    def __init__(self, engine: FakeEngine) -> None:
        self._engine = engine

    def execute(self, statement, params: dict | None = None) -> FakeResult:
        sql = str(statement)
        self._engine.statements.append((sql, dict(params or {})))
        if params and "BA01" in params.values() and self._engine.fail_on_code == "BA01":
            raise RuntimeError("connection lost")
        if sql.startswith("SELECT"):
            return FakeResult(list(self._engine.existing))
        return FakeResult([])


class FakeEngine:
    """Records one transaction: commit on success, rollback when the block raises."""

    def __init__(self, existing=(), fail_on_code: str | None = None) -> None:
        self.existing = list(existing)
        self.fail_on_code = fail_on_code
        self.statements: list[tuple[str, dict]] = []
        self.begins = 0
        self.commits = 0
        self.rollbacks = 0

    def begin(self):
        engine = self

        class _Transaction:
            def __enter__(self_inner):
                engine.begins += 1
                return FakeConn(engine)

            def __exit__(self_inner, exc_type, exc, tb):
                if exc_type is None:
                    engine.commits += 1
                else:
                    engine.rollbacks += 1
                return False

        return _Transaction()


def _no_sleep(_seconds: float) -> None:
    return None


def test_walk_collects_only_entities_with_a_code_and_strips_markup() -> None:
    tree = FakeTree(_tree())

    codes = walk(tree, ROOT, sleep=_no_sleep)

    assert codes == [
        Cie11Code("BA00", "Hipertensión esencial"),
        Cie11Code("BA01", "Otra forma"),
    ]
    assert len(tree.requested) == 4
    assert all(url.startswith("https://") for url in tree.requested)


def test_walk_fails_when_the_depth_bound_is_reached_and_nothing_is_written(monkeypatch) -> None:
    monkeypatch.setattr(import_cie11, "MAX_DEPTH", 2)
    nodes = {
        ROOT: {"child": [ROOT + "a"]},
        ROOT + "a": {"child": [ROOT + "b"]},
        ROOT + "b": {"child": [ROOT + "c"]},
        ROOT + "c": {"theCode": "ZZ99", "title": "Demasiado profundo", "child": []},
    }
    engine = FakeEngine()

    with pytest.raises(WalkBoundError):
        walk(FakeTree(nodes), ROOT, sleep=_no_sleep)

    code = run(
        fetch=FakeTree(nodes),
        write=lambda codes: write_catalog(engine, codes),
        dry_run=False,
        sleep=_no_sleep,
    )
    assert code == 1
    assert engine.begins == 0


def test_walk_fails_when_the_entity_bound_is_reached(monkeypatch) -> None:
    monkeypatch.setattr(import_cie11, "MAX_ENTITIES", 2)
    nodes = {ROOT: {"child": [ROOT + "a", ROOT + "b", ROOT + "c"]}}
    nodes.update({ROOT + x: {"child": []} for x in "abc"})

    with pytest.raises(WalkBoundError):
        walk(FakeTree(nodes), ROOT, sleep=_no_sleep)


def test_a_429_is_retried_and_the_walk_succeeds() -> None:
    sleeps: list[float] = []
    failures = {CHAPTER: [ExternalSourceError("ICD-11", "http_429")]}
    tree = FakeTree(_tree(), failures=failures)

    codes = walk(tree, ROOT, sleep=sleeps.append)

    assert [c.code for c in codes] == ["BA00", "BA01"]
    assert tree.requested.count(CHAPTER) == 2
    assert sleeps, "a backoff sleep must happen before the retry"


def test_repeated_5xx_fails_after_the_bounded_attempts() -> None:
    failures = {CHAPTER: [ExternalSourceError("ICD-11", "http_503") for _ in range(10)]}
    tree = FakeTree(_tree(), failures=failures)

    with pytest.raises(ExternalSourceError):
        walk(tree, ROOT, sleep=_no_sleep)

    assert tree.requested.count(CHAPTER) == import_cie11.MAX_ATTEMPTS


def test_missing_credentials_name_the_variables_and_never_a_value() -> None:
    missing = missing_credentials(None, None)
    assert missing == ["ICD11_CLIENT_ID", "ICD11_CLIENT_SECRET"]

    assert missing_credentials("id-value", SecretStr("s3cr3t-value")) == []
    assert missing_credentials("", SecretStr("s3cr3t-value")) == ["ICD11_CLIENT_ID"]


def test_main_stops_before_any_http_call_when_credentials_are_missing(monkeypatch, capsys) -> None:
    constructed: list[object] = []

    class FakeSettings:
        icd11_client_id = ""
        icd11_client_secret = SecretStr("s3cr3t-value")

    class RecordingIcd11:
        def __init__(self, *args) -> None:
            constructed.append(args)

    monkeypatch.setattr(import_cie11, "Settings", FakeSettings)
    monkeypatch.setattr(import_cie11, "Icd11", RecordingIcd11)

    code = import_cie11.main(["--dry-run"])

    captured = capsys.readouterr()
    assert code == 1
    assert constructed == []
    assert "ICD11_CLIENT_ID" in captured.out
    assert "s3cr3t-value" not in captured.out + captured.err


def test_dry_run_counts_the_codes_and_writes_nothing(capsys) -> None:
    engine = FakeEngine()

    code = run(
        fetch=FakeTree(_tree()),
        write=lambda codes: write_catalog(engine, codes),
        dry_run=True,
        sleep=_no_sleep,
    )

    assert code == 0
    assert "cie11_entities=2" in capsys.readouterr().out
    assert engine.begins == 0


def test_real_run_writes_every_code_in_one_transaction(capsys) -> None:
    engine = FakeEngine()

    code = run(
        fetch=FakeTree(_tree()),
        write=lambda codes: write_catalog(engine, codes),
        dry_run=False,
        sleep=_no_sleep,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "inserted=2 updated_skipped=0" in out
    assert engine.begins == 1
    assert engine.commits == 1
    assert engine.rollbacks == 0
    merge_params = [p for sql, p in engine.statements if sql.startswith("MERGE")]
    assert {"BA00", "BA01"} <= {v for p in merge_params for v in p.values()}


def test_a_failure_mid_write_rolls_back_the_whole_transaction(monkeypatch, capsys) -> None:
    monkeypatch.setattr(import_cie11, "BATCH_SIZE", 1)
    engine = FakeEngine(fail_on_code="BA01")

    code = run(
        fetch=FakeTree(_tree()),
        write=lambda codes: write_catalog(engine, codes),
        dry_run=False,
        sleep=_no_sleep,
    )

    out = capsys.readouterr().out
    assert code == 1
    assert "inserted=" not in out
    assert engine.rollbacks == 1
    assert engine.commits == 0


def test_an_existing_title_is_never_overwritten(capsys) -> None:
    engine = FakeEngine(existing=[("BA00", "Título fijado por el equipo")])

    code = run(
        fetch=FakeTree(_tree()),
        write=lambda codes: write_catalog(engine, codes),
        dry_run=False,
        sleep=_no_sleep,
    )

    assert code == 0
    assert "inserted=1 updated_skipped=1" in capsys.readouterr().out
    merge_sql = [sql for sql, _ in engine.statements if sql.startswith("MERGE")]
    assert merge_sql, "the write must go through a MERGE"
    assert all("WHEN NOT MATCHED" in sql and "UPDATE" not in sql for sql in merge_sql)
