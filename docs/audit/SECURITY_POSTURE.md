# Security Posture — jol-hermes-agents

Audit date: 2026-08-13 · commit `dc79827`. Traceable controls only;
each claim cites the implementing file.

> **Superseded in part — 2026-09-29.** §1–§8 below are a preserved snapshot and
> are not edited. Several controls changed after the audit date, and one row
> overstated its status at the time it was written. Read **§9 Post-audit
> amendments** before relying on any row above.

## 1. Secrets management strategy

| Control | Status | Evidence |
|---|---|---|
| Zero secrets in repo | enforced | `${ENV_VAR}` references only; `config/hermes.yaml:2`, `config/model-routing.yaml:14,22`, `config/gateway/telegram.yaml:6,10` |
| Template committed, real `.env` ignored | enforced | `config/example.env` (value-free); `.gitignore:14-18` |
| CI secret scan on every push | enforced | gitleaks CLI, `.github/workflows/ci.yaml:42-49`; local approximation `scripts/lint.sh:15-22` |
| Pre-commit secret scan | enforced | gitleaks hook, `.pre-commit-config.yaml:26-29` |
| File permissions | **to do at deploy** | `.env` must be `600`; no `auth.json` concept in this repo (see `AUDIT_REPORT.md` I1) |
| Rotation procedure | documented | `docs/runbooks/operating-hermes.md:11-19` |
| Secrets stripped from outbound messages | declared | redaction patterns, `config/gateway/telegram.yaml:20-25`; pre-send checklist item 1, `prompts/validation-prompts/pre-send-checklist.md:6` |
| Secrets never enter LLM prompts | declared | `config/agent-policy.yaml:59` (`secrets_in_prompts: deny`); `blocked_data_classes: [credentials, payment_data]`, `config/model-routing.yaml:33-35` |

Gap: `config/example.env:13` default memory path is repo-relative (M6);
`${ENV_VAR}` interpolation itself is a runtime contract not implemented in
this repo (C2).

## 2. Command approval policy

There is no literal `approval.mode` key; the functional equivalent:

| Mandate requirement | Implementation | Evidence |
|---|---|---|
| Approval never `off` in production | Autonomy level ≥2 requires approval; level 3 disabled | `config/agent-policy.yaml:36-50` |
| Dangerous pattern/action list populated | 7 forbidden actions, incl. `exfiltrate_data`, `disable_security_controls` | `config/agent-policy.yaml:66-73` |
| Mutating infra needs confirmation | `mutating_infrastructure: require_confirmation` | `config/agent-policy.yaml:62` |
| Deletion needs confirmation + second factor | `data_deletion: require_confirmation_and_second_factor` | `config/agent-policy.yaml:63` |
| Gateway-level gate | `confirmation_required_above: medium` | `config/gateway/telegram.yaml:12` |
| Skill-level risk gate | low→execute, medium→announce, high→plan+confirm | `prompts/master-prompt.md:11-14` |
| Uncertainty escalation | `min_confidence_to_act: 0.8` | `config/agent-policy.yaml:77` |

Sensitive-env stripping for `execute_code`/`terminal` tools: not assessable —
no tool execution code exists in this repo (C1). Flagged as a runtime gate.

## 3. Container isolation boundaries

- **Present**: none in this repo (no Dockerfile/compose — H3). Proposed
  hardening (`read_only`, `cap_drop: ALL`, `no_new_privileges`,
  `pids_limit: 512`, custom bridge network) is specified in
  `DEPLOYMENT_GUIDE.md` §5.
- **Declared intent**: destructive skills are allowlist-based and
  confirmation-gated regardless of container backend
  (`skills/operations/disk-cleanup.md:25-35`); restore drills confined to
  scratch space (`skills/infrastructure/backup-verify.md:36-37`).
- `docker_forward_env` whitelist: N/A until packaging exists; mandate
  requires an explicit list, never wildcard.

## 4. Network ingress/egress rules

| Direction | Allowed | Evidence |
|---|---|---|
| Egress → LLM | EU endpoints only: Mistral (FR), OVH AI (FR) | `config/model-routing.yaml:9-24`; region allowlist `{eu, eu-central, eu-west}`, `main.py:37` |
| Egress → messaging | Telegram Bot API (polling; no inbound port needed) | `config/gateway/telegram.yaml` |
| Egress → Bitrix24 | webhook API only, env-sourced URL | `skills/bitrix/crm-notify.md:33` |
| Ingress | none required | polling model |
| Non-EU routing | prohibited + CI-blocked | `config/agent-policy.yaml:70`, `.github/workflows/compliance-check.yml:39-48` |
| Provider fallback | only on `timeout / rate_limited / server_error` | `config/model-routing.yaml:27-31` |

## 5. Audit log locations & content policy

- Skill invocations: logged, `log_every_skill_invocation: true`,
  `config/agent-policy.yaml:100`.
- Provider calls: `metadata_only` — never full prompt/completion,
  `config/agent-policy.yaml:101`.
- PII redaction in logs: `redact_pii: true`, `config/hermes.yaml:41`.
- Physical log paths: not defined in this repo (runtime concern, M7);
  proposed in `DEPLOYMENT_GUIDE.md` §6 (`/var/log/hermes/{agent,errors}.log`).

## 6. Code & supply-chain posture

| Check | Result |
|---|---|
| `eval`/`exec`/`shell=True`/`os.system` in shipped code | none (only `subprocess.run` with list argv in `tests/integration/test_validate_cli.py:13`) |
| YAML parsing | `yaml.safe_load` everywhere (`main.py:42`) |
| Network/telemetry in shipped code | none |
| Path traversal / SQL injection surface | none (no file-op or SQL code shipped) |
| CI permissions minimised | `permissions: contents: read` at job level; CodeQL scoped `security-events: write` (`.github/workflows/codeql.yml:10-20`) |
| Dependabot (pip + actions, weekly) | `.github/dependabot.yml` |
| CODEOWNER review on behaviour-shaping paths | `.github/CODEOWNERS` |
| CodeQL + Qodana static analysis | `.github/workflows/codeql.yml`, `qodana.yaml` (`failThreshold: 0`) |
| Residual supply-chain gaps | unpinned gitleaks `:latest` (M1), major-tag actions (M2) |

## 7. GDPR posture (declared controls)

- Retention rule per namespace, mechanically expressible, test-enforced:
  `memory/retention-policy.yaml`, `tests/test_memory_schema.py:62-77`.
- Data-subject rights: erasure ≤30 days, JSON export
  (`memory/retention-policy.yaml:40-46`).
- Prohibited content classes in memory
  (`memory/schema.yaml:62-66`), mirrored as routing `blocked_data_classes`.
- DPIA on file: `docs/dpia-ai-processing.md`, template `docs/DPIA-template.md`.
- Enforcement gap: the daily purge job itself is not implemented in this
  repo (M5) — control is documentary until the runtime/purge tool is audited.

## 8. Known accepted risks (from threat model)

- Coarse chat-ID-based ACL accepted for a small operator group
  (`docs/threat-model.md:28-31`) — conditioned on H1 (type contract) fix.
- No encrypted memory at rest in v0 (`docs/threat-model.md:32`).

## 9. Post-audit amendments — 2026-09-29

§1–§8 are preserved unaltered as audit evidence for commit `dc79827`. Every
claim in them was re-checked against that commit and **was accurate when
written**: the CI workflows then carried `push` and `pull_request` triggers,
`Dockerfile` and `docker-compose.yml` did not exist, `qodana.yaml` and
`.github/CODEOWNERS` did, and all nine `config/agent-policy.yaml:<line>`
citations resolved to the content quoted. Nothing in the body is a fabrication;
it is a dated record that later changes have overtaken. Where the body and this
section disagree, this section is current.

### Controls that changed after the audit date

| § | Claim as at `dc79827` | Current state (2026-09-29) | Evidence |
|---|---|---|---|
| 1 | "CI secret scan on every push — enforced" | **No longer automatic.** All three workflows are `workflow_dispatch`-only (PR #12, Actions-minute budget). Secret scanning runs in the canonical local gate; CI gitleaks is on demand via `gh workflow run ci.yaml`. | `.github/workflows/ci.yaml` `on:` block; `scripts/local-validate.sh` |
| 1 | "Pre-commit secret scan — enforced" | **This row overstated its status when written.** The gitleaks hook was declared, but `pre-commit` was absent from the dev extras at `dc79827`, so it could not be installed from declared dependencies. Now declared and verified — `make hooks` runs all 9 hooks and all pass — but still opt-in per clone until `make hooks-install` is run. | `pyproject.toml` `[project.optional-dependencies].dev`; `Makefile` `hooks` |
| 2 | five `config/agent-policy.yaml:<line>` citations | `control_definitions` was inserted at line 73, which shifted every citation **below** it. Of the nine `agent-policy.yaml` citations in this document, five drifted and four are still exact — see the mapping table below. | `config/agent-policy.yaml` |
| 2 | "Deletion needs confirmation + second factor" recorded as satisfied | `second_factor` was **undefined** at the audit date, so the control was cited but not auditable. Now defined, with `confirmation` and a `deletion_classes` split: the policy-mandated scheduled purge is pre-approved but must leave evidence, while ad-hoc and DSR deletion needs confirmation plus a second factor. Two LLM agents agreeing is explicitly not a second factor. | `control_definitions.second_factor`, `control_definitions.deletion_classes` |
| 3 | "none in this repo (no Dockerfile/compose — H3)" | **H3 closed.** `Dockerfile` (non-root, healthcheck), hardened `docker-compose.yml`, `deploy/hermes.service` and `deploy/logrotate-hermes` exist. The hardening described in `DEPLOYMENT_GUIDE.md` §5 is implemented rather than merely specified. | `Dockerfile`, `docker-compose.yml`, `deploy/` |
| 4 | "Non-EU routing — prohibited + CI-blocked" | The region allowlist is enforced by the validator on every run, and the validator is now the canonical gate; the compliance workflow is on demand only. The control is stronger than "CI-blocked" but no longer automatic in CI. | `main.py` `ALLOWED_REGIONS` plus the provider region check; `.github/workflows/compliance-check.yml` |
| 5 | logging mandated (`log_every_skill_invocation`) with no schema to log into | `audit.events` and `audit.approvals` are declared namespaces — metadata-only, append-only, 730-day `hard_delete`. The DPIA was re-assessed to v0.2, as a new namespace requires. | `memory/schema.yaml`, `memory/retention-policy.yaml`, `docs/dpia-ai-processing.md` |
| 6 | "`.github/CODEOWNERS`" | Deleted under finding N1: two CODEOWNERS files meant the root file silently won and the fine-grained rules never applied. The root `CODEOWNERS` is the only file GitHub reads. | `CODEOWNERS` |
| 6 | "`qodana.yaml` (`failThreshold: 0`)" | Removed entirely by PR #10 (cost decision). CodeQL remains, on demand. | `.github/workflows/codeql.yml` |
| 6 | "Residual gaps: unpinned gitleaks `:latest` (M1), major-tag actions (M2)" | **Both closed.** gitleaks pinned to `v8.30.0`; all seven action references across the three workflows are SHA-pinned. | `.github/workflows/ci.yaml`, `codeql.yml`, `compliance-check.yml` |
| 7 | "the daily purge job itself is not implemented (M5)" | `scripts/retention_purge.py` exists and now **fails closed**: the deletion and its `audit.events` evidence row commit in one transaction, so a store without the audit table aborts with nothing deleted. Scheduling it remains an open operator gate. | `scripts/retention_purge.py`; `tests/unit/test_memory_tooling.py` |
| 7 | data-subject erasure declared as `hard_delete_by_reference` with nothing able to perform it | `scripts/memory_erase.py` performs and evidences a targeted erasure under the `ad_hoc_or_dsr_deletion` class, failing closed without its audit tables. **Discovery remains manual** — no namespace declares a subject-reference field, so enumerating every record referencing a subject is an operator judgement. | `scripts/memory_erase.py`; `docs/audit/CHECKLIST.md` |

### Key-path mapping for the `agent-policy.yaml` citations

Verified against both `dc79827` and the current file. "Still resolves" means the
line number in the body above is unchanged today.

| Body cite | Content at `dc79827` | Still resolves | Stable key path |
|---|---|---|---|
| `:36-50` | `autonomy.level_2` … `level_3.enabled: false` | yes | `autonomy.level_2.requires_approval`, `autonomy.level_3.enabled` |
| `:59` | `secrets_in_prompts: deny` | yes | `guardrails.secrets_in_prompts` |
| `:62` | `mutating_infrastructure: require_confirmation` | yes | `guardrails.autonomous_actions.mutating_infrastructure` |
| `:63` | `data_deletion: require_confirmation_and_second_factor` | yes | `guardrails.autonomous_actions.data_deletion` |
| `:66-73` | the 7-entry `forbidden` list | **no — now 104-111** | `forbidden` (a **top-level** key, not under `guardrails`) |
| `:70` | `- access_non_eu_providers` | **no — now 108** | the `access_non_eu_providers` entry of `forbidden`; see also `guardrails.eu_only` |
| `:77` | `min_confidence_to_act: 0.8` | **no — now 115** | `escalation.min_confidence_to_act` |
| `:100` | `log_every_skill_invocation: true` | **no — now 138** | `audit.log_every_skill_invocation` (top-level `audit` block, **not** `memory_policy`) |
| `:101` | `log_provider_calls: metadata_only` | **no — now 139** | `audit.log_provider_calls` |

### Citations verified as drifted

Three further citations no longer resolve, because the files they point at were
edited after the audit date:

- `main.py:37` — the region allowlist is now at line 52.
- `docs/runbooks/operating-hermes.md:11-19` — "Rotate secrets" now starts at line 13.
- `docs/threat-model.md:28-31` and `:32` — that range now holds threat-table rows
  added by the 2026-09-29 re-review; the accepted-risk list moved below them.

The remaining `file:line` citations in §1–§8 were **not** individually
re-verified and should be read as pointers to the relevant control, not as exact
locations. This is the failure mode `docs/capability-review-prompt.md` §8 now
requires new documents to avoid by preferring key paths.

### Still open after this amendment

- **Audit immutability is declared, not enforced.** The namespaces are marked
  append-only and the container root is read-only, but no runtime exists that
  would prevent alteration of the evidence (finding C1). Recorded as an
  unenforced runtime gate in `docs/threat-model.md`.
- **The retention purge is not scheduled.** It is implemented and self-auditing,
  but "Purge job scheduled" remains an open operator gate in
  `docs/audit/CHECKLIST.md`, so §7's enforcement gap is narrowed rather than
  closed.
- **Hooks are executable but not installed.** No clone installs them by default,
  so §1's pre-commit row is "available and verified", not "enforced".
- **Art. 17 erasure discovery is manual.** `scripts/memory_erase.py` can perform
  and evidence a targeted erasure, but `memory/schema.yaml` declares no
  subject-reference field, so `hard_delete_by_reference` cannot be resolved
  mechanically.
