# Runbook — operating Hermes

## Deploy a config/skill change

1. Open PR; run `bash scripts/local-validate.sh` (validate + lint + secret
   scan + tests) and paste the output into the PR. CI is manual-only
   (`workflow_dispatch`), so no checks turn green on the PR by themselves.
2. CODEOWNER review for `config/`, `memory/`, `agent-policy.yaml`. During the
   solo-operator phase this runs under `REVIEW_POLICY.md`: a 48h cooling-off
   period, the author self-review checklist, and §2.1 for whether a commit
   pushed after review began restarts the clock.
3. Merge → agent reloads declarative artefacts on next cycle.
4. Verify: `python main.py validate` on the deployed copy; trigger a
   low-risk skill (e.g. "morning report") and check output.

## Initialise the memory store (first deploy)

`scripts/retention_purge.py` **fails closed**: when the `audit.events` table is
absent it aborts and deletes nothing. The store must therefore contain one
table per namespace declared in `memory/schema.yaml` — currently 8, including
`audit.events` (10 columns) and `audit.approvals` (6) — carrying the columns
each namespace declares.

Verify after deploy:

```bash
sqlite3 "$HERMES_MEMORY_PATH" \
  "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;"
```

All 8 namespace names must appear. Tracked as the "Deploy prerequisite" gate in
`docs/audit/CHECKLIST.md`.

## Rotate secrets

Secrets live only in the environment (`.env` / secret manager), never in
the repo.

1. Issue new credential at the vendor (LLM provider / Telegram / Bitrix24).
2. Update the secret store; restart the agent process.
3. Verify with `scripts/smoke-test.sh` and one live skill invocation.
4. Revoke the old credential at the vendor.

## Kill switch (stop the agent immediately)

1. Stop the agent process / disable the systemd unit.
2. If remote stop is impossible: revoke the Telegram bot token — the
   gateway becomes unreachable.
3. Announce in the ops channel; create a Bitrix24 task for follow-up.

## Rollback a behaviour change

- Config/skill: revert the offending commit, redeploy (artefacts are pure
  files — rollback is a git revert).
- Bad memory writes: **`scripts/retention_purge.py` cannot remove them.** It has
  no namespace or row selector, and every delete is bounded by
  `created_at < now - retention_days`, so a recent bad write survives — 30 days
  in `bitrix.*`, 90 in `ops.reports` / `ops.cleanup`, 730 in `audit.*`. The two
  `anonymise` namespaces (`ops.incidents`, `compliance.findings`) are skipped
  outright. Running it during an incident reports success and deletes nothing
  relevant. Use "Targeted deletion" below.

## Targeted deletion of specific rows

**Gap — no tool exists.** `scripts/retention_purge.py` implements only the
scheduled retention purge
(`control_definitions.deletion_classes.scheduled_retention_purge`). Incident
cleanup and data-subject erasure are `ad_hoc_or_dsr_deletion`, which requires
confirmation **plus** a second factor and records in both `audit.approvals` and
`audit.events`.

Until a tool exists the procedure is manual. Do not skip a step:

1. Obtain confirmation and a second factor from
   `control_definitions.second_factor.allowed_methods`, and write the
   `audit.approvals` row **before** deleting anything.
2. Back up: `python scripts/backup_memory.py` (online sqlite backup verified
   with `PRAGMA integrity_check`; defaults to `runtime/backups/`).
3. Identify exact rows: `SELECT rowid, created_at FROM <namespace> WHERE ...`.
   Never delete a namespace wholesale — `audit.*` is accountability evidence,
   and destroying it removes the record of the deletion itself.
4. Delete inside one transaction that also inserts the `audit.events` row, so
   evidence exists if and only if the deletion does — the same invariant
   `retention_purge.py` enforces.
5. Verify the affected row count and record the outcome in the incident record.

`memory/retention-policy.yaml` declares erasure as `hard_delete_by_reference`
within 30 days (GDPR Art. 17). **Nothing implements deletion by reference** —
the only automated check (`tests/test_memory_schema.py`) asserts the deadline is
declared, not that erasure can actually be performed. Both gaps are recorded in
`docs/audit/CHECKLIST.md`.

## Suspected prompt injection

1. Kill switch (above).
2. Preserve evidence: gateway logs, the offending message, and the
   `audit.events` / `audit.approvals` rows for that run. They are metadata
   only — they never contain prompt or completion bodies, so expect
   identifiers and outcomes rather than content.
3. Triage via `skills/infrastructure/incident-triage.md`; treat as SEV2
   minimum if any mutation occurred.
4. Fix: tighten skill constraints or ACL, add regression test, redeploy.
