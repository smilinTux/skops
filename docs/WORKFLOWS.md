# skops Workflows — real-world walkthroughs

End-to-end examples of skops doing its job. Each is a real ITIL flow with the exact
tools/agents involved.

## 1. The 3am database crash (incident → auto-heal → problem → change)

The canonical loop. A service dies; skops fixes it, notices it keeps happening,
finds the cause, and ships the permanent fix — most of it while you sleep.

```mermaid
sequenceDiagram
    participant Mon as Gatus health check
    participant Bus as sk-alert
    participant Heal as skhealer
    participant KEDB as KEDB (skmem-pg)
    participant Flow as itil_flow
    participant IM as Incident Mgr
    participant PM as Problem Mgr
    participant CM as Change Mgr
    participant You as Operator

    Mon->>Bus: db.health = down (critical)
    Bus->>Heal: *.critical event
    Heal->>KEDB: itil_kedb_search("db down")
    KEDB-->>Heal: runbook: "restart skmem-pg container"
    Heal->>Heal: restart → doctor.py verify ✅
    Heal->>Flow: resolved (auto-heal logged)
    Note over IM: every 15m governance pass
    IM->>Flow: 3rd same-CI failure this week → promote
    Flow->>PM: PROBLEM opened (recurring db crash)
    PM->>PM: daily RCA — backup job starves DB memory
    PM->>CM: propose CHANGE (stagger backup + mem limit)
    CM->>You: CAB vote (Normal change) + rollback plan
    You-->>CM: approve
    CM->>CM: ansible apply → PIR (no new incidents) ✅
    CM->>Flow: CMDB updated, change closed
```

**Tools:** `itil_kedb_search`→`hybrid_search_docs`, `doctor.py`,
`itil_incident_*`, `itil_problem_create`, `itil_change_propose`,
`itil_cab_vote`, `run_ansible_playbook`.

## 2. Self-heal tiers (what skhealer tries, in order)

```mermaid
flowchart TD
    F["failure event"] --> L0{"L0: known restart?"}
    L0 -->|yes| RST["systemd/monit restart"] --> V{"doctor verify"}
    L0 -->|no| L1{"L1: KEDB runbook?"}
    L1 -->|yes| RUN["run runbook steps"] --> V
    L1 -->|no| L2{"L2: agent can reason?"}
    L2 -->|"confidence ≥ gate"| AGT["agent acts on incident+runbook"] --> V
    L2 -->|"low confidence"| ESC["escalate → incident + page human"]
    V -->|ok| CLOSE["close + grow KEDB with this fix"]
    V -->|still broken| ESC
```

Every successful fix is written back as a KEDB runbook, so the *next* occurrence
resolves one tier cheaper.

## 3. CMDB drift detection (Config Manager, every 30m)

```mermaid
sequenceDiagram
    participant CFG as Config Mgr
    participant SRC as sources (registry/heartbeat/app.yaml/cluster)
    participant AGE as AGE CMDB
    participant Bus as sk-alert
    CFG->>SRC: gather live state
    CFG->>AGE: cmdb_sync.sync_all() (MERGE Hosts/Services/Agents)
    CFG->>AGE: drift_audit() — graph vs heartbeat reality
    alt CI in CMDB but host is dead
        CFG->>Bus: alert: stale CI (orphaned)
    else live service not in CMDB
        CFG->>AGE: add new Service CI
        CFG->>Bus: alert: untracked service discovered
    end
```

**Example:** skingest's GPU cluster registers its nodes as `Host` CIs +
`PROVIDES_EMBED` `Service` CIs into the same AGE graph — so when a GPU box reboots,
the Config Manager sees the drift and reconciles it automatically.

## 4. The daily digest (Report Manager, 08:00)

```mermaid
flowchart LR
    RM["Report Mgr 08:00"] --> SH["service_health snapshot"]
    RM --> ST["itil_status (open incidents/problems/changes)"]
    RM --> MT["compute MTTR / availability"]
    SH & ST & MT --> DIG["format digest"]
    DIG --> AL["sk-alert → Telegram"]
    AL --> YOU["the operator's phone"]
```

Weekly (Monday) the same agent adds trend analysis + an SLA summary.

## 5. Change types (how approval routes)

```mermaid
flowchart TD
    C["change proposed"] --> T{type?}
    T -->|"Standard (pre-approved, low risk)"| AUTO["auto-approve → implement"]
    T -->|"Normal"| CAB["CAB vote on coord board → implement"]
    T -->|"Emergency"| ECAB["ECAB (expedited) → implement → retro-review"]
    AUTO & CAB & ECAB --> PIR["Post-Implementation Review"]
    PIR -->|"caused incidents?"| RB["rollback (plan was required)"]
    PIR -->|clean| DONE["close + CMDB update"]
```

## Onboarding intents (skguide-for-ops)

For people who don't speak ITIL, `skguide` maps plain intents onto these flows:

| You say… | skops does… |
|---|---|
| "something broke" | open/auto-heal an **Incident** |
| "it keeps breaking" | open a **Problem** (RCA) |
| "change something safely" | propose a **Change** (with rollback + approval) |
| "what do we run?" | query the **CMDB** |
| "what are the known issues?" | search the **KEDB** |
| "how are we doing?" | run a **Report** / digest |

> Priority is just "how bad?": **P1** everything's down → **P4** mildly annoying.
