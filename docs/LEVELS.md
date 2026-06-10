# skops Levels — light by default, leveled to enterprise

skops runs the **same model** at every scale; you just turn on more of it. Start at
L0 on a laptop; grow to L3 across a compliance-bound enterprise without re-architecting.

## The leveling matrix

| Level | Context | Monitoring | ITIL scope | Managers | CMDB | ITSM |
|---|---|---|---|---|---|---|
| **L0 — laptop** | one person / machine | systemd + monit, auto-restart, weekly digest | minimal (alerts only) | **one "Ops Steward"** soul wears all hats | AGE graph | native |
| **L1 — home** | 1–5 machines | + Gatus + Healthchecks | incident + problem, standard changes | managers split out (Incident/Problem/Change/Config/Report) | AGE (+ NetBox optional) | native (+ Icinga ingest) |
| **L2 — work** | team / prod | + skmon opt-in | + normal changes, async CAB, SLAs | full manager team | NetBox / iTop | iTop **or** Freshservice |
| **L3 — enterprise** | multi-team / compliance | full observability | full ITIL, ECAB, PIR, audit trail | full team + SLA roles | iTop / ServiceNow | ServiceNow / Freshservice |

## Per-axis progression (ports/adapters)

```mermaid
flowchart LR
    subgraph L0
      A0["systemd/monit"] & B0["AGE CMDB"] & C0["native ITSM"] & D0["Ops Steward"]
    end
    subgraph L1
      A1["+Gatus/Healthchecks"] & B1["+NetBox opt"] & C1["+Icinga ingest"] & D1["5 managers split"]
    end
    subgraph L2
      A2["+skmon/Netdata"] & B2["NetBox/iTop"] & C2["iTop / Freshservice"] & D2["team + SLAs"]
    end
    subgraph L3
      A3["full obs"] & B3["iTop/ServiceNow"] & C3["ServiceNow/Freshservice"] & D3["+ECAB/audit"]
    end
    L0 --> L1 --> L2 --> L3
```

## What to turn on, when

- **Just me, one box** → **L0**. `skops status`, auto-restart on failure, a weekly
  digest to Telegram. Nothing else to configure.
- **A few machines at home** → **L1**. Add Gatus/Healthchecks for real uptime checks;
  split the Ops Steward into the five dedicated managers so each process gets its own
  skeptical reviewer.
- **A team / production** → **L2**. Point the `itsm` port at iTop or Freshservice so
  humans get a familiar ticket queue; move the CMDB to NetBox if you want a dedicated
  DCIM; turn on SLAs and async CAB.
- **Enterprise / compliance** → **L3**. ServiceNow, Emergency CAB, full PIR + audit
  trail, SLA roles.

Every level is **the same ITIL loop and the same manager souls** — only the adapters
and the number of split-out agents change. You never rewrite anything to grow.

## Adapter support matrix

| Axis | L0 | L1 | L2 | L3 |
|---|---|---|---|---|
| **Monitoring** | systemd, monit | Gatus, Healthchecks | + skmon, Netdata | full obs |
| **ITSM** | native | + Icinga/Nagios ingest | iTop, Freshservice | ServiceNow, Freshservice |
| **CMDB** | AGE graph | AGE (+NetBox opt) | NetBox, iTop | iTop, ServiceNow |
| **Remediation** | systemd/monit restart | skhealer + KEDB runbooks | + agent reasoning | + StackStorm (>10 runbooks) |

Adapters live in `skops/itsm/` and `skops/monitoring/`, behind the `ITSMPort` and
monitoring port interfaces — add a new backend by implementing the port, nothing else
changes.
