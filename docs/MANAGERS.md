# skops Manager Agents — the governance layer

The thing that makes auto-ops *trustworthy* is that nothing the automation does is
taken on faith. Each ITIL process has a **manager agent**: a **soul** (a disposition
that shapes its judgment), a **capability** (what it's responsible for), a **tool
scope** (the only tools it may use), and a **scheduled governance pass** (when it
wakes up to review). They run *after* events and ask the uncomfortable questions.

Defined in `skops/managers/personas.py`; scheduled via `skops/managers/schedule.py`
on **skscheduler**.

## At L0: one steward wears all hats

On a single machine you don't run five agents — you run the **Ops Steward**: one
pragmatic soul with all the ITIL tools, doing incident validation every 15 minutes
and a daily RCA + CMDB + digest pass. Level up to split the hats into the dedicated
managers below. See [Levels](LEVELS.md).

## The manager matrix

| Manager | Soul / disposition | Governs | Tool scope | Schedule |
|---|---|---|---|---|
| **Ops Steward** (`ops-steward`, L0) | Pragmatic, thorough, calm under pressure — one person's worth of ITIL sense. *"When in doubt: log it, escalate it, fix it."* | Everything (all hats) | all `itil_*` + heartbeat/deploy/consciousness/security + ansible + notify/journal + memory | every 15m + daily + weekly |
| **Incident** (`incident-manager`, L1) | Urgent, **skeptical of "resolved"**. *"Was the fix actually verified? Is this CI recurring?"* | Validate auto-heals truly fixed it; reclassify severity; promote recurring→Problem; ensure documented | `itil_incident_{list,update,create}`, `itil_problem_create`, `heartbeat_health`, `consciousness_test` | `*/15 * * * *` (every 15m) |
| **Problem** (`problem-manager`, L1) | Analytical, **root-cause-obsessed**. Never satisfied with "we restarted it." *"WHY did it fail?"* | Drive RCA; ensure every known-error has a KEDB runbook; validate Problem→Change; track MTTR | `itil_problem_create`, `itil_incident_list`, `itil_kedb_search`, `itil_change_propose`, `memory_search`, `memory_store` | `0 9 * * *` (daily 09:00) |
| **Change** (`change-manager`, L1) | Cautious, **governance-minded**. *"Every change needs a rollback plan. PIR is not optional."* | Review changes for completeness (rollback/test plan); run CAB; Post-Implementation Review; correlate changes→incidents | `itil_change_{propose,update}`, `itil_cab_vote`, `itil_incident_list`, `run_ansible_playbook` | `0 10 * * 1` (weekly Mon 10:00) |
| **Config / CMDB** (`config-manager`, L1) | Meticulous, **accuracy-obsessed**. *"The CMDB is the truth — stale CIs are lies."* | `cmdb_sync` from sources; drift audit (CMDB vs heartbeat); reconcile orphaned/stale CIs; flag new services | `heartbeat_{peers,health}`, `deploy_status`, `consciousness_status`, `security_status` | `*/30 * * * *` (every 30m) |
| **Report / Service** (`report-manager`, L1) | Communicative, **trend-aware**. Translates ops data into human language. | Compile daily/weekly digest from `service_health`+`itil_status`; MTTR/availability/SLA; deliver via SKAlert | `itil_status`, `heartbeat_health`, `security_status`, `emotion_trend`, `send_notification` | `0 8 * * *` (daily 08:00) |

## What a governance pass actually does

```mermaid
sequenceDiagram
    participant S as skscheduler (cron slot)
    participant M as Manager agent (soul prompt + tool scope)
    participant Q as ITIL store / CMDB / health
    participant A as sk-alert / journal
    S->>M: governance pass due (e.g. Incident Mgr, every 15m)
    M->>Q: read open records in scope
    loop each record
        M->>M: apply disposition (skeptical / root-cause / cautious / meticulous)
        M->>Q: verify against live reality (re-check health, drift, regression)
        alt looks wrong
            M->>Q: reclassify / promote / reopen / reconcile
            M->>A: alert + journal the finding
        else looks right
            M->>Q: confirm + close + record evidence
        end
    end
```

### Per-manager governance descriptions (verbatim from the souls)

- **Incident** — *"Scan open incidents: verify auto-healed incidents are truly
  resolved (re-check health); reclassify severity; flag recurring same-CI incidents
  for problem promotion; ensure all sev1/sev2 have resolution notes."*
- **Problem** — *"Review all active problems: check root_cause populated; verify KEDB
  entry exists for known_error problems; validate problem→change promotion for rooted
  problems; summarize RCA progress to journal."*
- **Change** — *"Weekly PIR pass: for all changes deployed in the last 7 days, check
  if any subsequent incidents on the same CI suggest regression; verify rollback plans
  exist; close verified changes; flag unapproved normal changes."*
- **Config** — *"Continuous: run cmdb_sync.sync_all() to push from sources; run
  drift_audit() to compare CMDB vs live heartbeat; alert on stale/orphaned CIs;
  update Host/Service status from heartbeat."*
- **Report** — *"Daily: compile service_health snapshot + itil_status + MTTR; format
  digest; send via sk-alert. Weekly (Monday): extended digest with trend analysis and
  SLA summary."*

## Why souls (not just cron jobs)?

A cron job runs a script. A **manager agent** reads the situation and *judges* it
through a consistent disposition — the Incident Manager is built to distrust "it's
fine now," so it re-checks; the Change Manager is built to refuse changes without a
rollback, so it flags them. The disposition is the control: it's how you get
**automation that argues with itself before it trusts itself.**

```bash
skops managers list              # show active managers for the current level
skops managers show incident-manager
skops managers run incident-manager   # run a governance pass now (ad-hoc)
```
