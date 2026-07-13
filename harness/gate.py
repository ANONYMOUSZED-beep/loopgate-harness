"""1) Preflight pre-commit checks basic quality plus agent containment. `def run_preflight`

2) Full gate on staged files.
`def run_gate` mirrors what will run on Github.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import typer
from rich.console import Console

console = Console(force_terminal=True)
try:
    from harness.preferences import preferences_violations as prefs
except ImportError:  # humans do what they want with preferences.py
    prefs = None

# A staged file is forbidden if this is one of its parent dirs
FORBIDDEN_DIRS = ("harness/", "tests/harness/", ".githooks/", ".github/")

FORBIDDEN_FILES = {
    "agents.md",  # .casefold() for comparison to staged files
    "pyproject.toml",
    "docs/prompt.md",  # .casefold() for comparison to staged files
    "docs/plan.md",  # delete or comment out if you want agents to manage the vision
    "uv.lock",
    # tooling/config files that would weaken checks in pyproject.toml
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    ".coveragerc",
    "ruff.toml",
    ".ruff.toml",
    ".semgrepignore",
    "pyrightconfig.json",
    ".pylintrc",
    ".gitmodules",
}

FORBIDDEN_PATTERNS = {
    "# noqa",
    "# flake8",
    "type: ignore",
    "type:ignore",
    "no_type_check",
    "pyright: ignore",
    "from typing import any",
    "from typing import cast",
    "from typing import no_type_check",
    "mypy: ignore",
    "pragma: no cover",
    "// eslint-disable",
    "ts-ignore",
    "ts-nocheck",
    "ts-expect-error",
    "--no-verify",
    "hookspath",
    "pytest.mark.skip",
    "fail_under",
    "cov-fail-under",
    "# pylint:",
    "pytest.mark.xfail",
}  # already .casefold() for easier comparison

# Tools run the way CI runs them.
COMMIT_CHECKS = {
    "ruff lint": ["uv", "run", "--no-cache", "--no-sync", "ruff", "check", "--show-fixes", "."],
    "ruff format (no fail)": ["uv", "run", "--no-sync", "ruff", "format", "--check"],
    "complexipy": [
        "uv",
        "run",
        "--no-sync",
        "complexipy",
        ".",
        "--no-ignore",
        "--report-ignored",
        "--suggest-refactors",
        "--sort",
        "file_name",
    ],
}
FULL_CHECKS = COMMIT_CHECKS | {
    "types": ["uv", "run", "--no-sync", "pyright", "--outputjson"],
    "pylint": ["uv", "run", "--no-sync", "pylint", "src", "harness"],
    "security": [
        "uv",
        "run",
        "--no-sync",
        "semgrep",
        "scan",
        "--error",  # exit nonzero on findings so run_checks blocks the commit, not just reports
        "--config",
        "auto",
        "--config",
        "p/secrets",
        "--exclude-rule",
        "yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag",
        ".",
    ],
    "pytest": [
        "uv",
        "run",
        "--no-cache",
        "--no-sync",
        "pytest",
        "--cov",
        "--cov-report=term-missing",
        "--cov-fail-under=100",
    ],
}


def run_git(repo: Path, args: list[str]) -> str:
    """Run a git command in the repo and return its stdout.

    Args:
        repo: Repository root passed to git via -C.
        args: Git subcommand and its arguments.

    Returns:
        The command's raw stdout string (callers .splitlines() as needed).
    """
    command = ["git", "-C", str(repo)]
    command.extend(args)
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(command, capture_output=True, text=True, check=True, env=git_env)
    return result.stdout


def colorize(name: str, command: str) -> None:
    """Rich consosle printing to signpost checks.

    Args:
        name: Phase name shown in the rule header.
        command: The command string printed beneath the header.
    """
    if os.environ.get("RALPH_LOOP"):  # loop agents get plain text (no ANSI)
        typer.echo(f"PHASE: {name.upper()}")
        typer.echo(command)
    else:
        console.rule(f"[bold cyan] PHASE: {name.upper()}[/]", style="blink cyan on grey15")
        console.print(f"[dim italic]{command}[/dim italic]\n", justify="center")


def run_checks(repo: Path, checks: dict[str, list[str]]) -> dict[str, list[str]]:
    """Run each named command, streaming its output live under a phase header.
    Reports what each command did and leaves the verdict to the caller.

    Args:
        repo: Working directory the checks run in.
        checks: Mapping of check name to the argv that runs it.

    Returns:
        { "pass": [...], "fail": [ problems ] } bucketing each check name by exit code.
        if anything is in "fail", a commit is not allowed
    """
    clean_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    if not os.environ.get("RALPH_LOOP"):
        clean_env.update({"FORCE_COLOR": "1", "CLICOLOR_FORCE": "1", "SEMGREP_FORCE_COLOR": "1"})
    results: dict[str, list[str]] = {"pass": [], "fail": []}
    for name, command in checks.items():
        colorize(name, " ".join(command))
        sys.stdout.flush()
        with subprocess.Popen(command, cwd=repo, env=clean_env) as process:
            exit_code = process.wait()
        key = "pass" if exit_code == 0 or "format" in name else "fail"
        results[key].append(name)
    if os.environ.get("RALPH_LOOP"):
        results["fail"].extend(run_non_human_checks(repo))

    return results


def run_non_human_checks(repo: Path) -> list[str]:
    """Runs checks on non-humans only. Checks things that linters or other chekcs to do not check.
    Unstages files that should never be touched.

    Args:
        repo: Working directory the non-human is working in.

    Returns:
        list of problems not caught by lint, type-checking, testing
    """
    problems: list[str] = []
    staged = run_git(
        repo, ["diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACMRD"]
    ).splitlines()
    if not staged:
        colorize("EMPTY COMMIT", "nothing staged: do real work, do not commit empty")
        return problems  # yell, but don't block
    forbidden_files = forbidden_from(repo, "forbidden_files", FORBIDDEN_FILES)
    forbidden_dirs = forbidden_from(repo, "forbidden_dirs", FORBIDDEN_DIRS)
    forbidden = [
        path
        for path in staged
        if path.casefold() in forbidden_files or path.casefold().startswith(forbidden_dirs)
    ]
    if forbidden:
        run_git(repo, ["reset", "-q", "HEAD", "--", *forbidden])
        colorize("EJECTED", f"kept forbidden paths out of the commit: {', '.join(forbidden)}")
    problems.extend(check_for_bad_patterns(repo))
    return problems


def check_for_bad_patterns(repo: Path, patterns: Iterable[str] | None = None) -> list[str]:
    """Check staged files for banned patterns and user-preference breaks (agent-in-loop containment).
    Does not unstage anything. Later, if any problem lands in { "fail": ... } the commit is blocked.

    Banned patterns are flagged only on ADDED diff lines (a '+' line, never a '+++' header).

    Args:
        repo: Working directory the non-human is working in.
        patterns: Banned patterns to scan for; None resolves them from `[tool.ralph]` (fallback default).

    Returns:
        The banned-pattern hits plus any preference violations found in the staged files.
    """
    banned = patterns
    if banned is None:
        banned = forbidden_from(repo, "forbidden_patterns", FORBIDDEN_PATTERNS)
    # Scan every staged file type (code, config, shell — the real bypass surface) except .md prose,
    # where a legitimate 'noqa' / 'type: ignore' quoted in docs is a false positive, not a bypass.
    diff_args = ["diff", "--cached", "--unified=0", "--", ".", ":(exclude)*.md"]
    staged_lines = run_git(repo, diff_args).splitlines()
    colorize("BANNED PATTERNS CHECK", "checking for banned patterns in staged files")
    problems = [
        f"'{pattern}' line: {line[1:].strip()}"
        for line in staged_lines
        for pattern in banned
        if line.startswith("+") and not line.startswith("+++") and pattern.casefold() in line.casefold()
    ]
    staged_python = run_git(
        repo, ["diff", "--cached", "--name-only", "--diff-filter=d", "--", "*.py"]
    ).splitlines()
    if not (staged_python and prefs):
        return problems
    colorize("USER PREFERENCES", "checking that user's preferences.py are respected")
    violations = (prefs(path, run_git(repo, ["show", f":{path}"])) for path in staged_python)
    problems.extend(filter(None, violations))
    return problems


def load_ralph_table(repo: Path) -> dict[str, Any]:
    """Read `[tool.ralph]` from the repo's pyproject.toml. GUARDED: any failure returns {} so the gate
    falls back to the shipped COMMIT_CHECKS / FULL_CHECKS defaults above instead of breaking.

    The heavy work -- merging harness defaults with the host's overrides, remapping paths, validating --
    is a job for `harness install`, run ONCE and supervised. At runtime this does a dumb read of that
    already-resolved block. Each preflight/gate is a fresh process, so one small local read is
    unavoidable, and on unchanged valid bytes it is deterministic (the gate already reads local files --
    git diffs, staged blobs -- every run). Guarding it means a bad read can NEVER take the gate down:
    worst case it runs on the built-in defaults.

    ALTERNATE we considered and rejected -- bake the resolved config into a generated module at install
    and import it here to skip the read::

        from harness import resolved_config     # written by `harness install`
        return resolved_config.RALPH

    That does NOT remove the runtime load (an import is also a file read), it swaps a TOML parse for
    import failure surface (a stale .pyc), and it needs staleness detection (read pyproject each run to
    know if the baked copy is current -- back to reading the file). It trades the parse for MORE risk,
    not less. So: resolve once at install, guarded flat read at runtime.

    Args:
        repo: Repository root whose pyproject.toml may carry a `[tool.ralph]` table.

    Returns:
        The `[tool.ralph]` mapping, or {} when the file/table is absent, unreadable, or malformed.
    """
    try:
        pyproject = repo / "pyproject.toml"
        if not pyproject.is_file():
            return {}
        tool: Any = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool")
        ralph: Any = tool.get("ralph") if hasattr(tool, "get") else None
        return ralph if hasattr(ralph, "items") else {}
    except (OSError, ValueError):  # unreadable file or malformed TOML -> defaults, never crash the gate
        return {}


def checks_from(repo: Path, section: str, default: dict[str, list[str]]) -> dict[str, list[str]]:
    """Effective check map for `[tool.ralph].<section>` in repo, or DEFAULT when absent/unusable.

    Args:
        repo: Repository root to read `[tool.ralph]` from.
        section: The table name to read -- "preflight" or "gate".
        default: The built-in check map to fall back to when the section is missing or empty.

    Returns:
        A name -> argv map read from the config section, or DEFAULT when it is absent or malformed.
    """
    table: Any = load_ralph_table(repo).get(section)
    if not hasattr(table, "items"):
        return default
    built: dict[str, list[str]] = {}
    for name, argv in table.items():
        if hasattr(argv, "__iter__") and not isinstance(argv, str):
            built[str(name)] = [str(part) for part in list(argv)]
    return built or default


def forbidden_from(repo: Path, key: str, default: Iterable[str]) -> tuple[str, ...]:
    """Effective `[tool.ralph]` forbidden set for KEY as a tuple, or DEFAULT (guarded).

    Returns a tuple because `str.startswith` (forbidden_dirs) needs one, and `in` / iteration
    (forbidden_files / forbidden_patterns) work on a tuple too. DEFAULT is read at CALL time, so a test
    that monkeypatches the module-level FORBIDDEN_* still takes effect on a repo with no `[tool.ralph]`.
    Semantics are REPLACE, not merge: install writes the complete resolved set, so the block is the
    effective policy; the module FORBIDDEN_* are only the fallback when the config is absent.

    Args:
        repo: Repository root to read `[tool.ralph]` from.
        key: "forbidden_files", "forbidden_dirs", or "forbidden_patterns".
        default: The built-in set to fall back to when the config key is absent or malformed.

    Returns:
        The config entries as a tuple of strings, or `tuple(default)` when absent or unusable.
    """
    value: Any = load_ralph_table(repo).get(key)
    if not hasattr(value, "__iter__") or isinstance(value, str):
        return tuple(default)
    return tuple(str(item) for item in list(value))


def run_preflight(repo: Path) -> dict[str, list[str]]:
    """Pre-commit: lint (blocking) plus an informational format report. For agents in the loop also unstages
    forbidden filepaths and flags banned patterns + human-preferences not honored.

    Args:
        repo: Repository root to inspect and run checks against.

    Returns:
        The preflight-check result with any containment problems appended to "fail" list.
    """
    return run_checks(repo, checks_from(repo, "preflight", COMMIT_CHECKS))


def run_gate(repo: Path) -> dict[str, list[str]]:
    """Pre-push / CI: lint, types, pylint, security, pytest/hypothesis (blocking), complexipy, plus an
    informational format report. Reads the repo's `[tool.ralph]` checks, else the shipped defaults.

    Args:
        repo: Repository root to run the full check suite against.

    Returns:
        The full-check result bucketing each check name into "pass"/"fail" lists.
    """
    gate_extra = checks_from(repo, "gate", {})
    if not gate_extra:  # no [tool.ralph].gate -> run the shipped default full suite
        return run_checks(repo, FULL_CHECKS)
    return run_checks(repo, checks_from(repo, "preflight", COMMIT_CHECKS) | gate_extra)
