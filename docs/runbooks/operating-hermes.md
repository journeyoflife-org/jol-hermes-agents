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
- Bad memory writes: use `scripts/memory_erase.py` — see "Targeted deletion"
  below. `scripts/retention_purge.py` cannot remove them: it has no namespace or
  row selector and every delete is bounded by
  `created_at < now - retention_days`, so a recent bad write survives 30 days
  (`bitrix.*`), 90 (`ops.reports` / `ops.cleanup`) or 730 (`audit.*`), and the
  two `anonymise` namespaces are skipped outright.

## Targeted deletion of specific rows

`scripts/memory_erase.py` deletes by operator-specified predicate and implements
the `ad_hoc_or_dsr_deletion` class from
`control_definitions.deletion_classes`: confirmation **plus** a second factor,
with the `audit.approvals` row written before the delete and the `audit.events`
row written in the same transaction. It fails closed — rolled back, nothing
deleted — if either audit table is missing.

Always dry-run first; its output is the `dry_run_reviewed` second-factor input:

```bash
python scripts/memory_erase.py --namespace ops.reports \
    --column id --value report-123 --dry-run

python scripts/backup_memory.py      # verified copy before any deletion

python scripts/memory_erase.py --namespace ops.reports \
    --column id --value report-123 \
    --second-factor out_of_band --approved-by operator-1
```

`--second-factor` must be one of
`control_definitions.second_factor.allowed_methods`; `--approved-by` is a
pseudonymous principal, never a raw chat ID. `--all-namespaces` applies one
predicate to every erasable namespace declaring that column — dry-run it first,
since it widens the blast radius.

The tool **refuses**, by design:

- `audit.*` — accountability evidence; deleting it destroys the record of the
  deletion itself. A genuine need there is an incident, not an erasure.
- `purge_method: anonymise` namespaces (`ops.incidents`,
  `compliance.findings`) — anonymisation is runtime-owned, and a hard delete
  here would contradict `memory/retention-policy.yaml`.
- Any column not declared in `memory/schema.yaml`.

If the predicate matches nothing the run still exits 0, records both audit rows
and prints a warning. That is deliberate: a data-subject request must be
provably actioned even when no record is found.

**GDPR Art. 17 limitation.** `memory/retention-policy.yaml` declares erasure as
`hard_delete_by_reference`, but `memory/schema.yaml` declares no
subject-reference field in any namespace, so "all records referencing the
subject" is **not mechanically discoverable**. The tool deletes exactly what it
is told to; identifying the referencing rows remains an operator judgement. That
part of the erasure gate stays open in `docs/audit/CHECKLIST.md`.

## Suspected prompt injection

1. Kill switch (above).
2. Preserve evidence: gateway logs, the offending message, and the
   `audit.events` / `audit.approvals` rows for that run. They are metadata
   only — they never contain prompt or completion bodies, so expect
   identifiers and outcomes rather than content.
3. Triage via `skills/infrastructure/incident-triage.md`; treat as SEV2
   minimum if any mutation occurred.
4. Fix: tighten skill constraints or ACL, add regression test, redeploy.
