# skops Architecture

skops is **connective tissue + a governance layer**, not a new platform. It wires
existing SK primitives into the ITIL loop and adds soul-driven manager agents that
validate the automation. Light by default (L0), leveled to enterprise (L3),
ports/adapters on every axis.

## What skops reuses vs builds

**Reuses:** `itil_incident/problem/change/cab/kedb/status` tools · the ITIL coord
store (`~/.skcapstone/coordination/itil/`) · `sk-alert` bus · `skscheduler` ·
`heartbeat_health` · `service_health.py` · `doctor.py` · skmem-pg (AGE graph =
CMDB substrate, pgvector+mxbai = runbook/KEDB index) · `run_ansible_playbook` ·
systemd · the `itil-ops` skill.

**Builds (small, connective):** `itil_flow` orchestrator · `skhealer` ·
`cmdb_sync` · KEDB-as-runbook indexing · manager soul profiles + governance jobs ·
reporting digest · ITSM/CMDB/monitoring adapters · skguide-for-ops onboarding.

## The automatic ITIL loop (the core)

```mermaid
flowchart TD
    EV["Monitor / Event<br/>(systemd OnFailure · monit · Gatus · heartbeat)"]
    EV -->|failure| HEAL["skhealer<br/>auto-remediate"]
    HEAL -->|fixed| LOG["log + weekly digest"]
    HEAL -->|can't fix| INC["INCIDENT<br/>itil_incident_create"]
    INC -->|"recurring (N≥2, same CI)"| PRB["PROBLEM<br/>itil_problem_create"]
    PRB -->|root cause + permanent fix| CHG["CHANGE<br/>itil_change_propose"]
    CHG -->|"Normal → CAB"| CAB["itil_cab_vote<br/>(coord board)"]
    CHG -->|Standard| AUTO["auto-approve"]
    CAB --> IMPL["implement (ansible)"]
    AUTO --> IMPL
    IMPL --> PIR["Post-Impl Review"]
    PIR --> CI["CMDB / CI update<br/>(AGE graph)"]
    PRB -.->|workaround only| KEDB["KEDB runbook<br/>(skmem-pg docs)"]
    KEDB -.->|next time| HEAL
    CI --> RPT["Report<br/>daily / weekly digest"]
    INC --> RPT
```

The `itil_flow` orchestrator (a small daemon) watches the ITIL coord store + the
`sk-alert` bus and fires the state transitions: alert→incident, recurring→problem,
problem→change, change→CI, and auto-close-stale.

## The self-heal loop (skhealer — "automagically fix it")

```mermaid
flowchart LR
    A["health check fails"] --> B["sk-alert *.error/*.critical"]
    B --> C{"skhealer: known remediation?"}
    C -->|"L0 restart"| R["systemd / monit restart"]
    C -->|"L1 runbook"| RB["KEDB runbook<br/>(itil_kedb_search → hybrid_search_docs)"]
    C -->|"L2 agent"| AG["agent reads incident + runbook<br/>decides (confidence gate) → acts"]
    R --> V["verify (doctor.py)"]
    RB --> V
    AG --> V
    V -->|ok| OK["close + log + grow KEDB"]
    V -->|still broken| ESC["escalate → incident + human"]
    OK -.->|"each fix → new runbook"| RB
```

Remediation is **tiered**: L0 a plain restart, L1 a KEDB runbook retrieved by
hybrid search, L2 an agent reasoning over the incident + runbook behind a
confidence gate. Every successful fix becomes a new runbook — the library grows
itself.

## CMDB substrate (AGE graph)

The CMDB is the **AGE graph in skmem-pg** (`lumina_knowledge`). `cmdb_sync` MERGEs
Configuration Items from live sources; the Config Manager continuously audits the
graph against reality.

```mermaid
flowchart LR
    subgraph SOURCES["sources of truth"]
      REG["service registry"]
      HB["heartbeat peers"]
      APP["skstacks app.yaml"]
      INTEG["integration registry"]
      CLU["skingest cluster<br/>(GPU nodes)"]
    end
    SOURCES -->|cmdb_sync.sync_all| AGE[(AGE graph<br/>Host · Service · Application · Agent)]
    AGE -->|drift_audit| DRIFT{"CMDB == reality?"}
    DRIFT -->|no| FLAG["flag stale/orphaned CIs → alert"]
    DRIFT -->|yes| OK["clean"]
```

CIs follow the `skops.itsm.ConfigItem` schema (`ci_type=Host|Service|...`,
`status`, `ip`, `role` + properties). External systems (skingest's GPU cluster,
for example) register their own CIs into the same graph via the same helpers — so
the CMDB is one shared truth.

## The governance layer (soul-driven manager agents)

Each ITIL process has a **manager agent** = a soul (disposition) + a brain Agent
entity (capability + tool scope) + a **scheduled governance pass**. They run *after*
events to question and validate — the QA that makes auto-ops trustworthy.

```mermaid
flowchart TD
    subgraph MGRS["skops manager agents (souls)"]
      IM["Incident Mgr<br/>urgent, skeptical of 'resolved'"]
      PM["Problem Mgr<br/>analytical, root-cause-obsessed"]
      CM["Change Mgr<br/>cautious, governance-minded"]
      KM["Config Mgr<br/>meticulous, accuracy-obsessed"]
      RM["Report Mgr<br/>communicative, trend-aware"]
    end
    IM -->|"every 15m: did the fix really work? reclassify? recurring→problem"| INCq[(incidents)]
    PM -->|"daily: RCA, ensure KEDB runbook exists"| PRBq[(problems)]
    CM -->|"on-change + weekly PIR: CAB? rollback? did it cause the incident?"| CHGq[(changes)]
    KM -->|"continuous: cmdb-sync + drift audit"| CIq[(CMDB / AGE)]
    RM -->|"daily/weekly: digest → SKAlert/Telegram"| OUT["the operator"]
```

Full breakdown + exact schedules + tool scopes: **[Managers](MANAGERS.md)**.

## Ports / adapters (every axis swappable)

```mermaid
flowchart TD
    subgraph PORTS["skops ports"]
      ITSM["ITSMPort<br/>create_incident · update · create_problem · propose_change · sync_ci · subscribe_events"]
      CMDBP["CMDB port"]
      MON["monitoring tier"]
      REM["remediation tier"]
    end
    ITSM --> I0["native (L0)"] --> I1["Icinga/Nagios ingest (L1)"] --> I2["iTop (L2)"] --> I3["Freshservice / ServiceNow (L3)"]
    CMDBP --> C0["AGE graph (L0)"] --> C1["NetBox (L1-2)"] --> C2["iTop (L3)"]
    MON --> M0["systemd/monit (L0)"] --> M1["Gatus/Healthchecks (L1)"] --> M2["skmon/Netdata (L2)"]
    REM --> R0["systemd/monit (L0)"] --> R1["skhealer + KEDB runbook (L1)"] --> R2["agent reasoning (L2)"] --> R3["StackStorm (>10 runbooks)"]
```

- **`itsm` port** — one `ITSMPort` interface; adapters in `skops/itsm/`
  (`itop`, `freshservice`, `servicenow`, `netbox`, native ingest).
- **`cmdb` port** — AGE graph → NetBox → iTop.
- **monitoring** — adapters in `skops/monitoring/` (`gatus`, `healthchecks`, `icinga`).
- **remediation** — `skhealer` dispatcher, escalating L0→L2 (StackStorm beyond ~10 runbooks).

## Source map

| Module | Role |
|---|---|
| `itil_flow.py` | the orchestrator — state transitions on the ITIL store + sk-alert |
| `skhealer.py` | self-heal dispatcher (L0 restart / L1 runbook / L2 agent) → verify → close/escalate |
| `cmdb_sync.py` | populate the AGE CMDB from sources + `drift_audit` |
| `managers/personas.py` | the 5 manager souls + the L0 Ops Steward |
| `managers/schedule.py` | the skscheduler governance jobs |
| `itsm/` | ITSM adapters (port + iTop/Freshservice/ServiceNow/NetBox/native ingest) |
| `monitoring/` | monitoring adapters (port + Gatus/Healthchecks/Icinga ingest) |
| `wiring/` | `reporting` (digest) + `kedb_runbook` (runbook indexing) |

## Where skops lives in SKWorld

See the ecosystem diagram in the [README](../README.md#where-it-lives-in-skstack-v2):
skops is a **Core** capability, fed by **Compute** (monitoring + model reasoning),
persisting to **Data** (skmem-pg: AGE = CMDB, pgvector = KEDB), orchestrated by the
shared **platform services** (skscheduler, sk-alert, coord board), with **skguide**
as the plain-language front door.
