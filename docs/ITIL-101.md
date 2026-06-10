# ITIL-101 — ITIL explained for people who've never heard the word

You don't need to know ITIL to use skops. But here's the whole idea in plain
language — then, at the bottom, the formal terms for ops professionals.

## The everyday version

Imagine you run a small shop with some machines in the back. Things break. ITIL is
just **a sensible, named way of dealing with "things break"** so nothing falls
through the cracks. That's it. It's a vocabulary + a set of habits, not software.

skops gives you those habits automatically:

| Plain English | The ITIL word | What skops does |
|---|---|---|
| "Something broke, deal with it now." | **Incident** | Detects it, tries to auto-fix, opens a ticket if it can't. |
| "This keeps breaking — why?" | **Problem** | Notices the same thing failing repeatedly, opens an investigation. |
| "Let's change something, carefully." | **Change** | Proposes the fix with a rollback plan; gets approval before touching prod. |
| "A thing we run and care about." | **Configuration Item (CI)** | Keeps a live map of your machines/services (the **CMDB**). |
| "Our library of known issues + fixes." | **KEDB / runbooks** | Remembers every fix so next time it's automatic. |
| "How are we doing?" | **Service Reporting** | Sends you a daily/weekly digest. |
| "How bad is it?" | **Priority (P1–P4)** | P1 = everything's down · P4 = mildly annoying. |

## A story (this is literally what skops does)

> **3:02am** — the database health check fails. *(an **Incident** is born)*
> **3:02am** — skops checks its **runbook library**: "DB down → restart the
> container." It restarts it and re-checks health. ✅ Fixed. *(auto-remediation)*
> **3:02am** — logged. You're asleep. Nothing pages you.
> **That week** — it happens 3 nights running. skops notices the **recurrence** and
> opens a **Problem**: "why does this DB keep dying at 3am?"
> **Next morning** — the Problem Manager agent investigates, finds a backup job
> starving the DB of memory, and the root cause is recorded.
> **The fix** — skops proposes a **Change**: "stagger the backup, add a memory
> limit," *with a rollback plan*. You approve it from your phone.
> **After** — the Change Manager agent does a **Post-Implementation Review**: did any
> new incidents follow? No. The **CMDB** is updated. It goes in the **digest**.

No SaaS dashboard. No ticketing license. It ran on your own box, and every step left
a record you can read later.

## The five things that get managed

```mermaid
flowchart LR
    I["Incident<br/>(fix it now)"] -->|"keeps recurring"| P["Problem<br/>(why?)"]
    P -->|"the permanent fix"| C["Change<br/>(do it safely)"]
    C --> CM["CMDB<br/>(update the map)"]
    P -.->|"workaround for now"| K["KEDB<br/>(write it down)"]
    K -.->|"next time, automatic"| I
    I --> R["Report<br/>(tell the human)"]
```

Each of these has a **manager** in skops — a small AI agent with a personality suited
to the job (the Incident manager is skeptical of "it's fine now"; the Problem manager
is obsessed with *why*; the Change manager won't let anything ship without a rollback).
See **[Managers](MANAGERS.md)**.

## "Do I have to set all this up?"

No. skops starts at **Level 0**: one machine, one all-purpose "Ops Steward" agent,
auto-restarts + a weekly digest. As you grow, you turn on more (dedicated managers,
real monitoring, enterprise ticketing) — the model never changes. See
**[Levels](LEVELS.md)**.

---

## For ops professionals (the formal mapping)

skops implements the ITIL 4 practices that matter for running infrastructure, mapped
onto SK primitives:

| ITIL 4 practice | skops implementation |
|---|---|
| **Incident Management** | `itil_incident_*` tools + ITIL coord store; auto-detect via monitoring → `skhealer` remediation → ticket on failure; Incident Manager governance every 15m. |
| **Problem Management** | `itil_problem_*`; recurrence detection (N≥2 same CI) auto-promotes; RCA tracked; Problem Manager daily RCA pass. |
| **Change Enablement** | `itil_change_*` + `itil_cab_vote` on the coord board; Standard (auto-approve) vs Normal (CAB) vs Emergency (ECAB); rollback-required; weekly PIR. |
| **Service Configuration Mgmt (CMDB)** | AGE graph in skmem-pg as the CMDB substrate; `cmdb_sync` populates from service registry/heartbeat/app.yaml; continuous drift audit (CMDB vs reality). |
| **Knowledge Management (KEDB)** | Runbooks indexed into skmem-pg `docs` (pgvector + mxbai); `itil_kedb_search` → `hybrid_search_docs`; every fix grows the library. |
| **Monitoring & Event Mgmt** | systemd `OnFailure`/monit (L0) → Gatus/Healthchecks (L1) → Icinga ingest / skmon (L2); events land on the `sk-alert` bus. |
| **Service Level Mgmt / Reporting** | Report Manager compiles MTTR/availability/SLA from `service_health` + `itil_status` → digest via `sk-alert`/Telegram. |
| **Continual Improvement** | Each remediation that works becomes a KEDB runbook; manager governance passes are the CSI feedback loop. |

Severity maps `P1..P4` → sev1..sev3 internally (see `itsm/port.py::_PRIORITY_TO_ITIL`).
Ports/adapters make every axis swappable (native → iTop/Freshservice/ServiceNow for
ITSM, AGE → NetBox/iTop for CMDB) — see **[Architecture](ARCHITECTURE.md)**.

> The point of all the governance agents: **automation you can trust**. Anything a
> machine auto-resolved gets a second look by an agent whose job is to be skeptical.
> That's the difference between "we restarted it" and "we know it's actually fixed."
