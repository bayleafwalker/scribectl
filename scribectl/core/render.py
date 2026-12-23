"""Render-out: the beta-reader pack (docs/DESIGN.md, "Render-out is not copy-out").

One-way and derived: card order plus one draft per card plus the writer's front
matter, stamped with a content sha. Nothing reads it back. It never chooses
between drafts — a card with several needs the writer to name one.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .project import card_artifacts
from .vault import Vault, Note

# The voicer's working notes (.agents/skills/body_fill.md) are not manuscript.
WORKING_SECTIONS = ("introduced candidates", "uncertainties")
_COMMENT = re.compile(r"%%.*?%%|<!--.*?-->", re.DOTALL)
_LINK = re.compile(r"!?\[\[([^\]|]+?)(?:\|([^\]]+))?\]\]")


@dataclass
class BetaPack:
    markdown: str
    sha: str
    included: list[tuple[str, str]]   # (card, draft)
    omitted: list[str]                # cards with no draft yet


def reader_text(body: str) -> str:
    """A draft as a reader should see it: working sections and comments removed,
    wikilinks flattened to their display text."""
    out: list[str] = []
    skipping = False
    for line in _COMMENT.sub("", body).splitlines():
        if line.startswith("## ") or line.startswith("# "):
            title = line.lstrip("#").strip().lower()
            skipping = line.startswith("## ") and title.startswith(WORKING_SECTIONS)
        if not skipping:
            out.append(line)
    text = "\n".join(out)
    text = _LINK.sub(lambda m: m.group(2) or m.group(1), text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _order(card: Note, position_fields) -> tuple:
    pos = []
    for f in position_fields:
        try:
            pos.append(int(card.meta.get(f, 0)))
        except (TypeError, ValueError):
            raise ValueError(f"[[{card.name}]]: `{f}` is not a number: {card.meta.get(f)!r}")
    return (tuple(pos), card.name)


def build_beta_pack(vault: Vault, ts, title: str, front: str = "",
                    picks: tuple[str, ...] = ()) -> BetaPack:
    included: list[tuple[str, str]] = []
    omitted: list[str] = []
    ambiguous: list[str] = []
    used: set[str] = set()
    chunks: list[str] = []
    for card in sorted(vault.by_type(ts.card_type), key=lambda c: _order(c, ts.position_fields)):
        drafts = card_artifacts(vault, card.name)["drafts"]
        if not drafts:
            omitted.append(card.name)
            continue
        chosen = [d for d in drafts if d in picks]
        if len(chosen) > 1 or (not chosen and len(drafts) > 1):
            ambiguous.append(f"[[{card.name}]]: " + ", ".join(f'"{d}"' for d in drafts))
            continue
        draft = chosen[0] if chosen else drafts[0]
        used.add(draft)
        text = reader_text(vault.notes[draft].body)
        if not text:
            raise ValueError(f"draft {draft!r} has no reader-facing text")
        included.append((card.name, draft))
        chunks.append(text)
    if ambiguous:
        raise ValueError("more than one draft, name the one to ship with --pick:\n  "
                         + "\n  ".join(ambiguous))
    unknown = sorted(set(picks) - used)
    if unknown:
        raise ValueError("--pick names no card's draft: " + ", ".join(unknown))
    if not chunks:
        raise ValueError("no drafts to render")
    parts = [f"# {title}"]
    if front.strip():
        parts.append(reader_text(front))
    parts.append("\n\n* * *\n\n".join(chunks))
    body = "\n\n".join(parts) + "\n"
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    md = (f"---\ntype: beta_pack\nbeta_sha: {sha}\n---\n\n{body}\n"
          f"_Beta copy {sha}. Generated; edits here are not read back._\n")
    return BetaPack(md, sha, included, omitted)
