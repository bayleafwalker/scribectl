"""scribectl — the command surface.

core/ takes the vault as data and never writes. This module is the only place
that holds write paths, and they are exactly the designated outputs:
pack_output/ (pack), control/mining-packs/ + a quarantined control/proposals/
scaffold (propose, and its merge-proposal variant reconcile), control/Status.md
(status/next --write), ledger appends
(ratify), stubs (adopt, init; init --refresh only creates missing files), card + contract scaffolds (new card), dated
source notes under sources/ (capture), the verdict inbox (ratify --sweep clears
decided candidates), and — the one sanctioned append into a human note — a
swept fact landing in its node's `## Ratified facts`. That write is the
writer's own verdict executed: append-only, into exactly one section,
receipt-logged, byte-traceable to a checkbox the writer ticked
(docs/RATIFICATION.md, "the write-discipline question"). Nothing here ever
rewrites what a human wrote — `capture` grows the scribe-project note's
`sources:` frontmatter list, never its body.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

import yaml

from .config import DEFAULTS, DEFAULT_ROOTS, ProjectConfig, discover_projects, vault_roots
from .core.contextpack import build_pack
from .core.receipts import EXPORT_SCHEMA, SCHEMA, export_files, hazards, receipts
from .core.render import build_beta_pack, unedited
from .core.miningpack import build_mining_pack, build_reconciliation_pack
from .core.digest import build_digest, render_digest
from .doctor import run_doctor
from .core.inbox import append_bullets, mine, parse_inbox, receipt, remove_candidates
from .core.project import (card_artifacts, ledger_links, project as project_rows,
                           proposal_status, reconciled_into)
from .core.timeline import render_standing
from .core.vault import Vault, _parse
from .templateset import TemplateSet, list_sets, load_set


class CLIError(Exception):
    pass


def _ts(cfg: ProjectConfig) -> TemplateSet:
    try:
        return load_set(cfg.template_set)
    except ValueError as e:
        raise CLIError(f"{cfg.name}: {e}") from e


# -- project selection --------------------------------------------------------

def _select(name: str | None = None, card: str | None = None) -> ProjectConfig:
    """Resolve -p by name; else infer from cwd, then from where the card
    resolves, then fall back to the only project there is."""
    projects = discover_projects()
    if name:
        for p in projects:
            if p.name == name:
                return p
        raise CLIError(f"no project named {name!r} (known: {', '.join(p.name for p in projects) or 'none'})")
    if not projects:
        raise CLIError("no projects found under " + ", ".join(map(str, vault_roots())))
    cwd = Path.cwd()
    inside = [p for p in projects if p.root == cwd or p.root in cwd.parents]
    if len(inside) == 1:
        return inside[0]
    if card:
        holding = [p for p in projects
                   if (n := Vault.load(p.root).resolve(card)) and n.type == _ts(p).card_type]
        if len(holding) == 1:
            return holding[0]
    if len(projects) == 1:
        return projects[0]
    raise CLIError("ambiguous project; pass -p (" + ", ".join(p.name for p in projects) + ")")


# -- commands ------------------------------------------------------------------

def cmd_projects(args) -> int:
    projects = discover_projects()
    if not projects:
        print("no projects found under " + ", ".join(map(str, vault_roots())))
        return 0
    w = max(len(p.name) for p in projects)
    for p in projects:
        print(f"{p.name:<{w}}  {p.template_set:<8}  {p.root}")
    return 0


def _status_table(rows) -> str:
    w = max((len(n) for _, n, _, _ in rows), default=10)
    tw = max([len(t) for t, _, _, _ in rows] + [12])
    lines = [f"{'type':<{tw}} {'name':<{w}} status", "-" * (tw + 2 + w + 8)]
    lines += [f"{t:<{tw}} {n:<{w}} {s}" + (f"  ({d})" if d else "") for t, n, s, d in rows]
    return "\n".join(lines)


def _status_json(cfg: ProjectConfig, vault: Vault, ts: TemplateSet, rows) -> str:
    """Machine-readable derived state — the dispatch layer's entire view of a
    project (docs/DISPATCH.md). Paths are absolute; card rows carry their
    drafts and reviews-by-kind so the dispatcher never re-derives state."""
    out = {
        "project": {
            "name": cfg.name,
            "root": str(cfg.root),
            "template_set": cfg.template_set,
            "card_type": ts.card_type,
            "paths": {
                "voice_canon": str(cfg.voice_canon),
                "timeline": str(cfg.timeline),
                "ratification_log": str(cfg.ratification_log),
                "ratification_inbox": str(cfg.ratification_inbox),
                "pack_output": str(cfg.pack_output),
                "roots": {k: str(v) for k, v in cfg.roots.items()},
            },
        },
        "rows": [],
    }
    for t, n, s, d in rows:
        row = {"type": t, "name": n, "status": s, "detail": d}
        if t == ts.card_type:
            row.update(card_artifacts(vault, n))
        out["rows"].append(row)
    return json.dumps(out, ensure_ascii=False, indent=2)


def _digest_text(cfg: ProjectConfig, vault: Vault, ts: TemplateSet) -> str:
    inbox = cfg.ratification_inbox
    ledger = cfg.ratification_log
    d = build_digest(
        vault, ts,
        inbox.read_text(encoding="utf-8") if inbox.is_file() else "",
        ledger.read_text(encoding="utf-8") if ledger.is_file() else "",
    )
    return render_digest(d, cfg.name)


def _write_status(cfg: ProjectConfig, vault: Vault, ts: TemplateSet, rows) -> Path:
    """Status.md = the next-actions digest pinned atop the derived-state table.
    A cache regenerated whole every run and read back by nothing (both `status
    --write` and `next --write` produce it, so the two never diverge)."""
    dash = cfg.roots["control"] / "Status.md"
    body = [
        "---", "type: status_dashboard", "---", "",
        _digest_text(cfg, vault, ts), "",
        "---", "",
        f"# Status — {cfg.name}", "",
        f"_Generated on {date.today().isoformat()}. A cache: regenerated every "
        "run, read back by nothing. Do not edit — edit the vault._", "",
        "| type | name | status | detail |", "| --- | --- | --- | --- |",
    ]
    body += [f"| {t} | {n} | {s} | {d} |" for t, n, s, d in rows]
    dash.parent.mkdir(parents=True, exist_ok=True)
    dash.write_text("\n".join(body) + "\n", encoding="utf-8")
    return dash


def cmd_status(args) -> int:
    cfg = _select(args.project)
    vault = Vault.load(cfg.root)
    ts = _ts(cfg)
    rows = project_rows(vault, ts)
    if args.json:
        print(_status_json(cfg, vault, ts, rows))
    else:
        print(_status_table(rows))
    if args.write:
        print(f"\nwrote {_write_status(cfg, vault, ts, rows)}")
    return 0


def cmd_next(args) -> int:
    cfg = _select(args.project)
    vault = Vault.load(cfg.root)
    ts = _ts(cfg)
    print(_digest_text(cfg, vault, ts))
    if args.write:
        rows = project_rows(vault, ts)
        print(f"\nwrote {_write_status(cfg, vault, ts, rows)}")
    return 0


def cmd_pack(args) -> int:
    cfg = _select(args.project, card=args.card)
    try:
        pack = build_pack(Vault.load(cfg.root), args.card, _ts(cfg))
    except ValueError as e:
        raise CLIError(str(e)) from e
    cfg.pack_output.mkdir(parents=True, exist_ok=True)
    # The sha is in the filename so a regenerated pack never clobbers the
    # frozen pack an earlier draft cites — freeze-to-audit survives iteration.
    out = cfg.pack_output / f"{args.card.replace(' ', '-')}-{pack.sha}-context.md"
    if out.exists():
        print(f"unchanged {out}  (sha {pack.sha} already frozen)")
    else:
        out.write_text(pack.markdown, encoding="utf-8")
        print(f"wrote {out}  (sha {pack.sha}, {len(pack.markdown)} bytes)")
    for warn in pack.warnings:
        print(f"scribectl: warning: {warn}", file=sys.stderr)
    return 0



def cmd_beta(args) -> int:
    cfg = _select(args.project)
    ts = _ts(cfg)
    front = cfg.roots["body"] / "Front Matter.md"
    try:
        pack = build_beta_pack(Vault.load(cfg.root), ts, cfg.name,
                               _parse(front).body if front.is_file() else "",
                               tuple(args.pick))
    except ValueError as e:
        raise CLIError(str(e)) from e
    out = Path(args.out) if args.out else \
        cfg.roots["control"] / "renders" / f"{cfg.name} (beta pack).md"
    # Regenerating replaces an earlier render and nothing else.
    if out.exists() and not unedited(out.read_text(encoding="utf-8", errors="replace")):
        raise CLIError(f"refusing to overwrite {out}: it is not an unedited beta pack")
    _replace_text_atomic(out, pack.markdown)
    print(f"wrote {out}  (sha {pack.sha}, {len(pack.included)} draft(s))")
    for card, draft in pack.included:
        note = pack.removed.get(draft)
        print(f"  {card}: {draft}" + (f"  ({note} working-note lines left out)" if note else ""))
    if pack.removed.get("Front Matter"):
        print(f"  Front Matter: {pack.removed['Front Matter']} working-note lines left out")
    if pack.omitted:
        print("  no draft yet, left out: " + ", ".join(pack.omitted))
    return 0


def cmd_receipts(args) -> int:
    cfg = _select(args.project, card=args.card)
    found = hazards(cfg.root)
    try:
        rows = receipts(Vault.load(cfg.root), _ts(cfg), cfg.pack_output, args.card)
    except Exception as e:
        raise CLIError("cannot read the project: " + "; ".join(found or [str(e)])) from e
    if args.card and not rows:
        print(f"no drafts for [[{args.card}]]", file=sys.stderr)
    broken = [r for r in rows if r["pack"] in ("missing", "altered")]
    if args.export:
        dest = Path(args.export).resolve()
        if args.card:
            raise CLIError("--export covers the whole project; drop --card")
        if dest.exists() or not dest.parent.is_dir() or dest.is_relative_to(cfg.root.resolve()):
            raise CLIError(f"--export needs a new file in an existing directory outside the project: {dest}")
    if args.json or args.export:
        effort = cfg.roots["control"] / "effort" / EFFORT_NOTE
        report = json.dumps({"schema": SCHEMA, "project": cfg.name, "drafts": rows,
                          "hazards": found,
                          "review_effort": [l[2:] for l in effort.read_text(encoding="utf-8").splitlines()
                                            if l.startswith("- ")] if effort.is_file() else []},
                            ensure_ascii=False, indent=2, default=str)
    if args.export:
        bundle = {"schema": EXPORT_SCHEMA, "receipts": json.loads(report),
                  "files": export_files(cfg.root)}
        with open(args.export, "x", encoding="utf-8") as f:
            json.dump(bundle, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.export}  ({len(bundle['files'])} files — private: full project text)")
    if args.json:
        print(report)
    elif not args.export:
        for r in rows:
            moved = " (canon changed since)" if r["canon_changed_since"] else ""
            print(f"{r['card']}: {r['draft']}  pack {r['pack_sha'] or '-'} {r['pack']}{moved}")
            if r["pack_path"] and r["pack"] == "verified":
                print(f"    {r['pack_path']}")
        for h in found:
            print(f"hazard: {h}")
    return 1 if broken or found else 0


EFFORT_NOTE = "Review effort.md"


def cmd_effort(args) -> int:
    """The writer's own record of what reviewing a draft cost. Append-only."""
    cfg = _select(args.project, card=args.card)
    vault = Vault.load(cfg.root)
    note = vault.resolve(args.card)
    if note is None or note.type != _ts(cfg).card_type:
        raise CLIError(f"no card named {args.card!r}")
    if args.minutes < 0:
        raise CLIError("--minutes cannot be negative")
    path = cfg.roots["control"] / "effort" / EFFORT_NOTE
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("---\ntype: review_effort\n---\n\n# Review effort\n\n", encoding="utf-8")
    extra = " ".join((args.note or "").split())
    # A hand edit may have left no trailing newline; never join the writer's line.
    gap = "" if path.read_bytes().endswith(b"\n") else "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{gap}- {date.today().isoformat()} [[{args.card}]] {args.minutes:g} min, "
                f"{args.outcome}" + (f": {extra}" if extra else "") + "\n")
    print(f"recorded in {path}")
    return 0


def cmd_timeline(args) -> int:
    """The standing timeline: what replay keeps, corrections applied, no prose.
    The canon reviewer's oracle, so it judges by events and the pack alone."""
    cfg = _select(args.project)
    print(render_standing(_parse(cfg.timeline)) if cfg.timeline.is_file() else "(no timeline)",
          end="")
    return 0


PROPOSAL_NOTE = """\
---
type: fact_proposal
target: "[[{node}]]"
source: "[[{source}]]"
mining_pack_sha: {sha}
created: {today}
---

# Fact proposal — {node} ← {source}

Agent output, quarantined. Mined from [[{source}]] against mining pack `{sha}`
(under control/mining-packs/). Nothing here is canon and no context pack cites
it — an unswept proposal has exactly the standing of the ore it was mined from.
Fill in the candidate facts below, then `scribectl ratify --mine` queues them
into the ratification inbox, where the writer's checkbox is the only verdict.

## Candidate facts
<!-- One bullet per candidate, worded as it should read in canon. It routes to
     [[{node}]] by default; add `→ [[Other Node]]` only if it belongs elsewhere.
     Indent supporting detail (quote / confidence / conflicts) — that stays in
     this proposal; the inbox gets only the fact and a link back here. -->
- "<candidate fact — a checkable claim>"
      quote: "<the supporting span from the source>"
      confidence: <high|medium|low>
      conflicts: <none | the ratified fact or timeline event it rubs against>
"""


def cmd_propose(args) -> int:
    """Freeze a mining pack and scaffold a quarantined fact proposal (#1092,
    docs/RATIFICATION.md build item 3). The pack is the ore an agent mines; the
    proposal is where it writes candidate facts. Agents never touch world/canon/
    — candidates ride the mine → inbox → sweep path, and only the writer's
    checkbox ever ratifies."""
    cfg = _select(args.project)
    ts = _ts(cfg)
    try:
        mp = build_mining_pack(Vault.load(cfg.root), args.into, args.source, ts)
    except ValueError as e:
        raise CLIError(str(e)) from e

    mp_dir = cfg.roots["control"] / "mining-packs"
    slug = lambda s: s.replace(" ", "-")
    # sha in the filename: regenerating a pack never clobbers the frozen one a
    # proposal already cites — freeze-to-audit survives iteration (as with pack).
    mp_path = mp_dir / f"{slug(args.into)}-{slug(args.source)}-{mp.sha}-mining.md"

    today = date.today().isoformat()
    prop_path = cfg.roots["control"] / "proposals" / f"{args.into} — {args.source} — {today}.md"
    if prop_path.exists():
        raise CLIError(f"refusing to overwrite existing proposal: {prop_path}")

    mp_dir.mkdir(parents=True, exist_ok=True)
    if mp_path.exists():
        print(f"unchanged {mp_path}  (sha {mp.sha} already frozen)")
    else:
        mp_path.write_text(mp.markdown, encoding="utf-8")
        print(f"wrote {mp_path}  (sha {mp.sha}, {len(mp.markdown)} bytes)")

    prop_path.parent.mkdir(parents=True, exist_ok=True)
    prop_path.write_text(
        PROPOSAL_NOTE.format(node=args.into, source=args.source, sha=mp.sha, today=today),
        encoding="utf-8")
    print(f"created {prop_path}  (fact_proposal → [[{args.into}]])")
    print("read the mining pack, fill the candidates, then `scribectl ratify --mine`")
    for warn in mp.warnings:
        print(f"scribectl: warning: {warn}", file=sys.stderr)
    return 0


MERGE_PROPOSAL = """\
---
type: fact_proposal
target: "[[{node}]]"
reconciles:
{reconciles}
mining_pack_sha: {sha}
created: {today}
---

# Reconciliation — {node}

Agent output, quarantined. Merges the sibling proposals named in `reconciles:`
above, laid out side by side in reconciliation pack `{sha}` (under
control/mining-packs/). Dedupe overlaps, drop what contradicts canon, and keep
one bullet per surviving fact — noting where the agents disagreed. Then
`scribectl ratify --mine` queues these into the inbox and the reconciled
siblings retire from the queue. Only the writer's checkbox ratifies.

## Candidate facts
<!-- One bullet per surviving fact, worded as it should read in canon; routes to
     [[{node}]] by default. Indent merged_from / conflicts detail — it stays
     here; the inbox gets only the fact and a link back. -->
- "<merged fact — a checkable claim>"
      merged_from: <which sibling proposals asserted it>
      conflicts: <none | the ratified fact or timeline event it still rubs against>
"""


def cmd_reconcile(args) -> int:
    """Merge the open proposals targeting one node into a single quarantined
    merge proposal (#1093, docs/RATIFICATION.md build item 4). Gated on ≥2
    distinct sources — reconciliation only earns its keep once independent
    agents have actually mined different ore and might disagree. Freezes a
    reconciliation pack (the sibling candidate sets side by side) and scaffolds
    the merge; the reconciled siblings retire from the queue, and the merged
    candidates ride the same mine → inbox → sweep path. No auto-ratify."""
    cfg = _select(args.project)
    ts = _ts(cfg)
    vault = Vault.load(cfg.root)
    node = args.into
    in_ledger = ledger_links(vault)
    reconciled = reconciled_into(vault)
    # Primary open proposals targeting the node: exclude swept, already
    # reconciled, and merge proposals themselves (never reconcile a merge).
    siblings = [p for p in vault.by_type("fact_proposal")
                if node in p.links("target") and not p.links("reconciles")
                and proposal_status(p, in_ledger, reconciled) == "open"]
    sources = {s for p in siblings for s in p.links("source")}
    if len(sources) < 2:
        raise CLIError(
            f"reconcile needs ≥2 open proposals from distinct sources targeting "
            f"[[{node}]] (found {len(siblings)} proposal{'s' if len(siblings) != 1 else ''} "
            f"from {len(sources)} source{'s' if len(sources) != 1 else ''}) — "
            "reconciliation only earns its keep once sources actually disagree")

    try:
        rp = build_reconciliation_pack(vault, node, siblings, ts)
    except ValueError as e:
        raise CLIError(str(e)) from e

    today = date.today().isoformat()
    merge_path = cfg.roots["control"] / "proposals" / f"{node} — reconciliation — {today}.md"
    if merge_path.exists():
        raise CLIError(f"refusing to overwrite existing reconciliation: {merge_path}")

    mp_dir = cfg.roots["control"] / "mining-packs"
    mp_dir.mkdir(parents=True, exist_ok=True)
    rp_path = mp_dir / f"{node.replace(' ', '-')}-reconciliation-{rp.sha}-mining.md"
    if rp_path.exists():
        print(f"unchanged {rp_path}  (sha {rp.sha} already frozen)")
    else:
        rp_path.write_text(rp.markdown, encoding="utf-8")
        print(f"wrote {rp_path}  (sha {rp.sha}, {len(rp.markdown)} bytes)")

    reconciles_yaml = "\n".join(f'  - "[[{p.name}]]"'
                                for p in sorted(siblings, key=lambda n: n.name))
    merge_path.parent.mkdir(parents=True, exist_ok=True)
    merge_path.write_text(
        MERGE_PROPOSAL.format(node=node, reconciles=reconciles_yaml, sha=rp.sha, today=today),
        encoding="utf-8")
    print(f"created {merge_path}  (reconciles {len(siblings)} proposals from {len(sources)} sources)")
    print("read the reconciliation pack, merge the candidates, then `scribectl ratify --mine`")
    return 0


def _append_ledger(ledger: Path, groups: list[tuple[str, list[str]]]) -> int:
    """Append one dated block of verdict entries; returns the entry count."""
    if not ledger.is_file():
        raise CLIError(f"ratification log missing: {ledger}")
    existing = ledger.read_text(encoding="utf-8")
    today = date.today().isoformat()
    date_headings = [l.strip()[3:].strip() for l in existing.splitlines()
                     if l.startswith("## ")]
    # Reuse today's block if it is already the ledger's last date heading;
    # still append-only — we only skip emitting a duplicate heading.
    block = [] if date_headings and date_headings[-1] == today else [f"\n## {today}"]
    for title, entries in groups:
        if entries:
            block.append(f"\n### {title}")
            block += [f"- {e}" for e in entries]
    lead = "" if existing.endswith("\n") else "\n"
    with ledger.open("a", encoding="utf-8") as f:  # append-only: the sole writer
        f.write(lead + "\n".join(block) + "\n")
    return sum(len(e) for _, e in groups)


def _replace_text_atomic(path: Path, text: str) -> None:
    """Replace one derived/inbox note without exposing a truncated file.

    The temporary is in the destination directory, so ``os.replace`` stays on
    one filesystem. This protects interrupted local writes; it does not claim
    compare-and-swap against a simultaneous human or livesync writer.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            tmp_name = f.name
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _unchanged_since(path: Path, read: str) -> None:
    """A sync or a hand edit since the sweep read `path` wins: stop before
    replacing it. The checkbox stays, so a rerun picks the change up."""
    if path.read_text(encoding="utf-8") != read:
        raise CLIError(f"{path.name} changed during the sweep — not replaced, run it again")


def _mine(cfg: ProjectConfig, dry_run: bool, standalone: bool = False) -> int:
    """Queue review-report candidates into the inbox as pending (mining is
    mechanics: only the writer's checkbox ever decides). Creates the inbox
    from the set's template on first use — mining is what first proposes
    canon. Idempotent: a report wikilinked from inbox or ledger is skipped."""
    vault = Vault.load(cfg.root)
    inbox = cfg.ratification_inbox
    base = inbox.read_text(encoding="utf-8") if inbox.is_file() \
        else (_ts(cfg).dir / "ratification_inbox.md").read_text(encoding="utf-8")
    ledger = cfg.ratification_log
    ledger_text = ledger.read_text(encoding="utf-8") if ledger.is_file() else ""
    blocks, names = mine(vault, base, ledger_text)
    if not blocks:
        if standalone:
            print("nothing to mine (no unqueued review-report or proposal candidates)")
        return 0
    reports = sum(1 for n in names
                  if (a := vault.resolve(n)) and a.type == "review_report")
    proposals = len(names) - reports
    kinds = [f"{c} {label}{'s' if c != 1 else ''}"
             for c, label in ((reports, "review report"), (proposals, "fact proposal")) if c]
    what = (f"{len(blocks)} candidate{'s' if len(blocks) != 1 else ''} from "
            + " and ".join(kinds))
    if dry_run:
        print(f"dry run — would queue {what} into {inbox.name}:\n")
        print("\n".join(blocks) + "\n")
        return 0
    inbox.parent.mkdir(parents=True, exist_ok=True)
    lead = base if base.endswith("\n") else base + "\n"
    inbox.write_text(lead + "\n".join(blocks) + "\n", encoding="utf-8")
    print(f"queued {what} into {inbox.name}")
    return 0


def _sweep(cfg: ProjectConfig, dry_run: bool) -> int:
    """Execute the writer's checkbox verdicts from the inbox: fact into the
    node, receipt into the ledger, candidate out of the inbox — the mechanics
    of ratification with the decision already made (docs/RATIFICATION.md)."""
    inbox = cfg.ratification_inbox
    if not inbox.is_file():
        raise CLIError(f"no inbox at {inbox} — nothing has proposed canon yet "
                       "(the ratification_inbox template creates it)")
    text = inbox.read_text(encoding="utf-8")
    candidates, problems = parse_inbox(text)
    for lineno, msg in problems:
        print(f"scribectl: warning: {inbox.name}:{lineno}: {msg}", file=sys.stderr)
    decided = [c for c in candidates if c.verdict != "pending"]
    pending = len(candidates) - len(decided)
    if not decided:
        print(f"nothing to sweep ({pending} pending candidate{'s' if pending != 1 else ''} in {inbox.name})")
        return 0

    # Validate every accept before writing anything: a fact with no node to
    # land in must keep its checkbox, not lose it to a half-executed sweep.
    vault = Vault.load(cfg.root)
    ts = _ts(cfg)
    stems = [p.stem for p in cfg.root.rglob("*.md")]
    ok: list = []
    for c in decided:
        node = vault.resolve(c.target)
        if c.verdict == "accept" and node is None:
            print(f"scribectl: warning: [[{c.target}]] does not resolve — "
                  f"candidate stays in the inbox", file=sys.stderr)
        elif c.verdict == "accept" and node.type not in ts.node_types:
            print(f"scribectl: warning: [[{c.target}]] is {node.type}, not a fact-bearing "
                  f"node ({', '.join(ts.node_types)}) — candidate stays in the inbox", file=sys.stderr)
        elif c.verdict == "accept" and stems.count(node.name) > 1:
            print(f"scribectl: warning: [[{c.target}]] names {stems.count(node.name)} files "
                  f"(sync conflict?) — candidate stays in the inbox", file=sys.stderr)
        else:
            ok.append(c)

    by_node: dict[str, list] = {}
    for c in ok:
        if c.verdict == "accept":
            by_node.setdefault(c.target, []).append(c)

    if dry_run:
        print("dry run — nothing written\n")
        for target, cs in by_node.items():
            print(f"would append to [[{target}]] · Ratified facts:")
            for c in cs:
                print(f"  - {c.fact}")
        for title, v in (("Accepted", "accept"), ("Rejected", "reject"), ("Deferred", "defer")):
            for c in ok:
                if c.verdict == v:
                    print(f"would ledger under {title}: - {receipt(c)}")
        print(f"\nwould clear {len(ok)} candidate{'s' if len(ok) != 1 else ''} from {inbox.name}; {pending} pending would remain")
        return 0

    # Validate the later write before touching any canon node. A sweep can
    # commit several files before it reaches the ledger, so discover this
    # deterministic failure before the first effect.
    if ok and not cfg.ratification_log.is_file():
        raise CLIError(f"ratification log missing: {cfg.ratification_log}")

    for target, cs in by_node.items():
        node = vault.resolve(target)
        original = node.path.read_text(encoding="utf-8")
        try:
            new = append_bullets(original, "Ratified facts", [c.fact for c in cs])
        except ValueError as e:
            print(f"scribectl: warning: [[{target}]]: {e} — "
                  f"candidate stays in the inbox", file=sys.stderr)
            ok = [c for c in ok if c.target != target or c.verdict != "accept"]
            continue
        if new == original:
            print(f"facts already present in [[{target}]]; replay is idempotent")
        else:
            _unchanged_since(node.path, original)
            _replace_text_atomic(node.path, new)
            print(f"ratified {len(cs)} fact{'s' if len(cs) != 1 else ''} into [[{target}]]")
    # The sweep is a small recoverable multi-file protocol, not a filesystem
    # transaction. If interrupted after a canon write or receipt append, the
    # checkbox is still present. Replaying must fill the missing later step
    # without appending a duplicate receipt. Exact receipt lines are stable
    # across retries because candidate wording and provenance remain in the
    # inbox until this final clear.
    old_receipts = {
        line[2:].strip() for line in cfg.ratification_log.read_text(encoding="utf-8").splitlines()
        if line.startswith("- ")
    } if ok else set()
    groups = [(title, [receipt(c) for c in ok if c.verdict == v
                       and receipt(c) not in old_receipts])
              for title, v in (("Accepted", "accept"), ("Rejected", "reject"), ("Deferred", "defer"))]
    if ok:
        n = sum(len(entries) for _, entries in groups)
        if n:
            _append_ledger(cfg.ratification_log, groups)
            print(f"appended {n} receipt{'s' if n != 1 else ''} to {cfg.ratification_log.name}")
        else:
            print(f"receipts already present in {cfg.ratification_log.name}; replay is idempotent")
        _unchanged_since(inbox, text)
        _replace_text_atomic(inbox, remove_candidates(text, ok))
    print(f"cleared {len(ok)} candidate{'s' if len(ok) != 1 else ''} from {inbox.name}; {pending} pending remain")
    return 0


def cmd_ratify(args) -> int:
    cfg = _select(args.project)
    groups = [("Accepted", args.accept), ("Rejected", args.reject), ("Deferred", args.defer)]
    if args.sweep or args.mine:
        if any(entries for _, entries in groups):
            raise CLIError("--sweep/--mine take their candidates from reports and the inbox; "
                           "drop --accept/--reject/--defer")
        if not args.sweep:
            return _mine(cfg, dry_run=args.dry_run, standalone=True)
        # Sweep lifts fresh report candidates first (they land pending, so the
        # writer's next look has them), then executes the decided ones.
        _mine(cfg, dry_run=args.dry_run)
        return _sweep(cfg, dry_run=args.dry_run)
    if args.dry_run:
        raise CLIError("--dry-run only applies to --sweep/--mine")
    if not any(entries for _, entries in groups):
        raise CLIError("nothing to ratify: pass --accept/--reject/--defer at least once, or --sweep")
    n = _append_ledger(cfg.ratification_log, groups)
    print(f"appended {n} entr{'y' if n == 1 else 'ies'} to {cfg.ratification_log}")
    return 0


ADOPT_STUB = """\
---
type: canon_node
domain: unclassified
importance: supporting
source: "[[{name}]]"
adopted: {today}
---

# {name}

## One-line function
_(unratified — adopted from [[{name}]]; write this once the node earns a job)_

## Ratified facts
_(none ratified yet — node is a stub)_

## Open questions
- Which claims in [[{name}]] survive contact with existing canon?
- What in the source is load-bearing enough to ratify first?

## Story utility
Discover-mode wrapper around the legacy source [[{name}]]. Extract facts by
hand; ratify them with `scribectl ratify` — the log is the receipt.
"""


def cmd_adopt(args) -> int:
    cfg = _select(args.project)
    src = Path(args.note)
    if not (src.is_file() and src.suffix == ".md"):
        hits = [p for root in vault_roots() if root.is_dir()
                for p in root.rglob(f"{args.note}.md")]
        if not hits:
            raise CLIError(f"no note named {args.note!r} under " + ", ".join(map(str, vault_roots())))
        src = hits[0]
    name = src.stem
    stub = cfg.roots["world"] / "canon" / f"{name}.md"
    if stub.exists():
        raise CLIError(f"refusing to overwrite existing note: {stub}")
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(ADOPT_STUB.format(name=name, today=date.today().isoformat()), encoding="utf-8")
    print(f"adopted {src} → {stub} (stub with open questions; source untouched)")
    return 0


PROJECT_NOTE = """\
---
type: scribe-project
name: {name}
template_set: {template_set}
roots:
{roots}
voice_canon: {voice_canon}
timeline: {timeline}
ratification_log: {ratification_log}
ratification_inbox: {ratification_inbox}
pack_output: {pack_output}
sources: []
---

Project notes go here — scribectl reads only the frontmatter above.
List legacy vault notes under `sources:` to mark them citable ore.
"""

def _note_type(path: Path) -> str | None:
    """The frontmatter `type:` by plain text, so broken YAML still counts."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return None
    found = re.search(r"(?m)^type:[ \t]*[\"']?([\w-]+)", text.split("\n---", 1)[0])
    return found.group(1) if found else None


def _project_notes(directory: Path) -> list[Path]:
    notes = []
    for p in sorted(directory.glob("*.md")):
        try:
            if _note_type(p) == "scribe-project":
                notes.append(p)
        except OSError:
            continue
    return notes


def _refresh_target(spec: str) -> ProjectConfig:
    """`init --refresh` takes a discovered project's name, else its directory.
    Either way the directory must hold exactly one scribe-project note: a sync
    conflict copy may name another template set."""
    if not spec.strip():
        raise CLIError("--refresh needs a project name or directory; nothing written")
    named = []  # discovery keeps one note per directory, so ask every note
    for found in discover_projects():
        if any(_load_note(n).name == spec for n in _project_notes(found.root)):
            named.append(found.root)
    if len(named) > 1:
        dirs = ", ".join(map(str, named))
        raise CLIError(f"more than one project named {spec!r} ({dirs}) — pass the directory")
    directory = named[0] if named else Path(spec)
    notes = _project_notes(directory)
    if not notes:
        raise CLIError(f"not a scribectl project: {spec!r} (no scribe-project note); "
                       "nothing written")
    if len(notes) > 1:
        names = ", ".join(n.name for n in notes)
        raise CLIError(f"ambiguous: several scribe-project notes in {directory} ({names}); "
                       "nothing written")
    return _load_note(notes[0])


def _load_note(path: Path) -> ProjectConfig:
    try:
        return ProjectConfig.from_note(path)
    except Exception as e:
        raise ValueError(f"broken note {path}: {e}") from e


def _any_case(root: Path, path: Path) -> Path:
    """`path` spelled as the project already spells it, so a name differing
    only by case counts as existing."""
    rel = Path(os.path.relpath(path, root))
    if rel.parts[0] == "..":
        return path
    real = root
    for part in rel.parts:
        names = sorted(os.listdir(real)) if real.is_dir() else []
        if part not in names:
            part = next((n for n in names if n.casefold() == part.casefold()), part)
        real = real / part
    return real


def _destination(cfg: ProjectConfig, rel: str) -> tuple[Path, str]:
    """Where this project keeps the init file `rel`, honouring relocated paths
    and renamed roots. Also returns a hint when the note needs an update."""
    key = next((k for k in ("voice_canon", "timeline", "ratification_log",
                            "ratification_inbox") if DEFAULTS[k] == rel), None)
    if key:
        configured = getattr(cfg, key)
        if configured == cfg.root:
            raise CLIError(f"{key}: in {cfg.note_path} is empty or names the project "
                           "directory; fix or remove that line; nothing written")
        if configured != cfg.root / rel or os.path.lexists(_any_case(cfg.root, configured)):
            return _any_case(cfg.root, configured), ""
    top, _, rest = rel.partition("/")
    if rest and top in cfg.roots and cfg.roots[top] != cfg.root / top:
        hint = f"  (set {key}: in {cfg.note_path.name} to this path)" if key else ""
        return _any_case(cfg.root, cfg.roots[top] / rest), hint
    return _any_case(cfg.root, cfg.root / rel), ""


def _held_elsewhere(root: Path, rel: str, template: Path) -> Path | None:
    """A typed template is a vault note, found by type or stem rather than by
    path: adding a blank one beside the author's moved or renamed note could
    shadow it. Returns that note, if there is one."""
    wanted = _note_type(template)
    if not wanted:
        return None
    for p in sorted(root.rglob("*.md")):
        try:
            if p.stem.casefold() == Path(rel).stem.casefold() or _note_type(p) == wanted:
                return p
        except OSError:
            continue
    return None


def _create(dest: Path, data: bytes) -> None:
    """Publish a whole file at `dest` or nothing; FileExistsError if something
    is there. Written aside first, then hard-linked, which never replaces.
    `dest` itself is never opened or unlinked."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{os.urandom(6).hex()}.tmp"
    try:
        with tmp.open("xb") as f:
            f.write(data)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            raise
        except OSError as e:
            raise OSError(e.errno, f"cannot hard-link it into place: {e.strerror}; "
                                   "this filesystem may not support hard links") from e
    finally:
        tmp.unlink(missing_ok=True)


def _refresh(spec: str) -> int:
    """Add the init.files a project's own template set has and the project
    lacks. Create-only: everything is planned and checked before the first
    write, and existing files are compared, never changed."""
    add, kept, different, added, failed = [], [], [], [], []
    try:
        cfg = _refresh_target(spec)
        ts = _ts(cfg)
        root = cfg.root.resolve()
        for src, rel in ts.init_files.items():
            template = (ts.dir / src).read_bytes()
            dest, hint = _destination(cfg, rel)
            shown = os.path.relpath(dest, cfg.root)
            if os.path.lexists(dest):
                if not dest.resolve().is_relative_to(root):
                    different.append(f"{shown}  (outside the project; not read)")
                    continue
                try:
                    same = dest.is_file() and dest.read_bytes() == template
                except OSError as e:
                    different.append(f"{shown}  (cannot read: {e.strerror})")
                    continue
                (kept if same else different).append(shown)
            elif other := _held_elsewhere(cfg.root, rel, ts.dir / src):
                kept.append(f"{shown}  (not added: you have {os.path.relpath(other, cfg.root)})")
            else:
                real = dest.parent.resolve() / dest.name
                nearest = next(p for p in real.parents if os.path.lexists(p))
                if not real.is_relative_to(root) or not nearest.is_dir():
                    raise CLIError(f"cannot add {shown}: it resolves to {real}, which is "
                                   "outside the project or blocked by a file; nothing written")
                add.append((shown, hint, real, ts.dir / src))
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, yaml.YAMLError) as e:
        raise CLIError(f"cannot refresh {spec!r}: {e}; nothing written") from e
    for shown, hint, real, source in add:
        try:
            _create(real, source.read_bytes())
        except FileExistsError:
            different.append(f"{shown}  (appeared during refresh; left alone)")
        except OSError as e:
            failed.append(f"{shown}  ({e.strerror}; add it by hand from {source})")
        else:
            added.append(shown + hint)
    print(f"refreshed {cfg.name} ({ts.name} set) at {cfg.root}")
    report = [("added", added), ("kept", kept), ("different", different)]
    for label, items in report + ([("failed", failed)] if failed else []):
        print(f"{label} ({len(items)}):")
        for item in items:
            print(f"  {item}")
    if failed:
        raise CLIError(f"{len(failed)} file(s) could not be added; see 'failed' above")
    return 0


def cmd_init(args) -> int:
    # Which dirs exist and which ledger templates get instantiated is the
    # template set's manifest, not this module's opinion.
    if args.refresh:
        if args.set or args.under:
            raise CLIError("--refresh takes the set and location from the project; "
                           "drop --set/--under")
        return _refresh(args.name)
    try:
        ts = load_set(args.set or "fiction")
    except ValueError as e:
        raise CLIError(str(e)) from e
    under = Path(args.under) if args.under else vault_roots()[0] / "30 Creative" / "Works"
    dest = under / args.name
    if dest.exists():
        raise CLIError(f"refusing to touch existing directory: {dest}")
    for d in ts.init_dirs:
        (dest / d).mkdir(parents=True)
    for src, rel in ts.init_files.items():
        (dest / rel).write_text((ts.dir / src).read_text(encoding="utf-8"), encoding="utf-8")
    note = dest / f"{args.name}.md"
    roots_yaml = "\n".join(f"  {k}: {v}" for k, v in DEFAULT_ROOTS.items())
    fields = {**DEFAULTS, "name": args.name, "template_set": ts.name, "roots": roots_yaml}
    note.write_text(PROJECT_NOTE.format(**fields), encoding="utf-8")
    print(f"initialized {args.name} at {dest}")
    return 0


def _fill_contract(template: str, name: str, slug: str) -> str:
    """Wire the set's contract template to a card: the frontmatter placeholders
    become real values line by line; the Task/Scope/Output prose stays the
    writer's to author — contracts are intent, only the ceremony is automated."""
    out = []
    for line in template.splitlines():
        if line.startswith("contract_id:"):
            line = f"contract_id: fill-{slug}"
        elif line.startswith("target:"):
            line = f'target: "[[{name}]]"'
        elif line.startswith("mode:"):
            line = "mode: body_fill"
        elif line.startswith("agent_profile:"):
            line = "agent_profile: prose_drafter"
        elif line.startswith("output_target:"):
            line = f'output_target: "/body/drafts/{slug}-draft-a.md"'
        out.append(line)
    return "\n".join(out) + "\n"


def cmd_new_card(args) -> int:
    """Card + its body_fill dispatch contract in one motion (#1086). The card
    lands with template placeholders intact, so it derives awaiting_scope —
    never dispatched until the writer authors the scope (see project.py)."""
    cfg = _select(args.project)
    ts = _ts(cfg)
    name = args.name.strip()
    if not name or "/" in name:
        raise CLIError("card name must be a plain note name (no slashes)")
    slug = "-".join(name.lower().split())
    card_path = cfg.root / ts.card_dir / f"{name}.md"
    contract_path = cfg.root / "control" / "contracts" / f"fill-{slug}.md"
    for p in (card_path, contract_path):
        if p.exists():
            raise CLIError(f"refusing to overwrite existing note: {p}")
    card_lines = (ts.dir / ts.card_template).read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(card_lines):
        if line.startswith("# "):
            card_lines[i] = f"# {name}"
            break
    card_path.parent.mkdir(parents=True, exist_ok=True)
    card_path.write_text("\n".join(card_lines) + "\n", encoding="utf-8")
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(
        _fill_contract((ts.dir / "contract.md").read_text(encoding="utf-8"), name, slug),
        encoding="utf-8")
    print(f"created {card_path}")
    print(f"created {contract_path}  (target [[{name}]], mode body_fill)")
    print("author the card in Obsidian — it stays awaiting_scope (never dispatched) "
          "until the [[ ]] placeholders are filled in or removed")
    return 0


SOURCE_NOTE = """\
---
type: source
kind: {kind}
captured: {today}
origin: "{origin}"
---

# {title}

{body}"""


def _register_source(note_path: Path, existing: list[str], link: str) -> bool:
    """Grow the scribe-project note's `sources:` frontmatter list by one link,
    preserving the note body byte-for-byte. This is the only config edit
    scribectl makes to a human-authored note; it rebuilds exactly the
    `sources:` block (an empty `sources: []` becomes a block list) and touches
    nothing else. Returns False when the link is already registered."""
    if link in existing:
        return False
    raw = note_path.read_text(encoding="utf-8")
    if not raw.startswith("---") or (end := raw.find("\n---", 3)) == -1:
        raise CLIError(f"{note_path.name}: cannot register source — no closed frontmatter")
    head, inner, tail = raw[:3], raw[3:end], raw[end:]
    lines = inner.split("\n")
    block = ["sources:"] + [f'  - "{s}"' for s in existing + [link]]
    start = next((i for i, l in enumerate(lines) if l.startswith("sources:")), None)
    if start is None:
        lines = lines + block
    else:
        j = start + 1  # consume the existing block list (indented, non-blank)
        while j < len(lines) and lines[j][:1] in (" ", "\t") and lines[j].strip():
            j += 1
        lines[start:j] = block
    note_path.write_text(head + "\n".join(lines) + tail, encoding="utf-8")
    return True


def cmd_capture(args) -> int:
    """Land raw ore — a design dialogue, a brainstorm transcript — as a dated
    source note and register it under the project's `sources:` (#1087). The
    transcript is written verbatim; the project note's body is never touched,
    only its `sources:` list grows. Raw ore stops depending on the writer's
    discipline to survive (the Runosong raw-dialogue gap, generalized)."""
    cfg = _select(args.project)
    title = args.title.strip()
    if not title or "/" in title:
        raise CLIError("capture title must be a plain note name (no slashes)")
    if args.src_file:
        src = Path(args.src_file)
        if not src.is_file():
            raise CLIError(f"no such file: {src}")
        text = src.read_text(encoding="utf-8")
        origin = str(src)
    else:
        if sys.stdin.isatty():
            raise CLIError("no transcript to capture — pipe one in "
                           "(`scribectl capture <title> < transcript.md`) or pass --from FILE")
        text = sys.stdin.read()
        origin = "stdin"
    if not text.strip():
        raise CLIError("nothing to capture — the transcript is empty")
    today = date.today().isoformat()
    stem = f"{today} {title}"
    dest = cfg.root / "sources" / f"{stem}.md"
    if dest.exists():
        raise CLIError(f"refusing to overwrite existing note: {dest}")
    body = text if text.endswith("\n") else text + "\n"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(SOURCE_NOTE.format(kind=args.kind, today=today, origin=origin,
                                       title=title, body=body), encoding="utf-8")
    link = f"[[{stem}]]"
    registered = _register_source(cfg.note_path, cfg.sources, link)
    print(f"captured {len(text)} chars → {dest}")
    if registered:
        print(f"registered {link} under sources: in {cfg.note_path.name}")
    else:
        print(f"{link} already under sources: in {cfg.note_path.name} (note written, registration unchanged)")
    return 0


# -- entry ---------------------------------------------------------------------

def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("scribectl")
    except PackageNotFoundError:  # running from a source checkout
        import re
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        found = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject.read_text()) if pyproject.exists() else None
        return found.group(1) if found else "unknown"


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="scribectl",
                                 description="contract runner for vault-resident writing projects")
    ap.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("projects", help="list discovered projects").set_defaults(fn=cmd_projects)

    sub.add_parser("doctor", help="environment health check: PATH, vault, projects, runners") \
        .set_defaults(fn=lambda args: run_doctor())

    p = sub.add_parser("status", help="derived state of every node + card")
    p.add_argument("-p", "--project")
    p.add_argument("--write", action="store_true", help="also emit control/Status.md")
    p.add_argument("--json", action="store_true",
                   help="machine-readable state: project header + rows with per-card drafts/reviews")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("next", help="next-actions digest: where the next ten minutes go")
    p.add_argument("-p", "--project")
    p.add_argument("--write", action="store_true",
                   help="also pin the digest atop control/Status.md")
    p.set_defaults(fn=cmd_next)

    p = sub.add_parser("pack", help="assemble + freeze a hashed context pack")
    p.add_argument("card")
    p.add_argument("-p", "--project")
    p.set_defaults(fn=cmd_pack)

    p = sub.add_parser("beta", help="render-out: one-way sha-stamped manuscript for beta readers")
    p.add_argument("-p", "--project")
    p.add_argument("--pick", action="append", default=[], metavar="DRAFT",
                   help="draft to ship for a card that has several (repeatable)")
    p.add_argument("--out", help="output file (default: control/renders/<project> (beta pack).md)")
    p.set_defaults(fn=cmd_beta)

    p = sub.add_parser("receipts",
                       help="verify every draft's frozen pack and list sync hazards (read-only)")
    p.add_argument("-p", "--project")
    p.add_argument("--card")
    p.add_argument("--json", action="store_true", help=f"report as {SCHEMA}")
    p.add_argument("--export", metavar="FILE",
                   help=f"write every project file, hashed, as {EXPORT_SCHEMA}")
    p.set_defaults(fn=cmd_receipts)

    p = sub.add_parser("effort", help="record the review effort a card's draft took")
    p.add_argument("card")
    p.add_argument("-p", "--project")
    p.add_argument("--minutes", type=float, required=True)
    p.add_argument("--outcome", choices=["kept", "reworked", "rejected"], required=True)
    p.add_argument("--note")
    p.set_defaults(fn=cmd_effort)

    p = sub.add_parser("timeline",
                       help="print the standing timeline: corrections applied, prose dropped")
    p.add_argument("-p", "--project")
    p.set_defaults(fn=cmd_timeline)

    p = sub.add_parser("propose",
                       help="freeze a mining pack + scaffold a quarantined fact proposal")
    p.add_argument("--into", required=True, metavar="NODE",
                   help="target fact-bearing node the mined facts route to")
    p.add_argument("--source", required=True, metavar="SOURCE",
                   help="note whose body is the ore to mine")
    p.add_argument("-p", "--project")
    p.set_defaults(fn=cmd_propose)

    p = sub.add_parser("reconcile",
                       help="merge sibling proposals for one node (needs ≥2 sources)")
    p.add_argument("--into", required=True, metavar="NODE",
                   help="node whose open proposals to reconcile")
    p.add_argument("-p", "--project")
    p.set_defaults(fn=cmd_reconcile)

    p = sub.add_parser("ratify", help="append invention verdicts to the ratification log")
    p.add_argument("-p", "--project")
    p.add_argument("--accept", action="append", default=[], metavar="ENTRY")
    p.add_argument("--reject", action="append", default=[], metavar="ENTRY")
    p.add_argument("--defer", action="append", default=[], metavar="ENTRY")
    p.add_argument("--sweep", action="store_true",
                   help="execute the checkbox verdicts in the ratification inbox "
                        "(mines new review-report candidates first)")
    p.add_argument("--mine", action="store_true",
                   help="queue review-report and fact-proposal candidates into the inbox as pending")
    p.add_argument("--dry-run", action="store_true",
                   help="with --sweep/--mine: print what would land where, write nothing")
    p.set_defaults(fn=cmd_ratify)

    p = sub.add_parser("adopt", help="wrap a legacy vault note as a canon-node stub")
    p.add_argument("note", help="note name (searched under vault roots) or path")
    p.add_argument("-p", "--project")
    p.set_defaults(fn=cmd_adopt)

    p = sub.add_parser("capture",
                       help="land a raw transcript as a dated, registered source note")
    p.add_argument("title", help="source note title (dated automatically)")
    p.add_argument("-p", "--project")
    p.add_argument("--from", dest="src_file", metavar="FILE",
                   help="read the transcript from FILE (default: stdin)")
    p.add_argument("--kind", default="dialogue",
                   choices=["dialogue", "brainstorm", "transcript", "notes"],
                   help="what the ore is — a frontmatter tag (default: dialogue)")
    p.set_defaults(fn=cmd_capture)

    p = sub.add_parser("new", help="scaffold artifacts in one motion")
    nsub = p.add_subparsers(dest="what", required=True)
    c = nsub.add_parser("card", help="card + its body_fill dispatch contract")
    c.add_argument("name", help="note name; also the contract's target")
    c.add_argument("-p", "--project")
    c.set_defaults(fn=cmd_new_card)

    p = sub.add_parser("init", help="instantiate a project subtree + scribe-project note")
    p.add_argument("name", help="new project name; with --refresh, a project name or directory")
    p.add_argument("--refresh", action="store_true",
                   help="add missing init files to an existing project; never changes a file")
    p.add_argument("--set",
                   help=f"template set (default: fiction; available: {', '.join(list_sets())})")
    p.add_argument("--under", help="parent directory (default: <vault>/30 Creative/Works)")
    p.set_defaults(fn=cmd_init)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.fn(args)
    except CLIError as e:
        print(f"scribectl: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
