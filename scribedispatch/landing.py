"""Artifact landing — the dispatcher's ONLY writes, and their whole discipline.

New files only (never overwrite: a human may have reworked what's there), in
exactly the designated dirs (`body/drafts/`, `reviews/<kind>/`). The
frontmatter is stamped here, deterministically — type, links, pack_sha,
runner, model, date — the agent supplies only the body. A review verdict the
agent failed to state parses as `issues`: fail toward the writer looking.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from . import DispatchError


def strip_frontmatter(body: str) -> str:
    """Agents are told not to emit frontmatter; if one does anyway, it does
    not get to stamp its own metadata."""
    if body.startswith("---\n"):
        end = body.find("\n---", 4)
        if end != -1:
            return body[end + 4:].lstrip("\n")
    return body


# Where the voicer's working notes start, however the model marked them.
# Unmarked, only a line that is nothing but the title counts: prose may begin
# with either word.
_TITLE = r"(?:\d+[.)]\s*)?(?:introduced candidates|uncertainties)"
WORKING = re.compile(rf"(?i)^\s*(?:(?:#{{1,6}}\s+|\*\*|__)\s*{_TITLE}\b"
                     rf"|{_TITLE}\s*(?:\([^)]*\))?\s*:?\s*$)")


def write_new(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as f:   # exclusive: no race
            f.write(text)
    except FileExistsError as e:
        raise DispatchError(f"refusing to overwrite existing file: {path}") from e
    return path


def land_draft(root: Path, card: str, contract: dict, body: str,
               pack_sha: str, runner: str, model: str | None,
               variant: int | None = None) -> Path:
    rel = str(contract.get("output_target") or f"body/drafts/{card} draft (dispatch).md").lstrip("/")
    if variant:
        # Variant fills (#1100) land side by side: the ` (vN)` name tag is
        # what policy reads back to plan per-variant reviews. Same pack_sha
        # receipt on every sibling — breadth from one frozen pack.
        p = Path(rel)
        rel = str(p.with_name(f"{p.stem} (v{variant}){p.suffix}"))
    fm = "\n".join([
        "---",
        "type: draft",
        f'card: "[[{card}]]"',
        f"pack_sha: {pack_sha}",
        "agent: body_fill",
        f"runner: {runner}",
        f"model: {model or 'default'}",
        *([f"variant: v{variant}"] if variant else []),
        f"generated: {date.today().isoformat()}",
        "---",
        "", "",
    ])
    return write_new(root / rel, fm + strip_frontmatter(body).strip() + "\n")


def parse_verdict(body: str) -> tuple[str, str]:
    """(verdict, rest-of-body). Missing/malformed verdict → issues."""
    lines = body.strip().splitlines()
    if lines and lines[0].strip().lower() in ("verdict: clean", "verdict: issues"):
        return lines[0].split(":", 1)[1].strip().lower(), "\n".join(lines[1:]).lstrip("\n")
    return "issues", body.strip()


def land_review(root: Path, card: str, kind: str, draft: str, body: str,
                pack_sha: str | None, runner: str, model: str | None) -> Path:
    verdict, rest = parse_verdict(strip_frontmatter(body))
    fm = "\n".join([
        "---",
        "type: review_report",
        f"kind: {kind}",
        f'target: "[[{card}]]"',
        f'draft: "[[{draft}]]"',
        f"pack_sha: {pack_sha or 'none'}",
        f"verdict: {verdict}",
        f"agent: review_{kind}",
        f"runner: {runner}",
        f"model: {model or 'default'}",
        f"generated: {date.today().isoformat()}",
        "---",
        "", "",
    ])
    path = root / "reviews" / kind / f"{draft} — {kind} review.md"
    return write_new(path, fm + rest.strip() + "\n")
