# Central

Server-authoritative hitbox, raycast, and shapecast querying for Roblox, with
built-in client latency compensation.

Central keeps a short rolling history of tagged hitbox parts on the server so
that raycasts/shapecasts issued against a player are resolved against where
that player actually saw the world, not just the current frame. It measures
each player's perceived replication delay automatically (see
[How Character Latency Is Measured](#how-character-latency-is-measured)) and
rewinds hitbox history to match. The whole history sits behind one AABB tree,
in which each part has a single leaf bounding everywhere it has been within
the history (see [Hitbox History](#hitbox-history)); the exact per-frame box is
still what every query is ultimately resolved against, using the
[Bolt](https://github.com/unityjaeger/Bolt) library for the collision-detection
math.

## Installation

Add to your `wally.toml`:

```toml
[dependencies]
Central = "vbaumel1337/central@^0.3.0"
```

Then `wally install`.

## Examples

A runnable example place is included at
[`examples/Server Authoritative Hitboxes Demo.rbxl`](<examples/Server Authoritative Hitboxes Demo.rbxl>),
and playable live on Roblox:
[Server-Authoritative Hitboxes Demo](https://www.roblox.com/games/92062322926252/Server-Authoritative-Hitboxes-Demo).

**Commands**: F fires a projectile, E fires a laser gun, Q does a super jump.
(This game can lag/error occasionally, since Roblox's instance streaming is
buggy right now.)

## Usage

Central is a single module required from both the server and the client; it
gates its own behavior based on `RunService`. Call `Central.Start()` once,
early, on both realms, before using any of the functions below. Calling it
twice, or from the wrong realm, warns and no-ops.

```lua
local Central = require(ReplicatedStorage.Packages.Central)
Central.Start()
```

### Queries

Every query takes the `player` it's being cast on behalf of (used to
lag-compensate against, and to resolve that player's own hitboxes at their
newest recorded frame) and an optional `querySettings`. On the client these
are a plain pass-through to their Roblox counterpart, no compensation
happens. On the server, each call runs a normal **live** query against the
rest of the world right now (everything that isn't a hitbox) plus a
**historical** query against that player's rewound hitbox history, and
merges them: the cast functions return whichever hit is closer, the overlap
functions union both result sets.

```lua
Central.Raycast(player, origin, direction, raycastParams?, querySettings?)          -- workspace:Raycast               -> distance, instance, position, normal
Central.Shapecast(player, part, direction, raycastParams?, querySettings?)          -- workspace:Shapecast             -> distance, instance, position, normal
Central.SimpleShapecast(player, part, direction, raycastParams?, querySettings?)    -- workspace:Shapecast, cheaper    -> distance, instance
Central.GetBoundsInRadius(player, position, radius, overlapParams?, querySettings?) -- workspace:GetPartBoundsInRadius -> {BasePart}, {[BasePart]: CFrame}
Central.GetPartBoundsInBox(player, cframe, size, overlapParams?, querySettings?)    -- workspace:GetPartBoundsInBox    -> {BasePart}, {[BasePart]: CFrame}
Central.GetPartsInPart(player, part, overlapParams?, querySettings?)                -- workspace:GetPartsInPart        -> {BasePart}, {[BasePart]: CFrame}
```

The overlap functions also return each part's `CFrame` as the query saw it: on
the server, a part matched in the player's past frames gets that frame's
`CFrame` (where the player saw it), any other part its current one; on the
client, every part its current `CFrame`. To loop over only the parts, wrap the
call in parentheses: `for _, part in (Central.GetPartsInPart(player, part)) do`.

Only these `RaycastParams`/`OverlapParams` properties are honored:
`CollisionGroup`, `RespectCanCollide`, `ExcludeInstances`,
`IncludeInstances`, and (overlap only) `MaxParts`.

`querySettings` (server only): `{ frameRange: number?, check: ((BasePart) -> boolean)? }`
- `frameRange`: extra frames around the player's latency-resolved frame to
  search. Defaults to `Settings.RAYCAST_FRAME_RANGE` for `Raycast`,
  `Settings.COLLISION_FRAME_RANGE` for the rest.
- `check`: a `(part: BasePart) -> boolean` filter for candidate hits. On
  `Raycast`/`Shapecast`/`SimpleShapecast` it also makes the live cast pierce
  through failing parts instead of stopping on them.

### Collision group registration (server only)

Central keeps hitbox parts and queries in two separate, always mutually
non-collidable, families of `PhysicsService` collision group: a **hitbox**
group (for the parts) never collides with a **query** group (for the
casts). That's what lets a live query skip right past a hitbox part instead
of hitting its current position; the historical pass is what checks
hitboxes.

```lua
Central.AddCollisionGroup(name)    -- registers a hitbox group, non-collidable with every query group
Central.RemoveCollisionGroup(name) -- reverses that; leaves the PhysicsService group registered
Central.AddQueryGroup(name)        -- registers a query group, non-collidable with every hitbox group
Central.RemoveQueryGroup(name)     -- reverses that; leaves the PhysicsService group registered
```

A tagged hitbox part or query whose `CollisionGroup` isn't a registered
hitbox/query group is silently forced onto
`Settings.DEFAULT_HITBOX_COLLISIONGROUP` / `Settings.DEFAULT_HITBOX_QUERY_GROUP`.
`Settings.INITIAL_COLLISION_GROUPS` / `Settings.INITIAL_QUERY_GROUPS`
(default: just those two) are registered automatically by `Central.Start()`.

### Creating a hitbox

Tag a `BasePart` with `Settings.HITBOX_TAG` (`"CompensatedHitbox"` by
default) to have the server start recording its `CFrame`, size, and
`CanCollide` every frame. Set the attribute and collision group *before*
adding the tag. Central only reads them once, at the moment the tag is
added:

```lua
-- server
part:SetAttribute(Settings.OWNER_ATTRIBUTE, player.Name) -- optional
part.CollisionGroup = "EnemyHitbox" -- must already be registered
part:AddTag(Settings.HITBOX_TAG)
```

- **Owner** (`Settings.OWNER_ATTRIBUTE`): the player who already sees this
  part in the right place on their own screen (e.g. their own character).
  Set to that player's `Name`, their own queries check it at its newest
  recorded frame instead of rewinding it. Everyone else still gets it
  lag-compensated.
- Each recorded frame is just a `CFrame`/size/`CanCollide` snapshot, not a
  simulated body, the history has no physics of its own. The live part
  still behaves normally in `workspace` under Roblox's own physics.

#### Tagging a Model

Tag a `Model` instead and every `Part` and `MeshPart` in it becomes a hitbox,
registered as one **group**: the history keeps a single entry for the whole
Model and only looks at its parts once a query is near the Model. That is
cheaper to record than a tag per part, and cheaper to query when the parts sit
together, as they do on a character. What a query returns does not change.

```lua
-- server
model:SetAttribute(Settings.OWNER_ATTRIBUTE, player.Name) -- optional, set before the tag
model:AddTag(Settings.HITBOX_TAG)
```

- **Members** are the Model's descendants that are a `Part` or a `MeshPart`,
  excluding anything under an `Accessory` (or other `Accoutrement`) or a
  `Tool` (a character's equipped Tool is inside its Model), and any other kind
  of `BasePart` (`WedgePart`, `TrussPart`, `UnionOperation`, ...).
  Members are followed as they come and go: a `Part` or `MeshPart` added to the
  Model later is registered, and one removed keeps its history for one ring
  of frames, like an untagged part.
- **Owner:** the `Settings.OWNER_ATTRIBUTE` that counts is the **Model's**, read
  once when the Model is tagged. A member's own attribute is ignored.
- **Filters** (`ExcludeInstances`, `IncludeInstances`, `RespectCanCollide`,
  `CollisionGroup`, `check`) apply to each member separately.
- `Settings.AUTO_ADD_CHARACTERS` tags the character Model this way, so a
  character is one group.
- A part that is tagged on its own *and* sits inside a tagged Model is
  registered once, by whichever registration happened first. Tag one or the
  other.
- A tagged Model inside a tagged Model is not supported: Central warns once and
  the outer Model owns all the parts.

### Debug hitbox visualization (server only)

No-ops unless `Settings.DEBUG_MODE` is `true`; when on, every query also
draws its ray/shape and hit via the vendored Bolt visualizer.

```lua
Central.ShowHitboxes(player, owner)         -- draw owner's hitboxes at player's rewound frame, i.e. what Central resolves player's queries against
Central.HideHitboxes(player, owner)         -- stop that draw
Central.ShowAllPlayerHitboxes(player)       -- like ShowHitboxes, for every other player + "Server"-owned hitboxes, recomputed live
Central.RemoveAllPlayerHitboxes(player)     -- stop that draw
```

`owner` is a player's `Name`, or `"Server"` for hitboxes with no owner
attribute. All four clean up automatically on `Players.PlayerRemoving`.

## Getting synced client/server results under `BindToSimulation`

For gameplay code like shooting, bind the *same* function to
`RunService:BindToSimulation` on both the client and server, and call
Central's query functions from inside it:

```lua
RunService:BindToSimulation(function(delta)
    local origin, direction = getAimRay()
    local distance, instance, position = Central.Raycast(player, origin, direction)

    if instance and isServer then
        applyDamage(instance)
    end
end, Settings.StepFrequency, Settings.HitboxStepPriority + 100)
```

Both sides run off the same input for a step; the client sees it instantly,
the server after a network delay. On the client, `Central.Raycast` is a
plain live raycast. On the server it rewinds to the frame matching the
firing player's own latency, so both sides usually land on the same hit
(not always, jitter and latency variance keep it approximate).

- Only apply real effects (damage, destroying a part) `if isServer`. The
  client's call is just local feedback.
- Widen `querySettings.frameRange` if jitter is causing disagreements.
- A hitbox owned by the querying player is checked at its newest recorded
  frame instead of the rewound one, on the server. It is tested as a box of
  its `Size`, like every other hitbox, and `ExcludeInstances`,
  `IncludeInstances`, `RespectCanCollide`, `CollisionGroup` and `check` all
  apply to it. With `PREFER_NEAREST_FRAME` on, an owned hit counts as a hit
  at frame offset 0. On the client a plain live cast is used.
- Something that moves every step (e.g. a projectile shapecast each frame)
  should use a registered **query** group, not a hitbox group, so it
  doesn't physically collide with hitboxes and all its hit detection goes
  through Central.
- Your binding's step priority must be **higher** than
  `Settings.HitboxStepPriority`. Central records that step's hitbox frame
  at that priority, so a lower/equal-priority binding queries last step's
  data instead of the current one.

## How Character Latency Is Measured

Instead of raw network ping, Central measures perceived replication delay
directly. Two rotors, far away from the playing area (make sure to set `Settings.LATENCY_RIG_POSITION` to a value that ensures that, but not too far to be affected by floating point), are swung around one anchored pivot by motorised `HingeConstraint`s at `Settings.LATENCY_ROTOR_SPEED`. In the server, they share the exact same angle. However, in the client, one of them is set to `Enum.PredictionMode.On`, and the other `Enum.PredictionMode.Off`. Roblox has to know the part interpolation delay to use it on the prediction, so the time the unpredicted rotor is behind the predicted rotor, *is the part interpolation delay*.

Every simulation step, the client takes the angle between the two hinges
and divides it by the rotor speed: that's how far behind the player's
replicated view is running, including Roblox's own interpolation buffering.
It averages those over `Settings.LATENCY_REPORT_INTERVAL` and reports the
result over a `RemoteEvent`.

The rotors are physics-driven, since prediction needs that, but have no
controller state and a fixed radius. Humanoid dummies walking a circle were
used before; the client's prediction of a walking NPC drifted from the
server's, causing a rollback about every 0.4 s, and their steering spiralled
outward until they walked off their platform.

Keep the rotors slow at the rim (`LATENCY_ROTOR_RADIUS * LATENCY_ROTOR_SPEED`
under about 3 studs/s). Under Server Authority the client's prediction timing
shifts by a frame or two every few seconds, and anything predicted that moved
0.1 studs or more in that time mispredicts, rolling the client back. At the old
25-stud radius (25 studs/s) the predicted rotor did that on every shift, on
every client, even for players standing still. The latency reading comes from
the hinge angle, so the radius doesn't change it.

The server discards invalid samples, adds `Settings.LATENCY_OFFSET` (change this value if you feel the measures are a bit off, by default its 0), clamps
into `[0, Settings.MAX_LATENCY]`, and averages the last
`Settings.LATENCY_SAMPLE_WINDOW` samples into `Settings.LATENCY_ATTRIBUTE`,
the number hitbox history gets rewound by.

**The measurement is client-reported.** The server clamps and sanity-checks
it but doesn't independently verify it, so a modified client can influence
how far back its own shots are rewound, bounded by `MAX_LATENCY`. Treat
`MAX_LATENCY` as the security-relevant knob if that matters for your game.

## Hitbox History

The last `FRAME_CAP` simulation frames (default 40) are kept. They are bounded
by a single tree, built on Bolt's
[temporal tree addon](https://unityjaeger.github.io/Bolt/guides/temporal_tree/):
each part owns one leaf (a tagged Model owns one leaf for all of its parts)
whose bounds are the union of everywhere it has been inside the history. The addon cuts the history into `TEMPORAL_BUCKETS` slots
and keeps one union per slot, so old motion retires a slot at a time instead
of the union being rebuilt every frame.

A candidate out of that tree only means "this part was near the query at some
point in the history". Each candidate is then checked against the exact record
for the one frame being resolved (CFrame, size, `CanCollide` and a tight
AABB, kept per frame in a ring): first the tight AABB, then the oriented
exact test. A Model's leaf is bounded by the union of its parts' tight AABBs
each frame, which is also kept per frame in a ring; a candidate Model is first
checked against that box for the frame being resolved, and only then are its
parts tested one by one.

Three things follow from the single-leaf design:

- **A resting part is nearly free.** It is only sampled when its pose or size
  changes; the leaf it already has still bounds it.
- **Leaves are refitted.** The addon never shrinks a leaf in place, so a part
  that stopped, or one moving around inside the box a teleport left behind,
  would keep an oversized leaf. Parts that changed recently have their leaf
  rebuilt at its current bounds on a staggered tick.
- **Leaves are fat in time.** A leaf covers the whole history rather than one
  frame, so in a dense scene where everything moves, more candidates reach
  the per-frame check than with a tree per frame. See
  [Performance](#performance).

`MAX_LATENCY` (the security-relevant rewind-distance knob, see
[above](#how-character-latency-is-measured)) is clamped to a derived
`LATENCY_CEILING`: a query resolves the player's rewound frame plus
`frameRange` frames either side, and the older side has to still be inside the
ring. At defaults (`FRAME_CAP` 40, frame range 0) that's 39/60 = 0.65s,
matching the authored `MAX_LATENCY` default of 0.65s. Each extra frame of range
takes a frame off it (~0.633s at a range of 1). `MAX_LATENCY` can still lower the
effective cap; it can't author a value the ring can't honor, and
`CharacterLatency.Start` warns once at startup if it tries to.

## Performance

> **These tables predate the temporal tree.** Everything below this note was
> measured on the previous design (history grouped into blocks, one tree per
> block, here called "union hitboxes" / "New"), and has not been regenerated.
> The temporal-tree numbers so far, from the same benchmark (400 hitboxes, all
> moving every frame, each implementation in its own Play session):
>
> | | previous (union blocks) | temporal tree |
> |---|---|---|
> | `UpdateFrame` | ~480 µs | ~580 µs |
> | Raycast, hit | 2.3 µs | 5.1 µs |
> | Raycast, miss | 1.1 µs | 1.4 µs |
> | SimpleShapecast, hit | 3.7 µs | 4.8 µs |
> | SimpleShapecast, miss | 1.2 µs | 1.4 µs |
>
> Both remain ahead of the original one-tree-per-frame design on
> `UpdateFrame` (~840 µs in a mixed session).

### Tagged Models (groups)

`bench/autobench.py --group-size N` registers every N consecutive grid parts as
one group; `--group-layout cluster` also moves a group's parts together, inside
a few studs of each other, the way a character's parts move. Figures are
microseconds (`UpdateFrame` per frame, the rest per query), the best of 3
launches, all hitboxes moving every frame, in Studio's edit mode, so only
compare them with each other. "Ungrouped" is the same implementation with every
part tagged on its own, run in the same session.

| 400 hitboxes | `UpdateFrame` | Raycast, hit | Raycast, miss | Shapecast, hit | Shapecast, miss |
|---|---|---|---|---|---|
| ungrouped | 370 | 4.7 | 1.2 | 4.4 | 1.1-1.4 |
| groups of 6, parts moving independently | 243 | 7.4 | 1.8 | 8.1 | 1.9 |
| groups of 16, parts moving independently | 226 | 6.0 | 1.2 | 5.8 | 1.3 |
| ungrouped, parts clustered in 6s | 371 | 9.3 | 1.2 | 9.5 | 2.4 |
| groups of 6, parts clustered | 249 | 3.1 | 1.2 | 5.1 | 2.1 |
| ungrouped, parts clustered in 16s | 377 | 16.1 | 1.2 | 11.5 | 1.3 |
| groups of 16, parts clustered | 228 | 3.5 | 1.2 | 5.6 | 1.3 |

- A group costs about **35-40% less to record** (`UpdateFrame`), whatever the
  layout: each part only works out its own tight AABB, and the temporal tree is
  sampled once per group instead of once per part.
- Parts that sit together (a character) also **query faster**, 3-4x on a
  raycast hit, because the tree hands back one candidate per Model where it
  handed back many overlapping per-part ones. A group of one costs nothing extra: a part tagged on its own takes
  the same path as before.
- Parts that are far apart, or move independently over a wide area, make the
  group's box loose, and then queries get slower (the "moving independently"
  rows): every candidate Model has its members tested one by one. A Model is
  worth tagging when its parts stay close together.

Measured server-side in a Studio Play session: a grid of anchored hitbox
parts (7 studs apart), all moved every frame, at default settings
(`FRAME_CAP = 80`, `UNION_SIZE = 16`, `UNIONS_PER_PART = 5`, frame range `1`,
`PREFER_NEAREST_FRAME = true`), compared against `bench/reference/HistoricalHitboxesRef` — the
pre-union-hitboxes implementation, kept frozen for exactly this comparison
(see `tests/DifferentialHarness.luau`, `bench/Benchmark.luau`). A Studio Play
session has more overhead than a packaged dedicated server, so treat absolute
numbers as directional; the ratios between old and new are what to trust.
Absolute numbers will also move with hardware.

**`UpdateFrame`** (the cost this redesign targets, paid once per simulation
step regardless of querying) drops 25–40%:

| hitboxes | ref (µs/hitbox) | new (µs/hitbox) | speedup |
|---|---|---|---|
| 100 | 3.71 | 2.82 | 1.32× |
| 400 | 4.13 | 2.98 | 1.39× |
| 1000 | 4.60 | 3.28 | 1.40× |

That's a real win, but smaller than the naive "every frame pays for a tree
op that should almost never fire" framing suggests: property reads
(`part.CFrame`/`part.CanCollide`, unavoidable by any tree design) are roughly
half of `UpdateFrame`'s cost, not the tree operations, so the redesign can
only ever attack the other half.

**Raycast query cost** gets measurably *worse* before accounting for one
more thing: a union leaf's envelope can cover up to `UNION_SIZE` frames of
sweep, so a tree candidate is a much weaker signal of relevance than it was
with one leaf per frame, meaning more candidates now reach the expensive
oriented test (`bolt.raycast.box`/GJK) per query. A cheap AABB pre-filter
against each candidate's exact per-frame box (already computed as a
byproduct of the union math, just reused) claws most of that back for
`Raycast`. It isn't implemented for `Shapecast`/`SimpleShapecast`/
`QueryShape` yet (would need the same idea: a swept-AABB or shape-AABB test
ahead of the GJK call), which shows in the sheets below.

**Whole-frame cost sheets**: each cell is `UpdateFrame` plus the stated
number of queries that frame, as % of one Hz60 step (16667 µs), median of 7
batches of 20 timed frames (median rather than mean specifically so one
outlier batch doesn't skew the cell — see `bench/Benchmark.luau`'s
`measureBatched`). Row 0 hitboxes isolates query overhead against empty
trees; column 0 queries isolates `UpdateFrame` alone. Generated with
`bench/RunBenchmarkSheets.luau`.

Rows stop at 100 hitboxes, not the design notes' suggested 10000. A
10000-hitbox row crashed a live Studio session outright. 1000 hitboxes ran,
but only cleanly when measured as its own short, freshly-started Play
session — combined into one longer run alongside the other rows, that tier
picked up unexplained, non-reproducible spikes (a bad batch landing near the
statistical median), and *more* batches made it worse, not better, which
points at cumulative session-level interference building up over a
longer-running script rather than ordinary measurement noise. Rows 0–100
below were unconditionally stable across every run, combined or isolated;
1000+ needs a clean, isolated session per row to trust, so it's left out of
the published sheets. The `UpdateFrame`-only comparison above already covers
that scale reliably.

**Raycast**

*Ref (pre-union-hitboxes):*

| hitboxes | 0 | 1 | 10 | 100 | 1000 |
|---|---|---|---|---|---|
| 0 | 0.00% | 0.00% | 0.02% | 0.61% | 5.44% |
| 1 | 0.01% | 0.02% | 0.04% | 0.57% | 5.52% |
| 10 | 0.18% | 0.19% | 0.26% | 1.20% | 9.93% |
| 100 | 2.25% | 2.37% | 2.53% | 3.41% | 11.33% |

*New (union hitboxes, with the raycast pre-filter):*

| hitboxes | 0 | 1 | 10 | 100 | 1000 |
|---|---|---|---|---|---|
| 0 | 0.00% | 0.01% | 0.07% | 0.56% | 5.56% |
| 1 | 0.02% | 0.02% | 0.10% | 0.69% | 6.31% |
| 10 | 0.18% | 0.18% | 0.35% | 1.30% | 11.98% |
| 100 | 1.81% | 2.14% | 2.16% | 3.75% | 14.84% |

New's 0-query column (pure `UpdateFrame`) is lower than Ref's at every
hitbox count here, matching the focused comparison above. The pre-filter
keeps New close to Ref through moderate query counts; at 1000 queries/frame
New runs a bit ahead of Ref at 100 hitboxes (14.84% vs. 11.33%) — the
pre-filter's own small per-call cost showing through once query volume gets
large relative to how little broad-phase work there is to save.

**SimpleShapecast** (no pre-filter yet — this is the gap a future pass would close)

*Ref:*

| hitboxes | 0 | 1 | 10 | 100 | 1000 |
|---|---|---|---|---|---|
| 0 | 0.00% | 0.00% | 0.03% | 0.67% | 6.21% |
| 1 | 0.01% | 0.02% | 0.05% | 0.81% | 7.02% |
| 10 | 0.18% | 0.22% | 0.45% | 2.87% | 22.32% |
| 100 | 2.39% | 2.29% | 2.59% | 4.55% | 24.00% |

*New:*

| hitboxes | 0 | 1 | 10 | 100 | 1000 |
|---|---|---|---|---|---|
| 0 | 0.00% | 0.01% | 0.08% | 0.71% | 5.82% |
| 1 | 0.02% | 0.03% | 0.09% | 0.85% | 10.48% |
| 10 | 0.17% | 0.20% | 0.48% | 2.67% | 28.48% |
| 100 | 1.91% | 2.11% | 2.38% | 5.20% | 33.54% |

Without a pre-filter, New's `SimpleShapecast` column climbs faster than
Ref's as query count grows — clearest at 100 hitboxes/1000 queries (33.54%
vs. Ref's 24.00%), and already visible at 10 hitboxes (28.48% vs. 22.32%).
Fatter envelopes mean more candidates reach GJK, and nothing narrows them
first. This is the case for extending the raycast pre-filter's idea to the
shapecast paths.

The tables below (query-shape routine costs, narrow-phase behavior on a
direct hit vs. a grazing contact) describe the exact-test code paths, which
this redesign didn't touch, so they're carried over unchanged from the
pre-union-hitboxes measurement:

**Closest-hit queries used to be flat in hitbox count** — 16× the hitboxes
cost the same, because the tree pruned to the closest hit during traversal.
That still roughly holds for `HistoricalHitboxesRef`; for the union-tree
implementation it's now closer to flat-with-a-slope (see the raycast table
above) — fatter envelopes mean the traversal prunes less aggressively as the
candidate count grows, even with the pre-filter in front of the exact test.

What actually moves the cost within a single query: **whether the cast
connects** (400 hitboxes, narrow-phase-only — this table predates the
union-tree change and the exact-test code paths it measures are unchanged by
it).
A clean hit bounds the search so everything farther is skipped; a grazing
shapecast never establishes that bound, so every candidate gets tested
(~10× a direct hit):

| | `Raycast` | `Shapecast` | `SimpleShapecast` |
|---|---|---|---|
| direct hit | 0.97 µs | 1.54 µs | 1.39 µs |
| grazing contact | 1.28 µs | 14.65 µs | 14.20 µs |
| empty space | 0.76 µs | 1.02 µs | 0.92 µs |

And for overlap queries, **which shape you query with**: a hitbox is
always a box, so the test is box × your shape; box/sphere/capsule get a
dedicated routine 1.5–5× faster than the GJK fallback everything else uses:

| query shape | routine | per-call (overlapping/separated) |
|---|---|---|
| box | `box_box` | 0.14 / 0.07 µs |
| sphere | `box_sphere` | 0.13 / 0.13 µs |
| capsule | `box_capsule` | 0.24 / 0.19 µs |
| cylinder, wedge, corner wedge, ellipsoid | GJK fallback | 0.5–0.8 µs |

`GetPartBoundsInBox`/`GetBoundsInRadius` always stay on a dedicated routine;
`GetPartsInPart` derives the shape from the part you hand it, so a
Cylinder/Wedge/mesh part drops to GJK, approximate with the other two on a
hot path if the exact silhouette doesn't matter. Overlap cost overall tracks
how many hitboxes fall *inside* the query volume, not how many exist.

If you need to cut cost, reduce how many parts carry `Settings.HITBOX_TAG` —
adding query volume is comparatively cheap, per the raycast crossover point
above. (One caveat: the history tree is checked for a partial rebuild every
`TREE_REBUILD_CHECK_FRAMES` frames; rare, so it shows up in the tail, not the
median.)

## Settings

Every tunable lives on the table at `lib/Settings.luau`
(`Central.Settings`/`CentralServer.Settings` are the same table). Several
fields are captured into locals the moment the package is first required,
so editing `lib/Settings.luau` directly, not mutating `Central.Settings` at
runtime, is the safe way to change a default.

| Setting | Default | What it controls |
|---|---|---|
| `DEBUG_MODE` | `false` | Draws rays/hitboxes for every query, and gates the `Show`/`Hide`Hitboxes functions. Costs performance, leave off outside debugging. |
| `DEBUG_LIFETIME` | `1.5` | Seconds a debug draw stays visible before clearing. |
| `StepFrequency` | `Hz60` | How often Central's `BindToSimulation` loop records a hitbox frame and recomputes rewound indices. |
| `HitboxStepPriority` | `1000` | Priority Central's internal binding runs at; your own query-calling bindings need a higher number. |
| `AUTO_ADD_CHARACTERS` | `true` | Auto-tags a spawning player's character Model, owned by that player, so every `Part` and `MeshPart` of it is a hitbox and the character is one group. |
| `DEFAULT_HITBOX_QUERY_GROUP` | `"HitboxQuery"` | Fallback query group for an unregistered `CollisionGroup`. |
| `INITIAL_QUERY_GROUPS` | `{DEFAULT_HITBOX_QUERY_GROUP}` | Query groups auto-registered by `Central.Start()`. |
| `DEFAULT_HITBOX_COLLISIONGROUP` | `"HitboxCollison"` | Fallback hitbox group for an unregistered `CollisionGroup`. |
| `INITIAL_COLLISION_GROUPS` | `{DEFAULT_HITBOX_COLLISIONGROUP}` | Hitbox groups auto-registered by `Central.Start()`. |
| `HITBOX_TAG` | `"CompensatedHitbox"` | `CollectionService` tag marking a part as lag-compensated. |
| `OWNER_ATTRIBUTE` | `"HitboxOwner"` | Attribute holding a hitbox's owning player's `Name`. |
| `LATENCY_ATTRIBUTE` | `"PartLatency"` | Attribute Central writes each player's averaged latency to. |
| `FRAME_CAP` | `40` | Depth of the hitbox history ring, in simulation frames. See [Hitbox History](#hitbox-history). |
| `LATENCY_CEILING` | *derived* = `0.65s` | What the ring can actually service: `FRAME_CAP` less the widest default frame range. `MAX_LATENCY` is clamped to this. |
| `AABB_PADDING` | `1` | Slack (studs) around each leaf in the history tree, so a part can move a little before its leaf is rewritten. |
| `TEMPORAL_BUCKETS` | `4` | Slots the temporal tree cuts the history into. More gives tighter leaves for slightly more work per sample. |
| `TREE_REBUILD_CHECK_FRAMES` | `600` | How often (frames) the history tree is checked for, and given, a partial rebuild. |
| `RAYCAST_FRAME_RANGE` | `0` | Default `querySettings.frameRange` for `Raycast`. |
| `COLLISION_FRAME_RANGE` | `0` | Default `querySettings.frameRange` for `Shapecast`/`SimpleShapecast`/overlap. |
| `PREFER_NEAREST_FRAME` | `true` | Tie-break when several frames in range produce a hit: `true` = nearest frame wins regardless of distance; `false` = spatially closest wins, ties to nearer frame. |
| `LATENCY_OFFSET` | `0` | Seconds added to each raw latency sample before clamp/average; bias compensation earlier/later. |
| `LATENCY_SAMPLE_WINDOW` | `5` | How many recent client reports are averaged into `LATENCY_ATTRIBUTE`. |
| `MAX_LATENCY` | `0.65` | Upper clamp (s) on a reported latency sample, itself clamped to `LATENCY_CEILING`; bounds how far a modified client can push its own rewind. |
| `LATENCY_RIG_POSITION` | `Vector3.new(0, 13337, 0)` | Where the two latency rotors spin, off-map. |
| `LATENCY_ROTOR_RADIUS` | `1` | Studs from the pivot to each latency rotor. Keep it small (see below). |
| `LATENCY_ROTOR_SPEED` | `1` | Rotor speed (rad/s). Must stay below `π / MAX_LATENCY`, or a delay of half a revolution or more reads as a smaller one; `CharacterLatency.Start` warns if it doesn't. |
| `LATENCY_REPORT_INTERVAL` | `0.5` | Seconds of measurement the client averages into each report it sends. |
| `RAYCAST_MARGIN` | `1e-4` | Slack added to the live-hit distance before the historical query runs, so a flush hitbox still registers. |
| `GJK_TOLERANCE` | `1e-4` | Convergence tolerance for the GJK shapecast/intersection routines. |
| `TREE_REBUILD_CHECK_INTERVAL`, `TREE_REBUILD_CHECK_JITTER` | `10`, `0.2` | Legacy, test-only — only the frozen `HistoricalHitboxesRef` reference implementation still reads these. The production tree is checked every `TREE_REBUILD_CHECK_FRAMES` instead. |

## Third-party code

`lib/bolt` and `lib/visualizer.luau` from
[unityjaeger/Bolt](https://github.com/unityjaeger/Bolt)

[Observers](https://sleitnick.github.io/RbxObservers/api/Observers/)
(`sleitnick/observers`), pulled in as a regular Wally dependency
