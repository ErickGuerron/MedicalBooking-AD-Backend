"""One-shot ICD-11 catalog importer: walk, bounds, retries, credentials, dry run and transaction.

No network and no database: the HTTP side is a fake tree and the engine is a recording fake.
Entity shapes follow the live WHO API: a coded entity has a non-empty "code" string, its title is
an object {"@language", "@value"} (a plain string is also accepted), and it has no "theCode".
"""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path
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


def _es(value: str) -> dict[str, str]:
    return {"@language": "es", "@value": value}


def _tree() -> dict[str, dict[str, Any]]:
    return {
        ROOT: {"title": _es("MMS"), "child": [CHAPTER, BLOCK]},
        CHAPTER: {
            "code": "BA00",
            "title": _es("Hipertensión <em class='x'>esencial</em>"),
            # A child link may still come as http://; the walk must request it over https.
            "child": [CATEGORY.replace("https://", "http://")],
        },
        CATEGORY: {"code": "BA01", "title": "Otra forma", "child": []},
        BLOCK: {"title": _es("Capítulo sin código"), "child": []},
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


@pytest.fixture(autouse=True)
def _repository_root_is_the_test_tmp_path(tmp_path, monkeypatch) -> None:
    """The importer reads and writes only inside the repository; in these tests that is tmp_path."""
    monkeypatch.setattr(import_cie11, "ALLOWED_ROOT", tmp_path.resolve(), raising=False)


def test_walk_collects_only_entities_with_a_code_and_strips_markup() -> None:
    tree = FakeTree(_tree())

    codes = walk(tree, ROOT, sleep=_no_sleep)

    assert codes == [
        Cie11Code("BA00", "Hipertensión esencial"),
        Cie11Code("BA01", "Otra forma"),
    ]
    assert len(tree.requested) == 4
    assert all(url.startswith("https://") for url in tree.requested)


def test_walk_collects_by_code_and_ignores_entities_that_only_have_a_the_code() -> None:
    nodes = {
        ROOT: {"child": [CHAPTER, BLOCK]},
        CHAPTER: {"code": "BA00", "title": _es("Hipertensión"), "child": []},
        BLOCK: {"theCode": "OLD1", "title": "Ya no existe", "child": []},
    }

    codes = walk(FakeTree(nodes), ROOT, sleep=_no_sleep)

    assert codes == [Cie11Code("BA00", "Hipertensión")]


def test_title_text_reads_the_language_object_and_the_plain_string() -> None:
    assert import_cie11._title_text(_es("A <b>b</b>")) == "A b"
    assert import_cie11._title_text("A <b>b</b>") == "A b"
    assert import_cie11._title_text({}) == ""
    assert import_cie11._title_text(None) == ""
    assert import_cie11._title_text(3) == ""


def test_walk_fails_when_the_depth_bound_is_reached_and_nothing_is_written(monkeypatch) -> None:
    monkeypatch.setattr(import_cie11, "MAX_DEPTH", 2)
    nodes = {
        ROOT: {"child": [ROOT + "a"]},
        ROOT + "a": {"child": [ROOT + "b"]},
        ROOT + "b": {"child": [ROOT + "c"]},
        ROOT + "c": {"code": "ZZ99", "title": "Demasiado profundo", "child": []},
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
# Live shapes: codeinfo/{code} -> {"code", "stemId"} (404 when the code does not exist);
# the stemId entity -> {"code", "title": {"@language", "@value"}} with no theCode.

STEM_BA00 = ROOT + "761947693"
STEM_BA01 = ROOT + "761948000"
WRONG_STEM = ROOT + "wrong"
LOWER_STEM = ROOT + "lower"


def _codes_nodes() -> dict[str, dict[str, Any]]:
    return {
        STEM_BA00: {"code": "BA00", "title": _es("Hipertensión <em>esencial</em>"), "child": []},
        STEM_BA01: {"code": "BA01", "title": "Otra forma", "child": []},
        WRONG_STEM: {"code": "BA0", "title": _es("Código distinto"), "child": []},
        LOWER_STEM: {"code": "ba00", "title": _es("Minúsculas"), "child": []},
    }


def _http(url: str) -> str:
    return url.replace("https://", "http://", 1)


def _info(code: str, stem: str) -> dict[str, Any]:
    return {
        "@context": "http://id.who.int/icd/contexts/contextForCodeInfo.json",
        "code": code,
        "stemId": _http(stem),
    }


def _both() -> dict[str, dict[str, Any]]:
    return {"BA00": _info("BA00", STEM_BA00), "BA01": _info("BA01", STEM_BA01)}


class FakeIcd:
    """codeinfo answers by requested code, entity JSON by https URL. Unknown codes answer 404."""

    def __init__(self, infos=None, nodes=None, info_failures=None) -> None:
        self.infos: dict[str, dict[str, Any]] = infos if infos is not None else {}
        self.info_failures: dict[str, list[Exception]] = info_failures or {}
        self.looked_up: list[str] = []
        self.entities = FakeTree(nodes if nodes is not None else _codes_nodes())

    def code_info(self, code: str) -> dict[str, Any]:
        self.looked_up.append(code)
        if self.info_failures.get(code):
            raise self.info_failures[code].pop(0)
        if code not in self.infos:
            raise ExternalSourceError("ICD-11", "http_404")
        return self.infos[code]

    def fetch(self, url: str) -> dict[str, Any]:
        return self.entities(url)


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
        info=icd.code_info,
        fetch=icd.fetch,
        write=lambda resolved: write_catalog(engine, resolved),
        **options,
    )


def test_a_code_resolves_only_when_codeinfo_and_the_entity_both_carry_that_exact_code() -> None:
    icd = FakeIcd(infos=_both())

    resolved, missing = import_cie11.resolve_codes(
        ["BA00"], icd.code_info, icd.fetch, sleep=_no_sleep
    )

    assert resolved == [Cie11Code("BA00", "Hipertensión esencial")]
    assert missing == []
    assert icd.looked_up == ["BA00"]
    assert icd.entities.requested == [STEM_BA00]


def test_codeinfo_with_a_different_code_marks_the_code_missing() -> None:
    icd = FakeIcd(infos={"BA00": _info("BA0", STEM_BA00)})

    resolved, missing = import_cie11.resolve_codes(
        ["BA00"], icd.code_info, icd.fetch, sleep=_no_sleep
    )

    assert resolved == []
    assert missing == ["BA00"]
    assert icd.entities.requested == [], "no entity is fetched when codeinfo already disagrees"


def test_an_entity_whose_code_differs_marks_the_code_missing_case_sensitively() -> None:
    for stem in (WRONG_STEM, LOWER_STEM):
        icd = FakeIcd(infos={"BA00": _info("BA00", stem)})

        resolved, missing = import_cie11.resolve_codes(
            ["BA00"], icd.code_info, icd.fetch, sleep=_no_sleep
        )

        assert resolved == [], stem
        assert missing == ["BA00"], stem


def test_a_404_on_codeinfo_is_missing_and_is_not_retried() -> None:
    icd = FakeIcd(infos={"BA00": _info("BA00", STEM_BA00)})

    resolved, missing = import_cie11.resolve_codes(
        ["BA00", "ZZ99"], icd.code_info, icd.fetch, sleep=_no_sleep
    )

    assert [c.code for c in resolved] == ["BA00"]
    assert missing == ["ZZ99"]
    assert icd.looked_up.count("ZZ99") == 1


def test_a_500_on_codeinfo_is_retried_then_fails_the_run_before_any_write(capsys) -> None:
    engine = FakeEngine()
    failures = {"BA00": [ExternalSourceError("ICD-11", "http_500") for _ in range(10)]}
    icd = FakeIcd(infos=_both(), info_failures=failures)

    code = _codes_run(engine, icd, ["BA00"])

    assert code == 1
    assert icd.looked_up.count("BA00") == import_cie11.MAX_ATTEMPTS
    assert "http_500" in capsys.readouterr().out
    assert engine.begins == 0


def test_another_client_error_on_codeinfo_fails_the_run_without_a_retry(capsys) -> None:
    engine = FakeEngine()
    failures = {"BA00": [ExternalSourceError("ICD-11", "http_403")]}
    icd = FakeIcd(infos=_both(), info_failures=failures)

    code = _codes_run(engine, icd, ["BA00"])

    assert code == 1
    assert icd.looked_up.count("BA00") == 1
    assert engine.begins == 0


def test_search_ids_is_removed_from_the_client() -> None:
    assert not hasattr(import_cie11.Icd11, "search_ids")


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
    icd = FakeIcd(infos={"BA00": _info("BA00", STEM_BA00)})

    code = _codes_run(engine, icd, ["BA00", "ZZ99"], missing_out=out_path)

    assert code == 1
    assert "codes_requested=2 resolved=1 missing=1" in capsys.readouterr().out
    assert out_path.read_text(encoding="utf-8").splitlines() == ["ZZ99"]
    assert engine.begins == 0


def test_allow_missing_lets_the_run_pass_and_writes_only_the_resolved_codes(
    tmp_path, capsys
) -> None:
    engine = FakeEngine()
    icd = FakeIcd(infos={"BA00": _info("BA00", STEM_BA00)})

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
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00", "BA01"], dry_run=True)

    out = capsys.readouterr().out
    assert code == 0
    assert "codes_requested=2 resolved=2 missing=0" in out
    assert "dry run: nothing written" in out
    assert engine.begins == 0


def test_a_real_run_writes_the_resolved_codes_in_one_transaction(capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 0
    assert "inserted=2 updated_skipped=0" in capsys.readouterr().out
    assert engine.begins == 1
    assert engine.commits == 1
    assert engine.rollbacks == 0


def test_a_failure_during_the_codes_write_rolls_back_everything(monkeypatch, capsys) -> None:
    monkeypatch.setattr(import_cie11, "BATCH_SIZE", 1)
    engine = FakeEngine(fail_on_code="BA01")
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 1
    assert "inserted=" not in capsys.readouterr().out
    assert engine.rollbacks == 1
    assert engine.commits == 0


def test_an_existing_title_is_never_overwritten_in_codes_mode(capsys) -> None:
    engine = FakeEngine(existing=[("BA00", "Título fijado por el equipo")])
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00", "BA01"])

    assert code == 0
    assert "inserted=1 updated_skipped=1" in capsys.readouterr().out
    merge_sql = [sql for sql, _ in engine.statements if sql.startswith("MERGE")]
    assert merge_sql
    assert all("UPDATE" not in sql for sql in merge_sql)


class _CodesIcd11:
    """Stands in for the Icd11 client in main(): it serves FakeIcd and records construction."""

    constructed: list[object] = []
    fake: FakeIcd | None = None

    def __init__(self, *args) -> None:
        _CodesIcd11.constructed.append(args)

    def code_info(self, code: str) -> dict[str, Any]:
        assert _CodesIcd11.fake is not None
        return _CodesIcd11.fake.code_info(code)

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
    _CodesIcd11.fake = FakeIcd(infos={"BA00": _info("BA00", STEM_BA00)})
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


# --- review output (--review-out) -------------------------------------------------------------


def test_parse_code_groups_maps_each_code_to_the_nearest_comment_above_it(tmp_path) -> None:
    path = tmp_path / "codes.txt"
    path.write_text(
        "BA00\n# Anemia: hemoglobina\nD50\n\nD51\n# Diabetes: glucosa\nBA01\n", encoding="utf-8"
    )

    groups = import_cie11.parse_code_groups(path)

    assert groups["BA00"] == ""
    assert groups["D50"] == "Anemia: hemoglobina"
    assert groups["D51"] == "Anemia: hemoglobina"
    assert groups["BA01"] == "Diabetes: glucosa"


def test_parse_code_groups_gives_seeded_codes_missing_from_the_file_an_empty_group(
    tmp_path,
) -> None:
    path = tmp_path / "codes.txt"
    path.write_text("# Anemia: x\nD50\n", encoding="utf-8")

    groups = import_cie11.parse_code_groups(path)

    assert set(groups) == {"BA00", "5A10", "5A11", "CA23", "D50"}
    assert groups["5A10"] == ""


def test_review_out_writes_one_line_per_resolved_code_with_its_group(tmp_path, capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())
    review = tmp_path / "revision.txt"

    code = _codes_run(
        engine,
        icd,
        ["BA00", "BA01", "ZZ99"],
        allow_missing=True,
        review_out=review,
        groups={"BA00": "Hipertensión: presión", "BA01": ""},
    )

    assert code == 0
    assert review.read_text(encoding="utf-8").splitlines() == [
        "BA00\tHipertensión esencial\tHipertensión: presión",
        "BA01\tOtra forma\t",
    ]


def test_review_out_works_on_a_dry_run_and_never_prints_titles(tmp_path, capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())
    review = tmp_path / "revision.txt"

    code = _codes_run(engine, icd, ["BA00"], dry_run=True, review_out=review, groups={})

    out = capsys.readouterr().out
    assert code == 0
    assert engine.begins == 0
    assert review.read_text(encoding="utf-8").splitlines() == ["BA00\tHipertensión esencial\t"]
    assert "Hipertensión" not in out


def test_review_out_sanitizes_tabs_and_newlines_in_the_title(tmp_path) -> None:
    engine = FakeEngine()
    nodes = _codes_nodes()
    nodes[STEM_BA00] = {"code": "BA00", "title": _es("Uno\tdos\ntres"), "child": []}
    icd = FakeIcd(infos=_both(), nodes=nodes)
    review = tmp_path / "revision.txt"

    _codes_run(engine, icd, ["BA00"], dry_run=True, review_out=review, groups={"BA00": "G"})

    assert review.read_text(encoding="utf-8").splitlines() == ["BA00\tUno dos tres\tG"]


def test_review_out_is_written_even_when_a_missing_code_fails_the_run(tmp_path, capsys) -> None:
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())
    review = tmp_path / "revision.txt"

    code = _codes_run(engine, icd, ["BA00", "ZZ99"], review_out=review, groups={})

    assert code == 1
    assert review.read_text(encoding="utf-8").splitlines() == ["BA00\tHipertensión esencial\t"]
    assert engine.begins == 0


def test_main_dry_run_with_review_out_groups_the_resolved_codes(
    monkeypatch, tmp_path, capsys
) -> None:
    _settings_ok(monkeypatch)
    _CodesIcd11.fake = FakeIcd(infos={"BA00": _info("BA00", STEM_BA00)})
    path = tmp_path / "codes.txt"
    path.write_text("# Hipertensión: presión\nBA00\n", encoding="utf-8")
    review = tmp_path / "revision.txt"

    code = import_cie11.main(
        ["--codes-file", str(path), "--dry-run", "--allow-missing", "--review-out", str(review)]
    )

    assert code == 0
    assert review.read_text(encoding="utf-8").splitlines() == [
        "BA00\tHipertensión esencial\tHipertensión: presión"
    ]


def test_review_out_without_codes_file_is_rejected(monkeypatch) -> None:
    _settings_ok(monkeypatch)

    with pytest.raises(SystemExit) as info:
        import_cie11.main(["--review-out", "x.txt"])

    assert info.value.code == 2
    assert _CodesIcd11.constructed == []


# --- file paths limited to the repository ------------------------------------------------------
# The autouse fixture makes tmp_path the repository root; outside_file is in the system temp folder.

REJECTED = "path must be inside the repository"


@pytest.fixture
def outside_file():
    """An existing file in the system temp folder, outside the test's repository root."""
    path = Path(tempfile.gettempdir()) / f"cie11-outside-{uuid.uuid4().hex}.txt"
    path.write_text("BA01\n", encoding="utf-8")
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def test_a_codes_file_outside_the_repository_is_rejected_before_it_is_read(outside_file) -> None:
    with pytest.raises(ValueError) as info:
        import_cie11.parse_codes_file(outside_file)

    assert str(info.value) == REJECTED
    assert outside_file.name not in str(info.value)


def test_code_groups_outside_the_repository_are_rejected(outside_file) -> None:
    with pytest.raises(ValueError) as info:
        import_cie11.parse_code_groups(outside_file)

    assert str(info.value) == REJECTED


def test_missing_out_outside_the_repository_is_refused_before_any_write(
    outside_file, capsys
) -> None:
    target = outside_file.with_name("missing-" + outside_file.name)
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00"], missing_out=target)

    out = capsys.readouterr().out
    assert code == 1
    assert "output not written: " + REJECTED in out
    assert outside_file.name not in out
    assert not target.exists()
    assert engine.begins == 0


def test_review_out_outside_the_repository_is_refused_before_any_write(
    outside_file, capsys
) -> None:
    target = outside_file.with_name("review-" + outside_file.name)
    engine = FakeEngine()
    icd = FakeIcd(infos=_both())

    code = _codes_run(engine, icd, ["BA00"], review_out=target, groups={"BA00": "grupo"})

    out = capsys.readouterr().out
    assert code == 1
    assert "output not written: " + REJECTED in out
    assert not target.exists()
    assert engine.begins == 0


def test_a_dotdot_path_that_escapes_the_repository_is_rejected(tmp_path, outside_file) -> None:
    escaping = tmp_path / os.path.relpath(outside_file, tmp_path)
    assert escaping.resolve() == outside_file.resolve()

    with pytest.raises(ValueError) as info:
        import_cie11.parse_codes_file(escaping)

    assert str(info.value) == REJECTED


def test_a_symlink_inside_the_repository_that_points_outside_is_rejected(
    tmp_path, outside_file
) -> None:
    link = tmp_path / "codes-link.txt"
    try:
        link.symlink_to(outside_file)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")

    with pytest.raises(ValueError) as info:
        import_cie11.parse_codes_file(link)

    assert str(info.value) == REJECTED


def test_a_path_inside_the_repository_is_accepted_and_resolved(tmp_path) -> None:
    (tmp_path / "list.txt").write_text("BA01\n", encoding="utf-8")

    assert import_cie11._repo_path(tmp_path / "list.txt") == (tmp_path / "list.txt").resolve()
    assert "BA01" in import_cie11.parse_codes_file(tmp_path / "list.txt")


def test_the_repository_root_is_three_levels_above_the_importer() -> None:
    root = Path(import_cie11.__file__).resolve().parents[3]

    assert (root / "pyproject.toml").is_file()
    assert (root / "src" / "medicalbooking").is_dir()


def test_main_refuses_an_outside_codes_file_before_any_network_call(
    monkeypatch, outside_file, capsys
) -> None:
    _settings_ok(monkeypatch)

    code = import_cie11.main(["--codes-file", str(outside_file), "--dry-run"])

    out = capsys.readouterr().out
    assert code == 1
    assert REJECTED in out
    assert outside_file.name not in out
    assert _CodesIcd11.constructed == []


def test_main_refuses_an_outside_missing_out_before_any_network_call(
    monkeypatch, tmp_path, outside_file, capsys
) -> None:
    _settings_ok(monkeypatch)
    codes = tmp_path / "codes.txt"
    codes.write_text("BA01\n", encoding="utf-8")
    target = outside_file.with_name("missing-" + outside_file.name)

    code = import_cie11.main(
        ["--codes-file", str(codes), "--dry-run", "--missing-out", str(target)]
    )

    out = capsys.readouterr().out
    assert code == 1
    assert "output not written: " + REJECTED in out
    assert _CodesIcd11.constructed == []
    assert not target.exists()
