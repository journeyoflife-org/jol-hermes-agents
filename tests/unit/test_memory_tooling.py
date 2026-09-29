"""Tests for the memory tooling: retention_purge.py, backup_memory.py, memory_erase.py."""

from __future__ import annotations

import importlib.util
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


purge = load_script("retention_purge")
backup_mod = load_script("backup_memory")
erase = load_script("memory_erase")


# Column contract for the audit namespace, mirroring memory/schema.yaml
# (common fields id/created_at/source_skill + the audit.events fields).
AUDIT_COLUMNS = (
    "id TEXT, created_at TEXT, source_skill TEXT, run_id TEXT, "
    "principal_ref TEXT, agent_id TEXT, skill_id TEXT, autonomy_level INTEGER, "
    "tools_invoked TEXT, data_classes_touched TEXT, result TEXT, error TEXT, "
    "evidence_ref TEXT"
)


def make_store(tmp_path: Path, *, with_audit: bool = True) -> Path:
    """A memory store per the schema.yaml contract: table per namespace."""
    db = tmp_path / "hermes-memory.sqlite"
    now = datetime.now(UTC)
    old = (now - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%S")
    fresh = now.strftime("%Y-%m-%dT%H:%M:%S")
    conn = sqlite3.connect(db)
    # ops.reports: hard_delete, retention 90 days -> old row must go.
    conn.execute('CREATE TABLE "ops.reports" (id TEXT, created_at TEXT, digest TEXT)')
    conn.execute("INSERT INTO \"ops.reports\" VALUES ('r1', ?, 'old')", (old,))
    conn.execute("INSERT INTO \"ops.reports\" VALUES ('r2', ?, 'new')", (fresh,))
    # ops.incidents: anonymise -> purge must skip it entirely.
    conn.execute('CREATE TABLE "ops.incidents" (id TEXT, created_at TEXT, severity TEXT)')
    conn.execute("INSERT INTO \"ops.incidents\" VALUES ('i1', ?, 'SEV2')", (old,))
    if with_audit:
        conn.execute(f'CREATE TABLE "audit.events" ({AUDIT_COLUMNS})')
    conn.commit()
    conn.close()
    return db


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    return make_store(tmp_path)


def count(db: Path, table: str) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    finally:
        conn.close()


def test_purge_rules_cover_every_policy_namespace():
    rules, _ = purge.load_rules()
    assert {"ops.reports", "ops.incidents", "bitrix.tasks"} <= set(rules)
    assert rules["ops.reports"]["purge_method"] == "hard_delete"
    assert rules["ops.incidents"]["purge_method"] == "anonymise"


def test_purge_dry_run_changes_nothing(store: Path, capsys):
    assert purge.main(["--db", str(store), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry-run: 1 row(s) due" in out
    assert count(store, "ops.reports") == 2


def test_purge_hard_deletes_only_expired_rows(store: Path, capsys):
    assert purge.main(["--db", str(store)]) == 0
    out = capsys.readouterr().out
    assert count(store, "ops.reports") == 1  # old row purged, fresh kept
    assert count(store, "ops.incidents") == 1  # anonymise namespace untouched
    assert "SKIPPED (anonymise" in out


def test_purge_writes_audit_evidence(store: Path, capsys):
    """Every mutating run must leave exactly one accountability record."""
    assert purge.main(["--db", str(store), "--run-id", "purge-test-1"]) == 0
    capsys.readouterr()
    conn = sqlite3.connect(store)
    try:
        rows = conn.execute(
            "SELECT run_id, agent_id, autonomy_level, data_classes_touched, result, "
            'evidence_ref FROM "audit.events"'
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    run_id, agent_id, level, touched, result, evidence = rows[0]
    assert run_id == "purge-test-1"
    assert agent_id == "agent:jol:hermes:retention:v1"
    assert level == purge.PLATFORM_JOB_LEVEL  # not mistaken for a real autonomy level
    assert "ops.reports:1" in touched
    assert "ops.incidents" not in touched  # anonymise namespace is never touched
    assert result == "deleted 1 row(s)"
    assert evidence == "deletion_class:scheduled_retention_purge"


def test_purge_fails_closed_without_audit_table(tmp_path: Path):
    """No evidence trail -> no deletion, and the rollback must be real."""
    db = make_store(tmp_path, with_audit=False)
    with pytest.raises(SystemExit, match="ABORTED, nothing deleted"):
        purge.main(["--db", str(db)])
    assert count(db, "ops.reports") == 2  # expired row survived the rollback


def test_purge_dry_run_writes_no_evidence(store: Path, capsys):
    """A dry run has no side effects, so it must not create evidence either."""
    assert purge.main(["--db", str(store), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "no evidence row written" in out
    assert count(store, "audit.events") == 0


def test_purge_requires_db(tmp_path: Path):
    with pytest.raises(SystemExit, match="memory store not found"):
        purge.main(["--db", str(tmp_path / "missing.sqlite")])


def test_backup_creates_verifiable_copy(store: Path, tmp_path: Path, capsys):
    dest = tmp_path / "backups"
    assert backup_mod.main(["--db", str(store), "--dest", str(dest)]) == 0
    capsys.readouterr()
    copies = list(dest.glob("hermes-memory-*.sqlite"))
    assert len(copies) == 1
    assert count(copies[0], "ops.reports") == 2  # full snapshot, nothing purged


def test_backup_requires_existing_store(tmp_path: Path):
    with pytest.raises(SystemExit, match="memory store not found"):
        backup_mod.main(["--db", str(tmp_path / "missing.sqlite"), "--dest", str(tmp_path / "out")])


# --- scripts/memory_erase.py: ad_hoc_or_dsr_deletion -------------------------

# Column contract for audit.approvals, mirroring memory/schema.yaml.
APPROVAL_COLUMNS = (
    "id TEXT, created_at TEXT, source_skill TEXT, run_id TEXT, "
    "requested_action TEXT, approval_method TEXT, second_factor TEXT, "
    "approved_by TEXT, decision TEXT"
)

TASKS_COLUMNS = "id TEXT, created_at TEXT, task_id TEXT, url TEXT, assignee TEXT"

# A valid confirmation + second factor pair per control_definitions.
ERASE_ARGS = ["--second-factor", "out_of_band", "--approved-by", "operator-1"]


def make_erase_store(tmp_path: Path, *, with_approvals: bool = True) -> Path:
    """A store with erasable, anonymise and audit namespaces side by side."""
    db = tmp_path / "erase-store.sqlite"
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE "ops.reports" (id TEXT, created_at TEXT, digest TEXT)')
    conn.execute("INSERT INTO \"ops.reports\" VALUES ('r1', ?, 'a')", (now,))
    conn.execute("INSERT INTO \"ops.reports\" VALUES ('r2', ?, 'b')", (now,))
    conn.execute(f'CREATE TABLE "bitrix.tasks" ({TASKS_COLUMNS})')
    conn.execute("INSERT INTO \"bitrix.tasks\" VALUES ('t1', ?, 'T-1', 'u', 'user-42')", (now,))
    # anonymise -> the tool must refuse this namespace outright.
    conn.execute('CREATE TABLE "ops.incidents" (id TEXT, created_at TEXT, severity TEXT)')
    conn.execute("INSERT INTO \"ops.incidents\" VALUES ('i1', ?, 'SEV2')", (now,))
    conn.execute(f'CREATE TABLE "audit.events" ({AUDIT_COLUMNS})')
    if with_approvals:
        conn.execute(f'CREATE TABLE "audit.approvals" ({APPROVAL_COLUMNS})')
    conn.commit()
    conn.close()
    return db


def rows(db: Path, table: str) -> list[dict]:
    conn = sqlite3.connect(db)
    try:
        cur = conn.execute(f'SELECT * FROM "{table}"')
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
    finally:
        conn.close()


def test_erase_deletes_only_the_targeted_row(tmp_path: Path):
    db = make_erase_store(tmp_path)
    rc = erase.main(
        [
            "--db",
            str(db),
            "--namespace",
            "ops.reports",
            "--column",
            "id",
            "--value",
            "r1",
            "--run-id",
            "e1",
            *ERASE_ARGS,
        ]
    )
    assert rc == 0
    assert count(db, "ops.reports") == 1
    survivor = rows(db, "ops.reports")[0]
    assert survivor["id"] == "r2"  # the untargeted row is untouched
    assert survivor["digest"] == "b"


def test_erase_writes_approval_and_event_evidence(tmp_path: Path):
    db = make_erase_store(tmp_path)
    erase.main(
        [
            "--db",
            str(db),
            "--namespace",
            "ops.reports",
            "--column",
            "id",
            "--value",
            "r1",
            "--run-id",
            "e2",
            *ERASE_ARGS,
        ]
    )
    approvals = rows(db, "audit.approvals")
    assert len(approvals) == 1
    assert approvals[0]["run_id"] == "e2"
    assert approvals[0]["second_factor"] == "out_of_band"
    assert approvals[0]["approved_by"] == "operator-1"
    assert approvals[0]["decision"] == "approved"
    events = rows(db, "audit.events")
    assert len(events) == 1
    assert events[0]["principal_ref"] == "operator-1"
    assert events[0]["autonomy_level"] == erase.AUTONOMY_LEVEL == 2
    assert events[0]["evidence_ref"] == "deletion_class:ad_hoc_or_dsr_deletion"
    assert events[0]["data_classes_touched"] == "ops.reports:1"
    assert events[0]["result"] == "deleted 1 row(s)"


def test_erase_refuses_audit_namespaces(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="REFUSED"):
        erase.main(
            [
                "--db",
                str(db),
                "--namespace",
                "audit.events",
                "--column",
                "id",
                "--value",
                "x",
                *ERASE_ARGS,
            ]
        )
    assert count(db, "audit.events") == 0
    assert count(db, "ops.reports") == 2


def test_erase_refuses_anonymise_namespaces(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="anonymise"):
        erase.main(
            [
                "--db",
                str(db),
                "--namespace",
                "ops.incidents",
                "--column",
                "id",
                "--value",
                "i1",
                *ERASE_ARGS,
            ]
        )
    assert count(db, "ops.incidents") == 1


def test_erase_requires_second_factor_and_approver(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="REFUSED"):
        erase.main(
            ["--db", str(db), "--namespace", "ops.reports", "--column", "id", "--value", "r1"]
        )
    assert count(db, "ops.reports") == 2


def test_erase_rejects_a_second_factor_that_is_not_allowed(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="not one of"):
        erase.main(
            [
                "--db",
                str(db),
                "--namespace",
                "ops.reports",
                "--column",
                "id",
                "--value",
                "r1",
                "--second-factor",
                "another_llm_agreed",
                "--approved-by",
                "operator-1",
            ]
        )
    assert count(db, "ops.reports") == 2


def test_erase_rejects_an_undeclared_column(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="not declared"):
        erase.main(
            [
                "--db",
                str(db),
                "--namespace",
                "ops.reports",
                "--column",
                "password",
                "--value",
                "x",
                *ERASE_ARGS,
            ]
        )
    assert count(db, "ops.reports") == 2


def test_erase_fails_closed_without_the_approvals_table(tmp_path: Path):
    db = make_erase_store(tmp_path, with_approvals=False)
    with pytest.raises(SystemExit, match="ABORTED, nothing deleted"):
        erase.main(
            [
                "--db",
                str(db),
                "--namespace",
                "ops.reports",
                "--column",
                "id",
                "--value",
                "r1",
                "--run-id",
                "e3",
                *ERASE_ARGS,
            ]
        )
    assert count(db, "ops.reports") == 2  # rolled back, not deleted
    assert count(db, "audit.events") == 0


def test_erase_dry_run_deletes_and_records_nothing(tmp_path: Path, capsys):
    db = make_erase_store(tmp_path)
    rc = erase.main(
        [
            "--db",
            str(db),
            "--namespace",
            "ops.reports",
            "--column",
            "id",
            "--value",
            "r1",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "1 row(s) match" in out
    assert "dry_run_reviewed" in out
    assert count(db, "ops.reports") == 2
    assert count(db, "audit.events") == 0
    assert count(db, "audit.approvals") == 0


def test_erase_still_records_evidence_when_nothing_matched(tmp_path: Path, capsys):
    db = make_erase_store(tmp_path)
    erase.main(
        [
            "--db",
            str(db),
            "--namespace",
            "ops.reports",
            "--column",
            "id",
            "--value",
            "does-not-exist",
            "--run-id",
            "e4",
            *ERASE_ARGS,
        ]
    )
    assert "WARNING" in capsys.readouterr().out
    # A data-subject request must be provably actioned even when nothing is found.
    assert count(db, "audit.approvals") == 1
    assert rows(db, "audit.events")[0]["result"] == "deleted 0 row(s)"
    assert count(db, "ops.reports") == 2


def test_erase_all_namespaces_applies_where_the_column_is_declared(tmp_path: Path):
    db = make_erase_store(tmp_path)
    rc = erase.main(
        [
            "--db",
            str(db),
            "--all-namespaces",
            "--column",
            "assignee",
            "--value",
            "user-42",
            "--run-id",
            "e5",
            *ERASE_ARGS,
        ]
    )
    assert rc == 0
    assert count(db, "bitrix.tasks") == 0
    assert count(db, "ops.reports") == 2  # declares no assignee column
    assert count(db, "ops.incidents") == 1  # anonymise -> excluded
    assert rows(db, "audit.events")[0]["data_classes_touched"] == "bitrix.tasks:1"


def test_erase_requires_exactly_one_target_selector(tmp_path: Path):
    db = make_erase_store(tmp_path)
    with pytest.raises(SystemExit, match="exactly one of"):
        erase.main(["--db", str(db), "--column", "id", "--value", "r1", *ERASE_ARGS])
