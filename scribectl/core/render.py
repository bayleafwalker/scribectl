"""Render-out: the beta-reader pack (docs/DESIGN.md, "Render-out is not copy-out").

One-way and derived: card order plus one draft per card plus the writer's front
matter, stamped with a content sha. Nothing reads it back. It never chooses
between drafts — a card with several needs the writer to name one.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

from .vault import Vault, Note, _parse

# The voicer's working notes (.agents/skills/body_fill.md) are not manuscript:
# `## Introduced candidates` and `## Uncertainties`, bullets, at the end. Only
# that shape is removed. Anything else that might be notes is refused, because
# a guess either ships the notes or drops the author's text.
_TITLE_LINE = re.compile(r"^(?:#{1,6} +(.+?)(?: +#+)?|(?:\*\*|__)([^*_]+)(?:\*\*|__):?)$")
_WORKING_TITLES = {"introduced candidates", "uncertainties"}
_NOTE_ITEM = re.compile(r"^(?:[-*+•]|\d+[.)]) +\S")
_THEMATIC = re.compile(r"^(?:[-*_] *){3,}$")
_SUSPECT = re.compile(r"uncertaint|candidate")
_MARKED = re.compile(r"^(?:#|\*\*|__|[-*+•>|<]|\d+[.)])")
_ANY: frozenset[str] = frozenset({"\0any"})   # sections unchecked
_COMMENT = re.compile(r"%%.*?%%|<!--.*?-->", re.DOTALL)
_LINK = re.compile(r"!?\[\[([^\]|]+?)(?:\|([^\]]+))?\]\]")


class Refused(ValueError):
    """Lines the writer has to allow or move."""

    def __init__(self, lines: list[str]):
        self.lines = lines
        super().__init__("lines that may not be prose:\n" + _allow_block(lines))


def _allow_block(lines: list[str]) -> str:
    """Frontmatter the writer can paste as it stands (JSON strings are YAML)."""
    return "beta_headings:\n" + "".join(
        f"  - {json.dumps(x, ensure_ascii=False)}\n" for x in dict.fromkeys(lines))


@dataclass
class BetaPack:
    markdown: str
    sha: str
    included: list[tuple[str, str]]   # (card, draft)
    omitted: list[str]                # cards with no draft yet
    removed: dict[str, int]           # draft -> working-note lines left out


def _plain(line: str) -> str:
    """A line for matching only: width and spacing variants folded."""
    return " ".join(unicodedata.normalize("NFKC", line).split())


def _is_working(line: str) -> bool:
    """A heading or bold line that is exactly one of the contract's titles,
    with the numbering or parenthetical a model may add."""
    m = _TITLE_LINE.match(_plain(line))
    if not m:
        return False
    title = re.sub(r"^\d+(?:\.\d+)*[.)]? +", "", (m.group(1) or m.group(2)).strip(" *_:"))
    title = re.sub(r" *\([^)]*\)$", "", title.strip(" *_:"))
    return title.lower() in _WORKING_TITLES


def _may_be_notes(line: str) -> bool:
    """Might this line title the working notes? It names them and is marked,
    a label, or too short to be a sentence."""
    plain = _plain(line)
    low = plain.lower()
    if not _SUSPECT.search(low):
        return False
    if low.strip(" .,;:!?") in _WORKING_TITLES | {"uncertainty"}:
        return True
    if _MARKED.match(plain):
        return True
    if re.match(r"(?:[a-z]+ ){0,3}[a-z]*(?:uncertaint|candidate)[a-z]*(?: [a-z]+){0,2} ?(?:\([^)]*\) ?)?[:—–-]", low):
        return True
    return len(low.split()) <= 8 and not re.search(r"[.!?]['\"”’]?$", low)


# What a manuscript line may look like. Listing the forms notes take failed, so
# this lists prose instead and refuses the rest.
_MARKUP = re.compile(r"^(?:[#>|=~`<+]|\*\*|__|\[(?!\[)|!(?!\[)|[-*•] |\d+[.)] )")
_ENDS = re.compile(r"(?:[.!?…\"”’'»—)\]]|[.!?,][*_]+)$")
# A label of up to three words, a longer one naming notes, a note word before a
# dash, or an editor's shout: none of these is a sentence.
_LABEL = re.compile(r"^(?:[\w'’#]+(?: [\w'’#]+){0,2} ?:(?: |$)"
                    r"|[^.!?:]{0,60}\b(?i:notes?|to ?do|fixme)\b[^.!?:]{0,60}:"
                    r"|(?i:notes?(?: to self)?|to ?do|reminder|idea|comment|aside|fixme) ?[-—–]"
                    r"|(?i:notes?|to ?do)[.]?$"
                    r"|(?:TODO|TK|FIXME|NB|XXX)\b)")
_STRONG = re.compile(r"(?i)\b(?:notes?|to ?do|fixme|tk)\b")
# Speech is excused only after he, she, they, I or we: note labels and change
# reports use the same verbs ("Added:", "I added:", "You asked:").
_SPOKE = "said|whispered|replied|answered|shouted|murmured|muttered|cried|yelled"
_SPEECH = re.compile(r"(?i)^(?:(?:then|and|but|so) )?"
                     rf"(?:(?:he|she|they) (?:{_SPOKE}|says|asked|asks|called|wrote|began)"
                     rf"|(?:I|we) (?:{_SPOKE}))\b[^.!?:]{{0,40}}:")


def _key(line: str) -> str:
    """A line or title as `beta_headings` matches it: without its markers,
    unless it is nothing but markers."""
    plain = _plain(line)
    return (plain.strip(" #*_:>-") or plain).casefold()  # "#" is a scene break


def _not_prose(lines: list[str], i: int) -> bool:
    """Is line `i` anything but manuscript prose or a scene break?"""
    plain = _plain(lines[i])
    if not plain or _THEMATIC.match(plain):
        return False
    under = lines[i + 1].strip() if i + 1 < len(lines) else ""
    if re.match(r"(?:=+|-+)$", under):      # a setext heading, or a break too close
        return True
    if _MARKUP.match(plain) or unicodedata.category(plain[0]).startswith("S"):
        return True
    # "Then she said:" before a line of speech, on the same line or the next.
    speech = _SPEECH.search(plain)
    if speech and not _STRONG.search(plain[:speech.end()]):
        rest = plain[speech.end():].strip() or next(
            (x.strip() for x in lines[i + 1:] if x.strip()), "")
        if rest[:1] in ('"', "“", "‘", "'", "—", "–", "«"):
            return False
    if _LABEL.match(re.sub(r"[*_]+", "", plain).lstrip("([{ ")):
        return True
    # Single emphasis, a leading wikilink or a short line must read as a sentence.
    if plain[0] in "*_[" or len(plain.split()) <= 8:
        return not _ENDS.search(plain)
    return False


def _split_notes(text: str, expected: bool, as_is: bool = False,
                 allowed: frozenset[str] = frozenset()) -> tuple[str, int]:
    """(manuscript, number of note lines removed). Before the notes the only
    section a draft may have unasked is its own `# Title`: any other may hold
    private notes under a name nobody anticipated."""
    lines = text.splitlines()
    first = next((i for i, x in enumerate(lines) if x.strip()), None)
    refused: list[str] = []
    notes_at = None
    for start, line in enumerate(lines):
        if not as_is and _is_working(line):
            notes_at = start
            break
        if allowed is not _ANY:
            if _key(line) in allowed:
                continue
            if not (start == first and re.match(r"# ", _plain(line))) and _not_prose(lines, start):
                refused.append(line.strip())
                continue
        if not as_is and _may_be_notes(line):
            raise ValueError(f"may be working notes, so neither shipped nor dropped: {line.strip()!r}")
    if refused:
        raise Refused(refused)
    if notes_at is None:
        if expected and not as_is:
            raise ValueError("a filled draft with neither working-notes heading; if it has "
                             "no notes, say `working_notes: none` in its frontmatter")
        return text, 0
    start = notes_at
    found = {title for title in _WORKING_TITLES
             for x in lines[start:] if _is_working(x) and title in _plain(x).lower()}
    if found != _WORKING_TITLES:
        raise ValueError("only one of the two working-notes headings is there, so the other "
                         "section may be under another name: " + repr(lines[start].strip()))
    item = False
    for line in lines[start + 1:]:
        stripped = line.strip()
        if not stripped or stripped.lower() in ("none", "(none)", "none."):
            continue
        if _is_working(line):
            item = False
        elif _NOTE_ITEM.match(stripped) and not _THEMATIC.match(stripped):
            item = True
        elif not (item and line[:1] in (" ", "\t")):
            raise ValueError("text follows the working notes that is not a note bullet: "
                             f"{stripped[:80]!r}")
    return "\n".join(lines[:start]), sum(1 for x in lines[start:] if x.strip())


def _allowed(value) -> frozenset[str]:
    """`beta_headings`: one entry or a list. A blank entry allows nothing."""
    values = value if isinstance(value, list) else [value]
    if any(isinstance(v, (dict, list)) for v in values):
        raise ValueError("a `beta_headings` entry is not one line of text: put it in quotes")
    return frozenset(k for v in values if isinstance(v, (str, int, float))
                     for k in [_key(str(v))] if k)


def reader_text(body: str, removed: list[int] | None = None,
                expected: bool = False, as_is: bool = False,
                allowed: frozenset[str] | None = None) -> str:
    """A draft as a reader should see it: the trailing working notes and
    comments removed, wikilinks flattened to their display text. A comment left
    open or anything that may or may not be notes is refused. `removed` gets
    the count of note lines taken out. `expected`: the dispatcher filled this
    draft, so it should carry notes. `as_is`: the writer says it carries none,
    so the words are not searched for. `allowed`: section titles the writer
    ships; None means the text is the writer's own and sections are not checked."""
    text = _COMMENT.sub("", body)
    if "%%" in text or "<!--" in text:
        raise ValueError("a comment is opened and never closed")
    if as_is and any(_is_working(x) for x in text.splitlines()):
        raise ValueError("`working_notes: none`, but a working-notes heading is there")
    if allowed is None:
        allowed = _ANY
    text, count = _split_notes(text, expected, as_is, allowed)
    if removed is not None:
        removed.append(count)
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
    refused: dict[str, list[str]] = {}
    removed: dict[str, int] = {}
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
            count: list[int] = []
            meta = vault.notes[draft].meta
            text = reader_text(vault.notes[draft].body, count,
                               # A refactor copy of a filled draft keeps its notes.
                               expected=meta.get("agent") == "body_fill" or (
                                   meta.get("agent") == "refactor" and bool(meta.get("pack_sha"))),
                               # Only the word: a blank value is None, not consent.
                               as_is=isinstance(meta.get("working_notes"), str)
                               and meta["working_notes"].lower() == "none",
                               allowed=_allowed(meta.get("beta_headings")))
            removed[draft] = count[0]
        except Refused as e:      # gather them all: one run, one round of edits
            refused[draft] = e.lines
            continue
        except ValueError as e:
            raise ValueError(f"draft {draft!r}: {e}") from e
        if not text:
            raise ValueError(f"draft {draft!r} has no reader-facing text")
        included.append((card.name, draft))
        chunks.append(text)
    if ambiguous:
        raise ValueError("more than one draft, name the one to ship with --pick:\n  "
                         + "\n  ".join(ambiguous))
    if refused:
        raise ValueError(
            "lines that may not be prose. Nothing was written. For each draft, move them out "
            "(or leave a blank line above a scene break), or, to ship them, paste this into "
            "its frontmatter (if it has `beta_headings` already, add the entries to that list):\n"
            + "".join(
                f"\ndraft {name!r}:\n{_allow_block(lines)}" for name, lines in refused.items()))
    unknown = sorted(set(picks) - used)
    if unknown:
        raise ValueError("--pick names no card's draft: " + ", ".join(unknown))
    if not chunks:
        raise ValueError("no drafts to render")
    parts = [f"# {title}"]
    if front.strip():
        count = []
        parts.append(reader_text(front, count))
        removed["Front Matter"] = count[0]
    parts.append("\n\n* * *\n\n".join(chunks))
    body = "\n\n".join(parts) + "\n"
    sha = _stamp(body)
    md = (f"---\ntype: beta_pack\nbeta_sha: {sha}\n---\n\n{body}\n"
          f"_Beta copy {sha}. Generated; edits here are not read back._\n")
    return BetaPack(md, sha, included, omitted, removed)
