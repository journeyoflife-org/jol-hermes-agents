# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `REVIEW_POLICY.md` — solo-operator review policy (48h cooling-off period,
  self-review checklist, automated gates as primary control, compliance
  mapping, transition trigger to restore full CODEOWNERS when team grows).
  §2.1 settles whether commits pushed after review begins restart the
  cooling-off clock: substantive changes (code, tests, `config/`, `memory/`,
  `prompts/`, the dependency set, or any declared control) restart it;
  documentation, citation and evidence additions do not. The transition action
  now names the root `CODEOWNERS` that GitHub actually reads, having previously
  pointed at `.github/CODEOWNERS`, which was deleted under finding N1.
- Initial repository scaffold: config/, skills/, memory/, context/, prompts/,
  tests/, scripts/, docs/, and GitHub workflows (CI, compliance check, CodeQL).
- EU-only model routing configuration (`config/model-routing.yaml`).
- GDPR memory schema and retention policy (`memory/`).
- Skill validation and memory-schema enforcement tests.
- DPIA for AI processing (`docs/dpia-ai-processing.md`).
- Audit artefacts under `docs/audit/` (report, deployment guide, security
  posture, LLM connectivity matrix, go-live checklist).
- Production packaging: `Dockerfile` (non-root, healthcheck), `.dockerignore`,
  hardened `docker-compose.yml`, `deploy/hermes.service`,
  `deploy/logrotate-hermes`, and idempotent `install.sh`.
- Validator: env-var contract check (every env var referenced in `config/`,
  including `*_env` keys, must exist in `config/example.env`) and
  model-pinning + `context_length >= 64000` enforcement.
- Memory tooling (audit round 2): `scripts/retention_purge.py` executes the
  GDPR retention policy (hard_delete; `anonymise` reported as runtime-owned)
  and `scripts/backup_memory.py` snapshots the store via the sqlite backup
  API with `PRAGMA integrity_check`; both resolve `HERMES_MEMORY_PATH`
  through `.env` (python-dotenv).
- Governance: capability and agent-boundary review artefact
  (`docs/capability-review-prompt.md`) — the five scoping questions, a
  classification ladder (config contract → deterministic script → skill →
  agent → supervisor → separate repository), the minimum control set for
  agent-grade capabilities, and evidence rules. Linked from `README.md`.
- Accountability evidence namespaces `audit.events` and `audit.approvals`
  (`memory/schema.yaml`) with 730-day `hard_delete` retention
  (`memory/retention-policy.yaml`). `docs/dpia-ai-processing.md` re-assessed to
  v0.2 with a revision record, as its own §5 review trigger requires.
- `control_definitions` in `config/agent-policy.yaml`: what `confirmation`
  means, what counts as a `second_factor` (and why two LLM agents are one
  factor, not two), and the two deletion classes — scheduled retention purge
  versus ad-hoc/DSR deletion.
- `scripts/memory_erase.py` — targeted deletion from the memory store, closing
  the gap where `scripts/retention_purge.py` could delete only by age across
  every `hard_delete` namespace and so could not remove one specific bad write.
  Implements the `ad_hoc_or_dsr_deletion` class from `control_definitions`:
  requires `--second-factor` drawn from
  `control_definitions.second_factor.allowed_methods` plus `--approved-by`,
  writes the `audit.approvals` row **before** the delete and the `audit.events`
  row in the same transaction, and fails closed — rolled back, nothing deleted —
  if either audit table is missing. Refuses `audit.*` (accountability evidence),
  `purge_method: anonymise` namespaces (runtime-owned) and any column not
  declared in `memory/schema.yaml`, so the predicate can be aimed neither at
  evidence nor at an unvalidated identifier. An unmatched predicate still
  records both rows and warns, so a data-subject request is provably actioned
  even when nothing is found. 12 unit tests and 45 end-to-end CLI assertions.

### Changed
- All GitHub Actions workflows (`ci.yaml`, `codeql.yml`, `compliance-check.yml`)
  converted to manual-only (`workflow_dispatch`) to preserve GitHub Actions
  minutes (insufficient budget for automated CI). Equivalent checks run
  locally via `scripts/local-validate.sh` + `.pre-commit-config.yaml`.
  Workflows preserved for on-demand use via `gh workflow run <name>`.
- All GitHub Actions pinned to commit SHAs at verified current majors
  (checkout/setup-python v7, codeql-action v4); Qodana CI job removal
  accepted (cost decision `7b49384`); `qodana.yaml` subsequently removed
  entirely by upstream PR #10 — deletion accepted in merge resolution.
- CODEOWNERS consolidated into the single root file (GitHub reads one file
  only; root wins). Fine-grained path rules preserved and mapped to verified
  org teams; every rule includes `@journeyoflife-org/security`.
- `SECURITY.md`: vulnerability reporting via GitHub private advisories
  (enablement gate noted); placeholder email marked do-not-use.
- `config/model-routing.yaml`: pinned primary model to `mistral-large-2411`
  (was the mutable `-latest` alias) and declared `context_length` per provider.
- `config/gateway/telegram.yaml`: documented the ACL contract (CSV of numeric
  chat IDs; empty = deny all; runtime must refuse to start when empty).
- `config/example.env`: production memory path is now an absolute volume path.
- `Makefile`: `setup` and `lint` no longer swallow failures; `clean` uses a
  portable `find`-based purge.
- Frontmatter parsing (`main.py`, `tests/test_skills.py`) is line-based and
  tolerates `---` horizontal rules inside skill bodies.
- CI secret scan pinned to `zricethezav/gitleaks:v8.30.0` (was `:latest`).
- `scripts/retention_purge.py` now fails closed: the deletion and its
  `audit.events` evidence row commit in one transaction, so a store without the
  audit table aborts with nothing deleted. Adds `--run-id`; dry runs write no
  evidence and identify their output as the `dry_run_reviewed` second-factor
  input. 3 new tests (44 total).
- Audit-evidence drift corrected: `docs/audit/LLM_CONNECTIVITY_MATRIX.md` and
  `docs/audit/DEPLOYMENT_GUIDE.md` still described H2 (unpinned models) and H3
  (no packaging) as open, contradicting the remediation log in
  `AUDIT_REPORT.md`. Both now state current reality, and §5/§6 of the
  deployment guide cite the canonical artefacts instead of duplicating
  divergent copies of them. The dated 2026-08-13 `AUDIT_REPORT.md` snapshot is
  intentionally unchanged.
- `docs/threat-model.md` re-reviewed, as its own review cadence requires
  (triggers: policy change and memory schema change). Three threats added —
  deletion without an evidence trail, the audit trail becoming a personal-data
  store, and audit evidence altered after the fact — the last recorded as an
  unenforced runtime gate rather than claimed as a control. A review log table
  now dates each re-review.
- `docs/data-flow.md`: rule 6 described the audit log as carrying `provider`
  and `duration`, fields that never existed in any declared schema, and omitted
  the principal and agent identity. It now matches `audit.events` /
  `audit.approvals`; an accountability-evidence data category and the 730-day
  audit retention are documented.
- `pre-commit` is now a declared dev dependency and is runnable: `make hooks`
  executes every hook against every file and `make hooks-install` wires the git
  hook into a clone. Previously `.pre-commit-config.yaml` was cited as a merge
  gate and its gitleaks hook recorded as "enforced" in
  `docs/audit/SECURITY_POSTURE.md`, while `pre-commit` was absent from the dev
  extras, from `uv.lock` and from the `Makefile` — a declared control that
  could not execute. Verified: `pre-commit run --all-files` passes all 9 hooks
  (ruff, ruff-format, check-yaml, large-files, merge-conflict,
  detect-private-key, end-of-file, trailing-whitespace, gitleaks) and modifies
  no file.
- Documentation corrected to match the manual-only CI reality introduced by
  PR #12. `README.md`, `SECURITY.md`, `CONTRIBUTING.md`,
  `docs/architecture.md` and `docs/runbooks/operating-hermes.md` each still
  asserted that CI enforces controls automatically — "CI runs a secret scan on
  every push", "Every push is scanned for secrets", "CI rejects these",
  "CI fails the build on drift", "CI ... must be green". None of those runs on
  a push or a PR any more. Each claim is restated as what actually executes:
  the local `scripts/local-validate.sh` gate, with the workflows available on
  demand via `gh workflow run <name>`.
- `docs/audit/SECURITY_POSTURE.md` amended rather than rewritten. It is a dated
  snapshot of commit `dc79827` (2026-08-13), and every claim in §1–§8 was
  re-verified against that commit and found **accurate when written**: the
  workflows then carried `push` and `pull_request` triggers, `Dockerfile` and
  `docker-compose.yml` did not exist, `qodana.yaml` and `.github/CODEOWNERS`
  did, and all nine `config/agent-policy.yaml:<line>` citations resolved to the
  content quoted. The body is preserved byte-identical (verified: 77 insertions,
  0 deletions) and a new §9 records what has since changed, maps all nine
  citations to stable key paths, and states which five drifted when
  `control_definitions` was inserted at line 73. One row is flagged as having
  overstated its status at the time — "Pre-commit secret scan: enforced" while
  `pre-commit` was absent from the dev extras.
- `docs/runbooks/operating-hermes.md`: two documented procedures could not be
  performed as written. "Bad memory writes: purge via retention tooling" is
  impossible — `scripts/retention_purge.py` exposes only `--db`, `--dry-run` and
  `--run-id`, and every delete is bounded by `created_at < now - retention_days`,
  so a recent bad write survives 30 days (`bitrix.*`), 90 (`ops.reports`,
  `ops.cleanup`) or 730 (`audit.*`), and the two `anonymise` namespaces
  (`ops.incidents`, `compliance.findings`) are skipped outright. Running it
  during an incident reports success while deleting nothing relevant. A new
  "Targeted deletion of specific rows" section documents
  `scripts/memory_erase.py`, which now performs that deletion under the controls
  the `ad_hoc_or_dsr_deletion` class requires. Also adds the memory-store
  initialisation prerequisite (the purge fails closed without `audit.events`),
  cross-references `REVIEW_POLICY.md` in the deploy steps, and names the audit
  namespaces in the prompt-injection evidence step.
- Of the two declared-but-unimplemented controls found while writing the
  runbook, targeted row deletion is now **closed** by `scripts/memory_erase.py`.
  GDPR Art. 17 erasure is only **narrowed**: the tool can perform and evidence an
  erasure, but `memory/schema.yaml` declares no subject-reference field in any
  namespace, so `hard_delete_by_reference` still cannot be resolved mechanically
  and enumerating every record referencing a subject remains an operator
  judgement. That half stays an open gate rather than being marked done.
- `docs/audit/CHECKLIST.md` gate count corrected from "39 passed · 10 open" to
  the mechanically verified **42 · 12**; round 4 had added gates without
  recounting, and this batch closes one and opens none.
- Residual CI mitigation claims corrected in `docs/threat-model.md` (two rows),
  `docs/dpia-ai-processing.md` and `docs/audit/DEPLOYMENT_GUIDE.md`: each named
  CI secret scanning or "CI parity" as a control without noting it runs on
  demand only. Missed by the previous sweep because its pattern matched
  explicit "every push" phrasing rather than mitigation lists.
- `docs/capability-review-prompt.md` §11 gains three acceptance criteria so this
  stops recurring: find and update every document asserting a changed control;
  record declared-but-unimplemented controls as gaps, never as satisfied
  controls; never rewrite a dated audit snapshot.
