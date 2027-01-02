# Designations — internal identity, display designations, and OMP naming

Operation Unimatrix M0. Baseline: `~/collective` @
`ce1404eb0b5b14ea52a96813909cde8b5e087984`, tag `borg-v1.0.0-qualified`
(preserved untouched; see `../BASELINE.md`). Companion docs:
[`COMPACTION.md`](COMPACTION.md), [`CONTRACTS.md`](CONTRACTS.md).

Assumptions carried through all M0 docs: **OpenCode Go only** (no premium
routes), no production migration and no remote push from this repository,
isolated vault copies only, and a visually impressive terminal whose identity
is Borg-cohesive (collective structure, seats, and checkpoints) — not merely a
green colour theme.

## 1. Principle: identity is never derived from display

Every drone **instance** (one spawn) has exactly one internal ID. It is
allocated once, is immutable for the life of that instance, and is never
parsed back out of a display string. Display designations are presentation:
they may be renumbered, re-cohorted, or refilled by a new instance without
touching identity, tracking, or recovery.

Recovery and tracking join on **internal ID + `spawnKey`** (with the baseline
fallback key below), never on display text. A checkpoint that prints
`Drone 014 · Auditor · M0` is a historical snapshot of what the drone was
called at checkpoint time; resolving a live or parked drone from that string
alone is forbidden.

## 2. Internal ID

Grammar (canonical form):

```text
drone:<unimatrix>:<seq>-<uuid-short>
example: drone:01:000118-9f3ac21e
```

| Component | Rule |
|---|---|
| `drone:` | Fixed prefix for **every** instance, including the Borg Queen and Seven of Nine seats (see §4). One prefix keeps recovery code free of special cases; seat kind is an axis on the record (§3), not a different ID scheme. |
| `<unimatrix>` | Two-digit zero-padded Unimatrix number (`01`, `02`, …). [INFERENCE] Beyond `99`, widen to three digits monotonically; numbers are never reused. |
| `<seq>` | Six-digit zero-padded, registry-allocated, strictly monotonic per Unimatrix. Never reused, never reset per mission, and independent of the display counter (§5). Allocated exactly once per instance, inside the spawn-binding critical section ([`CONTRACTS.md`](CONTRACTS.md) §5). |
| `<uuid-short>` | 8 lowercase hex chars from a fresh UUID at allocation. Makes IDs collision-safe across registries/branches even if a `<seq>` counter is ever re-seeded from a restored branch [INFERENCE: on the astronomically unlikely 32-bit collision within one Unimatrix, the registry detects the duplicate and regenerates; the `<seq>` component alone is never trusted as unique]. |

### 2.1 Keys stored with the ID

The registry record (§7) binds the internal ID to the OMP spawn identity:

- `spawnKey` — the optional stable key carried by `before_subagent_spawn`
  when OMP provides one (`omp://extensions.md:847`: "an optional stable
  `spawnKey`"). **Optional in the documented contract**, so its presence is
  [INFERENCE] until probed on the pinned OMP build — code must not require it.
- `parentToolCallId` + `itemIndex` — the baseline binding. Baseline
  `drones.ts` captures real `task` payloads in `tool_call` and matches them in
  `before_subagent_spawn` via `parentToolCallId` + `itemIndex`
  (`omp-extension/borg/drones.ts:788`, `:887ff`; documented at
  `omp://extensions.md:847`). M0 records **both** keys when available.
- Allocation is idempotent: replay of the same `spawnKey` (or same
  `parentToolCallId:itemIndex`) returns the already-allocated internal ID,
  never a second one.

## 3. Axes

Four orthogonal axes describe an instance. Display uses three of them (§6);
the fourth, Unimatrix, is in the internal ID and in subsystem headers.

| Axis | Values | Notes |
|---|---|---|
| **Unimatrix** | `01`, `02`, … | The collective/cell the drone belongs to. Standalone harness starts at `01`. |
| **Subgroup** | `Gather` / `Build` / `Verify`, or a named collective (a cohort name, §5) | Mirrors the baseline waves *Gather → Build → Verify & Audit* (`docs/BORG_SYSTEM.md` §2, `/drones plan`). A named collective names a peer cohort (e.g. a named build cohort), not a wave phase. |
| **Mission** | `M0`, `M1`, … | The operation the instance was spawned for. Display-scoped: internal IDs survive mission rollover. |
| **Role seat** | `Gatherer`, `Mechanic`, `Analyst`, `Builder`, `Auditor`, `Sentinel`, `Queen`, plus the reserved seats in §4 | The seat the instance fills for this spawn. Seats are refilled by new instances with new internal IDs (§4.2). |

## 4. Seats and reserved designations

### 4.1 Specialist seats (OMP kind → seat → router role)

OMP routing kind (agent-definition name, §8) is unchanged from baseline.
`AGENT_TO_ROLE` (`omp-extension/borg/router.ts:57-71`) remains the mapping of
record ([`CONTRACTS.md`](CONTRACTS.md) §3).

| Display seat | OMP kinds (`agent:`) | Router role | Writer? |
|---|---|---|---|
| **Gatherer** | `scout`, `gatherer` | `gatherer` | No |
| **Mechanic** | `sonic`, `mechanic` | `mechanic` | Yes |
| **Analyst** | `analyst` | `analyst` | No |
| **Builder** | `task`, `builder` | `builder` | Yes |
| **Auditor** | `reviewer`, `auditor` | `auditor` | No (baseline `WRITER_ROLES.auditor=false`, `router.ts:73-81`; any change is an explicit tested policy change, not inherited) |
| **Sentinel** | `security-reviewer`, `sentinel` | `sentinel` | No (verdict only) |
| **Borg Queen** | `second-opinion`, `queen` | `queen` | No (advice/verdict only) |

Writer flags per baseline `WRITER_ROLES` (`router.ts:73ff`); wave validation
applies disjoint write ownership to writer seats only
(`router.ts:474ff`, `validateWave`).

### 4.2 Borg Queen — unique second-opinion seat

- Display designation: **`Borg Queen`** (unique; exactly one per Unimatrix).
  Reserved: no generic, cohort, or other-seat instance may use it, in any
  capitalisation.
- Role: independent second opinion / hard-problem escalation, routed to a
  vendor family distinct from the lead (`router.ts` queen branches;
  `docs/BORG_SYSTEM.md` §3). The Queen never writes wave files and never
  counts as a wave writer for overlap validation.
- Instance alias (§8): `BorgQueen`.

### 4.3 Seven of Nine — the Queen's primary builder-executor

- Display designation: **`Seven of Nine`** (reserved homage; exactly one
  active primary builder-executor seat per Unimatrix). Reserved: no other
  instance may use it, in any capitalisation or alias form other than the
  seat's own instance alias `SevenOfNine`.
- Seat: the **primary builder-executor** — the `builder`/`task` instance that
  carries the mission's main build work under the Borg Queen's second-opinion
  oversight. Precedence rule: if a mission spawns a primary builder, that
  instance fills this seat; every additional builder instance is generic or
  cohort-numbered (§5). The generic `Builder` seat label in §4.1 is the seat
  *class*; Seven of Nine is its primary occupant.
- **Rationale for the homage.** Seven of Nine is the canonical named Borg —
  a drone who retains a proper name rather than a number, and who operates as
  a bridge between the Collective and individual agency. That is precisely
  the primary builder-executor's position in this harness: autonomous in
  execution, yet bound to collective memory, checkpoints, and Queen review.
  The name also does mechanical work: it gives the one seat that humans and
  the terminal refer to constantly a short, stable, unmistakable address,
  while signalling that the "7 of 9" numeral is a cohort artefact of the
  source fiction — **it does not mean she is the seventh of nine drones**,
  and the registry must never parse a cohort ordinal/total out of it.
- Seat vs instance: the *seat* is durable across missions; each *instance*
  filling it gets a fresh internal ID (`drone:01:<seq>-<uuid-short>`) and may
  display as `Seven of Nine` while active. Display reuse across instances
  never implies identity reuse; recovery joins on the instance's internal ID
  + spawn key, so a refilled seat cannot resurrect a dead instance's state.

## 5. Display designations for ordinary instances

Two schemes, chosen at spawn-binding time and recorded on the registry
record. Both are pure presentation over the internal ID.

### 5.1 Cohort designation — `<Ordinal> of <Total>`

Used when a batch of peer instances is spawned together with a known total
(e.g. three parallel Gatherers, five Builders in one wave):

```text
One of Three · Gatherer · M0
Two of Three · Gatherer · M0
Three of Three · Gatherer · M0
```

Ordinal/total words: `One, Two, Three, Four, Five, Six, Seven, Eight, Nine,
Ten, Eleven, Twelve` [INFERENCE: beyond twelve, use digits (`13 of 20`) —
unverified against any OMP or baseline behaviour; the word list is a harness
presentation choice]. Note the collision guard: the reserved seat (§4.3) owns
the display `Seven of Nine` exclusively while occupied; a genuine 7-of-9
cohort's seventh member must then render generically (`Drone 007`) — never
`Seven of Nine` — so the reserved human/terminal address stays unambiguous.
The registry stores `reservedSeat` separately (§7) so renderers never parse
identity from display text.

### 5.2 Generic designation — `Drone NNN`

Used for singleton spawns and whenever no cohort total is known at binding
time:

```text
Drone 001 · Builder · M0
Drone 014 · Auditor · M0
```

`NNN` is a per-Unimatrix, per-mission display counter, zero-padded to three
digits (widening naturally past 999 [INFERENCE]). It resets each mission —
that reset is safe precisely because nothing keys on it. It is *not* the
internal `<seq>`.

### 5.3 Renumbering

Display designations may change after allocation — a cohort total grows, a
mission rolls over, the Seven of Nine seat is refilled. Rules:

1. The registry keeps the current display value plus a log of prior values
   with timestamps; old checkpoints keep the value they printed (§6).
2. Renumbering never mutates `internalId`, `spawnKey`, or
   `parentToolCallId:itemIndex`, and never requires re-binding a parked or
   running instance.
3. Any surface that needs to *join* records (recovery, reconciliation,
   compaction summaries) uses internal ID + spawn key; display appears only
   as a human label beside the join result.

## 6. Display format

One canonical format everywhere a human reads a designation:

```text
<Designation> · <Role> · <Mission>
Seven of Nine · Builder · M0
Drone 014 · Auditor · M0
Borg Queen · Queen · M0
```

- `<Designation>`: `Seven of Nine`, `Borg Queen`, `<Ordinal> of <Total>`, or
  `Drone NNN`.
- `<Role>`: the seat label from §4.1 (`Gatherer`, `Mechanic`, `Analyst`,
  `Builder`, `Auditor`, `Sentinel`, `Queen`).
- `<Mission>`: `M0`, `M1`, …

Applied consistently in: the terminal (status line, spawn/settled rows,
`/drones` panels), peer comms message headers, logs, Collective checkpoints
(`collective_checkpoint` summaries and branch entries), and the registry UI.
Machine-readable records (JSONL, branch entries, `preserveData` — see
[`COMPACTION.md`](COMPACTION.md) §4) carry `internalId`, `spawnKey`, agent
kind, and seat as fields; the formatted string may be included as a
`display` convenience field but is never parsed.

## 7. Registry record (M0 shape)

One record per instance, persisted with swarm state (baseline:
`borg.swarm` branch entries, `drones.ts:641`) and summarised into checkpoints:

```text
internalId        drone:01:000118-9f3ac21e        (immutable, §2)
spawnKey          string | null                   (§2.1, may be absent)
parentToolCallId  string | null                   (baseline binding)
itemIndex         number | null
unimatrix         "01"
mission           "M0"
subgroup          "Gather" | "Build" | "Verify" | <named collective>
seat              "gatherer" | "mechanic" | "analyst" | "builder" |
                  "auditor" | "sentinel" | "queen"   (router role, §4.1)
reservedSeat      "seven-of-nine" | "borg-queen" | null
agentKind         "scout" | "task" | "sonic" | "analyst" | "reviewer" |
                  "security-reviewer" | "second-opinion" | ...  (§8)
instanceAlias     "SevenOfNine" | "Drone014" | "OneOfThree" | "BorgQueen"
cohort            { id, ordinal, total } | null    (§5.1)
displaySeq        14 | null                       (§5.2 generic counter)
display           "Drone 014 · Auditor · M0"      (cached, regenerable, §5.3)
model             first routed model selector
status            pending | running | done | failed | blocked-approval
createdAt, updatedAt
waveTaskId        baseline wave-task id (router.ts WaveTask.id), if any
```

Baseline compatibility: the baseline `WaveTask.agentName` field
(`router.ts:474`; set at `drones.ts:352,362`) records the OMP **kind** today.
In M0 that value maps to `agentKind`; it is never the display designation
and never the instance alias. See [`CONTRACTS.md`](CONTRACTS.md) §3–§4.

## 8. OMP naming: three different names that must not be conflated

Finding (verified against OMP docs): OMP has three distinct naming surfaces.
M0 uses each only for its documented purpose.

| Surface | Set where | Value in M0 | Purpose / limits |
|---|---|---|---|
| **Agent-definition frontmatter `name:`** | Agent definition files | The **spawn kind**: `scout`, `task`, `sonic`, `analyst`, `reviewer`, `security-reviewer`, `second-opinion` (lowercase, exactly as baseline kinds) | Discovery and routing identity. Discovery dedups first-wins by exact `agent.name` (`omp://task-agent-discovery.md:187-190`); `before_subagent_spawn` carries this as `agent`, and `resolveRole` maps it to a seat (`router.ts:57-71`). **Keep routing on this name — never rename a definition to a display designation.** |
| **Task instance name** | Per-spawn `task` item `name` | CamelCase alias, ≤ 32 chars: `SevenOfNine`, `Drone001`, `OneOfThree`, `BorgQueen` | Human/OMP-UI label for one spawn. OMP "cleaned and made unique like a `task` subagent's name" (`omp://extensions.md:590`); the ≤32 cap is imposed by the harness so aliases survive cleaning intact [INFERENCE: the exact OMP length limit was not found in the searched docs — the harness cap is a design rule, not a verified OMP guarantee]. Aliases are unique-ified by OMP if needed, so an alias is never an identity key. |
| **`--agent-name <name>`** (CLI) | Process launch | Unchanged from baseline use (`main` default) | **Rules-scoping only**: matches rule `agents` frontmatter so a standalone process loads rules for a named agent; "tools, model, prompt and main-session behaviour stay the same" (`omp://cli-reference.md:188`). It does not rename the agent, create a seat, or confer a designation. **Never** launch with `--agent-name SevenOfNine`/`BorgQueen` to impersonate a seat; the reserved main-session sentinel names are restricted by OMP itself (`omp://rulebook-matching-pipeline.md:188`). |

Related: hook code sees the definition name, not the instance alias —
`ctx.agent.name` is "the lowercased agent definition `name`"
(`omp://extensions.md:500`). Routing decisions in `before_subagent_spawn`
therefore read kind/seat from `event.agent`, and bind the instance alias +
internal ID from the `tool_call`-captured payload (baseline mechanism,
`drones.ts:788`), exactly as §2.1 describes.

## 9. Terminal identity note

The display format above is what the terminal renders, but Borg cohesion is
structural, not chromatic: the Queen / Seven of Nine / numbered-drone
hierarchy, wave subgrouping (Gather → Build → Verify), and checkpoint
recovery are the identity. A green theme over generic labels would not meet
the M0 terminal requirement; the designation system — who is named, who is
numbered, and who answers to the Collective — is the identity. (Rendering
mechanics belong to the terminal design; this doc fixes only the strings.)

## 10. Open points

- `spawnKey` presence on the pinned OMP build: [INFERENCE] probe-and-record;
  binding must work from `parentToolCallId:itemIndex` alone (baseline does).
- Cohort word list beyond `Twelve`, and `Drone NNN` past `999`: [INFERENCE]
  presentation choices above; revisit only if waves grow that large.
- Whether `<seq>` allocation lives in the extension, the `brain` CLI, or a
  registry file under the isolated vault: implementation choice for M1;
  the atomicity requirement (one allocation point, same critical section as
  spawn binding) is fixed by [`CONTRACTS.md`](CONTRACTS.md) §5.
