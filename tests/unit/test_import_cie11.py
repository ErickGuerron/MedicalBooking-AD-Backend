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


# --- curated codes mode (--codes-file) -------------------------------------------------------

BA00_URL = ROOT + "ba00"
BA01_URL = ROOT + "ba01"
WRONG_URL = ROOT + "wrong"
LOWER_URL = ROOT + "lower"


def _codes_nodes() -> dict[str, dict[str, Any]]:
    return {
        BA00_URL: {"theCode": "BA00", "title": "Hipertensión <em>esencial</em>"},
        BA01_URL: {"theCode": "BA01", "title": "Otra forma"},
        WRONG_URL: {"theCode": "BA0", "title": "Código distinto"},
        LOWER_URL: {"theCode": "ba00", "title": "Minúsculas"},
    }


class FakeIcd:
    """Search hits by term (recorded) and entity JSON by URL; scripted search errors first."""

    def __init__(self, hits, nodes=None, search_failures=None) -> None:
        self.hits: dict[str, list[str]] = hits
        self.searched: list[str] = []
        self.search_failures: dict[str, list[Exception]] = search_failures or {}
        self.entities = FakeTree(nodes if nodes is not None else _codes_nodes())

    def search(self, term: str) -> list[str]:
        self.searched.append(term)
        if self.search_failures.get(term):
            raise self.search_failures[term].pop(0)
        return list(self.hits.get(term, []))

    def fetch(self, url: str) -> dict[str, Any]:
        return self.entities(url)


def _http(url: str) -> str:
    return url.replace("https://", "http://", 1)


def _codes_run(engine: FakeEngine, icd: FakeIcd, codes, **overrides) -> int:
    options = {
        "dry_run": False,
        "allow_missing": False,
        "missing_out": None,
        "sleep": _no_sleep,
    }
    options.update(overrides)
    return import_cie11.run_codes(
        codes=codes,
        search=icd.search,
        fetch=icd.fetch,
        write=lambda resolved: write_catalog(engine, resolved),
        **options,
    )


def test_a_code_resolves_only_when_the_entity_the_code_is_exactly_the_requested_one() -> None:
    icd = FakeIcd(hits={"BA00": [_http(WRONG_URL), _http(LOWER_URL)]})

    resolved, missing = import_cie11.resolve_codes(["BA00"], icd.search, icd.fetch, sleep=_no_sleep)
    assert resolved == []
    assert missing == ["BA00"]

    icd = FakeIcd(hits={"BA00": [_http(WRONG_URL), _http(BA00_URL)]})
    resolved, missing = import_cie11.resolve_codes(["BA00"], icd.search, icd.fetch, sleep=_no_sleep)
    assert resolved == [Cie11Code("BA00", "Hipertensión esencial")]
    assert missing == []
    assert icd.searched == ["BA00"]
    assert all(url.startswith("https://") for url in icd.entities.requested)


def test_codes_file_ignores_comments_and_blanks_merges_duplicates_and_keeps_seeded(
    tmp_path,
) -> None:
    path = tmp_path / "codes.txt"
    path.write_text("# lista\n\n  ba01 \n5A10\nBA01\n# otra\nAB12.3\n", encoding="utf-8")

    codes = import_cie11.parse_codes_file(path)

    assert len(codes) == len(set(codes))
    assert set(codes) == {"BA00", "5A10", "5A11", "CA23", "BA01", "AB12.3"}


def test_codes_file_with_only_comments_still_requests_the_seeded_codes(tmp_path) -> None:
    path = tmp_path / "codes.txt"
    path.write_text("# nada todavía\n", encoding="utf-8")

    assert set(import_cie11.parse_codes_file(path)) == {"BA00", "5A10", "5A11", "CA23"}


def test_an_invalid_code_fails_naming_only_the_line_number(tmp_path) -> None:
    path = tmp_path / "codes.txt"
    path.write_text("BA01\n\n# c\nba-01 secreto\n", encoding="utf-8")

    with pytest.raises(import_cie11.CodesFileError) as info:
        import_cie11.parse_codes_file(path)

    assert info.value.line == 4
    assert "secreto" not in str(info.value)


def test_a_code_longer_than_twenty_characters_is_rejected(tmp_path) -> None:
    path = tmp_path / "codes.txt"
    path.write_text("BA01\nABCD.ABCD.ABCD.ABCD.ABCD\n", encoding="utf-8")

    with pytest.raises(import_cie11.CodesFileError) as info:
        import_cie11.parse_codes_file(path)

    assert info.value.line == 2


def test_a_missing_code_fails_the_run_by_default_and_lists_it_in_missing_out(
    tmp_path, capsys
) -> None:
    engine = FakeEngine()
    out_path = tmp_path / "missing.txt"
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)]})

    code = _codes_run(engine, icd, ["BA00", "ZZ99"], missing_out=out_path)

    assert code == 1
    assert "codes_requested=2 resolved=1 missing=1" in capsys.readouterr().out
    assert out_path.read_text(encoding="utf-8").splitlines() == ["ZZ99"]
    assert engine.begins == 0


def test_allow_missing_lets_the_run_pass_and_writes_only_the_resolved_codes(
    tmp_path, capsys
) -> None:
    engine = FakeEngine()
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)]})

    code = _codes_run(engine, icd, ["BA00", "ZZ99"], allow_missing=True)

    out = capsys.readouterr().out
    assert code == 0
    assert "codes_requested=2 resolved=1 missing=1" in out
    assert "inserted=1 updated_skipped=0" in out
    merged = {v for sql, p in engine.statements if sql.startswith("MERGE") for v in p.values()}
    assert "BA00" in merged
    assert "ZZ99" not in merged


def test_a_dry_run_resolves_and_counts_but_writes_nothing(capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)], "BA01": [_http(BA01_URL)]})

    code = _codes_run(engine, icd, ["BA00", "BA01"], dry_run=True)

    out = capsys.readouterr().out
    assert code == 0
    assert "codes_requested=2 resolved=2 missing=0" in out
    assert "dry run: nothing written" in out
    assert engine.begins == 0


def test_a_real_run_writes_the_resolved_codes_in_one_transaction(capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)], "BA01": [_http(BA01_URL)]})

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 0
    assert "inserted=2 updated_skipped=0" in capsys.readouterr().out
    assert engine.begins == 1
    assert engine.commits == 1
    assert engine.rollbacks == 0


def test_a_failure_during_the_codes_write_rolls_back_everything(monkeypatch, capsys) -> None:
    monkeypatch.setattr(import_cie11, "BATCH_SIZE", 1)
    engine = FakeEngine(fail_on_code="BA01")
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)], "BA01": [_http(BA01_URL)]})

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 1
    assert "inserted=" not in capsys.readouterr().out
    assert engine.rollbacks == 1
    assert engine.commits == 0


def test_an_existing_title_is_never_overwritten_in_codes_mode(capsys) -> None:
    engine = FakeEngine(existing=[("BA00", "Título fijado por el equipo")])
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)], "BA01": [_http(BA01_URL)]})

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 0
    assert "inserted=1 updated_skipped=1" in capsys.readouterr().out
    merge_sql = [sql for sql, _ in engine.statements if sql.startswith("MERGE")]
    assert merge_sql
    assert all("UPDATE" not in sql for sql in merge_sql)


def test_a_search_error_is_retried_then_fails_before_any_write(capsys) -> None:
    engine = FakeEngine()
    failures = {"BA00": [ExternalSourceError("ICD-11", "http_503") for _ in range(10)]}
    icd = FakeIcd(hits={"BA00": [_http(BA00_URL)]}, search_failures=failures)

    code = _codes_run(engine, icd, ["BA00"])

    assert code == 1
    assert icd.searched.count("BA00") == import_cie11.MAX_ATTEMPTS
    assert engine.begins == 0


class _CodesIcd11:
    """Stands in for the Icd11 client in main(): it serves FakeIcd and records construction."""

    constructed: list[object] = []
    fake: FakeIcd | None = None

    def __init__(self, *args) -> None:
        _CodesIcd11.constructed.append(args)

    def search_ids(self, term: str) -> list[str]:
        assert _CodesIcd11.fake is not None
        return _CodesIcd11.fake.search(term)

    def linearization_entity(self, url: str) -> dict[str, Any]:
        assert _CodesIcd11.fake is not None
        return _CodesIcd11.fake.fetch(url)


def _settings_ok(monkeypatch) -> None:
    class FakeSettings:
        icd11_client_id = "id-value"
        icd11_client_secret = SecretStr("s3cr3t-value")

    _CodesIcd11.constructed = []
    monkeypatch.setattr(import_cie11, "Settings", FakeSettings)
    monkeypatch.setattr(import_cie11, "Icd11", _CodesIcd11)


def test_main_rejects_a_bad_codes_file_before_any_network_call(
    monkeypatch, tmp_path, capsys
) -> None:
    _settings_ok(monkeypatch)
    path = tmp_path / "codes.txt"
    path.write_text("BA01\nno valido!\n", encoding="utf-8")

    code = import_cie11.main(["--codes-file", str(path), "--dry-run"])

    out = capsys.readouterr().out
    assert code == 1
    assert "line 2" in out
    assert _CodesIcd11.constructed == []


def test_main_dry_run_with_codes_file_writes_the_missing_list(
    monkeypatch, tmp_path, capsys
) -> None:
    _settings_ok(monkeypatch)
    _CodesIcd11.fake = FakeIcd(hits={"BA00": [_http(BA00_URL)]})
    path = tmp_path / "codes.txt"
    path.write_text("BA01\n", encoding="utf-8")
    out_path = tmp_path / "missing.txt"

    code = import_cie11.main(
        ["--codes-file", str(path), "--dry-run", "--allow-missing", "--missing-out", str(out_path)]
    )

    assert code == 0
    assert "codes_requested=5 resolved=1 missing=4" in capsys.readouterr().out
    assert set(out_path.read_text(encoding="utf-8").splitlines()) == {
        "5A10",
        "5A11",
        "CA23",
        "BA01",
    }


def test_codes_options_without_codes_file_are_rejected(monkeypatch) -> None:
    _settings_ok(monkeypatch)

    with pytest.raises(SystemExit) as info:
        import_cie11.main(["--allow-missing"])

    assert info.value.code == 2
    assert _CodesIcd11.constructed == []
