# skops — Sovereign ITIL Ops

> **We speak ITIL — with receipts.** skops turns your machines into a self-healing,
> self-documenting operation: it watches for failures, fixes what it can, opens a
> ticket when it can't, learns the fix, and tells you how everything's doing — all
> on **your** hardware, no SaaS, no per-seat pricing.

skops is the **ops/ITSM capability** of the [SKWorld](https://skworld.io) sovereign
agent ecosystem. It is **not a new platform** — it's the connective tissue that
wires together tools you already run (alerts, scheduler, health checks, the
knowledge graph) into a real ITIL loop, plus a **soul-driven governance layer**:
small AI "manager" agents that review the automation and ask *"did that actually
work?"*

**Never heard of ITIL?** Start with **[docs/ITIL-101.md](docs/ITIL-101.md)** — it
explains the whole thing in plain language before any jargon.

---

## The 60-second version

```mermaid
flowchart LR
    EV["something breaks<br/>(a service goes down)"] --> HEAL["skops tries to fix it<br/>(restart / runbook / agent)"]
    HEAL -->|fixed| LOG["logged + in the digest"]
    HEAL -->|can't fix| TICK["opens an Incident<br/>(a tracked ticket)"]
    TICK -->|"keeps happening"| PROB["opens a Problem<br/>(find the root cause)"]
    PROB --> CHG["proposes a Change<br/>(the permanent fix)"]
    CHG --> CMDB["updates the CMDB<br/>(the map of what you run)"]
    CMDB --> RPT["daily/weekly digest<br/>→ your phone"]
```

Everything that happens is recorded, validated by a manager agent, and retrievable —
that's the "with receipts" part.

## Where it lives in SKStack v2

skops is a **Core** capability. It consumes signals from the **Compute** tier
(monitoring) and writes its state into **Data** (the knowledge graph + runbook index).

```mermaid
flowchart TD
    subgraph CORE["Core (governance & identity)"]
      SKOPS["**skops**<br/>ITIL flow · self-heal · CMDB sync · manager agents"]
      CAPAUTH["capauth<br/>identity"]
      SKMEMORY["skmemory"]
    end
    subgraph COMPUTE["Compute"]
      SKMON["skmon / Gatus / Healthchecks / Icinga<br/>(monitoring)"]
      SKMODEL["skmodel (ollama)<br/>(agent reasoning)"]
    end
    subgraph DATA["Data"]
      SKDATA["skdata → skmem-pg<br/>AGE graph = CMDB · pgvector = KEDB/runbooks"]
    end
    subgraph PLATFORM["Platform services skops reuses"]
      SCHED["skscheduler"]
      ALERT["sk-alert bus"]
      COORD["coord board<br/>(ITIL store)"]
      SKGUIDE["skguide<br/>(ops onboarding)"]
    end
    SKMON -->|failure events| SKOPS
    SKOPS -->|reason about fix| SKMODEL
    SKOPS -->|CIs · runbooks| SKDATA
    SKOPS -->|governance jobs| SCHED
    SKOPS -->|tickets/state| COORD
    SKOPS -->|digests/alerts| ALERT
    SKGUIDE -->|"plain-language intents"| SKOPS
```

## Quickstart

```bash
pip install -e .                      # into the ~/.skenv venv (see skcapstone)
skops status                          # current ITIL + health snapshot
skops managers list                   # the manager agents (L0 Ops Steward by default)
skops cmdb sync                        # populate the CMDB (AGE graph) from live sources
skops cmdb drift                       # audit: CMDB vs reality
```

skops runs **light by default** (L0: one machine, one "Ops Steward" agent wearing
all the hats) and **levels up to enterprise** (L3: full manager team, ServiceNow/
iTop, ECAB, SLAs) without changing the model — see [docs/LEVELS.md](docs/LEVELS.md).

## Documentation

| Doc | For whom |
|---|---|
| **[ITIL-101](docs/ITIL-101.md)** | Anyone — what ITIL is, in plain words, with real examples |
| **[skguide-for-ops](docs/SKGUIDE-FOR-OPS.md)** | Non-engineers running the fleet: hands-on onboarding with the exact `skcapstone itil` commands |
| **[Architecture](docs/ARCHITECTURE.md)** | The automatic ITIL loop + self-heal loop + ports/adapters (mermaids) |
| **[Managers](docs/MANAGERS.md)** | The soul-driven manager agents — full matrix + governance schedules |
| **[Levels](docs/LEVELS.md)** | L0→L3 leveling + adapter support matrix |
| **[Workflows](docs/WORKFLOWS.md)** | End-to-end real-world walkthroughs (incident→problem→change) |

## Design lineage

Synthesis of 5 deep-research streams + the manager-agents insight. Built on the
SK platform primitives (`itil_*` tools, coord ITIL store, `sk-alert`, `skscheduler`,
`heartbeat`, `service_health`, `doctor`, skmem-pg AGE+pgvector, ansible). The
`itil-ops` skill carries the runtime-agnostic workflows; skops adds the orchestrator
daemon, the manager agents, the adapters, and the onboarding.

Part of the **[SKWorld](https://skworld.io)** sovereign ecosystem · site:
**[skops.skworld.io](https://skops.skworld.io)** · 🐧 smilinTux
