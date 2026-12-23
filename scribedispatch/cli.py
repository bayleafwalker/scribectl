"""scribe-dispatch — plan and run the automatic agentic mode.

`plan` prints what would fire and why (including why not); `run` executes it:
freeze pack → render skill → runner → land artifact with the sha receipt.
`watch` repeats `run` on an interval, but only when the vault has been quiet
for the settle window — livesync delivers notes as bursts of file writes, and
a half-synced note must never dispatch. No retries-with-feedback anywhere —
a bad draft is information for the writer, not fuel for the coordinator
(docs/DISPATCH.md).
"""
from __future__ import annotations

import argparse
import itertools
import os
import sys
import time
from pathlib import Path

import yaml

from . import DispatchError
from . import compare, engine, landing, skills
from .refactor import paragraphs, refactor
from .policy import Dispatch, plan as plan_dispatches
from .runner import make_runner
from .vaultio import (contract_for, find_note, load_contracts, pack_for_sha,
                      read_note, verify_pack)


def _read(path: Path, missing: str) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else missing


def execute(d: Dispatch, state: dict, contracts: dict, runner) -> Path:
    model = runner.model
    proj = state["project"]
    root = Path(proj["root"])
    if d.skill == "body_fill":
        contract = contract_for(contracts, root, d.card)
        pack_path = engine.freeze_pack(d.card, proj["name"])
        sha = verify_pack(pack_path)
        prompt = skills.render(
            "body_fill",
            card_name=d.card,
            card_text=find_note(root, d.card).read_text(encoding="utf-8"),
            contract_text=contract["_text"],
            pack_path=str(pack_path),
            pack_text=pack_path.read_text(encoding="utf-8"),
        )
        out = runner.generate("body_fill", prompt)
        return landing.land_draft(root, d.card, contract, out, sha, runner.name, model,
                                  variant=d.variant)

    # review_canon / review_voice
    draft_path = find_note(root, d.draft)
    meta, _ = read_note(draft_path)
    sha = str(meta.get("pack_sha") or "") or None
    pack_path = pack_for_sha(Path(proj["paths"]["pack_output"]), sha) if sha else None
    if sha and pack_path:
        verify_pack(pack_path)
    pack_text = (pack_path.read_text(encoding="utf-8") if pack_path
                 else "(no frozen pack recorded for this draft — review against the oracle alone)")
    common = dict(card_name=d.card, draft_name=d.draft,
                  draft_text=draft_path.read_text(encoding="utf-8"))
    if d.kind == "canon":
        prompt = skills.render("review_canon", pack_path=str(pack_path or "none"),
                               pack_text=pack_text,
                               timeline_text=engine.timeline(proj["name"]), **common)
    elif d.kind == "mechanics":
        # The pack briefs the in-scope mechanic nodes — it IS the rulebook.
        prompt = skills.render("review_mechanics", pack_path=str(pack_path or "none"),
                               pack_text=pack_text, **common)
    else:
        prompt = skills.render("review_voice",
                               voice_canon_text=_read(Path(proj["paths"]["voice_canon"]),
                                                      "(no voice canon)"), **common)
    out = runner.generate(d.skill, prompt)
    return landing.land_review(root, d.card, d.kind, d.draft, out, sha, runner.name, model)


def last_change(root: Path) -> float:
    """Newest mtime under the project root, directories included — a deletion
    only shows on its parent dir."""
    return max((p.stat().st_mtime for p in itertools.chain([root], root.rglob("*"))
                if p.is_file() or p.is_dir()), default=0.0)


def _run_once(args, runners: "RunnerPool", chatty: bool = True) -> bool:
    """One dispatch pass. The follow-up iteration exists only so reviews fire
    on drafts this pass just landed — never a second fill, never iteration.
    Returns whether any review artifact landed — the signal watch uses to
    invoke the engine's candidate mining (#1101)."""
    first = True
    reviewed = False
    while True:
        state = engine.status(args.project)
        contracts = load_contracts(Path(state["project"]["root"]))
        dispatches, notes = plan_dispatches(state, contracts, only_card=args.card)
        if first:
            if chatty:
                for note in notes:
                    print(f"  - {note}")
        else:
            dispatches = [d for d in dispatches if d.skill.startswith("review_")]
        if not dispatches:
            if first and chatty:
                print("nothing to dispatch")
            return reviewed
        filled = False
        for d in dispatches:
            runner = runners.for_skill(d.skill, d.variant)
            if args.skip_unreachable and not runner.reachable():
                print(f"skipping {d.skill} for {d.card} [{runner.name}] — "
                      "runner unreachable (start it, or drop --skip-unreachable)")
                continue
            print(f"dispatching {d.skill} for {d.card} [{runner.name}] — {d.reason}")
            path = execute(d, state, contracts, runner)
            print(f"  landed {path}")
            filled = filled or d.skill == "body_fill"
            reviewed = reviewed or d.skill.startswith("review_")
        if not filled:
            return reviewed
        first = False


def _watch(args, runners: "RunnerPool") -> int:
    """Poll-and-pass loop. A tick where the vault changed inside the settle
    window dispatches nothing — wait out the livesync burst and let the next
    tick look again. Errors are not survived: a dead watch is visible, a watch
    that silently skips failures is not. `--ticks 1` is the systemd-timer /
    cron shape (one debounced pass, exit 0 either way)."""
    root = Path(engine.status(args.project)["project"]["root"])
    tick = 0
    while args.ticks is None or tick < args.ticks:
        if tick:
            time.sleep(args.interval)
        tick += 1
        quiet = time.time() - last_change(root)
        if quiet < args.settle:
            print(f"[watch] vault changed {quiet:.0f}s ago (settle {args.settle:.0f}s) — "
                  "waiting for livesync to finish")
            continue
        if _run_once(args, runners, chatty=False) and not args.no_mine:
            # Reviews landed: invoke the engine's own mining so their
            # candidates queue as pending — ambient flow, invoke-don't-do
            # (#1101, docs/DISPATCH.md). Idempotent, so a crash between
            # landing and mining costs nothing but the next tick.
            print(f"[watch] {engine.mine(args.project).strip()}")
    return 0


def _config() -> dict:
    p = Path.home() / ".config" / "scribectl" / "dispatch.yaml"
    if p.is_file():
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return cfg if isinstance(cfg, dict) else {}
    return {}


class RunnerPool:
    """Per-skill runner routing (backlog item 1076). Backend choice stays
    machine policy: an explicit --runner (or env) pins one backend for the
    whole pass — that's how the bake-off harness forces a model — otherwise
    the config's `skills:` map routes each skill (frontier reviews + local
    fills, say) and the top-level keys are the fallback."""

    def __init__(self, args, cfg: dict):
        self._cli_runner = args.runner or os.environ.get("SCRIBE_DISPATCH_RUNNER")
        self._cli_model = args.model or os.environ.get("SCRIBE_DISPATCH_MODEL")
        self._cli_base = args.base_url or os.environ.get("SCRIBE_DISPATCH_BASE_URL")
        self._fake_dir = args.fake_dir or os.environ.get("SCRIBE_DISPATCH_FAKE_DIR")
        self._cfg = cfg
        self._skills = cfg.get("skills") if isinstance(cfg.get("skills"), dict) else {}
        self._cache: dict[tuple, object] = {}

    def route(self, skill: str, variant: int | None = None
              ) -> tuple[str | None, str | None, str | None, float | None]:
        per = self._skills.get(skill) if isinstance(self._skills.get(skill), dict) else {}
        if self._cli_runner:
            per = {}  # explicit invocation overrides the routing map entirely
        # Variant routes (#1100): the skill entry's `variants:` list overlays
        # the skill route per fill index — distinct runners/models/temperatures
        # are what make N fills breadth instead of N coin flips. A variant
        # past the list's end just rides the plain skill route.
        routes = per.get("variants") if isinstance(per.get("variants"), list) else []
        over = (routes[variant - 1]
                if variant and variant <= len(routes) and isinstance(routes[variant - 1], dict)
                else {})
        name = (self._cli_runner or over.get("runner") or per.get("runner")
                or self._cfg.get("runner") or "claude")
        model = self._cli_model or over.get("model") or per.get("model") or self._cfg.get("model")
        base_url = (self._cli_base or over.get("base_url") or per.get("base_url")
                    or self._cfg.get("base_url"))
        temperature = over.get("temperature", per.get("temperature", self._cfg.get("temperature")))
        return name, model, base_url, temperature

    def for_skill(self, skill: str, variant: int | None = None):
        key = self.route(skill, variant)
        if key not in self._cache:
            name, model, base_url, temperature = key
            self._cache[key] = make_runner(name, model=model, base_url=base_url,
                                           fake_dir=self._fake_dir,
                                           temperature=temperature)
        return self._cache[key]

    def describe(self, skill: str, variant: int | None = None) -> str:
        name, model, _, temperature = self.route(skill, variant)
        desc = f"{name}:{model}" if model else name
        return f"{desc} t={temperature}" if temperature is not None else desc


def _refactor(args, runners: "RunnerPool") -> int:
    project = engine.status(args.project)["project"]
    if args.paragraph is None:
        _, body = read_note(find_note(Path(project["root"]), args.draft))
        lines = body.split("\n")
        for n, (start, end) in enumerate(paragraphs(body), 1):
            print(f"{n:>3}  {' '.join(lines[start:end])[:90]}")
        return 0
    path = refactor(project, args.draft, args.paragraph, args.constraint,
                    runners.for_skill("refactor"))
    print(f"landed {path}")
    return 0


def _compare(args, runners: "RunnerPool") -> int:
    project = engine.status(args.project)["project"]
    out = Path(args.out) if args.out else \
        Path(project["paths"]["roots"]["control"]) / "comparisons" / args.id
    if args.action == "run":
        if not (args.card and args.arrangements):
            raise DispatchError("compare run needs --card and --arrangements")
        arrangements = compare.load_arrangements(Path(args.arrangements))
        state = engine.status(args.project)
        status = next((r["status"] for r in state["rows"] if r["name"] == args.card), None)
        if status in ("awaiting_scope", "blocked_unresolved_scope"):
            raise DispatchError(f"{args.card}: {status} — the card is not fillable yet")

        def make(route: dict):
            return make_runner(route["runner"], model=route.get("model"),
                               base_url=route.get("base_url"), fake_dir=runners._fake_dir,
                               temperature=route.get("temperature"))

        labels = compare.run(out, project, args.card,
                             engine.freeze_pack(args.card, project["name"]),
                             arrangements, make)
        print(f"{len(labels)} of {len(arrangements)} candidates readable in {out}: "
              + (", ".join(labels) or "none"))
    elif args.action == "record":
        if args.pick is None or args.minutes is None:
            raise DispatchError("compare record needs --pick (a label or none) and --minutes")
        print(f"recorded {compare.record(out, args.pick, args.minutes, args.violation, args.note)}")
    else:
        print(compare.reveal(out))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scribe-dispatch",
                                 description="automatic agentic mode: fire fill + reviews from derived state")
    ap.add_argument("command", choices=["plan", "run", "watch", "refactor", "compare"])
    ap.add_argument("action", nargs="?", choices=["run", "record", "reveal"],
                    help="compare only")
    ap.add_argument("--draft", help="refactor: the draft to copy")
    ap.add_argument("--paragraph", type=int, help="refactor: paragraph number (omit to list)")
    ap.add_argument("--constraint", action="append", default=[], help="refactor: repeatable")
    ap.add_argument("--id", default="comparison", help="compare: name under control/comparisons/")
    ap.add_argument("--out", help="compare: directory instead of control/comparisons/<id>")
    ap.add_argument("--arrangements", help="compare run: yaml file of arrangements")
    ap.add_argument("--pick", help="compare record: candidate label, or none")
    ap.add_argument("--minutes", type=float, help="compare record: your review minutes")
    ap.add_argument("--violation", action="append", default=[], metavar="LABEL=REASON",
                    help="compare record: a candidate that breaks canon (repeatable)")
    ap.add_argument("--note", help="compare record")
    ap.add_argument("-p", "--project")
    ap.add_argument("--card", help="restrict to one card")
    ap.add_argument("--runner", help="claude | codex | openai | fake (default: config, env, then claude)")
    ap.add_argument("--model")
    ap.add_argument("--base-url", help="openai runner endpoint, e.g. http://127.0.0.1:8080")
    ap.add_argument("--fake-dir", help="fake runner canned-responses directory")
    ap.add_argument("--interval", type=float, default=60.0,
                    help="watch: seconds between polls (default: 60)")
    ap.add_argument("--settle", type=float, default=30.0,
                    help="watch: dispatch only after the vault has been quiet this long "
                         "(livesync debounce; default: 30)")
    ap.add_argument("--ticks", type=int,
                    help="watch: exit after N polls (timer/cron single-shot: --ticks 1)")
    ap.add_argument("--no-mine", action="store_true",
                    help="watch: don't invoke `scribectl ratify --mine` after a pass "
                         "that landed reviews (ambient candidate flow is the default; "
                         "the engine mines, the dispatcher only invokes)")
    ap.add_argument("--skip-unreachable", action="store_true",
                    help="skip (don't crash on) a dispatch whose runner is down — "
                         "ambient default so a stopped vllm-writer skips fills while "
                         "reviews still fire on the frontier")
    args = ap.parse_args(argv)

    runners = RunnerPool(args, _config())

    if (args.command == "compare") != (args.action is not None):
        ap.error("`compare` takes run | record | reveal; other commands take none")
    if args.command == "refactor" and not args.draft:
        ap.error("refactor needs --draft")

    try:
        if args.command == "refactor":
            return _refactor(args, runners)
        if args.command == "compare":
            return _compare(args, runners)
        if args.command == "plan":
            state = engine.status(args.project)
            contracts = load_contracts(Path(state["project"]["root"]))
            dispatches, notes = plan_dispatches(state, contracts, only_card=args.card)
            for note in notes:
                print(f"  - {note}")
            for d in dispatches:
                extra = f" (draft: {d.draft})" if d.draft else ""
                print(f"would dispatch {d.skill} for {d.card}{extra} "
                      f"[{runners.describe(d.skill, d.variant)}] — {d.reason}")
            if any(d.skill == "body_fill" for d in dispatches):
                print("(reviews for landed fills fire in the same run)")
            if not dispatches:
                print("nothing to dispatch")
            return 0
        if args.command == "watch":
            return _watch(args, runners)
        _run_once(args, runners)
        return 0
    except DispatchError as e:
        print(f"scribe-dispatch: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
