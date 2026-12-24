# scribectl — application architecture

Companion to DESIGN.md. This is what gets built; PLAN.md is the order.

## Package layout

```
scribectl/
  pyproject.toml
  scribectl/
    core/
      vault.py         note / frontmatter / wikilink / section parsing
      timeline.py      append-only chronology — the oracle review_canon checks
      contextpack.py   the assembler: minimal canon slice per card   ← center
      miningpack.py    the extraction analog: what an agent mines a source with
      project.py       derived state (status computed, never stored)
    config.py          vault roots + project discovery (scribe-project notes)
    templateset.py     set.yaml manifest loader — the shape of a project as data
    cli.py             the command surface
    templates/
      fiction/         the eight artifact contracts + set.yaml (moved from ff)
      gamedev/         canon + mechanic nodes, kind-parameterized output cards
                       (demanded by Runosong; see DESIGN.md)
      <essay/ etc. — NOT until a third project demands it>
  fixtures/
    fertile-flames/    the volcanic city-state vault, moved from
                       fertile-flames-pipeline/vault/ — the test fixture
    runosong/          the rhythm-game vault distilled from the Runosong
                       design dialogue — the gamedev-set fixture
  tests/               contact tests: status + pack green against the fixtures
```

The four core modules are extracted from `fertile-flames-pipeline/pipeline/`
as-is, with one change: every hardcoded path assumption becomes a parameter on
`ProjectConfig`. No behavior changes ride along with the extraction.

## ProjectConfig — the one new concept

Each project root contains a note whose frontmatter is the config and whose
existence is the discovery marker:

```markdown
---
type: scribe-project
name: Fertile Flames
template_set: fiction
roots:
  world: world
  structure: structure
  body: body
  control: control
  reviews: reviews
voice_canon: world/language/Prose Voice Canon.md
timeline: control/timeline/Timeline.md
ratification_log: control/ratification/Ratification Log.md
pack_output: control/context-packs
sources:                  # legacy vault notes the assembler may cite as
  - "[[Fertile Flames Saga]]"        # UNRATIFIED source material
---

Freeform project notes below the fence — scribectl reads only the frontmatter.
```

Discovery: `config.py` scans configured vault roots (default
`/media/Creative`, overridable via `SCRIBECTL_VAULT` / `~/.config/scribectl/`)
for `type: scribe-project` notes. All paths in the frontmatter are relative to
the note's directory. The body of the note is the human's; the engine never
touches it.

Why a vault note and not a TOML file in this repo: the registry syncs with the
vault via livesync, is visible in Obsidian, and cannot drift from the project
it describes because it lives inside it.

## CLI surface

```
scribectl projects                     list discovered projects
scribectl init <name> [--set fiction]  instantiate a project subtree under
                                       Works/ from a template set; writes the
                                       scribe-project note
scribectl init --refresh <name|dir>    add the set's missing init files to an
                                       existing project; never changes a file
scribectl status  [-p PROJECT]         derived state of every node + card
scribectl status --write               also emit control/Status.md (generated
                                       dashboard; a cache, read back by nothing)
scribectl pack <card> [-p PROJECT]     assemble + freeze a hashed context pack
scribectl propose --into <node>        freeze a mining pack (extraction analog
          --source <ore>               of the context pack) + scaffold a
                                       quarantined fact_proposal; agents fill
                                       candidates that ratify --mine queues
scribectl reconcile --into <node>      merge the node's open proposals (needs
                                       ≥2 from distinct sources): freeze a
                                       reconciliation pack + scaffold a merge
                                       fact_proposal; the siblings retire
scribectl ratify  [-p PROJECT]         append accepted/rejected/deferred
                                       inventions to the ratification log
                                       (sole writer of that file — see DESIGN)
scribectl adopt <legacy-note>          wrap a vault note as a canon-node STUB
                                       with open questions (discover-mode
                                       output, never final canon)
scribectl capture <title>              land a raw transcript (stdin or --from)
                                       as a dated source note under sources/ and
                                       register it under the project's sources:
scribectl beta [--pick DRAFT]           one-way manuscript render for beta readers
scribectl receipts [--json]             verify frozen packs, report sync hazards
scribectl effort <card> --minutes N     record the writer's review effort
```

`-p/--project` may be omitted when the argument (a card name, a path) resolves
to exactly one project, or when cwd is inside a project subtree.

## Core invariants (enforced, not documented-and-hoped)

1. **Read-only over the vault** except designated outputs: `pack_output/`,
   `control/mining-packs/` + a quarantined `control/proposals/` scaffold via
   `propose` (and its merge variant `reconcile`), `control/Status.md`, ledger
   appends via `ratify`, stubs via
   `adopt`/`init`, card + contract scaffolds via `new card`, and dated source
   notes under `sources/` via `capture` — which also grows the scribe-project
   note's `sources:` frontmatter list (the one config edit into a human-authored
   note, never its body). Also the generated `control/renders/` beta pack and
   the append-only `control/effort/` record. `core/` takes the vault as data; only `cli.py` holds
   write paths.
2. **Status is derived, never stored.** No status enums in frontmatter,
   anywhere, including the generated dashboard's inputs.
3. **Packs are frozen and hashed.** A pack's sha is the reproducibility
   receipt; agents consume the frozen file, never live vault state.
4. **Ledgers are append-only.** Timeline and ratification log grow; they do
   not get rewritten. This is also the livesync safety property. A wrong
   timeline entry is corrected by a later `supersedes:` bullet, which drops
   it from every pack and oracle query while the line stays as history. The
   canon reviewer reads the standing timeline (`scribectl timeline`), not the
   file: events only, so it holds no rule from the timeline's prose that the
   voicer's pack does not carry.
5. **The engine never calls an LLM.** No API client in this package, ever.

## The agent boundary

Dispatch lives outside the engine, in the `.agents/skills/` pattern:

```
skill            consumes                        emits into vault
body_fill        frozen pack + scene card        body/drafts/<draft>.md
review_canon     draft + timeline                reviews/canon/<report>.md
review_voice     draft + voice canon exemplars   reviews/voice/<report>.md
refactor         one paragraph + its constraints edited draft (new file)
```

The coordinator never authors. scribectl can *detect* that a review landed
(derived state) without ever having requested one — that separation is what
keeps "review firing automatic, consumption manual" enforceable, and keeps the
engine testable with zero network.

Skills receive a pack *path*, not pack contents, so the sha in the emitted
artifact's frontmatter can be verified against what was actually consumed.

## Template sets

A template set = a directory of artifact contracts + one `set.yaml` manifest
declaring the shape the engine needs: `card_type` (the fillable unit),
`node_types` (which notes carry ratified facts), the pull spec (which
frontmatter link fields the assembler gathers, which contribute timeline
actors/location), `position` (the frontmatter ints ordering a card — a card
carrying none sees the whole timeline), and the `init` layout. Sets are data
plus this small registration, not subclasses; `templateset.py` loads the
manifest and the CLI passes the resulting shape into `contextpack.py` /
`project.py` as plain parameters — core/ never reads the manifests itself.

`fiction/` declares scene cards over canon nodes with the
`canon_scope`/`characters`/`location` pull. `gamedev/` declares output cards
(`kind`: scene, spoken_fic, blog_post, research_note, generated; `mode` up to
`auto_generate` from a `base` node) over canon nodes *and* mechanic nodes,
adding `mechanics_scope` to the pull and a `reviews/mechanics` lane. Both
node types brief identically into packs: one-line function + ratified facts,
scaffolding excluded.

`essay/` declares essay cards for standalone nonfiction — a notes garden, a
blog — drafted from captured research. Cards are unsequenced (no `position`)
and carry no fiction fields; canon nodes hold ratified *positions* the essays
must stay true to, and the world seed becomes a Site Seed whose hard
constraints ("no private infrastructure details") ship into every pack. The
set's distinguishing rule is the pull spec's `ore:` list: link fields (here
`sources`, fed by `scribectl capture`) whose notes ship into the pack
*verbatim* under "Source material (raw ore — unratified)" instead of briefing
as empty fact stubs — ratified-facts-only discipline is right for settled
world canon and wrong for essay-from-notes, where the capture *is* the
research. Ore fields gate the card exactly like scope fields (placeholders
derive `awaiting_scope`, unresolved links block the fill); sets that declare
no `ore:` are byte-for-byte unaffected.

`listening/` declares fragment cards for a small place overheard through
partial sources (the Listening Post). Its manifest sets `knowledge: scoped`:
the timeline is world truth that no narrator holds whole, and a fragment's
pack carries only what reached its `source` before its `clock` — events the
source took part in (`actors:`; learning is taking part), events at the
source when the source is a place (`loc:`), and events that reached it
without taking part (the `heard:` prefix: a horn across the water, news
second-hand). An actor-less event is no longer global; it reaches only its
location. Scoped packs print where and what, never the list of who else
knew. The card's `position` (the listening position) ships as canon in scope
for what is audible there. What happened, who learned it, and what the
listener could observe stay three separate things. A fragment is real time
over `[window_from, clock)`: its fill is a clock-stamped cue sheet, not a
compressed montage. Because events record only what changed, what persists
(the cold holding into a second evening) is recorded as an event too, or no
source knows it lasted. With `already_heard: position`, a pack also carries
the earlier fragments heard at the same listening position, so recurring talk
can vary instead of each independent voicer reinventing it word for word.
That text is ambient, not canon, and never a knowledge channel. An earlier
fragment ships only when everything its source knew is also known to this
card's source. Only its latest canon-clean draft ships, cut before the
voicer's notes. In practice the café hears its own and its staff's evenings,
but never the radio bulletins the café's knowledge excludes. Sets that
declare no `knowledge:` are byte-for-byte unaffected.
`fixtures/listening-post/` holds event sheet 001. `tests/test_listening.py`
checks every pack against the sheet's knowledge-boundary table and a leak
oracle, unvoiced and again with the iteration-2 voicings heard.

## Testing

The fixture vault moves to `fixtures/fertile-flames/` and the existing contact
tests become real tests: `status` derives the expected states, `pack` produces
a byte-stable (sha-stable) pack. Every core change runs against the fixture
before it touches the real vault. `fertile-flames-pipeline/` itself is retired
once parity is demonstrated — same commands, same output, new package.
