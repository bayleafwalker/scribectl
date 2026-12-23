"""Render-out: the beta-reader pack (docs/DESIGN.md, "Render-out is not copy-out").

One-way and derived: card order plus one draft per card plus the writer's front
matter, stamped with a content sha. Nothing reads it back. It never chooses
between drafts — a card with several needs the writer to name one.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .vault import Vault, Note, _parse

# The voicer's working notes (.agents/skills/body_fill.md) are not manuscript.
# Models drift on how they mark them, so any heading level and bold count too.
_HEADING = re.compile(r"^\s*(#{1,6})\s+(.*)$")
_BOLD = re.compile(r"^\s*(?:[-*+]\s+)?(\*\*|__)(.+?)\1:?\s*$")
_WORKING_TITLES = {"introduced candidates", "candidates introduced", "uncertainties",
                   "uncertainty", "uncertainties and choices"}
_STEMS = ("introduced candidates", "candidates introduced", "uncertaint")
_COMMENT = re.compile(r"%%.*?%%|<!--.*?-->", re.DOTALL)
_LINK = re.compile(r"!?\[\[([^\]|]+?)(?:\|([^\]]+))?\]\]")


@dataclass
class BetaPack:
    markdown: str
    sha: str
    included: list[tuple[str, str]]   # (card, draft)
    omitted: list[str]                # cards with no draft yet


def _title(text: str) -> str:
    """A title without its markers or the numbering the prompt invites."""
    text = re.sub(r"^\s*(?:>\s*)*(?:[-*+]\s+)?", "", text).strip(" \t#*_:")
    return re.sub(r"^\d+[.)]?\s+", "", text).strip(" \t*_:").lower()


def _is_working(title: str) -> bool:
    return re.sub(r"\s*\([^)]*\)$", "", _title(title)) in _WORKING_TITLES


def _looks_working(line: str) -> bool:
    """Could this line start the working notes? A heading, a bold lead, a
    `Title:` label or a line that is only the title. Prose that merely begins
    with the word is none of these."""
    bare = _title(line)
    if not bare.startswith(_STEMS):
        return False
    marked = re.match(r"^\s*(?:>\s*)*(?:[-*+]\s+)?(?:#{1,6}\s|\*\*|__)", line)
    label = re.match(r"[a-z ]{0,40}(?:\([^)]*\)\s*)?(?:\*\*|__)?\s*:", bare)
    return bool(marked or label) or _is_working(line)


def reader_text(body: str) -> str:
    """A draft as a reader should see it: working sections and comments removed,
    wikilinks flattened to their display text. It never guesses: a comment left
    open, a line that may be a working title, or a later section after the
    notes (which might be either) is refused."""
    text = _COMMENT.sub("", body)
    if "%%" in text or "<!--" in text:
        raise ValueError("a comment is opened and never closed")
    out: list[str] = []
    skip_level = 0      # heading level of the working section being skipped
    for line in text.splitlines():
        heading, bold = _HEADING.match(line), _BOLD.match(line)
        title = heading.group(2) if heading else bold.group(2) if bold else None
        if title is not None and _is_working(title):
            level = len(heading.group(1)) if heading else 2
            skip_level = min(skip_level or level, level)
        elif skip_level:
            if heading and len(heading.group(1)) <= skip_level:
                raise ValueError(f"a section follows the working notes: {line.strip()!r}")
        elif _looks_working(line):
            raise ValueError(f"working notes would ship: {line.strip()!r}")
        if not skip_level:
            out.append(line)
    text = "\n".join(out)
    text = re.sub(r"!\[\[[^\]]*\]\]", "", text)
    text = _LINK.sub(lambda m: m.group(2) or m.group(1).split("#")[0], text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _stamp(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]


_RENDERED = re.compile(r"\A---\ntype: beta_pack\nbeta_sha: ([0-9a-f]{12})\n---\n\n"
                       r"(.*)\n_Beta copy \1\. Generated; edits here are not read back\._\n\Z",
                       re.DOTALL)


def unedited(rendered: str) -> bool:
    """Is this file exactly what a render wrote? A hand-edited copy is not ours
    to replace."""
    m = _RENDERED.match(rendered)
    return bool(m) and _stamp(m.group(2)) == m.group(1)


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
    # The vault keys notes by stem, so one of two same-named files silently
    # hides the other; a draft in that position is a choice between drafts.
    stems: dict[str, list] = {}
    for p in sorted(vault.root.rglob("*.md")):
        stems.setdefault(p.stem, []).append(p)
    clashes = [paths for paths in stems.values()
               if len(paths) > 1 and any(_parse(p).type == "draft" for p in paths)]
    if clashes:
        raise ValueError("two files share a draft's name, rename one:\n  " + "\n  ".join(
            ", ".join(str(p.relative_to(vault.root)) for p in paths) for paths in clashes))
    for card in sorted(vault.by_type(ts.card_type), key=lambda c: _order(c, ts.position_fields)):
        # The draft's own `card:` field only: a prose link to another card
        # must not make this draft that card's chapter.
        drafts = sorted(n.name for n in vault.by_type("draft")
                        if card.name in n.links("card"))
        if not drafts:
            omitted.append(card.name)
            continue
        chosen = [d for d in drafts if d in picks]
        if len(chosen) > 1 or (not chosen and len(drafts) > 1):
            ambiguous.append(f"[[{card.name}]]: " + ", ".join(f'"{d}"' for d in drafts))
            continue
        draft = chosen[0] if chosen else drafts[0]
        used.add(draft)
        try:
            text = reader_text(vault.notes[draft].body)
        except ValueError as e:
            raise ValueError(f"draft {draft!r}: {e}") from e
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
    sha = _stamp(body)
    md = (f"---\ntype: beta_pack\nbeta_sha: {sha}\n---\n\n{body}\n"
          f"_Beta copy {sha}. Generated; edits here are not read back._\n")
    return BetaPack(md, sha, included, omitted)
