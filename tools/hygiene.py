"""
Repo hygiene checks that keep comments, docstrings and docs from bloating.

CLI: hygiene.py [file ...]  -- no args checks everything (files + repo).
Library: check_file(path) is what the edit hook runs; check_repo() is cross-file.
Budgets below are the one place to tune. Decisions: docs/decisions/hygiene.md
"""

import ast
import contextlib
import dataclasses
import functools
import io
import json
import os
import re
import stat
import sys
import tokenize
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MAX_COMMENT_BLOCK_LINES = 5
MAX_COMMENT_BLOCK_CHARS = 400
MAX_COMMENT_LINE_CHARS = 100
MAX_INLINE_COMMENT_CHARS = 100
MAX_PRAGMA_CHARS = 100
MAX_DOCSTRING_LINES = 10
MAX_DOCSTRING_CHARS = 900
MAX_MODULE_DOCSTRING_LINES = 12
MAX_MODULE_DOCSTRING_CHARS = 1200
MAX_TOOLS_MODULE_DOCSTRING_LINES = 25
MAX_TOOLS_MODULE_DOCSTRING_CHARS = 2200
MAX_PROSE_RATIO_NEW_FILE = 0.30
MAX_PROSE_RATIO_ANY_FILE = 0.50
MAX_NEW_FILE_PROSE_BYTES = 600
PROSE_RATIO_MIN_LINES = 40
BASELINE_PATH = ROOT / "tools" / "hygiene_baseline.json"
BASELINE_SLACK_BYTES = 400
BASELINE_SLACK_FRACTION = 0.05
REPEATED_SENTENCE_WORDS = 12
MAX_CLAUDE_MD_LINES = 200
MAX_CLAUDE_MD_CHARS = 12000
MAX_DECISION_FILE_LINES = 150
MAX_DECISION_FILE_CHARS = 15000
MAX_RULE_LINES, MAX_RULE_CHARS = 80, 6000
MAX_SKILL_LINES, MAX_SKILL_CHARS = 80, 6000
MAX_ARCH_LINES, MAX_ARCH_CHARS = 150, 9000
MAX_README_LINES = 120

SKIP_DIRS = {".venv", "models", "logs", "__pycache__", ".git", ".pytest_cache", ".ruff_cache"}
SCAN_SUFFIXES = {".py", ".md", ".json", ".ini", ".toml"}
PRAGMA = re.compile(
    r"#\s*(?:noqa(?::\s*[A-Za-z]+\d+|\s*$)|type:\s*ignore\b|pragma:\s*no\s+(?:cover|branch)\b"
    r"|(?:fmt|ruff|pylint|pyright|mypy|isort):)", re.I)
CODING_COOKIE = re.compile(r"#.*?coding[:=]\s*[-\w.]+")
REMOVED_DOCS = {"DECISIONS.md", "ARCHITECTURE.md", "ENVIRONMENT.md", "STATUS.md", "KNOWN_LIMITATIONS.md"}
MD_ALLOWLIST = {"CLAUDE.local.md", "SKILL.md", "README.md"}
APPEND_STYLE_HEADING = re.compile(
    r"\bround\s+(?:two|three|2|3)\b|\bcorrections?\b|\baddendum\b|\bupdates?\b|\bupdated\b|\b\d{4}-\d{2}-\d{2}\b", re.I)
FENCE = re.compile(r"\s*(```|~~~)")
HEADING = re.compile(r"#{1,6}\s")

FIX_COMMENT = "keep a <=2-line constraint here; move evidence/history to docs/decisions/<area>.md"
READ_ERRORS = (OSError, ValueError, SyntaxError, RecursionError, MemoryError)
_RUN = None


def _root() -> Path:
    return ROOT.resolve()


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(_root()).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


@contextlib.contextmanager
def _run_scope():
    global _RUN
    if _RUN is not None:
        yield
        return
    _RUN = {"files": None, "py": {}, "text": {}, "names": {}}
    try:
        yield
    finally:
        _RUN = None


def _robust(fn):
    @functools.wraps(fn)
    def wrapper(path, *args):
        path = Path(path)
        try:
            return fn(path, *args)
        except FileNotFoundError:
            return []
        except SyntaxError as exc:
            return [f"{_rel(path)}:{exc.lineno or '?'}: syntax error: {exc.msg}"]
        except UnicodeDecodeError:
            return [f"{_rel(path)}: not valid UTF-8 (or its declared encoding); re-save it as UTF-8"]
        except READ_ERRORS as exc:
            return [f"{_rel(path)}: cannot check ({type(exc).__name__}: {exc})"]
    return wrapper


def _read_text(path: Path, errors: str = "strict") -> str:
    key = (path, errors)
    if _RUN is not None and key in _RUN["text"]:
        return _RUN["text"][key]
    text = path.read_text(encoding="utf-8-sig", errors=errors)
    if _RUN is not None:
        _RUN["text"][key] = text
    return text


def _is_link(p) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return True
    tags = {getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None), getattr(stat, "IO_REPARSE_TAG_SYMLINK", None)}
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in tags - {None}


def _all_files() -> list:
    if _RUN is not None and _RUN["files"] is not None:
        return _RUN["files"]
    root, skip, out = str(_root()), {d.lower() for d in SKIP_DIRS}, []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        top = dirpath == root
        dirnames[:] = sorted(d for d in dirnames
                             if not (top and d.lower() in skip) and not _is_link(os.path.join(dirpath, d)))
        for name in filenames:
            fp = os.path.join(dirpath, name)
            if Path(name).suffix.lower() in SCAN_SUFFIXES and not _is_link(fp):
                out.append(Path(fp))
    out.sort()
    if _RUN is not None:
        _RUN["files"] = out
    return out


def _repo_files(suffixes):
    return [p for p in _all_files() if p.suffix.lower() in suffixes]


def _is_pragma(text: str, lineno: int) -> bool:
    if len(text) > MAX_PRAGMA_CHARS:
        return False
    if lineno == 1 and text.startswith("#!"):
        return True
    return bool(PRAGMA.match(text) or (lineno <= 2 and CODING_COOKIE.match(text)))


@dataclasses.dataclass
class _Py:
    src: str
    tree: ast.AST
    blocks: list
    inline: list
    docs: list
    bare: list

    def prose_bytes(self) -> int:
        n = sum(len(" ".join(t for _, t in b).encode()) for b in self.blocks)
        n += sum(len(t.encode()) for _, t in self.inline)
        return n + sum(len(d.encode()) for _, _, d in self.docs)


def _analyze(src: str) -> _Py:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(src)
    blocks, inline, cur, prev = [], [], [], -5
    try:
        for t in tokenize.generate_tokens(io.StringIO(src).readline):
            if t.type != tokenize.COMMENT:
                continue
            (ln, col), text = t.start, t.string.strip()
            pragma = _is_pragma(text, ln)
            if t.line[:col].strip():
                if not pragma:
                    inline.append((ln, text))
                continue
            if cur and ln != prev + 1:
                blocks.append(cur)
                cur = []
            prev = ln
            if not pragma:
                cur.append((ln, text))
    except tokenize.TokenError as exc:
        raise SyntaxError(str(exc)) from exc
    if cur:
        blocks.append(cur)
    docs, doc_nodes, bare = [], set(), []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.append((first.lineno, isinstance(node, ast.Module), first.value.value))
                doc_nodes.add(id(first))
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and id(node) not in doc_nodes and (
                isinstance(node.value, ast.JoinedStr)
                or (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str))):
            bare.append(node.lineno)
    return _Py(src, tree, blocks, inline, docs, sorted(bare))


def _load_py(path: Path) -> _Py:
    if _RUN is not None and path in _RUN["py"]:
        return _RUN["py"][path]
    try:
        f = tokenize.open(path)
    except SyntaxError:
        raise UnicodeDecodeError("utf-8", b"", 0, 1, "bad encoding declaration") from None
    with f:
        info = _analyze(f.read())
    if _RUN is not None:
        _RUN["py"][path] = info
    return info


def _sentences(info: _Py):
    for block in info.blocks:
        text = " ".join(t.lstrip("#").strip() for _, t in block)
        for sent in re.split(r"(?<=[.!?])\s+", " ".join(text.split())):
            words = re.findall(r"[a-z0-9_']+", sent.lower())
            if len(words) >= REPEATED_SENTENCE_WORDS:
                yield " ".join(words)


@_robust
def check_py(path: Path) -> list:
    rel, info, v = _rel(path), _load_py(path), []
    for block in info.blocks:
        chars = sum(len(t) for _, t in block)
        if len(block) > MAX_COMMENT_BLOCK_LINES or chars > MAX_COMMENT_BLOCK_CHARS:
            v.append(f"{rel}:{block[0][0]}: comment block of {len(block)} lines/{chars} chars "
                     f"(max {MAX_COMMENT_BLOCK_LINES}/{MAX_COMMENT_BLOCK_CHARS}); {FIX_COMMENT}")
        for ln, t in block:
            if len(t) > MAX_COMMENT_LINE_CHARS:
                v.append(f"{rel}:{ln}: comment line over {MAX_COMMENT_LINE_CHARS} chars; wrap it, don't stretch it")
    for ln, t in info.inline:
        if len(t) > MAX_INLINE_COMMENT_CHARS:
            v.append(f"{rel}:{ln}: inline comment over {MAX_INLINE_COMMENT_CHARS} chars; {FIX_COMMENT}")
    for ln in info.bare:
        v.append(f"{rel}:{ln}: bare string statement that is not a docstring; delete it or make it a short # comment")
    is_tool = rel.startswith("tools/")
    for lineno, is_module, text in info.docs:
        lines, chars = len(text.strip().splitlines()), len(text)
        if is_module:
            ml = MAX_TOOLS_MODULE_DOCSTRING_LINES if is_tool else MAX_MODULE_DOCSTRING_LINES
            mc = MAX_TOOLS_MODULE_DOCSTRING_CHARS if is_tool else MAX_MODULE_DOCSTRING_CHARS
        else:
            ml, mc = MAX_DOCSTRING_LINES, MAX_DOCSTRING_CHARS
        if lines > ml or chars > mc:
            v.append(f"{rel}:{lineno}: docstring of {lines} lines/{chars} chars (max {ml}/{mc}); "
                     "one-line summary + non-obvious contract only; evidence goes to docs/decisions/<area>.md")
    seen = set()
    for sent in _sentences(info):
        if sent in seen:
            v.append(f"{rel}: repeated sentence in comments: '{sent[:70]}...'; say it once")
        seen.add(sent)
    return v + prose_ratchet(path, info)


@_robust
def check_caps(path: Path, max_lines, max_chars) -> list:
    text, rel, v = _read_text(path), _rel(path), []
    n = len(text.splitlines())
    if max_lines and n > max_lines:
        v.append(f"{rel}: {n} lines (max {max_lines}); move detail to docs/decisions/<area>.md")
    if max_chars and len(text) > max_chars:
        v.append(f"{rel}: {len(text)} chars (max {max_chars}); move detail to docs/decisions/<area>.md")
    return v


@_robust
def check_decision_file(path: Path) -> list:
    rel, text = _rel(path), _read_text(path)
    lines, v = text.splitlines(), check_caps(path, MAX_DECISION_FILE_LINES, MAX_DECISION_FILE_CHARS)
    sections, fenced = [], False
    for n, line in enumerate(lines, 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.startswith("## "):
            sections.append([n, line[3:].strip(), []])
        elif sections:
            sections[-1][2].append(line)
        if HEADING.match(line) and APPEND_STYLE_HEADING.search(line):
            v.append(f"{rel}:{n}: heading looks like an appended update; rewrite the existing section in place")
    for n, title, body in sections:
        if title.lower() != "open gaps" and not any(b.startswith("**Decision:**") for b in body):
            v.append(f"{rel}:{n}: section '{title}' has no line starting **Decision:** (template: Decision / Why / Rejected)")
    return v


def frontmatter_ok(text: str) -> bool:
    m = re.match(r"﻿?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    k = re.search(r"^paths:[ \t]*(.*)$", m.group(1), re.M) if m else None
    if not k:
        return False
    rest = k.group(1).strip()
    if rest:
        items = rest[1:-1].split(",") if rest.startswith("[") and rest.endswith("]") else []
        return any(i.strip().strip("'\"") for i in items)
    tail = m.group(1)[k.end():].splitlines()
    items = []
    for ln in tail:
        im = re.match(r"[ \t]*-[ \t]+(\S.*?)\s*$", ln)
        if im:
            items.append(im.group(1).strip("'\""))
        elif ln.strip() and not ln.strip().startswith("#"):
            break
    return any(items)


@_robust
def check_rules_file(path: Path) -> list:
    v = check_caps(path, MAX_RULE_LINES, MAX_RULE_CHARS)
    if not frontmatter_ok(_read_text(path)):
        v.append(f"{_rel(path)}: frontmatter must be '---', a non-empty 'paths:' list of globs, '---' "
                 "(malformed rules load every session)")
    return v


def check_file(path) -> list:
    try:
        path = Path(path).resolve()
        parts = path.relative_to(_root()).parts
    except (ValueError, OSError):
        return []
    if not parts or (len(parts) > 1 and parts[0].lower() in {d.lower() for d in SKIP_DIRS}):
        return []
    low, suffix = "/".join(parts).lower(), path.suffix.lower()
    if suffix == ".py":
        return check_py(path)
    if suffix != ".md":
        return []
    if low.startswith("docs/decisions/"):
        return check_decision_file(path)
    if low == "claude.md":
        return check_caps(path, MAX_CLAUDE_MD_LINES, MAX_CLAUDE_MD_CHARS)
    if low.startswith(".claude/rules/"):
        return check_rules_file(path)
    if low.startswith(".claude/skills/") and path.name.lower() == "skill.md":
        return check_caps(path, MAX_SKILL_LINES, MAX_SKILL_CHARS)
    if low == "docs/architecture.md":
        return check_caps(path, MAX_ARCH_LINES, MAX_ARCH_CHARS)
    if low == "readme.md":
        return check_caps(path, MAX_README_LINES, None)
    return []


class BaselineError(Exception):
    pass


def _load_baseline(missing_ok: bool = False) -> dict:
    fix = "run tools/hygiene.py --update-baseline"
    name = _rel(BASELINE_PATH)
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if missing_ok:
            return {}
        raise BaselineError(f"{name}: baseline is missing; {fix}") from None
    except (OSError, ValueError) as exc:
        raise BaselineError(f"{name}: baseline is unreadable ({exc}); {fix}") from None
    if not isinstance(data, dict) or not all(isinstance(k, str) and type(n) is int and n >= 0 for k, n in data.items()):
        raise BaselineError(f"{name}: baseline must map file -> non-negative int; {fix}")
    return data


def prose_ratchet(path: Path, info: _Py) -> list:
    rel, prose = _rel(path), info.prose_bytes()
    total, lines = max(1, len(info.src.encode())), len(info.src.splitlines())
    try:
        base = _load_baseline().get(rel)
    except BaselineError as exc:
        return [str(exc)]
    fix = "trim comments/docstrings (evidence belongs in docs/decisions/<area>.md)"
    big, ratio = lines > PROSE_RATIO_MIN_LINES, prose / total
    if base is None:
        if prose > MAX_NEW_FILE_PROSE_BYTES and not (big and ratio <= MAX_PROSE_RATIO_NEW_FILE):
            return [f"{rel}: new file has {prose} bytes ({ratio:.0%}) of comments+docstrings "
                    f"(max {MAX_NEW_FILE_PROSE_BYTES} bytes, or {MAX_PROSE_RATIO_NEW_FILE:.0%} when over "
                    f"{PROSE_RATIO_MIN_LINES} lines); {fix}"]
    else:
        allowed = base + max(BASELINE_SLACK_BYTES, int(base * BASELINE_SLACK_FRACTION))
        if prose > allowed:
            return [f"{rel}: comments+docstrings grew to {prose} bytes (baseline {base}, allowed {allowed}); {fix}. "
                    "Run `tools/hygiene.py --update-baseline` only after trimming."]
    if big and ratio > MAX_PROSE_RATIO_ANY_FILE:
        return [f"{rel}: {ratio:.0%} comments+docstrings (hard max {MAX_PROSE_RATIO_ANY_FILE:.0%}); {fix}"]
    return []


def update_baseline(force: bool = False) -> int:
    """Lower (or add) baseline entries; raise only with force. Raises BaselineError on a corrupt file."""
    with _run_scope():
        base, changes = _load_baseline(missing_ok=True), 0
        for p in _repo_files({".py"}):
            rel = _rel(p)
            try:
                cur = _load_py(p).prose_bytes()
            except READ_ERRORS as exc:
                print(f"skipped {rel}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            if rel not in base or cur < base[rel] or (force and cur != base[rel]):
                base[rel] = cur
                changes += 1
        for rel in [r for r in base if not (_root() / r).exists()]:
            del base[rel]
            changes += 1
    with open(BASELINE_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(dict(sorted(base.items())), indent=1) + "\n")
    return changes


def check_md_references() -> list:
    v, reported = [], set()
    history, url = re.compile(r"git show [0-9a-f]{7,40}:\S+"), re.compile(r"\w+://\S+")
    name = re.compile(r"[\w./-]+\.md\b")
    files = _repo_files(SCAN_SUFFIXES)
    existing = {p.name for p in files if p.suffix.lower() == ".md"}
    root = _root()
    for p in files:
        parts = p.relative_to(root).parts
        if parts[0] == "tests" or p.name in ("hygiene.py", "settings.local.json", ".hygiene_cache.json"):
            continue
        try:
            text = url.sub("", history.sub("", _read_text(p, "ignore")))
        except OSError:
            continue
        for m in name.findall(text):
            base = m.rsplit("/", 1)[-1]
            if (p, m) in reported or base in MD_ALLOWLIST:
                continue
            ok = ((root / m).exists() or (p.parent / m).exists()) if "/" in m else base in existing
            if base in REMOVED_DOCS or not ok:
                reported.add((p, m))
                v.append(f"{_rel(p)}: references '{m}', which doesn't exist; "
                         "point at docs/decisions/<area>.md or docs/architecture.md")
    return v


def _listed(text: str, name: str) -> bool:
    return bool(re.search(r"(?<![\w./-])" + re.escape(name) + r"(?!\w)", text))


def check_index_and_modules() -> list:
    v, root = [], _root()
    dec_dir = root / "docs" / "decisions"
    files = {p.name for p in dec_dir.glob("*.md")} if dec_dir.exists() else set()
    claude = root / "CLAUDE.md"
    if claude.exists():
        rows = [ln for ln in _read_text(claude).splitlines() if ln.startswith("| `")]
        indexed = {m.group(1) for ln in rows for m in [re.match(r"\| `([\w-]+\.md)`", ln)] if m}
        for name in sorted(files - indexed):
            v.append(f"CLAUDE.md: area index is missing docs/decisions/{name}")
        for name in sorted(indexed - files):
            v.append(f"CLAUDE.md: area index lists docs/decisions/{name}, which doesn't exist")
    arch = root / "docs" / "architecture.md"
    if arch.exists():
        text = _read_text(arch)
        mods = [p for p in root.glob("*.py") if p.name != "conftest.py"]
        mods += list((root / "tools").glob("*.py")) + list((root / "tools" / "hooks").glob("*.py"))
        for p in sorted(mods):
            rel = _rel(p)
            if not _listed(text, rel if "/" in rel else p.name):
                v.append(f"docs/architecture.md: module list is missing {rel}")
        for listed in sorted(set(re.findall(r"(?<![\w./-])((?:[\w-]+/)*[\w-]+\.py)(?!\w)", text))):
            base = listed.rsplit("/", 1)[-1]
            if listed.startswith(("tests/", "logs/")) or base.startswith("test_"):
                continue
            if not any((root / d / listed).exists() for d in ("", "tools", "tools/hooks")):
                v.append(f"docs/architecture.md: lists {listed}, which doesn't exist")
    return v


def _resolve_pointer(tok: str):
    """(path, symbol-or-None) for 'tests/x.py::name', 'module.func', 'module', 'module.py', 'docs/x.md'."""
    root = _root()
    if re.search(r"\.(md|json|toml|ini|ps1|cmd)$", tok):
        cand = root / tok
        return (cand if cand.exists() else None), None
    if "::" in tok:
        file, sym = tok.split("::", 1)
    elif tok.endswith(".py"):
        file, sym = tok, None
    else:
        file, _, sym = tok.partition(".")
        sym = sym or None
    file = file if file.endswith(".py") else file + ".py"
    for cand in (root / file, root / "tools" / file, root / "tools" / "hooks" / file):
        if cand.exists():
            return cand, sym
    return None, sym


def _symbol_defined(path: Path, sym: str) -> bool:
    """True if every name in 'A::b.c[param]' is an AST-defined name (def/class/assignment/arg/import,
    nested included) in path, else falls back to a word-bounded text match (closure names, unparsable files)."""
    names = _RUN["names"].get(path) if _RUN is not None else None
    if names is None:
        names = set()
        try:
            for n in ast.walk(_load_py(path).tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(n.name)
                elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    names.add(n.id)
                elif isinstance(n, ast.arg):
                    names.add(n.arg)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    names.update((a.asname or a.name).split(".")[0] for a in n.names)
        except READ_ERRORS:
            names = set()
        if _RUN is not None:
            _RUN["names"][path] = names
    text = _read_text(path, "ignore")
    parts = [s for s in re.split(r"::|\.", sym.split("[")[0]) if s]
    return all(s in names or re.search(rf"\b{re.escape(s)}\b", text) for s in parts)


def check_code_pointers() -> list:
    v, root = [], _root()
    dec_dir = root / "docs" / "decisions"
    for p in sorted(dec_dir.glob("*.md")) if dec_dir.exists() else []:
        for n, line in enumerate(_read_text(p).splitlines(), 1):
            m = re.match(r"\s*(Code|Tests):\s*(.*)", line)
            for raw in re.split(r",\s*(?![^\[]*\])", m.group(2)) if m else []:
                tok = re.sub(r"\s*\([^)]*\)\s*$", "", raw.strip().strip("`.")).strip("`")
                tok = re.sub(r"(?<!:):\d+(?:-\d+)?$", "", tok)
                if not tok:
                    continue
                if not re.fullmatch(r"[\w./-]+(?:::[\w\[\]., -]+)*", tok):
                    v.append(f"{_rel(p)}:{n}: {m.group(1)} pointer '{tok}': not a path/symbol; separate pointers with commas")
                    continue
                path, sym = _resolve_pointer(tok)
                if path is None:
                    v.append(f"{_rel(p)}:{n}: {m.group(1)} pointer '{tok}': no such file")
                elif sym and not _symbol_defined(path, sym):
                    v.append(f"{_rel(p)}:{n}: {m.group(1)} pointer '{tok}': '{sym}' not found in {_rel(path)}")
    for p in _repo_files({".py"}):
        try:
            doc = ast.get_docstring(_load_py(p).tree) or ""
        except READ_ERRORS:
            continue
        for m in re.finditer(r"Decisions:\s*(docs/decisions/[\w-]+\.md)", doc):
            if not (root / m.group(1)).exists():
                v.append(f"{_rel(p)}: module docstring points at {m.group(1)}, which doesn't exist")
    return v


def check_rules_frontmatter() -> list:
    rules = _root() / ".claude" / "rules"
    return [msg for p in sorted(rules.glob("*.md")) if rules.exists() for msg in check_rules_file(p)]


def check_repo() -> list:
    with _run_scope():
        return (check_md_references() + check_index_and_modules()
                + check_code_pointers() + check_rules_frontmatter())


def check_all() -> list:
    with _run_scope():
        v = [msg for p in _repo_files({".py", ".md"}) for msg in check_file(p)] + check_repo()
    return list(dict.fromkeys(v))


def main(argv) -> int:
    if argv and argv[0] in ("--update-baseline", "--force-baseline"):
        try:
            print(f"{update_baseline(force=argv[0] == '--force-baseline')} baseline change(s)")
        except BaselineError as exc:
            print(f"{exc}; fix or delete the file by hand, then rerun")
            return 1
        return 0
    v = [msg for a in argv for msg in check_file(Path(a))] if argv else check_all()
    for msg in v:
        print(msg)
    if not argv:
        print(f"{len(v)} violation(s)")
    return 1 if v else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
