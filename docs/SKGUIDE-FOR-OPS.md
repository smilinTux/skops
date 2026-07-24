# skguide-for-ops: your first day running the fleet (no engineering degree required)

This is the hands-on onboarding guide. If you have never run ops before, start here.
By the end you will be able to open an incident, check what is going on, propose a
change and get it voted through, and look up how something was fixed last time. All
from one command: `skcapstone itil`.

You do **not** need to memorize ITIL theory to do the job. skops already runs the
loop for you (it detects failures, auto-heals what it can, and only bothers a human
when it needs a decision). This guide is for the moments when you *are* that human.

- Want the plain-English "what is ITIL even" explainer first? Read
  **[ITIL-101](ITIL-101.md)**. It is a 5-minute read and this guide assumes nothing
  more than that.
- Want to see the whole automatic loop end to end? See **[Workflows](WORKFLOWS.md)**.

---

## The five words you will actually use

Everything in ops is one of these five things. Here is each one in one sentence, plus
a concrete fleet example so it sticks.

| Word | Plain meaning | A real fleet example |
|---|---|---|
| **Incident** | Something is broken right now, deal with it. | skchat on the .41 node stops answering. Users cannot send messages. That is an incident. |
| **Problem** | The same thing keeps breaking, find out why. | skchat has gone down three nights in a row. The recurring cause is a Problem, separate from each night's Incident. |
| **Change** | We are going to change something on purpose, carefully, with a way to undo it. | "Bump the skchat memory limit and stagger the backup job." That is a Change, and it needs a rollback plan and a sign-off. |
| **CAB** | The Change Advisory Board: the people (or agents) who vote yes or no on a Change before it ships. | Before that memory-limit change touches production, the CAB votes to approve it. |
| **KEDB** | The Known Error Database: the library of "this broke before, here is the fix." | "skmem-pg container down, restart it" is a KEDB entry. Next time it happens, skops fixes it automatically from this runbook. |

How they connect: an **Incident** that keeps recurring becomes a **Problem**. Solving
the Problem usually means making a **Change** (approved by the **CAB**). The fix gets
written into the **KEDB** so next time it is automatic. That is the whole ITIL loop.

> One more word you will see: **severity**. It is just "how bad is it?" In the tool
> the flag values are `sev1` (everything is down, all hands) through `sev4` (mildly
> annoying, no rush). If you have read ITIL-101 and think in P1 to P4: `sev1` is P1,
> `sev4` is P4.

---

## When something breaks, do this first

Do not panic and do not start "fixing" random things. Work the list top to bottom.

1. **Look before you touch.** Get the current picture:

   ```bash
   skcapstone itil status
   ```

   This shows open incidents, active problems, and pending changes in one view. Often
   skops has already opened (and maybe already healed) the thing you noticed.

2. **Has this happened before?** Search the known-error library before inventing a fix:

   ```bash
   skcapstone itil kedb search "skchat not responding"
   ```

   If there is a runbook, follow it. That is the fastest, safest path, and it is the
   fix that already worked last time.

3. **If it is genuinely broken and not already tracked, open an incident** (next
   section). Logging it is never wrong. An incident is a record, not an accusation.

4. **Do not change production to fix it without a Change record.** If the fix means
   altering a running service, that is a Change with a rollback plan and a vote. The
   only exception is a true emergency, and even then you file an emergency change so
   there is a receipt. See "Changing something safely" below.

5. **When it is resolved, close it and say how.** Future-you (and the KEDB) will thank
   you. Use `incident update ... --resolution "..."`.

Rule of thumb: **log it, look it up, then fix it, always with a receipt.**

---

## The common flows, command by command

Every command below was taken straight from `skcapstone itil ... --help`. Copy, edit
the text in quotes, run. Anything in `UPPERCASE` (like `INCIDENT_ID`) is an ID the
tool prints when you create the thing.

### 1. Open an incident ("something broke")

```bash
skcapstone itil incident create \
  -t "skchat unresponsive on .41" \
  -s sev2 \
  --service skchat \
  --impact "users cannot send or receive messages" \
  --by yourname
```

- `-t` (title) is the only required flag.
- `-s` severity is one of `sev1 sev2 sev3 sev4` (default is used if you omit it).
- `--service`, `--impact`, `--by` (who is handling it), and `--tag` are optional but
  make the record useful later.

The command prints an incident ID. Keep it.

### 2. Check status ("what is going on?")

The whole-fleet view:

```bash
skcapstone itil status
```

Just the incidents, filtered how you like:

```bash
skcapstone itil incident list                 # everything open
skcapstone itil incident list --status investigating
skcapstone itil incident list --severity sev1 # only the "everything is on fire" ones
skcapstone itil incident list --service skchat
```

### 3. Work and close an incident

As you make progress, add timeline notes and move the status along:

```bash
skcapstone itil incident update INCIDENT_ID --status investigating \
  --note "restarted the skchat container, watching health" --agent yourname
```

Valid `--status` values while working: `acknowledged`, `investigating`, `escalated`,
`resolved`, `closed`. When it is fixed, record how:

```bash
skcapstone itil incident update INCIDENT_ID --status resolved \
  --resolution "container OOM-killed; restarted, health green" --agent yourname
```

### 4. Turn a repeat offender into a problem ("it keeps breaking")

If the same thing has broken more than once, open a Problem so someone actually finds
the root cause instead of restarting it forever:

```bash
skcapstone itil problem create \
  -t "skchat on .41 crashes nightly around 3am" \
  --incident INCIDENT_ID \
  --workaround "restart the container" \
  --by yourname
```

When the cause is understood, record it (and optionally spin up a KEDB entry so the
fix is reusable):

```bash
skcapstone itil problem update PROBLEM_ID --status known_error \
  --root-cause "nightly backup starves skchat of memory" \
  --create-kedb --agent yourname
```

Problem `--status` values: `analyzing`, `known_error`, `resolved`.

### 5. Change something safely, then vote it through (Change + CAB)

Never edit production by hand and hope. Propose the change with a rollback plan:

```bash
skcapstone itil change propose \
  -t "raise skchat memory limit + stagger nightly backup" \
  --type normal \
  --risk medium \
  --rollback "revert compose file to previous revision, restart" \
  --test-plan "watch health for 24h, confirm no 3am OOM" \
  --problem PROBLEM_ID \
  --by yourname
```

- `--type` is `standard` (pre-approved, low risk, ships itself), `normal` (needs a CAB
  vote), or `emergency` (expedited, reviewed after the fact).
- `--rollback` is the "how do we undo this" plan. Always fill it in.

The command prints a change ID. A `normal` change needs the CAB to approve it. Cast a
vote:

```bash
skcapstone itil cab vote CHANGE_ID --decision approved \
  --conditions "deploy off-peak only" --agent yourname
```

`--decision` is `approved`, `rejected`, or `abstain`. Once approved, move it through
its lifecycle as it ships:

```bash
skcapstone itil change update CHANGE_ID --status implementing --agent yourname
skcapstone itil change update CHANGE_ID --status deployed     --agent yourname
skcapstone itil change update CHANGE_ID --status verified     --agent yourname
```

Change `--status` values: `reviewing`, `approved`, `rejected`, `implementing`,
`deployed`, `verified`, `failed`, `closed`. See the current changes with
`skcapstone itil change list` (add `--status ...` to filter).

### 6. Search the KEDB ("has anyone fixed this before?")

```bash
skcapstone itil kedb search "database container keeps dying"
```

Do this early and often. The KEDB is the accumulated memory of every fix that worked.
Using it is not cheating, it is the job done well.

---

## A full worked example (5 minutes, start to finish)

skchat just went down on .41 and you are on call.

```bash
# 1. Look first
skcapstone itil status

# 2. Has this happened before?
skcapstone itil kedb search "skchat unresponsive"

# 3. Nothing tracked yet, so open the incident
skcapstone itil incident create -t "skchat down on .41" -s sev2 --service skchat --by yourname
#   -> prints INC-... ; note it

# 4. You restart the container, health comes back. Record it.
skcapstone itil incident update INC-... --status resolved \
  --resolution "container restart, health green" --agent yourname

# 5. This is the third night running. Open a Problem so someone finds the real cause.
skcapstone itil problem create -t "skchat nightly crash on .41" --incident INC-... --by yourname

# 6. Root cause found: nightly backup starves memory. Propose the permanent fix.
skcapstone itil change propose -t "stagger backup + raise skchat mem limit" \
  --type normal --risk medium --rollback "revert compose, restart" --by yourname
#   -> prints CHG-...

# 7. Get it approved, then ship it.
skcapstone itil cab vote CHG-... --decision approved --agent yourname
skcapstone itil change update CHG-... --status deployed --agent yourname
```

That is the ITIL loop, done by hand, with a full paper trail. Most nights skops does
all of this for you and you just read the morning digest. This guide is for the nights
it needs you.

---

## Where to go next

| If you want to... | Read |
|---|---|
| Understand what ITIL is, in plain words | **[ITIL-101](ITIL-101.md)** |
| See the whole automatic loop end to end | **[Workflows](WORKFLOWS.md)** |
| Know which agent watches what, and when | **[Managers](MANAGERS.md)** |
| Understand light-vs-enterprise scaling (L0 to L3) | **[Levels](LEVELS.md)** |
| See how the pieces fit together technically | **[Architecture](ARCHITECTURE.md)** |

Every `skcapstone itil` command supports `--help`. When in doubt, run it. It will show
you the exact flags and valid values for that command, which is where every command in
this guide came from.
