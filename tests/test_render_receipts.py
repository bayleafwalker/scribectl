"""Beta render-out, receipts, effort and sweep sync safety — on fixture copies."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scribedispatch.policy import plan
from scribectl import cli
from scribectl.core.vault import Vault

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CARD = "Scene 01-01"


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "ff"
    shutil.copytree(FIXTURES / "fertile-flames", root)
    monkeypatch.setenv("SCRIBECTL_VAULT", str(root))
    monkeypatch.chdir(tmp_path)
    return root


def run(capsys, *argv) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def draft(root: Path, name: str, body: str, sha: str = "") -> Path:
    path = root / "body" / "drafts" / f"{name}.md"
    path.write_text(f'---\ntype: draft\ncard: "[[{CARD}]]"\n'
                    + (f"pack_sha: {sha}\n" if sha else "")
                    + f"---\n\n{body}\n", encoding="utf-8")
    return path


def freeze(capsys, root: Path) -> tuple[str, Path]:
    code, out, _ = run(capsys, "pack", CARD)
    assert code == 0
    path = next((root / "control" / "context-packs").glob("*-context.md"))
    return path.name.split("-context")[0].rsplit("-", 1)[1], path


def snapshot(root: Path) -> dict:
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_beta_strips_working_notes_and_is_stable(project, capsys):
    draft(project, "Invented", "# One\n\nThe lamp in [[Mara Vey|her]] hand. %% private %%\n\n"
          "## Introduced candidates\n\n- a secret guild\n\n## Uncertainties\n\n- none")
    (project / "body" / "Front Matter.md").write_text("For invented readers.\n", encoding="utf-8")
    before = snapshot(project)
    assert run(capsys, "beta")[0] == 0
    out = project / "control" / "renders" / "Fertile Flames (beta pack).md"
    text = out.read_text(encoding="utf-8")
    assert "The lamp in her hand." in text and "For invented readers." in text
    for leaked in ("secret guild", "private", "Uncertainties", "[["):
        assert leaked not in text
    assert run(capsys, "beta")[0] == 0 and out.read_text(encoding="utf-8") == text
    assert {p: b for p, b in snapshot(project).items() if p != out} == before
    assert out.stem not in Vault.load(project).notes


def test_beta_never_chooses_between_drafts(project, capsys):
    draft(project, "Invented", "First.")
    draft(project, "Invented (v2)", "Second.")
    code, _, err = run(capsys, "beta")
    assert code != 0 and "--pick" in err
    assert not (project / "control" / "renders").exists()
    assert run(capsys, "beta", "--pick", "Invented (v2)")[0] == 0
    code, _, err = run(capsys, "beta", "--pick", "Invented", "--pick", "Nope")
    assert code != 0 and "Nope" in err


def test_beta_refuses_to_overwrite_a_human_note(project, capsys):
    draft(project, "Invented", "First.")
    note = project / "mine.md"
    note.write_text("my own words\n", encoding="utf-8")
    assert run(capsys, "beta", "--out", str(note))[0] != 0
    assert note.read_text(encoding="utf-8") == "my own words\n"


def test_receipts_cold_resume_and_altered_pack(project, capsys):
    sha, pack = freeze(capsys, project)
    draft(project, "Invented", "Prose.", sha)
    before = snapshot(project)
    code, out, _ = run(capsys, "receipts", "--json")
    data = json.loads(out)
    assert code == 0 and data["schema"] == "scribectl.receipts/v1" and not data["hazards"]
    [row] = data["drafts"]
    assert row["pack"] == "verified" and row["canon_changed_since"] is False
    assert project / row["pack_path"] == pack
    assert snapshot(project) == before

    node = project / "world" / "canon" / "The Mist.md"
    node.write_text(node.read_text(encoding="utf-8").replace(
        "## Ratified facts", "## Ratified facts\n\n- The Mist hums."), encoding="utf-8")
    assert json.loads(run(capsys, "receipts", "--json")[1])["drafts"][0]["canon_changed_since"]

    pack.write_text(pack.read_text(encoding="utf-8")[:-40], encoding="utf-8")  # partial sync
    code, out, _ = run(capsys, "receipts")
    assert code == 1 and "altered" in out
    pack.unlink()
    code, out, _ = run(capsys, "receipts")
    assert code == 1 and "missing" in out


def test_receipts_reports_sync_hazards(project, capsys):
    ledger = project / "control" / "ratification" / "Ratification Log.md"
    shutil.copy(ledger, ledger.with_name("Ratification Log.sync-conflict-1.md"))
    (project / "body" / "drafts" / "half.md").write_text("---\ntype: dra", encoding="utf-8")
    (project / "body" / "drafts" / "Mara Vey.md").write_text("x\n", encoding="utf-8")
    code, out, _ = run(capsys, "receipts")
    assert code == 1
    for expected in ("conflict copy", "more than one ratification_log",
                     "unterminated frontmatter", "name used twice"):
        assert expected in out


def inbox(root: Path) -> Path:
    path = root / "control" / "ratification" / "Inbox.md"
    path.write_text('---\ntype: ratification_inbox\n---\n\n- [x] "The Mist hums." → [[The Mist]]\n',
                    encoding="utf-8")
    return path


def test_sweep_refuses_ambiguous_target(project, capsys):
    path = inbox(project)
    node = project / "world" / "canon" / "The Mist.md"
    copy = project / "body" / "The Mist.md"
    shutil.copy(node, copy)
    before = (node.read_bytes(), copy.read_bytes(), path.read_bytes())
    code, _, err = run(capsys, "ratify", "--sweep")
    assert code == 0 and "names 2 files" in err
    assert (node.read_bytes(), copy.read_bytes(), path.read_bytes()) == before


def test_sweep_does_not_overwrite_a_concurrent_edit(project, capsys, monkeypatch):
    inbox(project)
    node = project / "world" / "canon" / "The Mist.md"
    real = cli.append_bullets

    def racing(text, section, bullets):
        node.write_text(text + "\nsynced from the other device\n", encoding="utf-8")
        return real(text, section, bullets)

    monkeypatch.setattr(cli, "append_bullets", racing)
    code, _, err = run(capsys, "ratify", "--sweep")
    assert code != 0 and "changed during the sweep" in err
    assert "synced from the other device" in node.read_text(encoding="utf-8")
    assert "The Mist hums." not in node.read_text(encoding="utf-8")


def test_effort_appends_only(project, capsys):
    assert run(capsys, "effort", CARD, "--minutes", "12", "--outcome", "reworked")[0] == 0
    assert run(capsys, "effort", CARD, "--minutes", "3", "--outcome", "kept",
               "--note", "two\nlines")[0] == 0
    data = json.loads(run(capsys, "receipts", "--json")[1])
    assert len(data["review_effort"]) == 2 and data["review_effort"][1].endswith("two lines")
    assert run(capsys, "effort", "Nope", "--minutes", "1", "--outcome", "kept")[0] != 0


@pytest.mark.parametrize("heading", ["### Introduced candidates", "# Introduced candidates",
                                     "**Introduced candidates**", " ## Uncertainties",
                                     "## Uncertainties (none)", "## 2.1 Uncertainties",
                                     "## Introduced \u00a0candidates", "__Uncertainties__:",
                                     "**Uncertainties (3)**", "## 2. Introduced candidates"])
def test_beta_drops_working_notes_however_marked(project, capsys, heading):
    draft(project, "Invented", f"Prose [[Mara Vey#Arc]] ![[map.png]].\n\n{heading}\n\n- a guild\n\n"
          "## Introduced candidates\n- none\n\n## Uncertainties\n- none")
    assert run(capsys, "beta")[0] == 0
    text = next((project / "control" / "renders").glob("*.md")).read_text(encoding="utf-8")
    assert "guild" not in text and "Arc" not in text and "map" not in text
    assert "Prose Mara Vey" in text


@pytest.mark.parametrize("body", [
    "Prose. %% open", "Prose.\n\nIntroduced candidates:\n- x",
    "Prose.\n\n**Uncertainties:** SECRET", "Prose.\n\nUncertainties: SECRET",
    "Prose.\n\n- **Uncertainties:** SECRET", "Prose.\n\nUncertainty (minor): SECRET",
    "Prose.\n\n## Uncertainties of the Crown\n\nMore prose.",
    "Prose.\n\n**Uncertainties plagued her.**\n\nMore prose.",
    "Prose.\n\n## Uncertainties\n- a\n\n## Notes on choices\nSECRET",
    # drifted or unmarked titles: neither shipped nor silently dropped
    *[f"Prose.\n\n{t}\n\n- SECRET" for t in (
        "## Uncertainty", "**Uncertainty**", "## Introduced candidate", "## Candidates",
        "## Areas of uncertainty", "## Candidates introduced", "## Uncertainties and choices",
        "- **Uncertainties**", "Uncertainties — see", "Uncertainties：see", "• Uncertainties: x",
        "| Uncertainties |", "<h2>Uncertainties</h2>", "Uncertainties\n---")],
    "Prose.\n\n## Candidates\n- SECRET\n\n## Uncertainties\n- none",
    # anything but bullets after the notes may be the manuscript going on
    *[f"Prose.\n\n## Uncertainties\n- a\n\n{t}\n\nMore prose." for t in (
        "* * *", "---", "**The Ford**", "### The Ford", "She crossed.")],
])
def test_beta_refuses_what_it_cannot_clean(project, capsys, body):
    draft(project, "Invented", body)
    assert run(capsys, "beta")[0] != 0
    assert not (project / "control" / "renders").exists()


@pytest.mark.parametrize("heading", ["## 3 Uncertainties", "## Introduced candidates ##"])
def test_beta_drops_more_marks(project, capsys, heading):
    draft(project, "Invented", f"Uncertainties plagued her for days.\n\n{heading}\n\n- SECRET\n\n## Introduced candidates\n- x\n\n## Uncertainties\n- y")
    assert run(capsys, "beta")[0] == 0
    text = next((project / "control" / "renders").glob("*.md")).read_text(encoding="utf-8")
    assert "SECRET" not in text and "plagued her" in text


@pytest.mark.parametrize("prose", ["Uncertainty gnawed at her all night.",
                                   "The candidates for mayor stood in the rain and waited."])
def test_beta_keeps_prose_that_only_mentions_the_words(project, capsys, prose):
    draft(project, "Invented", f"{prose}\n\n* * *\n\nShe left.\n\n## Introduced candidates\n\n- a guild\n"
          "  with a hall\n\n## Uncertainties\n\n- none")
    code, out, _ = run(capsys, "beta")
    assert code == 0 and "working-note lines left out" in out
    text = next((project / "control" / "renders").glob("*.md")).read_text(encoding="utf-8")
    assert prose in text and "She left." in text and "guild" not in text and "hall" not in text


@pytest.mark.parametrize("body", [
    "Prose.\n\n## Introduced names\n- SECRET\n\n## Uncertainties\n- none",
    "Prose.\n\n## Notes\n- SECRET\n\n## Uncertainties\n- none",
    "Prose.\n\nUncertainties.\n\n- SECRET",
])
def test_beta_refuses_a_drifted_second_section(project, capsys, body):
    draft(project, "Invented", body)
    assert run(capsys, "beta")[0] != 0
    assert not (project / "control" / "renders").exists()


def test_beta_wants_notes_on_a_filled_draft_unless_the_writer_says_none(project, capsys):
    path = draft(project, "Invented", "The candidate waited.\n\n## Working notes\n- x")
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", "---\nagent: body_fill\n", 1),
                    encoding="utf-8")
    assert run(capsys, "beta")[0] != 0
    draft(project, "Invented", "# The Last Candidate\n\nShe waited.")
    assert run(capsys, "beta")[0] != 0
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", "---\nworking_notes: none\n", 1),
                    encoding="utf-8")
    assert run(capsys, "beta")[0] == 0
    assert "The Last Candidate" in next((project / "control" / "renders").glob("*.md")).read_text(encoding="utf-8")


@pytest.mark.parametrize("front,body", [
    ("working_notes:", "Prose.\n\n## Introduced candidates\n- SECRET\n\n## Uncertainties\n- none"),
    ("working_notes: null", "Prose.\n\n## Introduced candidates\n- SECRET\n\n## Uncertainties\n- none"),
    ("working_notes: none", "Prose.\n\n## Introduced candidates\n- SECRET\n\n## Uncertainties\n- none"),
    ("agent: refactor\npack_sha: abc123", "Prose.\n\n## Introduced names\n- SECRET\n\n## Open questions\n- x"),
])
def test_beta_never_takes_a_blank_or_contradicted_consent(project, capsys, front, body):
    path = draft(project, "Invented", body)
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", f"---\n{front}\n", 1),
                    encoding="utf-8")
    code = run(capsys, "beta")[0]
    renders = list((project / "control" / "renders").glob("*.md"))
    text = renders[0].read_text(encoding="utf-8") if renders else ""
    assert "SECRET" not in text
    assert code != 0 or front.startswith("working_notes:") and front != "working_notes: none"


NOTES = "\n\n## Introduced candidates\n- none\n\n## Uncertainties\n- none"


@pytest.mark.parametrize("section", [
    "## Notes\n- SECRET", "## Private\nSECRET", "**Reminders**\n\nSECRET", "> [!note] mine\n> SECRET",
    "Todo\n----\nSECRET", "Todo\n===\nSECRET", "TODO:\n- SECRET", "<h3>Plot</h3>\nSECRET",
    "# Second title\nSECRET",
    "**Notes:** SECRET", "**Notes** - SECRET", "**Notes** (private)", "***Notes***", "*Notes*",
    "==Notes==", "Notes:\n\nSECRET.", "Notes\n- SECRET", "Things I still want to check before the end:\n- SECRET",
    "> ## Notes\nSECRET", "> **Notes**\nSECRET", "- **Notes**", "> > [!note]\n> > SECRET",
    "- [ ] SECRET", "<details><summary>x</summary>SECRET</details>", "<b>Notes</b>", "[^1]: SECRET",
    "```\nSECRET\n```", "| SECRET |", "#Notes\nSECRET", "Todo\n-\nSECRET", "Note: the SECRET is out.",
    "Working notes: the SECRET is out.", "Editor's note: SECRET stays.", "Continuity: SECRET stays.",
    "(Note: SECRET stays.)", "TODO check the SECRET", "Note to self - SECRET stays.", "POV: SECRET.",
    "Open question: who has the SECRET?", "*Continuity:* the SECRET holds.", "(TODO check the SECRET.)",
    "Notes for the next draft of this chapter: SECRET.", "→ the SECRET holds.", "☐ the SECRET holds.",
    "TK the SECRET goes here.", "NOTES.\n\nThe SECRET holds.",
    'Cut lines:\n"The SECRET."', 'Alternate ending:\n"The SECRET."', "Continuity:\n– The SECRET holds.",
    "Questions:\n— Does the SECRET hold?",
    'Added: "The SECRET."', 'Repeated phrases: "the SECRET"', 'Beta reader asked: "SECRET?"',
    "Added:\n— The SECRET holds.", 'Lines added:\n"The SECRET."', "Questions asked:\n— SECRET?",
    "I added:\n— The SECRET.", 'I added: "The SECRET."', 'I added two lines here:\n"The SECRET."', "We added:\n– The SECRET.",
    'I repeated: "the SECRET"', 'You asked: "SECRET?"',
])
@pytest.mark.parametrize("tail,front", [(NOTES, ""), ("", ""), ("", "working_notes: none")])
def test_beta_stops_at_an_unknown_section_and_names_it(project, capsys, section, tail, front):
    path = draft(project, "Invented", f"# One\n\nProse.\n\n{section}{tail}")
    if front:
        path.write_text(path.read_text(encoding="utf-8").replace("---\n", f"---\n{front}\n", 1),
                        encoding="utf-8")
    code, _, err = run(capsys, "beta")
    assert code != 0 and "may not be prose" in err.replace("\n", " ") or "working notes" in err
    assert not (project / "control" / "renders").exists()


def test_beta_ships_ordinary_prose(project, capsys):
    prose = ("# One\n\n\"Yes,\" she said.\n\n— Never, he said, and the lamp went out—\n\n"
             "*She was gone.*\n\nOne thing was certain: the tide would not wait.\n\n"
             "Then she said:\n\"Wait.\"\n\nHe said: \"Go.\"\n\nShe whispered: “Run.”\n\nPrivate Harlan — the tall one — spoke first.\n\n"
             "Remember the summer we had — the long one.\n\nIdeas came to him slowly: none were good.\n\n"
             "[[Mara Vey|Mara]] waited.\n\n* * *\n\nShe **never** came back.\n\n---\n\nThe end.")
    draft(project, "Invented", prose + NOTES)
    code, _, err = run(capsys, "beta")
    assert code == 0, err


@pytest.mark.parametrize("entry,line", [("1984", "## 1984"), ("[1]", "## 1"), ("['CLOSED']", "**CLOSED**")])
def test_beta_headings_accepts_numbers_and_marked_lines(project, capsys, entry, line):
    path = draft(project, "Invented", f"Prose.\n\n{line}\n\nMore." + NOTES)
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", f"---\nbeta_headings: {entry}\n", 1),
                    encoding="utf-8")
    assert run(capsys, "beta")[0] == 0


def test_beta_names_an_entry_that_needs_quotes(project, capsys):
    path = draft(project, "Invented", "Prose.\n\nHe knew: the tide had turned." + NOTES)
    path.write_text(path.read_text(encoding="utf-8").replace(
        "---\n", "---\nbeta_headings:\n  - He knew: the tide had turned.\n", 1), encoding="utf-8")
    code, _, err = run(capsys, "beta")
    assert code != 0 and "quotes" in err


def test_beta_prints_frontmatter_that_allows_every_refused_line(project, capsys):
    body = 'Prose.\n\n## The Ford\n\nMore.\n\n## Nightfall: the "camp"\n\nEnd.'
    path = draft(project, "Invented", body)
    code, _, err = run(capsys, "beta")
    assert code != 0 and "Invented" in err
    block = err[err.index("beta_headings:"):].rstrip() + "\n"
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", "---\n" + block, 1), encoding="utf-8")
    assert run(capsys, "beta")[0] == 0


@pytest.mark.parametrize("marker", ["#", "##", "--"])
def test_beta_allows_a_line_that_is_only_markers(project, capsys, marker):
    path = draft(project, "Invented", f"Prose.\n\n{marker}\n\nMore." + NOTES)
    path.write_text(path.read_text(encoding="utf-8").replace(
        "---\n", f"---\nbeta_headings: ['{marker}']\n", 1), encoding="utf-8")
    assert run(capsys, "beta")[0] == 0


def test_beta_ships_the_sections_the_writer_allows(project, capsys):
    path = draft(project, "Invented", "# One\n\nProse.\n\n## The Ford\n\nMore." + NOTES)
    assert run(capsys, "beta")[0] != 0
    path.write_text(path.read_text(encoding="utf-8").replace(
        "---\n", "---\nbeta_headings: [The Ford]\n", 1), encoding="utf-8")
    assert run(capsys, "beta")[0] == 0
    assert "## The Ford" in next((project / "control" / "renders").glob("*.md")).read_text(encoding="utf-8")


def test_effort_never_joins_a_hand_written_line(project, capsys):
    args = ("effort", CARD, "--minutes", "1", "--outcome", "kept")
    assert run(capsys, *args)[0] == 0
    path = project / "control" / "effort" / "Review effort.md"
    path.write_text(path.read_text(encoding="utf-8") + "my own line", encoding="utf-8")
    assert run(capsys, *args)[0] == 0
    assert "my own line\n- " in path.read_text(encoding="utf-8")


def test_beta_refuses_two_drafts_with_one_name(project, capsys):
    draft(project, "Invented", "One version.")
    first = next(project.rglob("Invented.md"))
    other = first.parent / "old" / first.name
    other.parent.mkdir()
    other.write_text(first.read_text(encoding="utf-8").replace("One", "Another"), encoding="utf-8")
    code, *_ = run(capsys, "beta")
    assert code != 0 and not (project / "control" / "renders").exists()


def test_beta_ignores_prose_links_and_keeps_human_edits(project, capsys):
    other = project / "structure" / "scenes" / "Scene 01-02.md"
    other.write_text("---\ntype: scene_card\nbook: 1\nchapter: 1\nscene: 2\n---\n\n# Two\n",
                     encoding="utf-8")
    draft(project, "Invented", "Once, see [[Scene 01-02|later]].")
    code, out, _ = run(capsys, "beta")
    assert code == 0 and "left out: Scene 01-02" in out
    render = next((project / "control" / "renders").glob("*.md"))
    render.write_text(render.read_text(encoding="utf-8") + "reader note\n", encoding="utf-8")
    assert run(capsys, "beta")[0] != 0 and "reader note" in render.read_text(encoding="utf-8")


def test_export_rebuilds_the_project(project, capsys, tmp_path):
    sha, _ = freeze(capsys, project)
    draft(project, "Invented", "Prose.", sha)
    (project / "reviews" / "canon" / "Invented review.md").write_text(
        f'---\ntype: review_report\nkind: canon\ntarget: "[[{CARD}]]"\n'
        'draft: "[[Invented]]"\nverdict: clean\n---\n', encoding="utf-8")
    ledger = project / "control" / "ratification" / "Ratification Log.md"
    ledger.write_text(ledger.read_text(encoding="utf-8")
                      + "\n- x (via [[Invented review]])\n", encoding="utf-8")
    bundle = tmp_path / "export.json"
    assert run(capsys, "receipts", "--export", str(bundle))[0] == 0
    assert run(capsys, "receipts", "--export", str(bundle))[0] != 0
    assert run(capsys, "receipts", "--export", str(project / "x.json"))[0] != 0
    data = json.loads(bundle.read_text(encoding="utf-8"))
    assert data["receipts"]["drafts"][0]["cited_in_ledger"]
    rebuilt = tmp_path / "rebuilt"
    for f in data["files"]:
        path = rebuilt / f["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        assert f["encoding"] == "utf-8"
        path.write_bytes(f["content"].encode("utf-8"))
    original = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}
    assert {p.relative_to(rebuilt): p.read_bytes()
            for p in rebuilt.rglob("*") if p.is_file()} == original


def test_draftless_review_counts_only_for_a_single_draft():
    def kinds_wanted(drafts):
        row = {"type": "scene_card", "name": "C", "status": "has_draft", "drafts": drafts,
               "reviews": [{"name": "r", "kind": "canon", "draft": "", "verdict": ""}]}
        state = {"project": {"root": "/invented", "card_type": "scene_card"}, "rows": [row]}
        return [(d.draft, d.kind) for d in plan(state, {})[0]]

    assert kinds_wanted(["D"]) == [("D", "voice")]
    assert ("D (v1)", "canon") in kinds_wanted(["D (v1)", "D (v2)"])
