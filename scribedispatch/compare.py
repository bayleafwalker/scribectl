"""Blind comparison of writing arrangements on one frozen pack (SC-K02).

Candidates land as A, B, C… with no model identity; who made what, every stage
text (rejected ones included) and the cost sit under sealed/ as non-markdown.
The writer records a pick before the identities are shown. Nothing here
ratifies, scores, picks, loops or changes any configuration.
"""
from __future__ import annotations

import json
import os
import random
import string
import time
from datetime import date
from pathlib import Path

import yaml

from . import DispatchError, landing, skills
from .vaultio import contract_for, find_note, load_contracts, verify_pack

SCHEMA = "scribectl.comparison/v1"
ROUTE_KEYS = {"runner", "model", "base_url", "temperature", "role"}
REQUIRED_SECTION = "## introduced candidates"   # the body_fill output contract


def load_arrangements(path: Path) -> list[dict]:
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise DispatchError(f"cannot read arrangements {path}: {e}") from e
    items = cfg.get("arrangements") if isinstance(cfg, dict) else None
    if not isinstance(items, list) or len(items) < 2:
        raise DispatchError("arrangements: need a list of at least two")
    names = set()
    for a in items:
        if not isinstance(a, dict) or not a.get("name") or a["name"] in names:
            raise DispatchError("every arrangement needs a unique name")
        names.add(a["name"])
        drafts = a.get("drafts")
        routes = (drafts if isinstance(drafts, list) else []) + \
                 ([a["editor"]] if "editor" in a else [])
        if not isinstance(drafts, list) or not drafts or not all(
                isinstance(r, dict) and r.get("runner") and not set(r) - ROUTE_KEYS
                for r in routes):
            raise DispatchError(f"arrangement {a['name']}: `drafts` (and `editor`) are routes "
                                f"with a runner and only {', '.join(sorted(ROUTE_KEYS))}")
        for r in routes:
            if r["runner"] != "openai" and "temperature" in r:
                raise DispatchError(f"arrangement {a['name']}: {r['runner']} ignores "
                                    "temperature — recording it would mislead")
            if r["runner"] == "codex" and not r.get("model"):
                raise DispatchError(f"arrangement {a['name']}: codex needs a model")
        if len(drafts) > 1 and "editor" not in a:
            raise DispatchError(f"arrangement {a['name']}: several drafts need an editor")
    if len(items) > len(string.ascii_uppercase):
        raise DispatchError("at most 26 arrangements")
    return items


def _save(path: Path, key: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _call(route: dict, stage: str, prompt: str, make, sealed: Path, label: str) -> dict:
    """One model call, recorded whether or not it works."""
    rec = {"stage": stage, "runner": route["runner"], "requested_model": route.get("model"),
           "role": route.get("role"), "temperature": route.get("temperature"),
           "usage": None, "cost": "unknown", "error": None, "file": None}
    started = time.monotonic()
    try:
        runner = make(route)
        text = runner.generate("body_fill", prompt)
        rec["usage"] = getattr(runner, "last_usage", None)
        rec["file"] = f"{label}-{stage}.txt"
        landing.write_new(sealed / rec["file"], text + "\n")
    except Exception as e:  # one bad reply must not lose the calls already paid for
        rec["error"], text = f"{type(e).__name__}: {e}", None
    rec["seconds"] = round(time.monotonic() - started, 2)
    rec["text"] = text
    return rec


def _problem(text: str | None) -> str | None:
    """The deterministic check, before anyone reads: does it have the shape?"""
    if not text:
        return "no output"
    lower = text.lower()
    if REQUIRED_SECTION not in lower:
        return "missing the Introduced candidates section"
    body = landing.strip_frontmatter(text)
    if not body[:max(body.lower().find(REQUIRED_SECTION), 0)].strip():
        return "no prose"
    return None


def run(out: Path, project: dict, card: str, pack_path: Path,
        arrangements: list[dict], make, rng: random.Random | None = None) -> list[str]:
    """Returns the labels that produced a readable candidate."""
    if out.exists():
        raise DispatchError(f"comparison already exists: {out}")
    root = Path(project["root"])
    contract = contract_for(load_contracts(root), root, card)
    if contract is None:
        raise DispatchError(f"{card}: no contract — contracts are authored intent")
    sha = verify_pack(pack_path)
    base = skills.render(
        "body_fill", card_name=card,
        card_text=find_note(root, card).read_text(encoding="utf-8"),
        contract_text=contract["_text"], pack_path=pack_path.name,
        pack_text=pack_path.read_text(encoding="utf-8"))

    shuffled = list(arrangements)
    (rng or random.SystemRandom()).shuffle(shuffled)
    sealed = out / "sealed"
    sealed.mkdir(parents=True)
    key: dict = {"schema": SCHEMA, "card": card, "pack_sha": sha,
                 "generated": date.today().isoformat(), "candidates": {}}
    readable: list[str] = []
    labelled = list(zip(string.ascii_uppercase, shuffled))
    for label, a in labelled:
        key["candidates"][label] = {"arrangement": a["name"], "rejected": "incomplete",
                                    "stages": []}
    # The key exists before the first paid call and grows with each one, so an
    # interrupted run still has identities, errors and cost.
    _save(sealed / "key.json", key)

    for label, a in labelled:
        stages = key["candidates"][label]["stages"]
        texts: list[str | None] = []

        def call(route, stage, prompt):
            rec = _call(route, stage, prompt, make, sealed, label)
            texts.append(rec.pop("text"))
            stages.append(rec)
            _save(sealed / "key.json", key)

        for i, route in enumerate(a["drafts"], 1):
            role = f"\n\n# Your angle\n\n{route['role']}" if route.get("role") else ""
            call(route, f"draft{i}", base + role)
        final, problem = texts[-1], None
        if "editor" in a:
            if all(texts):
                call(a["editor"], "editor", skills.render(
                    "synthesize", fill_prompt=base,
                    drafts="\n\n".join(f"## Draft {n}\n\n{t}" for n, t in enumerate(texts, 1))))
                final = texts[-1]
            else:
                # A thinner arrangement is not the arrangement being compared.
                final, problem = None, "a draft stage failed"
        problem = problem or _problem(final)
        key["candidates"][label]["rejected"] = problem
        _save(sealed / "key.json", key)
        if not problem:
            readable.append(label)
            prose = landing.strip_frontmatter(final).strip()
            landing.write_new(out / f"{out.name} {label}.md",
                              f"---\ntype: comparison_candidate\nlabel: {label}\n"
                              f"pack_sha: {sha}\n---\n\n{prose}\n")
    return readable


def _key(out: Path) -> dict:
    path = out / "sealed" / "key.json"
    if not path.is_file():
        raise DispatchError(f"no comparison at {out}")
    return json.loads(path.read_text(encoding="utf-8"))


def record(out: Path, pick: str, minutes: float,
           violations: list[str], note: str | None = None) -> Path:
    """The writer's verdict, once. `pick` is a label or `none` (keep nothing)."""
    candidates = _key(out)["candidates"]
    pick = "none" if pick.lower() == "none" else pick.upper()
    bad: dict[str, str] = {}
    for v in violations:
        label, _, reason = v.partition("=")
        label = label.strip().upper()
        if label not in candidates or not reason.strip():
            raise DispatchError(f"--violation is LABEL=reason, got {v!r}")
        bad[label] = reason.strip()
    if pick != "none":
        if pick not in candidates or candidates[pick]["rejected"]:
            raise DispatchError(f"{pick} is not a readable candidate")
        if pick in bad:
            raise DispatchError(f"{pick} breaks canon ({bad[pick]}) — it cannot be the pick")
    if minutes < 0:
        raise DispatchError("--minutes cannot be negative")
    return landing.write_new(out / "sealed" / "verdict.json", json.dumps({
        "recorded": date.today().isoformat(), "pick": pick, "review_minutes": minutes,
        "canon_violations": bad, "note": note}, indent=2) + "\n")


def reveal(out: Path) -> str:
    key = _key(out)
    path = out / "sealed" / "verdict.json"
    if not path.is_file():
        raise DispatchError("record your pick first — identities stay sealed until then")
    verdict = json.loads(path.read_text(encoding="utf-8"))
    lines = [f"card: {key['card']}  pack {key['pack_sha']}",
             f"pick: {verdict['pick']}  review: {verdict['review_minutes']:g} min"]
    for label, c in sorted(key["candidates"].items()):
        status = (f"rejected: {c['rejected']}" if c["rejected"]
                  else f"canon violation: {verdict['canon_violations'][label]}"
                  if label in verdict["canon_violations"]
                  else "picked" if label == verdict["pick"] else "not picked")
        lines.append(f"{label}  {c['arrangement']}  [{status}]")
        for s in c["stages"]:
            usage = json.dumps(s["usage"]) if s["usage"] else "unknown"
            lines.append(f"    {s['stage']}: {s['runner']}:{s['requested_model'] or 'default'} "
                         f"{s['seconds']}s  tokens {usage}  cost {s['cost']}"
                         + (f"  error: {s['error']}" if s["error"] else ""))
    calls = [s for c in key["candidates"].values() for s in c["stages"]]
    lines.append(f"total: {len(calls)} call(s), {sum(s['seconds'] for s in calls):.1f}s, "
                 "including rejected and unpicked material")
    return "\n".join(lines)
