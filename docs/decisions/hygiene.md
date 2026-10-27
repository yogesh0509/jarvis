# Repo hygiene (anti-bloat guardrails)
Code: hygiene.check_file, hygiene.check_repo, hygiene.prose_ratchet, hygiene.update_baseline, post_edit.main, post_edit.shell_violations
Tests: tests/test_hygiene_tools.py::test_long_comment_block_is_flagged, tests/test_hygiene_tools.py::test_bare_string_statements_are_flagged, tests/test_hygiene_tools.py::test_shell_hook_reports_changed_files_only, tests/test_hygiene_tools.py::test_update_baseline_only_lowers_without_force, tests/test_hygiene_tools.py::test_architecture_module_list_is_word_bounded_and_checked_both_ways

## Rules enforced
**Decision:** `tools/hygiene.py` enforces size budgets (constants at its top) and runs per edit via the PostToolUse hook (exit 2 + message); `tests/test_hygiene.py` runs the repo-wide pass plus ruff.
- Python: comment blocks <=5 lines/400 chars (built from tokenize COMMENT tokens, so `#` inside strings never counts), full-line comments <=100 chars, inline comments <=100 chars, docstrings 10 lines/900 chars (module 12/1200, tools 25/2200), repeated sentences (>=12 words) in comment blocks, and bare non-docstring string statements (dead code used as a comment). Data and prompt strings assigned to variables are allowed.
- Pragmas are exempt only when real (bare `noqa` or `noqa: CODE`, type: ignore, pragma: no cover/branch, fmt/ruff/pylint/pyright/mypy/isort, shebang, coding cookie) and <=100 chars.
- Prose bytes per file may not exceed their entry in `tools/hygiene_baseline.json` plus slack. A file with no entry needs <=600 prose bytes, or >40 lines and <=30% prose. Every file is capped at 50% prose once over 40 lines.
- Docs: decision files <=150 lines/15000 chars, every `##` section except Open gaps has a line starting `**Decision:**`, no appended-update headings (round two/three, correction(s), addendum, update(s)/updated, a date); fenced code is ignored. CLAUDE.md <=200 lines/12000 chars; rules and SKILL.md <=80 lines/6000 chars; `docs/architecture.md` <=150 lines/9000 chars; README <=120 lines.
- Cross-file: `Code:`/`Tests:` pointers (comma separated) must resolve to a file and an AST-defined symbol (text match as fallback for closure names); `.md` references must exist; the architecture module list is complete and has no stale entries; rules frontmatter needs a non-empty `paths:` list.
**Why:**
- By bytes 46% of the Python was prose, mostly incident narrative duplicated in the decision log. The harness default ("match surrounding comment density") compounds it with every change.
- A review found the first version gameable (loose pragma regex, uncounted strings, line-scan comment blocks, silent baseline loss), so each of those holes is a rule above.
**Rejected — don't retry:**
- Line-count targets alone: gameable with long lines. Budgets use lines and chars.
- A Stop hook running the full suite each turn: declined by the owner.
- Per-edit ruff/index checks: they fire falsely between "add import" and "use it"; they live in the tests.

## Shell-edit coverage
**Decision:** The hook also fires for Bash and PowerShell. It checks every `.py`/`.md` file whose (mtime_ns, size) differs from `tools/.hygiene_cache.json` (gitignored, last-seen-clean stamps), within a 20s budget, and exits 2 for changed files that violate. The first run only records files that pass and reports nothing.
**Why:** `sed -i`, heredocs and `Set-Content` bypass the Edit|Write matcher, so those edits were only caught by the tests at the end.
- A failing file is not stamped, so it is reported on every shell call until fixed. A passing file is never rechecked until it changes.
**Rejected — don't retry:**
- `git status` as the changed-file source: it misses gitignored paths and costs a subprocess per call.

## Baseline workflow
**Decision:** `tools/hygiene.py --update-baseline` only lowers, adds, or drops entries for deleted files. Raising one needs `--force-baseline`. Both are permission-gated (`ask`) in `.claude/settings.json`. Never loosen a budget or raise a baseline to pass a change: trim the comments, move evidence to `docs/decisions/<area>.md`.
**Why:** The ratchet only works if the baseline cannot be re-blessed after growth. A missing or corrupt baseline is itself a violation, and `--update-baseline` refuses to run on a corrupt file instead of recording the current bloat.
- Run `--update-baseline` after trimming, or when a new file appears.

## Decision files
**Decision:** One file per code area in `docs/decisions/`, rewritten in place (template: Decision / Why / Rejected / Open gaps), indexed in `CLAUDE.md`. Never append dated or "round two" sections; edit the existing section.
**Why:** The old single append-only log reached 2306 lines (~35k tokens) with later sections contradicting earlier ones; Claude had to read all of it to find the final word.

## Open gaps
- A `git mv` of a prose-heavy file loses its baseline entry; the new-file rule applies until `--update-baseline` runs.
- Budgets were calibrated once against the trimmed repo; recalibrate deliberately, never silently loosen to pass a change.
