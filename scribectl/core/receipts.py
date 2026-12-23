"""Receipts: what a cold session needs to continue, read from the vault alone.

For every draft: its card, the frozen pack it cites, whether that pack still
verifies and whether canon has moved since. Plus the sync hazards that would
make any of it untrustworthy. Read-only.
"""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from .contextpack import build_pack
from .project import card_artifacts, ledger_links
from .vault import DERIVED_TYPES, Vault, _parse

SCHEMA = "scribectl.receipts/v1"
EXPORT_SCHEMA = "scribectl.export/v1"
SINGLETONS = ("ratification_log", "ratification_inbox", "voice_canon", "world_seed", "timeline")
_SHA_LINE = re.compile(r"`pack-sha: ([0-9a-f]{12})`\n\n")
_GENERATED = re.compile(r"^_Generated .*$|^`pack-sha: .*\n\n", re.MULTILINE)


def pack_verifies(text: str, sha: str) -> bool:
    m = _SHA_LINE.search(text)
    if not m or m.group(1) != sha:
        return False
    stripped = text[:m.start()] + text[m.end():]
    return hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:12] == sha


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hazards(root: Path) -> list[str]:
    """Things livesync can leave behind that the loader would otherwise resolve
    silently: one name in two folders, two ledgers, conflict copies, half files."""
    out: list[str] = []
    stems: dict[str, list[str]] = {}
    singles: dict[str, list[str]] = {}
    for p in sorted(root.rglob("*.md")):
        rel = str(p.relative_to(root))
        if re.search(r"sync-conflict|conflicted|\(conflict", p.stem, re.IGNORECASE):
            out.append(f"conflict copy: {rel}")
        try:
            note = _parse(p)
            kind = note.type
        except Exception as e:
            out.append(f"unreadable note: {rel} ({type(e).__name__})")
            continue
        raw = p.read_text(encoding="utf-8")
        if raw.startswith("---") and raw.find("\n---", 3) == -1:
            out.append(f"unterminated frontmatter (partial write?): {rel}")
        if not raw.strip():
            out.append(f"empty note (partial sync?): {rel}")
        if p.name != "AGENTS.md" and kind not in DERIVED_TYPES:
            stems.setdefault(p.stem, []).append(rel)
        if kind in SINGLETONS:
            singles.setdefault(kind, []).append(rel)
    out += [f"name used twice, links are ambiguous: {', '.join(v)}"
            for v in stems.values() if len(v) > 1]
    out += [f"more than one {t}: {', '.join(v)}" for t, v in singles.items() if len(v) > 1]
    return out


def export_files(root: Path) -> list[dict]:
    """Every project file with its bytes and hash — drafts, packs, reviews,
    ledger, canon, comparisons — so the project can be rebuilt from the export.
    App and VCS dot-directories and regenerable renders are left out."""
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if (not p.is_file() or any(part.startswith(".") and part != ".gitkeep"
                                   for part in rel.parts)
                or rel.parts[:2] == ("control", "renders")):
            continue
        data = p.read_bytes()
        try:
            encoding, content = "utf-8", data.decode("utf-8")
        except UnicodeDecodeError:
            encoding, content = "base64", base64.b64encode(data).decode("ascii")
        out.append({"path": rel.as_posix(), "sha256": hashlib.sha256(data).hexdigest(),
                    "encoding": encoding, "content": content})
    return out


def receipts(vault: Vault, ts, pack_output: Path, only_card: str | None = None) -> list[dict]:
    rows: list[dict] = []
    ledger = ledger_links(vault)
    for card in sorted(vault.by_type(ts.card_type), key=lambda c: c.name):
        if only_card and card.name != only_card:
            continue
        art = card_artifacts(vault, card.name)
        current = None
        for name in art["drafts"]:
            note = vault.notes[name]
            sha = str(note.meta.get("pack_sha") or "")
            row = {"card": card.name, "draft": name,
                   "draft_path": str(note.path.relative_to(vault.root)),
                   "draft_sha256": _file_sha(note.path),
                   "pack_sha": sha or None, "pack_path": None,
                   "runner": note.meta.get("runner"), "model": note.meta.get("model"),
                   "reviews": [r for r in art["reviews"] if r["draft"] == name],
                   "canon_changed_since": None,
                   # Sweep receipts cite the review that proposed the fact.
                   "cited_in_ledger": name in ledger or any(
                       r["name"] in ledger for r in art["reviews"] if r["draft"] == name)}
            hits = sorted(pack_output.glob(f"*-{sha}-context.md")) if sha and pack_output.is_dir() else []
            if not sha:
                row["pack"] = "not recorded"
            elif not hits:
                row["pack"] = "missing"
            else:
                text = hits[0].read_text(encoding="utf-8")
                row["pack_path"] = (str(hits[0].relative_to(vault.root))
                                    if hits[0].is_relative_to(vault.root) else str(hits[0]))
                if not pack_verifies(text, sha):
                    row["pack"] = "altered"
                else:
                    row["pack"] = "verified"
                    if current is None:
                        current = _GENERATED.sub("", build_pack(vault, card.name, ts).markdown)
                    row["canon_changed_since"] = _GENERATED.sub("", text) != current
            rows.append(row)
    return rows
