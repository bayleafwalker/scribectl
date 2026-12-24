"""Refactor: one paragraph plus its constraints in, a new draft file out.

Always a manual command — never planned or watched. The source draft is read
and left alone; the result is a copy of it with that one paragraph replaced.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import yaml

from . import DispatchError, landing, skills
from .vaultio import find_note, pack_for_sha, read_note, verify_pack, wikilinks

_TAG = re.compile(r" \(refactor \d+\)$")


def paragraphs(body: str) -> list[tuple[int, int]]:
    """(start, end) line spans of the prose paragraphs: blank-line separated,
    headings, scene breaks and the voicer's working sections excluded."""
    spans: list[tuple[int, int]] = []
    start = None
    lines = body.split("\n")
    for i, line in enumerate(lines + [""]):
        s = line.strip()
        boundary = not s or s.startswith("#") or s in ("* * *", "---", "***")
        if boundary and start is not None:
            spans.append((start, i))
            start = None
        if landing.WORKING.match(s):
            break
        if not boundary and start is None:
            start = i
    return spans


def _replacement(out: str) -> str:
    text = landing.strip_frontmatter(out).strip()
    if not text:
        raise DispatchError("runner returned an empty paragraph — nothing landed")
    if re.search(r"\n\s*\n", text) or re.search(r"(?m)^#", text):
        raise DispatchError("runner returned more than one paragraph — nothing landed")
    return text


def _next_path(source: Path) -> Path:
    base = _TAG.sub("", source.stem)
    n = 1
    while (path := source.with_name(f"{base} (refactor {n}).md")).exists():
        n += 1
    return path


def refactor(project: dict, draft: str, number: int, constraints: list[str], runner) -> Path:
    root = Path(project["root"])
    source = find_note(root, draft)
    meta, body = read_note(source)
    if meta.get("type") != "draft":
        raise DispatchError(f"{draft!r} is not a draft — refactor only copies drafts")
    spans = paragraphs(body)
    if not 1 <= number <= len(spans):
        raise DispatchError(f"{draft!r} has {len(spans)} paragraph(s); no paragraph {number}")
    constraints = [" ".join(c.split()) for c in constraints if c.strip()]
    if not constraints:
        raise DispatchError("refactor needs at least one --constraint")
    lines = body.split("\n")
    start, end = spans[number - 1]

    sha = str(meta.get("pack_sha") or "")
    pack = pack_for_sha(Path(project["paths"]["pack_output"]), sha) if sha else None
    if sha and not pack:
        raise DispatchError(f"{draft!r} cites pack {sha}, which is not on disk")
    if pack:
        verify_pack(pack)
    voice = Path(project["paths"]["voice_canon"])
    prompt = skills.render(
        "refactor",
        constraints="\n".join(f"- {c}" for c in constraints),
        paragraph="\n".join(lines[start:end]),
        draft_text=body,
        voice_canon_text=voice.read_text(encoding="utf-8") if voice.is_file() else "(no voice canon)",
        pack_text=pack.read_text(encoding="utf-8") if pack else "(no frozen pack recorded)",
    )
    lines[start:end] = _replacement(runner.generate("refactor", prompt)).split("\n")

    card = next(iter(wikilinks(meta.get("card"))), "")
    stamp = {
        "type": "draft",
        **({"card": f"[[{card}]]"} if card else {}),
        **({"pack_sha": sha} if sha else {}),
        "refactor_of": f"[[{draft}]]",
        "paragraph": number,
        "constraints": constraints,
        **({"working_notes": meta["working_notes"]} if "working_notes" in meta else {}),
        "agent": "refactor",
        "runner": runner.name,
        "model": runner.model or "default",
        "generated": date.today().isoformat(),
    }
    head = yaml.safe_dump(stamp, allow_unicode=True, sort_keys=False, width=10**6)
    return landing.write_new(_next_path(source), f"---\n{head}---\n\n" + "\n".join(lines))
