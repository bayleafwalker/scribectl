"""Codex runner, paragraph refactor and blind comparison — invented text only."""
from __future__ import annotations

import json
import random
import subprocess
from pathlib import Path

import pytest

from scribectl.core.vault import Vault
from scribedispatch import DispatchError, compare, engine, runner
from scribedispatch.cli import main
from scribedispatch.refactor import paragraphs

CARD = "Scene 01-01"
BODY = ("# Title\n\nFirst invented paragraph.\n\nSecond invented paragraph\nover two lines.\n\n"
        "## Introduced candidates\n\n- none\n")
CANDIDATE = "# T\n\nThe lamp guttered.\n\n## Introduced candidates\n- none\n"


@pytest.fixture
def env(scratch_root, scratch_project, monkeypatch, tmp_path):
    monkeypatch.setenv("SCRIBECTL_VAULT", str(scratch_root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fake = tmp_path / "fake"
    fake.mkdir()
    # The fixture card is deliberately blocked on this link; resolve it.
    (scratch_project / "world" / "canon" / "Lower Ashmarket.md").write_text(
        "---\ntype: canon_node\n---\n\n## Ratified facts\n_(none yet)_\n", encoding="utf-8")
    return scratch_project, fake


def hashes(root: Path) -> dict:
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def source(project: Path) -> Path:
    path = project / "body" / "drafts" / "Invented.md"
    path.write_text(f'---\ntype: draft\ncard: "[[{CARD}]]"\n---\n\n{BODY}', encoding="utf-8")
    return path


def test_refactor_lands_a_copy_and_leaves_the_source(env, capsys):
    project, fake = env
    path = source(project)
    original = path.read_bytes()
    (fake / "refactor.md").write_text("Second, revised.", encoding="utf-8")
    args = ["refactor", "--draft", "Invented", "--runner", "fake", "--fake-dir", str(fake)]
    assert main(args) == 0
    assert "  2  Second invented paragraph" in capsys.readouterr().out
    for _ in range(2):
        assert main(args + ["--paragraph", "2", "--constraint", "tighter: no lists"]) == 0
    assert path.read_bytes() == original
    text = path.with_name("Invented (refactor 1).md").read_text(encoding="utf-8")
    assert path.with_name("Invented (refactor 2).md").is_file()
    assert "First invented paragraph.\n\nSecond, revised.\n\n## Introduced" in text
    note = Vault.load(project).notes["Invented (refactor 1)"]
    assert note.type == "draft" and note.links("card") == [CARD]
    assert note.meta["constraints"] == ["tighter: no lists"]


@pytest.mark.parametrize("reply, extra", [
    ("One.\n\nTwo.", ["--paragraph", "1", "--constraint", "x"]),
    ("## Heading", ["--paragraph", "1", "--constraint", "x"]),
    ("Fine.", ["--paragraph", "9", "--constraint", "x"]),
    ("Fine.", ["--paragraph", "1"]),
])
def test_refactor_refusals_land_nothing(env, reply, extra):
    project, fake = env
    source(project)
    (fake / "refactor.md").write_text(reply, encoding="utf-8")
    before = hashes(project)
    assert main(["refactor", "--draft", "Invented", "--runner", "fake",
                 "--fake-dir", str(fake), *extra]) == 2
    assert hashes(project) == before


def arrangements(tmp_path: Path) -> Path:
    path = tmp_path / "arr.yaml"
    path.write_text(
        "arrangements:\n"
        "  - {name: direct, drafts: [{runner: fake, model: premium}]}\n"
        "  - name: broad\n"
        "    drafts: [{runner: fake, role: structure}, {runner: fake, role: voice}]\n"
        "    editor: {runner: fake}\n", encoding="utf-8")
    return path


def test_compare_is_blind_until_a_pick_and_keeps_everything(env, tmp_path, capsys):
    project, fake = env
    (fake / "body_fill.md").write_text(CANDIDATE, encoding="utf-8")
    out = project / "control" / "comparisons" / "c1"
    base = ["compare", "--id", "c1", "--fake-dir", str(fake)]
    assert main(base[:1] + ["run"] + base[1:] + ["--card", CARD, "--arrangements",
                                                 str(arrangements(tmp_path))]) == 0
    seen = [p for p in out.glob("*.md")]
    assert sorted(p.name for p in seen) == ["c1 A.md", "c1 B.md"]
    for p in seen:
        text = p.read_text(encoding="utf-8")
        assert "premium" not in text and "broad" not in text and "direct" not in text
    assert not list((out / "sealed").glob("*.md"))
    assert len(list((out / "sealed").glob("*.txt"))) == 4
    # A candidate is not a draft: the card is still unfilled and nothing is canon.
    state = engine.status(None)
    assert next(r for r in state["rows"] if r["name"] == CARD)["status"] == "ready_for_fill"
    capsys.readouterr()
    assert main(["compare", "reveal", "--id", "c1"]) == 2
    assert "premium" not in "".join(capsys.readouterr())
    canon = hashes(project / "world")
    assert main(["compare", "record", "--id", "c1", "--pick", "a", "--minutes", "9",
                 "--violation", "B=the lamp is banned"]) == 0
    assert main(["compare", "record", "--id", "c1", "--pick", "b", "--minutes", "1"]) == 2
    capsys.readouterr()
    assert main(["compare", "reveal", "--id", "c1"]) == 0
    report = capsys.readouterr().out
    assert "total: 4 call(s)" in report and "canon violation" in report
    assert hashes(project / "world") == canon
    assert main(["compare", "run", "--id", "c1", "--card", CARD, "--fake-dir", str(fake),
                 "--arrangements", str(arrangements(tmp_path))]) == 2


def test_compare_rejects_bad_shape_and_violating_pick(env, tmp_path):
    project, fake = env
    (fake / "body_fill.md").write_text("Prose without the required section.", encoding="utf-8")
    out = tmp_path / "cmp"
    assert main(["compare", "run", "--out", str(out), "--card", CARD, "--fake-dir", str(fake),
                 "--arrangements", str(arrangements(tmp_path))]) == 0
    key = json.loads((out / "sealed" / "key.json").read_text(encoding="utf-8"))
    assert all(c["rejected"] for c in key["candidates"].values())
    assert not list(out.glob("*.md"))
    with pytest.raises(DispatchError, match="not a readable"):
        compare.record(out, "A", 1, [])
    with pytest.raises(DispatchError, match="breaks canon"):
        key["candidates"]["A"]["rejected"] = None
        (out / "sealed" / "key.json").write_text(json.dumps(key), encoding="utf-8")
        compare.record(out, "A", 1, ["A=no"])
    compare.record(out, "none", 2, [])


def test_compare_records_a_provider_failure(env, tmp_path):
    project, fake = env
    out = tmp_path / "cmp"
    assert main(["compare", "run", "--out", str(out), "--card", CARD, "--fake-dir", str(fake),
                 "--arrangements", str(arrangements(tmp_path))]) == 0
    key = json.loads((out / "sealed" / "key.json").read_text(encoding="utf-8"))
    for c in key["candidates"].values():
        assert c["rejected"] and all(s["error"] for s in c["stages"])


def test_codex_runner_is_isolated_read_only_and_fails_loudly(monkeypatch, tmp_path):
    calls = {}

    def fake_run(cmd, **kw):
        calls["cmd"], calls["kw"] = cmd, kw
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(" drafted \n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "noise", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    with pytest.raises(DispatchError, match="model"):
        runner.make_runner("codex").generate("body_fill", "PROMPT")
    codex = runner.make_runner("codex", model="m1")
    monkeypatch.setenv("SCRIBE_DISPATCH_CODEX_HOME", str(tmp_path))
    with pytest.raises(DispatchError, match="codex login"):
        codex.generate("body_fill", "PROMPT")
    (tmp_path / "auth.json").write_text("{}", encoding="utf-8")
    assert codex.generate("body_fill", "PROMPT") == "drafted"
    cmd = calls["cmd"]
    assert cmd[cmd.index("--sandbox") + 1] == "read-only" and cmd[-1] == "-"
    assert cmd[cmd.index("--model") + 1] == "m1" and calls["kw"]["input"] == "PROMPT"
    assert not Path(calls["kw"]["cwd"]).exists()
    assert calls["kw"]["env"]["CODEX_HOME"] == str(tmp_path)

    for result, message in ((subprocess.CompletedProcess([], 1, "", "quota"), "quota"),
                            (subprocess.CompletedProcess([], 0, "", ""), "nothing")):
        monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: result)
        with pytest.raises(DispatchError, match=message):
            codex.generate("body_fill", "PROMPT")


def test_compare_refuses_an_unfillable_card(env, tmp_path):
    project, fake = env
    (project / "world" / "canon" / "Lower Ashmarket.md").unlink()
    out = tmp_path / "cmp"
    assert main(["compare", "run", "--out", str(out), "--card", CARD, "--fake-dir", str(fake),
                 "--arrangements", str(arrangements(tmp_path))]) == 2
    assert not out.exists()


def test_refactor_copies_get_their_own_reviews(env, capsys):
    project, fake = env
    source(project)
    (fake / "review_canon.md").write_text("verdict: clean\n", encoding="utf-8")
    (fake / "review_voice.md").write_text("verdict: clean\n", encoding="utf-8")
    (fake / "refactor.md").write_text("Revised.", encoding="utf-8")
    fk = ["--runner", "fake", "--fake-dir", str(fake)]
    assert main(["run", *fk]) == 0
    assert main(["refactor", "--draft", "Invented", "--paragraph", "1",
                 "--constraint", "x", *fk]) == 0
    capsys.readouterr()
    assert main(["plan", *fk]) == 0
    out = capsys.readouterr().out
    assert out.count("Invented (refactor 1)") == 2 and "fully reviewed" not in out


def test_compare_survives_a_crashing_backend(env, tmp_path, monkeypatch):
    project, fake = env
    def boom(self, skill, prompt):
        raise AttributeError("content is null")
    monkeypatch.setattr(runner.FakeRunner, "generate", boom)
    out = tmp_path / "cmp"
    assert main(["compare", "run", "--out", str(out), "--card", CARD, "--fake-dir", str(fake),
                 "--arrangements", str(arrangements(tmp_path))]) == 0
    key = json.loads((out / "sealed" / "key.json").read_text(encoding="utf-8"))
    assert all("content is null" in s["error"]
               for c in key["candidates"].values() for s in c["stages"])


@pytest.mark.parametrize("route", ["{runner: claude, temperature: 1}", "{runner: codex}"])
def test_compare_refuses_misleading_routes(tmp_path, route):
    path = tmp_path / "a.yaml"
    path.write_text(f"arrangements:\n  - {{name: a, drafts: [{route}]}}\n"
                    "  - {name: b, drafts: [{runner: fake}]}\n", encoding="utf-8")
    with pytest.raises(DispatchError):
        compare.load_arrangements(path)


def test_prose_beginning_with_a_working_word_is_still_a_paragraph():
    body = "One.\n\nUncertainties plagued her.\n\nThree.\n\n## 2. Introduced candidates\n\n- x\n"
    assert len(paragraphs(body)) == 3
    assert len(paragraphs("One.\n\nUncertainties (none)\n\n- x\n")) == 1
