"""
PostToolUse hook: runs hygiene on the edited file (Edit/Write) or on shell-changed files (Bash/PowerShell).

Exit 2 + stderr = violations (Claude sees them and fixes); exit 1 = the hook itself broke.
Decisions: docs/decisions/hygiene.md
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hygiene  # noqa: E402

SHELL_TOOLS = {"Bash", "PowerShell"}
SHELL_BUDGET_SECONDS = 20.0
CACHE_NAME = ".hygiene_cache.json"


def _stamp(path: Path):
    st = path.stat()
    return [st.st_mtime_ns, st.st_size]


def _load_cache(cache: Path):
    try:
        data = json.loads(cache.read_text(encoding="utf-8-sig"))
        files = data["files"]
        return files if isinstance(files, dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def shell_violations(cache=None, budget=SHELL_BUDGET_SECONDS) -> list:
    """Check Python and Markdown files whose (mtime_ns, size) differs from the last-seen-clean cache.

    First run (no cache): only record stamps of files that pass, report nothing.
    """
    cache = cache or hygiene.ROOT / "tools" / CACHE_NAME
    deadline = time.monotonic() + budget
    stamps = _load_cache(cache)
    first = stamps is None
    stamps = {} if first else stamps
    root = hygiene.ROOT.resolve()
    seen, violations = {}, []
    with hygiene._run_scope():
        for p in hygiene._repo_files({".py", ".md"}):
            rel = p.relative_to(root).as_posix()
            try:
                cur = _stamp(p)
            except OSError:
                continue
            if stamps.get(rel) == cur:
                seen[rel] = cur
            elif time.monotonic() < deadline:
                found = hygiene.check_file(p)
                if not found:
                    seen[rel] = cur
                elif not first:
                    violations += found
    if seen != stamps or first:
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps({"files": dict(sorted(seen.items()))}, indent=1), encoding="utf-8", newline="\n")
        os.replace(tmp, cache)
    return violations


def _resolve(file_path: str) -> Path:
    p = Path(file_path)
    if p.is_absolute():
        return p
    bases = [Path(d) for d in (os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd()) if d]
    return next((b / p for b in bases if (b / p).exists()), bases[0] / p if bases else p)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        try:
            payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        except ValueError:
            return 0
        if not isinstance(payload, dict):
            return 0
        if payload.get("tool_name") in SHELL_TOOLS:
            violations = shell_violations()
        else:
            tool_input = payload.get("tool_input")
            file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
            if not isinstance(file_path, str) or not file_path:
                return 0
            violations = hygiene.check_file(_resolve(file_path))
    except Exception as exc:
        print(f"hygiene hook error: {exc!r}", file=sys.stderr)
        return 1
    if violations:
        print("Hygiene violations (fix before continuing):\n" + "\n".join(violations), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
