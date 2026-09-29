#!/usr/bin/env python3
"""Targeted deletion from the memory store (ad-hoc and data-subject erasure).

Complements ``scripts/retention_purge.py``, which deletes by *age* across every
``hard_delete`` namespace and cannot remove one specific row. This tool deletes
by *operator-specified predicate* and implements the
``ad_hoc_or_dsr_deletion`` class from ``config/agent-policy.yaml``
``control_definitions.deletion_classes``, which requires confirmation **plus** a
second factor and evidence in ``audit.approvals`` and ``audit.events``.

Evidence contract: the ``audit.approvals`` row is written BEFORE the delete and
the ``audit.events`` row is written in the same transaction, so evidence exists
if and only if the deletion does. The run **fails closed** — rolled back,
nothing deleted — if either audit table is missing.

Namespaces this tool refuses, and why:

- ``audit.*`` — accountability evidence. Deleting it destroys the record of the
  deletion itself. A genuine need (personal data written into an audit row) is
  an incident, not an erasure; handle it under
  ``docs/runbooks/operating-hermes.md`` and record the decision.
- ``purge_method: anonymise`` namespaces (``ops.incidents``,
  ``compliance.findings``) — the declared method is anonymisation, which needs
  personal-data column knowledge this repo does not have and the runtime owns.
  Erasure there must go through the runtime; a hard delete here would silently
  contradict ``memory/retention-policy.yaml``.

Discovery limitation (GDPR Art. 17): ``memory/schema.yaml`` declares no
subject-reference field in any namespace, so "all records referencing the
subject" is **not mechanically discoverable**. This tool deletes exactly what it
is told to; identifying the referencing rows remains an operator judgement, and
``docs/audit/CHECKLIST.md`` keeps that part of the erasure gate open.

Usage:
    python scripts/memory_erase.py --namespace ops.reports \\
        --column id --value report-123 \\
        --second-factor out_of_band --approved-by operator-1 [--dry-run]

    # apply one predicate to every erasable namespace that declares the column
    python scripts/memory_erase.py --all-namespaces --column assignee \\
        --value user-42 --second-factor single_use_token --approved-by operator-1

A dry run deletes nothing and writes no evidence; its output is the
``dry_run_reviewed`` second-factor input.

DB path resolution: --db > $HERMES_MEMORY_PATH > .env (python-dotenv).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "memory" / "schema.yaml"
POLICY_PATH = ROOT / "memory" / "retention-policy.yaml"
AGENT_POLICY_PATH = ROOT / "config" / "agent-policy.yaml"

# Identity and authority for the evidence rows. Unlike the scheduled purge this
# run has a human principal, and it is exactly the "controlled action requiring
# human confirmation" case, so it records autonomy level 2 rather than the
# platform-job sentinel.
AUDIT_EVENTS = "audit.events"
AUDIT_APPROVALS = "audit.approvals"
DELETION_CLASS = "ad_hoc_or_dsr_deletion"
AGENT_ID = "agent:jol:hermes:erasure:v1"
SKILL_ID = "memory.erase"
TOOL = "sqlite.delete"
AUTONOMY_LEVEL = 2


class ApprovalError(RuntimeError):
    """The run is not authorised: confirmation or second factor missing/invalid."""


class AuditEvidenceError(RuntimeError):
    """A mutating run could not record its own evidence."""


def resolve_db_path(cli_value: str | None) -> Path:
    if cli_value:
        return Path(cli_value)
    load_dotenv(ROOT / ".env")
    from_env = os.environ.get("HERMES_MEMORY_PATH")
    if not from_env:
        raise SystemExit("memory_erase: HERMES_MEMORY_PATH is not set (see config/example.env)")
    return Path(from_env)


def load_namespaces() -> tuple[dict[str, set[str]], dict[str, str]]:
    """Return ``(namespace -> allowed columns, namespace -> purge_method)``."""
    with SCHEMA_PATH.open(encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)
    with POLICY_PATH.open(encoding="utf-8") as fh:
        policy = yaml.safe_load(fh)

    common = {f["name"] for f in schema.get("common_fields", [])}
    columns: dict[str, set[str]] = {}
    for entry in schema.get("namespaces", []):
        name = entry["namespace"]
        columns[name] = common | {f["name"] for f in entry.get("fields", [])}

    methods = {
        ns: rule.get("purge_method", "hard_delete")
        for ns, rule in (policy.get("retention") or {}).items()
    }
    return columns, methods


def load_second_factors() -> list[str]:
    with AGENT_POLICY_PATH.open(encoding="utf-8") as fh:
        agent_policy = yaml.safe_load(fh)
    methods = (
        agent_policy.get("control_definitions", {})
        .get("second_factor", {})
        .get("allowed_methods", [])
    )
    if not methods:
        raise ApprovalError(
            "control_definitions.second_factor.allowed_methods is empty or missing; "
            "refusing to guess what counts as a second factor"
        )
    return list(methods)


def refusal_reason(
    namespace: str, columns: dict[str, set[str]], methods: dict[str, str]
) -> str | None:
    """Return why ``namespace`` may not be erased, or ``None`` if it may."""
    if namespace not in columns:
        return f"'{namespace}' is not declared in memory/schema.yaml"
    if namespace.startswith("audit."):
        return (
            f"'{namespace}' is accountability evidence and must not be deleted by this tool; "
            "erasing it destroys the record of the erasure (see module docstring)"
        )
    if methods.get(namespace) == "anonymise":
        return (
            f"'{namespace}' declares purge_method: anonymise, which is runtime-owned; "
            "a hard delete here would contradict memory/retention-policy.yaml"
        )
    return None


def erasable_namespaces(columns: dict[str, set[str]], methods: dict[str, str]) -> list[str]:
    return sorted(ns for ns in columns if refusal_reason(ns, columns, methods) is None)


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def count_matches(conn: sqlite3.Connection, namespace: str, column: str, value: str) -> int:
    if not table_exists(conn, namespace):
        return 0
    return conn.execute(
        f'SELECT COUNT(*) FROM "{namespace}" WHERE "{column}" = ?', (value,)
    ).fetchone()[0]


def erase_namespace(conn: sqlite3.Connection, namespace: str, column: str, value: str) -> int:
    if not table_exists(conn, namespace):
        return 0
    cur = conn.execute(f'DELETE FROM "{namespace}" WHERE "{column}" = ?', (value,))
    return cur.rowcount


def record_approval(
    conn: sqlite3.Connection,
    run_id: str,
    now: datetime,
    requested_action: str,
    second_factor: str,
    approved_by: str,
) -> None:
    """Write the ``audit.approvals`` row BEFORE any deletion happens."""
    if not table_exists(conn, AUDIT_APPROVALS):
        raise AuditEvidenceError(
            f"table '{AUDIT_APPROVALS}' is missing; {DELETION_CLASS} requires an approval "
            "record written before execution"
        )
    conn.execute(
        f'INSERT INTO "{AUDIT_APPROVALS}" ('
        "id, created_at, source_skill, run_id, requested_action, approval_method,"
        " second_factor, approved_by, decision)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            now.strftime("%Y-%m-%dT%H:%M:%S"),
            "scripts/memory_erase.py",
            run_id,
            requested_action,
            "explicit_confirmation",
            second_factor,
            approved_by,
            "approved",
        ),
    )


def record_event(
    conn: sqlite3.Connection,
    run_id: str,
    now: datetime,
    counts: dict[str, int],
    requested_action: str,
    approved_by: str,
) -> None:
    if not table_exists(conn, AUDIT_EVENTS):
        raise AuditEvidenceError(
            f"table '{AUDIT_EVENTS}' is missing from the memory store; the runtime must "
            "create one table per memory/schema.yaml namespace before anything is deleted"
        )
    touched = "; ".join(f"{ns}:{n}" for ns, n in sorted(counts.items())) or "none"
    conn.execute(
        f'INSERT INTO "{AUDIT_EVENTS}" ('
        "id, created_at, source_skill, run_id, principal_ref, agent_id, skill_id,"
        " autonomy_level, tools_invoked, data_classes_touched, result, error, evidence_ref)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            now.strftime("%Y-%m-%dT%H:%M:%S"),
            "scripts/memory_erase.py",
            run_id,
            approved_by,
            AGENT_ID,
            SKILL_ID,
            AUTONOMY_LEVEL,
            TOOL,
            touched,
            f"deleted {sum(counts.values())} row(s)",
            None,
            f"deletion_class:{DELETION_CLASS}",
        ),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Refusals exit non-zero with a ``REFUSED`` message."""
    try:
        return _run(argv)
    except ApprovalError as exc:
        raise SystemExit(f"memory_erase: REFUSED — {exc}") from exc


def _run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="sqlite store path (default: $HERMES_MEMORY_PATH)")
    parser.add_argument("--namespace", help="declared namespace to erase from")
    parser.add_argument(
        "--all-namespaces",
        action="store_true",
        help="apply the predicate to every erasable namespace that declares --column",
    )
    parser.add_argument("--column", required=True, help="declared field name to match on")
    parser.add_argument("--value", required=True, help="exact value to match")
    parser.add_argument("--dry-run", action="store_true", help="report matches, delete nothing")
    parser.add_argument("--run-id", help="correlation id (default: generated from UTC time)")
    parser.add_argument(
        "--second-factor",
        help="required for a mutating run; one of "
        "control_definitions.second_factor.allowed_methods",
    )
    parser.add_argument(
        "--approved-by",
        help="required for a mutating run; pseudonymous principal, never a raw chat ID",
    )
    args = parser.parse_args(argv)

    if bool(args.namespace) == args.all_namespaces:
        raise SystemExit("memory_erase: pass exactly one of --namespace or --all-namespaces")

    columns, methods = load_namespaces()
    allowed_factors = load_second_factors()

    if args.column not in {c for cols in columns.values() for c in cols}:
        raise SystemExit(
            f"memory_erase: column '{args.column}' is not declared in memory/schema.yaml"
        )

    if args.all_namespaces:
        targets = [ns for ns in erasable_namespaces(columns, methods) if args.column in columns[ns]]
        if not targets:
            raise SystemExit(f"memory_erase: no erasable namespace declares column '{args.column}'")
    else:
        reason = refusal_reason(args.namespace, columns, methods)
        if reason:
            raise SystemExit(f"memory_erase: REFUSED — {reason}")
        if args.column not in columns[args.namespace]:
            raise SystemExit(
                f"memory_erase: '{args.namespace}' does not declare column '{args.column}'"
            )
        targets = [args.namespace]

    mutating = not args.dry_run
    if mutating and (not args.second_factor or not args.approved_by):
        raise ApprovalError(
            f"{DELETION_CLASS} requires --second-factor and --approved-by "
            "(confirmation plus a second factor; see control_definitions)"
        )
    if mutating and args.second_factor not in allowed_factors:
        raise ApprovalError(
            f"second factor '{args.second_factor}' is not one of {allowed_factors}; "
            "two LLM agents agreeing is not a second factor"
        )

    db_path = resolve_db_path(args.db)
    if not db_path.is_file():
        raise SystemExit(f"memory_erase: memory store not found: {db_path}")

    now = datetime.now(UTC)
    run_id = args.run_id or f"erase-{now.strftime('%Y%m%dT%H%M%SZ')}"
    requested_action = f"erase {args.column}={args.value!r} from {', '.join(targets)}"

    counts: dict[str, int] = {}
    conn = sqlite3.connect(db_path)
    try:
        if args.dry_run:
            for namespace in targets:
                counts[namespace] = count_matches(conn, namespace, args.column, args.value)
            conn.rollback()  # a dry run writes nothing, not even evidence
            for namespace in targets:
                print(f"{namespace}: dry-run: {counts[namespace]} row(s) match")
            print(f"memory_erase: dry-run done (run_id {run_id})")
            print("  nothing deleted and no evidence row written; this output is the")
            print("  'dry_run_reviewed' second-factor input.")
            return 0

        record_approval(conn, run_id, now, requested_action, args.second_factor, args.approved_by)
        for namespace in targets:
            counts[namespace] = erase_namespace(conn, namespace, args.column, args.value)
        record_event(conn, run_id, now, counts, requested_action, args.approved_by)
        conn.commit()
    except AuditEvidenceError as exc:
        conn.rollback()
        raise SystemExit(f"memory_erase: ABORTED, nothing deleted — {exc}") from exc
    finally:
        conn.close()

    total = sum(counts.values())
    for namespace in targets:
        print(f"{namespace}: deleted {counts[namespace]} row(s)")
    if total == 0:
        print("memory_erase: WARNING — the predicate matched nothing. The approval and")
        print("  evidence rows are still recorded, so a data-subject request can be shown")
        print("  to have been actioned even though no record was found.")
    print(f"memory_erase: done — deleted {total} row(s)")
    print(f"  approval: {AUDIT_APPROVALS} run_id {run_id} second_factor {args.second_factor}")
    print(f"  evidence: {AUDIT_EVENTS} run_id {run_id} deletion_class {DELETION_CLASS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
