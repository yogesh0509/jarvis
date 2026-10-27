"""Tests for tools/hygiene.py's rules and the tools/hooks/post_edit.py hook."""

import io
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "hooks"))

import hygiene  # noqa: E402
import post_edit  # noqa: E402

HOOK = ROOT / "tools" / "hooks" / "post_edit.py"
BLOCK = "# a\n" * 9 + "x = 1\n"
LONG_SENTENCE = "This exact sentence has plenty of words in it and then a few more words."


@pytest.fixture
def pyfile(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "tools").mkdir(parents=True)
    (root / "tools" / "hygiene_baseline.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(hygiene, "ROOT", root)
    monkeypatch.setattr(hygiene, "BASELINE_PATH", root / "tools" / "hygiene_baseline.json")

    def make(text, name="mod.py"):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text, encoding="utf-8", newline="\n")
        return p

    make.root = root
    return make


def test_clean_file_passes(pyfile):
    assert hygiene.check_py(pyfile('"""One line."""\n\n# short why\nx = 1\n')) == []


def test_long_comment_block_is_flagged(pyfile):
    v = hygiene.check_py(pyfile("# a\n" * 6 + "x = 1\n"))
    assert len(v) == 1 and "comment block" in v[0]


def test_long_comment_line_is_flagged(pyfile):
    assert "over 100 chars" in hygiene.check_py(pyfile("# " + "x" * 120 + "\nx = 1\n"))[0]


def test_long_inline_comment_is_flagged(pyfile):
    assert "inline comment over 100" in hygiene.check_py(pyfile("x = 1  # " + "w" * 120 + "\n"))[0]


def test_pragma_comments_do_not_count(pyfile):
    assert hygiene.check_py(pyfile("# noqa: E402\n# type: ignore\n# a\nx = 1\n")) == []


def test_real_pragmas_are_exempt_even_in_bulk(pyfile):
    pragmas = ["noqa: E402", "noqa", "type: ignore[attr-defined]", "pragma: no cover", "pragma: no branch",
               "fmt: off", "ruff: noqa", "pylint: disable=x", "pyright: ignore", "mypy: ignore-errors", "isort: skip"]
    src = "#!/usr/bin/env python\n# -*- coding: utf-8 -*-\n" + "".join(f"# {p}\n" for p in pragmas) + "x = 1\n"
    assert hygiene.check_py(pyfile(src)) == []


@pytest.mark.parametrize("lead", ["pragma: ", "pragmatic: ", "noqa-ish story ", "type: ", "noqa story "])
def test_lookalike_pragmas_are_prose(pyfile, lead):
    assert any("comment block" in m for m in hygiene.check_py(pyfile(f"# {lead}word\n" * 6 + "x = 1\n")))


def test_overlong_pragma_is_not_exempt(pyfile):
    assert "over 100 chars" in hygiene.check_py(pyfile("# noqa: E402 " + "x" * 100 + "\nx = 1\n"))[0]


def test_pragma_line_does_not_split_a_comment_block(pyfile):
    v = hygiene.check_py(pyfile("# a\n" * 4 + "# noqa: E402\n" + "# a\n" * 4 + "x = 1\n"))
    assert any("comment block of 8 lines" in m for m in v)


def test_long_docstring_is_flagged(pyfile):
    body = "\n".join(f"line {i}" for i in range(15))
    assert "docstring" in hygiene.check_py(pyfile(f'def f():\n    """\n{body}\n    """\n'))[0]


def test_bare_string_statements_are_flagged(pyfile):
    for src in ('"""Doc."""\n"""notes ' + "x" * 300 + '"""\n', "x = 1\n'dead code'\n",
                'def f():\n    """Doc."""\n    "second string"\n    return 1\n'):
        assert any("bare string" in m for m in hygiene.check_py(pyfile(src))), src


def test_data_and_prompt_strings_are_not_flagged(pyfile):
    src = '"""Doc."""\nPROMPT = """' + "word " * 200 + '"""\nPOOL = ["a long phrase", "another"]\n'
    assert hygiene.check_py(pyfile(src)) == []


def test_hash_lines_inside_strings_and_form_feeds_are_not_comments(pyfile):
    assert hygiene.check_py(pyfile('PROMPT = """\n' + "# Rules\n" * 10 + '"""\n')) == []
    assert hygiene.check_py(pyfile("# a\x0c# b\x0c# c\x0c# d\x0c# e\x0c# f\nx = 1\n")) == []


def test_repeated_long_comment_sentence_is_flagged(pyfile):
    v = hygiene.check_py(pyfile(f"# {LONG_SENTENCE}\nx = 1\n\n# {LONG_SENTENCE}\ny = 2\n"))
    assert any("repeated sentence" in m for m in v)


def test_repeated_short_sentences_and_docstrings_are_fine(pyfile):
    short = "# Never let an exception escape a callback here.\n"
    doc = f'    """{LONG_SENTENCE}"""\n'
    src = f"{short}x = 1\n\n{short}y = 2\n\ndef f():\n{doc}\n\ndef g():\n{doc}"
    assert hygiene.check_py(pyfile(src)) == []


def test_syntax_error_is_reported(pyfile):
    assert "syntax error" in hygiene.check_py(pyfile("def (:\n"))[0]


def test_bom_and_declared_encodings_are_read(pyfile):
    assert hygiene.check_py(pyfile(b"\xef\xbb\xbfx = 1\n")) == []
    assert hygiene.check_py(pyfile(b"# -*- coding: latin-1 -*-\n# caf\xe9\nx = 1\n")) == []


def test_unreadable_sources_become_violations_not_crashes(pyfile, monkeypatch):
    v = hygiene.check_py(pyfile(b"# caf\xe9\nx = 1\n"))
    assert len(v) == 1 and "UTF-8" in v[0]
    assert len(hygiene.check_py(pyfile(b"x = 1\x00\n"))) == 1
    assert isinstance(hygiene.check_py(pyfile("x = " + "+".join(["1"] * 20000) + "\n")), list)
    for exc in (RecursionError("deep"), MemoryError("big")):
        monkeypatch.setattr(hygiene, "_load_py", lambda p, exc=exc: (_ for _ in ()).throw(exc))
        assert "cannot check" in hygiene.check_py(pyfile("x = 1\n"))[0]


def test_vanished_file_is_a_pass(pyfile):
    gone = pyfile.root / "gone.py"
    assert hygiene.check_py(gone) == [] and hygiene.check_file(gone) == []


def test_files_outside_root_are_not_checked(pyfile, tmp_path):
    outside = tmp_path / "out" / "x.py"
    outside.parent.mkdir()
    outside.write_text(BLOCK, encoding="utf-8")
    assert hygiene.check_file(outside) == []


def test_skip_dirs_apply_only_to_the_first_component_and_suffix_is_case_blind(pyfile):
    assert hygiene.check_file(pyfile(BLOCK, "logs/x.py")) == []
    assert hygiene.check_file(pyfile(BLOCK, ".venv/x.py")) == []
    assert any("comment block" in m for m in hygiene.check_file(pyfile(BLOCK, "tools/logs/x.py")))
    assert any("comment block" in m for m in hygiene.check_file(pyfile(BLOCK, "Foo.PY")))


def test_walk_prunes_skip_dirs_and_does_not_follow_junctions(pyfile, tmp_path):
    pyfile("x = 1\n", ".venv/a.py")
    pyfile("x = 1\n", "docs/models/y.py")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "z.py").write_text("x = 1\n")
    link = pyfile.root / "linked"
    made = os.name == "nt" and subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                              capture_output=True).returncode == 0
    names = {p.name for p in hygiene._repo_files({".py"})}
    assert "y.py" in names and "a.py" not in names
    if made:
        assert "z.py" not in names


def test_check_all_parses_each_file_once(pyfile, monkeypatch):
    pyfile("x = 1\n")
    calls, real = [], hygiene._analyze
    monkeypatch.setattr(hygiene, "_analyze", lambda s: (calls.append(1), real(s))[1])
    assert hygiene.check_all() == [] and len(calls) == 1


def test_decision_file_template(pyfile):
    good = pyfile("# Area\n## Topic\n**Decision:** x\n## Open gaps\n- y\n", "good.md")
    assert hygiene.check_decision_file(good) == []
    bad = pyfile("# Area\n## Topic\nno decision\n## Round two\n**Decision:** z\n", "bad.md")
    msgs = hygiene.check_decision_file(bad)
    assert any("**Decision:**" in m for m in msgs) and any("appended update" in m for m in msgs)


def test_decision_file_ignores_fences_and_partial_word_headings(pyfile):
    text = ("# Area\n## Topic\n```\n# update the cache here\n## not a heading\n```\n**Decision:** x\n"
            "## Autoupdate behaviour\n**Decision:** y\n")
    assert hygiene.check_decision_file(pyfile(text, "ok.md")) == []


@pytest.mark.parametrize("heading", ["Updated flow", "Round Three", "Corrections", "Addendum", "Timing 2026-10-23", "Update"])
def test_append_style_headings_are_flagged(pyfile, heading):
    v = hygiene.check_decision_file(pyfile(f"## {heading}\n**Decision:** x\n", "d.md"))
    assert any("appended update" in m for m in v)


def test_decision_line_must_start_the_line(pyfile):
    v = hygiene.check_decision_file(pyfile("## Topic\nWe made a **Decision:** mid-line\n", "d.md"))
    assert any("no line starting" in m for m in v)


def test_decision_file_and_claude_md_char_caps(pyfile):
    v = hygiene.check_decision_file(pyfile("## Topic\n**Decision:** " + "x" * 16000 + "\n", "d.md"))
    assert any("chars (max 15000)" in m for m in v)
    v = hygiene.check_file(pyfile("x" * 13000 + "\n", "CLAUDE.md"))
    assert any("chars (max 12000)" in m for m in v)
    assert any("lines (max 200)" in m for m in hygiene.check_file(pyfile("x\n" * 201, "CLAUDE.md")))


def test_context_loaded_docs_have_size_caps(pyfile):
    rule = "---\npaths:\n  - a.py\n---\n"
    cases = [(".claude/rules/r.md", rule + "x\n" * 81, "lines (max 80)"),
             (".claude/rules/r.md", rule + "x" * 6001, "chars (max 6000)"),
             (".claude/skills/s/SKILL.md", "x\n" * 81, "lines (max 80)"),
             ("docs/architecture.md", "x\n" * 151, "lines (max 150)"),
             ("docs/architecture.md", "x" * 9001, "chars (max 9000)"),
             ("README.md", "x\n" * 121, "lines (max 120)")]
    for name, text, expect in cases:
        assert any(expect in m for m in hygiene.check_file(pyfile(text, name))), (name, expect)


def test_rules_frontmatter_forms():
    ok = ['---\npaths:\n  - "a.py"\n---\nbody', '---\npaths: ["a", "b"]\n---\nbody', "---\npaths:\n- a\n---\nbody",
          "﻿---\r\npaths:\r\n  - a\r\n---\r\nbody", "---\npaths:\n  - a\n---"]
    bad = ["body", "---\npaths:\n---\nbody", "---\npaths: []\n---\n", "---\nglobs:\n  - a\n---\n", "---\npaths: a\n---\n",
           "---\npaths:\n  - a\nbody"]
    assert all(hygiene.frontmatter_ok(t) for t in ok)
    assert not any(hygiene.frontmatter_ok(t) for t in bad)


def test_rules_frontmatter_is_checked_per_edit(pyfile):
    v = hygiene.check_file(pyfile("# no frontmatter\n", ".claude/rules/r.md"))
    assert any("frontmatter" in m for m in v)
    assert hygiene.check_file(pyfile("---\npaths:\n  - a.py\n---\nx\n", ".claude/rules/ok.md")) == []


def test_pointer_resolution(pyfile):
    pyfile("def thing(): pass\n")
    pyfile("def test_it(): pass\n", "tests/test_mod.py")
    assert hygiene._resolve_pointer("mod.thing")[1] == "thing"
    assert hygiene._resolve_pointer("tests/test_mod.py::test_it")[0] is not None
    assert hygiene._resolve_pointer("nope.fn")[0] is None


def _pointer_repo(pyfile, lines):
    pyfile("def thing(): pass\n\n\ndef main():\n    def closure(): pass\n\n\nclass TestA:\n    def test_b(self): pass\n")
    pyfile("class TestA:\n    def test_b(self): pass\n", "tests/test_mod.py")
    pyfile("x\n", "docs/architecture.md")
    pyfile("# X\n## T\n**Decision:** x\n" + lines, "docs/decisions/x.md")
    return hygiene.check_code_pointers()


def test_code_pointers_accept_lists_chains_lines_and_docs(pyfile):
    lines = ("Code: mod.thing, `mod.main`, mod.closure (nested), mod.py:3, docs/architecture.md\n"
             "Tests: tests/test_mod.py::TestA::test_b[a b], tests/test_mod.py::TestA::test_b\n")
    assert _pointer_repo(pyfile, lines) == []


@pytest.mark.parametrize("line", ["Code: mod.th", "Code: mod.thing_missing", "Code: nope.fn", "Code: docs/gone.md",
                                  "Code: see mod.thing for details", "Tests: tests/test_mod.py::TestA::nope"])
def test_code_pointers_reject_bogus_symbols_and_prose(pyfile, line):
    assert len(_pointer_repo(pyfile, line + "\n")) == 1


def test_md_references_handle_urls_relative_links_and_local_settings(pyfile):
    pyfile("# guide\n", "docs/guide.md")
    pyfile("# b\n", "docs/decisions/b.md")
    pyfile("[g](../guide.md) ./b.md https://example.com/docs/other.md `docs/guide.md`\n", "docs/decisions/a.md")
    pyfile('{"allow": ["Read(//d/foo/bar.md)"]}', ".claude/settings.local.json")
    pyfile("see nothing.md\n", "tests/notes.md")
    assert hygiene.check_md_references() == []
    pyfile("see docs/missing.md and the old DECISIONS.md\n", "docs/c.md")
    assert len(hygiene.check_md_references()) == 2


def test_md_references_work_when_the_checkout_lives_under_a_tests_dir(tmp_path, monkeypatch):
    root = tmp_path / "tests" / "proj"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("see docs/missing.md\n")
    monkeypatch.setattr(hygiene, "ROOT", root)
    assert len(hygiene.check_md_references()) == 1


def test_architecture_module_list_is_word_bounded_and_checked_both_ways(pyfile):
    pyfile("x = 1\n", "actions.py")
    pyfile("x = 1\n", "hud.py")
    pyfile("x = 1\n", "tools/_report.py")
    pyfile("`actions.py` tests/test_actions.py shud.py ghost_module.py logs/old.py tests/test_hud.py\n",
           "docs/architecture.md")
    v = hygiene.check_index_and_modules()
    assert any("missing hud.py" in m for m in v) and any("missing tools/_report.py" in m for m in v)
    assert any("lists shud.py" in m for m in v) and any("lists ghost_module.py" in m for m in v)
    assert not any("old.py" in m or "test_" in m for m in v)
    pyfile("`actions.py` `hud.py` `tools/_report.py` tests/test_hud.py\n", "docs/architecture.md")
    assert hygiene.check_index_and_modules() == []


@pytest.mark.parametrize("content", [None, "{", "", "[]", '{"mod.py": "abc"}', '{"mod.py": -1}', '{"mod.py": true}'])
def test_missing_or_corrupt_baseline_is_a_violation(pyfile, content):
    path = hygiene.BASELINE_PATH
    path.unlink()
    if content is not None:
        path.write_text(content, encoding="utf-8")
    v = hygiene.check_py(pyfile("x = 1\n"))
    assert len(v) == 1 and "--update-baseline" in v[0]


def test_bom_baseline_loads_and_update_refuses_a_corrupt_one(pyfile):
    hygiene.BASELINE_PATH.write_bytes(b"\xef\xbb\xbf" + b'{"mod.py": 0}')
    assert hygiene._load_baseline() == {"mod.py": 0}
    hygiene.BASELINE_PATH.write_text("[]", encoding="utf-8")
    pyfile("# a\nx = 1\n")
    with pytest.raises(hygiene.BaselineError):
        hygiene.update_baseline()
    assert hygiene.BASELINE_PATH.read_text() == "[]"


def test_update_baseline_writes_lf_creates_missing_and_skips_unparsable(pyfile, capsys):
    pyfile("x = 1\n")
    pyfile("def (:\n", "bad.py")
    hygiene.BASELINE_PATH.unlink()
    assert hygiene.update_baseline() == 1
    assert b"\r" not in hygiene.BASELINE_PATH.read_bytes()
    assert list(hygiene._load_baseline()) == ["mod.py"] and "skipped bad.py" in capsys.readouterr().err


def test_update_baseline_only_lowers_without_force(pyfile):
    f = pyfile("# one\nx = 1\n")
    hygiene.update_baseline()
    f.write_text("# one\n# two two\nx = 1\n", encoding="utf-8")
    assert hygiene.update_baseline() == 0
    assert hygiene.update_baseline(force=True) == 1


def test_new_file_prose_rule(pyfile):
    assert hygiene.check_py(pyfile("# why\nx = 1\n")) == []
    mid = "".join(f"# {'w' * 88}\nx{i} = 1\n" for i in range(10))
    assert any("new file" in m for m in hygiene.check_py(pyfile(mid, "mid.py")))
    big = f"# {'w' * 88}\n" + "value_name = some_function(argument_one, two)\n" * 60
    big += "".join(f"# {'w' * 88}\nx{i} = 1\n" for i in range(9))
    assert hygiene.check_py(pyfile(big, "big.py")) == []


def test_hard_prose_ratio_cap_applies_to_every_file(pyfile):
    hygiene.BASELINE_PATH.write_text('{"mod.py": 100000}', encoding="utf-8")
    src = "".join(f"# {'w' * 90}\nx = {i}\n" for i in range(30))
    assert any("hard max" in m for m in hygiene.check_py(pyfile(src)))


def test_prose_ratchet_blocks_growth_past_baseline_and_allows_trimming(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    monkeypatch.setattr(hygiene, "BASELINE_PATH", tmp_path / "baseline.json")
    f = tmp_path / "mod.py"
    f.write_text("# why one\nx = 1\n", encoding="utf-8")
    hygiene.update_baseline()
    assert hygiene.check_py(f) == []
    f.write_text("# why one\nx = 1\n# a second short constraint line\ny = 2\n", encoding="utf-8")
    assert hygiene.check_py(f) == []
    f.write_text("# why one\nx = 1\n" + "\n\n".join("# " + "word " * 18 for _ in range(8)) + "\ny = 2\n", encoding="utf-8")
    assert any("grew to" in m for m in hygiene.check_py(f))
    f.write_text("x = 1\n", encoding="utf-8")
    assert hygiene.check_py(f) == []
    hygiene.update_baseline()
    assert hygiene._load_baseline()["mod.py"] == 0


def test_new_large_prose_heavy_file_is_flagged(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    monkeypatch.setattr(hygiene, "BASELINE_PATH", tmp_path / "baseline.json")
    (tmp_path / "baseline.json").write_text("{}", encoding="utf-8")
    f = tmp_path / "new.py"
    f.write_text("\n\n".join("# " + "word " * 17 for _ in range(30)) + "\n" + "x = 1\n" * 12, encoding="utf-8")
    assert any("new file" in m for m in hygiene.check_py(f))


def _run_hook(payload_bytes, env=None, cwd=None):
    full_env = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(HOOK)], input=payload_bytes, capture_output=True, timeout=30,
                          env=full_env, cwd=cwd)


def _probe(name, data):
    f = ROOT / "tools" / name
    f.write_bytes(data)
    return f


def test_hook_blocks_a_violation_and_reports_utf8():
    f = _probe("_tmp_hook_probe.py", ("# ≤ " + "x" * 120 + "\nx = 1\n").encode())
    try:
        r = _run_hook(json.dumps({"tool_input": {"file_path": str(f).replace("/", "\\")}}).encode())
    finally:
        f.unlink()
    assert r.returncode == 2 and b"over 100 chars" in r.stderr


def test_hook_passes_a_clean_file_with_drive_letter_case_changed():
    target = str(ROOT / "tools" / "hygiene.py")
    flipped = target[0].swapcase() + target[1:]
    assert _run_hook(json.dumps({"tool_input": {"file_path": flipped}}).encode()).returncode == 0


@pytest.mark.parametrize("payload", [b"[1]", b'"x"', b"null", b"123", b"not json", b"", b'{"tool_input": null}',
                                     b'{"tool_input": {}}', b'{"tool_input": {"file_path": 123}}',
                                     b'{"tool_input": {"file_path": ""}}',
                                     b'{"tool_input": {"file_path": "no/such/file.py"}}'])
def test_hook_ignores_anything_that_is_not_an_edit_payload(payload):
    assert _run_hook(payload).returncode == 0


def test_hook_accepts_a_bom_payload_and_reports_non_utf8_source_in_one_line():
    f = _probe("_tmp_hook_probe_bytes.py", b"# caf\xe9\nx = 1\n")
    try:
        r = _run_hook(b"\xef\xbb\xbf" + json.dumps({"tool_input": {"file_path": str(f)}}).encode())
    finally:
        f.unlink()
    assert r.returncode == 2 and b"UTF-8" in r.stderr and b"Traceback" not in r.stderr


def test_hook_resolves_relative_paths_against_project_dir_then_cwd(tmp_path):
    f = _probe("_tmp_hook_probe_rel.py", b"# a\n" * 9 + b"x = 1\n")
    payload = json.dumps({"tool_input": {"file_path": "tools/_tmp_hook_probe_rel.py"}}).encode()
    try:
        assert _run_hook(payload, env={"CLAUDE_PROJECT_DIR": str(ROOT)}, cwd=tmp_path).returncode == 2
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, timeout=30,
                           env=env, cwd=ROOT)
        assert r.returncode == 2
    finally:
        f.unlink()


def test_hook_skips_files_outside_the_repo(tmp_path):
    f = tmp_path / "scratch.py"
    f.write_text(BLOCK, encoding="utf-8")
    assert _run_hook(json.dumps({"tool_input": {"file_path": str(f)}}).encode()).returncode == 0


def test_shell_hook_first_run_is_silent_and_records_only_clean_files(pyfile):
    cache = pyfile.root / "tools" / ".hygiene_cache.json"
    pyfile(BLOCK, "bad.py")
    pyfile("x = 1\n", "good.py")
    assert post_edit.shell_violations(cache) == []
    files = json.loads(cache.read_text())["files"]
    assert "good.py" in files and "bad.py" not in files


def test_shell_hook_reports_changed_files_only(pyfile, monkeypatch):
    cache = pyfile.root / "tools" / ".hygiene_cache.json"
    bad, good = pyfile(BLOCK, "bad.py"), pyfile("x = 1\n", "good.py")
    post_edit.shell_violations(cache)
    assert any("bad.py" in m for m in post_edit.shell_violations(cache))
    bad.write_text("x = 1\n", encoding="utf-8")
    assert post_edit.shell_violations(cache) == []
    checked = []
    real = hygiene.check_file
    monkeypatch.setattr(hygiene, "check_file", lambda p: (checked.append(Path(p).name), real(p))[1])
    assert post_edit.shell_violations(cache) == [] and checked == []
    good.write_text(BLOCK, encoding="utf-8")
    v = post_edit.shell_violations(cache)
    assert [m.split(":")[0] for m in v] == ["good.py"] * len(v) and checked == ["good.py"]
    os.utime(bad, ns=(1, 1))
    checked.clear()
    post_edit.shell_violations(cache)
    assert "bad.py" in checked


def test_shell_hook_respects_its_time_budget(pyfile):
    cache = pyfile.root / "tools" / ".hygiene_cache.json"
    pyfile("x = 1\n", "good.py")
    start = time.monotonic()
    assert post_edit.shell_violations(cache, budget=-1) == []
    assert json.loads(cache.read_text())["files"] == {} and time.monotonic() - start < 5


def test_hook_main_covers_shell_edits(pyfile, monkeypatch, capsys):
    def run(tool):
        data = json.dumps({"tool_name": tool, "tool_input": {"command": "sed -i x y"}}).encode()
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(data)))
        return post_edit.main()

    bad = pyfile("x = 1\n", "bad.py")
    assert run("Bash") == 0
    bad.write_text(BLOCK, encoding="utf-8")
    assert run("PowerShell") == 2 and "bad.py" in capsys.readouterr().err
    assert run("Bash") == 2


def test_settings_json_wires_both_hooks_and_gates_baseline_edits():
    cfg = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    perms = cfg["permissions"]
    assert all(isinstance(r, str) for k in ("allow", "ask") for r in perms[k])
    entries = {e["matcher"]: e["hooks"] for e in cfg["hooks"]["PostToolUse"]}
    assert set(entries) == {"Edit|Write", "Bash|PowerShell"}
    assert entries["Edit|Write"] == entries["Bash|PowerShell"]
    assert all(h["type"] == "command" and h["args"] and h["timeout"] for hooks in entries.values() for h in hooks)
    for shell in ("Bash(", "PowerShell("):
        for needle in ("--update-baseline", "--force-baseline", "--fix", "--unsafe-fixes"):
            assert any(r.startswith(shell) and needle in r for r in perms["ask"]), (shell, needle)
    assert any("tools\\hygiene.py --update-baseline" in r for r in perms["ask"])
    allow = perms["allow"]
    for rule in ("Bash(./.venv/Scripts/python.exe -m pytest:*)", "Bash(jarvis status:*)", "Bash(jarvis stats:*)",
                 "PowerShell(.\\.venv\\Scripts\\python.exe -m ruff check *)",
                 "PowerShell(.\\.venv\\Scripts\\python.exe tools\\_report.py *)"):
        assert rule in allow


def test_hygiene_cache_is_gitignored():
    assert "tools/.hygiene_cache.json" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
