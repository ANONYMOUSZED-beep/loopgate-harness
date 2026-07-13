# Ralph Drop-In Spec

Make the Ralph harness adoptable by **any** Python repo — greenfield or existing/red — without
forking-and-hoping, without forcing a `src/` layout or 100% coverage on day one, and without the
gate's checks living in two places that drift.

Guiding constraint: **keep Ralph dumb.** Config is *data*; nothing here adds runtime cleverness.
When a repo declares nothing, behavior is byte-identical to today.

---

## 1. The single idea: `[tool.ralph]` is the source of truth

The gate policy lives once, as data, in `[tool.ralph]` in the repo's `pyproject.toml`:

```toml
[tool.ralph]
source_roots  = ["src"]      # the ONE knob every path-taking tool derives from
min_coverage  = 100          # explicit field (not buried in argv) so weakening is a number diff

forbidden_dirs     = ["harness/", ".githooks/", ".github/"]
forbidden_files    = ["pyproject.toml", "docs/plan.md", "..."]
forbidden_patterns = ["# noqa", "type: ignore", "--no-verify", "..."]

[tool.ralph.preflight]       # fast pre-commit checks (name = argv, run exactly as CI runs)
"ruff lint"             = ["uv","run","--no-cache","--no-sync","ruff","check","--show-fixes","."]
"ruff format (no fail)" = ["uv","run","--no-sync","ruff","format","--check"]
"complexipy"            = ["uv","run","--no-sync","complexipy",".","..."]

[tool.ralph.gate]            # full pre-push / CI checks, unioned on top of preflight
"types"    = ["uv","run","--no-sync","pyright","--outputjson"]
"pylint"   = ["uv","run","--no-sync","pylint","<source_roots>"]
"security" = ["uv","run","--no-sync","semgrep","scan","--error","..."]
"pytest"   = ["uv","run","--no-cache","--no-sync","pytest","--cov","--cov-report=term-missing"]
```

Three consumers **read** it; none hardcode:
1. **`gate.py`** builds `FORBIDDEN_*` + the check maps from it (the literals go away).
2. **`ci.yml`** runs `uv run harness gate` (and `harness preflight`) — no command list in YAML.
3. **`harness install`** writes/seeds it into the adopting repo.

Consequence: the CI-vs-gate **parity test is deleted** — there is nothing left to keep in sync.

---

## 2. Two config namespaces — different rules

**(a) Harness-private: `[tool.ralph]`.** Only `gate.py` reads it. We define precedence and merging.

**(b) Tool config: `[tool.ruff]`, `[tool.pytest.ini_options]`, `[tool.pyright]`, `[tool.pylint]`,
`[tool.coverage]`.** Read by the *external tools*, each with its own discovery rules:

| Tool | Discovery | Merges multiple configs? |
|---|---|---|
| ruff | per-file, nearest-ancestor; supports `extend=` | **yes** |
| pytest | one `rootdir`, first inifile found | no |
| pyright | single project config | no |
| pylint | single rcfile | no |
| coverage | single config from rootdir | no |

**Critical fact:** none of these tools ever read the *harness's installed-package* pyproject. When a
user runs `harness gate` in their repo, every tool discovers config from *their* project root. So the
harness cannot "ship" `[tool.ruff]`/`[tool.pyright]`/etc. and have them apply — those must physically
live in the **user's** pyproject. That is the whole reason `install` exists.

---

## 3. `gate.py` — read per-repo, once per process

- `run_gate(repo)` / `run_preflight(repo)` read `repo/pyproject.toml → [tool.ralph]` and build the
  check maps + forbidden sets from it. Ship built-in defaults for the no-`[tool.ralph]` case.
- **Per-repo** (via the `repo` arg already passed), not import-time: CI runs `harness gate` from the
  repo root, so it *must* read that repo's own config; import-time reads the wrong pyproject once
  installed into site-packages.
- **Efficiency:** each hook run is a fresh process, so config is parsed **once per process** — a
  single `tomllib` read, negligible. No caching gymnastics; no codegen.
- Keep `min_coverage` a **first-class field** (not only inside the pytest argv) so the weakening
  check (§8) is a number comparison, not argv parsing.

---

## 4. `ci.yml` — invoke the harness, don't list commands

Replace the per-tool steps with:
```yaml
- run: uv sync
- run: uv run harness gate      # reads [tool.ralph]; single source
```
Keep checkout / install-uv / `uv sync` / dependency-review. Delete `test_ci_runs_every_local_gate_check`
and `test_ci_runs_the_format_report`.

---

## 5. Two install modes

| | Greenfield (fork the template) | Adopt (existing repo, PyPI-installed) |
|---|---|---|
| pyproject edited | the forked one, in place | the user's root one |
| tool configs | already present; keep as-is | **injected from bundled template data**, paths remapped, write-if-absent |
| deps | already present | injected into the user's dev-deps |
| `[tool.ralph]` | already present | seeded |
| `[project]` | set `name`/`version`; clear ralph metadata (`description`, `authors`, `urls`, `keywords`, `classifiers`) | untouched (theirs) |
| result | one pyproject | one pyproject |

### 5a. Bundled template data (the wheel gotcha)
`pyproject.toml` is **build metadata and is not shipped in the wheel** — so `install` in an existing
repo cannot read "our pyproject." The injectable config must ship as **package data**, e.g.
`harness/templates/*.toml`, included in the wheel and read via `importlib.resources`. That bundled
file is the **canonical** injectable config; the harness's own dev pyproject either reads it too or a
tiny build step keeps them in sync (decide in implementation).

### 5b. Injection is not a blind copy
- **Remap paths** to `[tool.ralph].source_roots`: `[tool.coverage].source`, `[tool.pyright].include`,
  `complexipy.paths`, the pylint target, `testpaths`.
- **Drop harness-specific bits** — never add `harness/tests` to the user's `testpaths` or coverage.
- **Conflict policy:** **write-if-absent**; on an existing `[tool.ruff]`/`[tool.pytest]`/dep, **warn
  and let the human reconcile** (do not auto-merge tool configs). Ruff is the exception — prefer
  `extend=` since ruff layers.
- **Deps:** inject the tool deps (ruff, pyright, pylint, semgrep, complexipy, hypothesis, pytest-cov)
  into the user's dev-deps — keeps `ralph-harness` itself lean (semgrep is heavy).

---

## 6. `source_roots` — the one layout knob

The dir name is irrelevant; every path-taking tool checks whatever the config points at. `install`
writes the one `source_roots` value into each tool's slot (pyright `include`, coverage `source`,
complexipy `paths`, pylint argv). Detection order:
1. `src/` present → use it.
2. else detect the top-level package dir (`__init__.py` / project name).
3. else **notify and require** `[tool.ralph].source_roots`.

`install` **validates** `source_roots` points at real dirs and **notifies** if it can't tell — never
silently guess, because a wrong value means the strict tools quietly check nothing while the gate
looks green.

---

## 7. Tests, packaging, and the no-recursion invariant

- **Wheel ships:** `harness/*.py` (runtime) + `ralph.sh` + `ralph.ps1` + `templates/*.toml`.
  **Excludes:** `harness/tests/`, `.github/`, `scratchpad/`.
- **Never ship/collect the harness MACHINERY tests** (`test_gate.py`, `test_cli.py`, `test_ralph.py`,
  `test_integration.py`) into a consumer — they cover installed-package code the user doesn't own
  (trusted, pre-verified; you don't run numpy's tests in your project). pytest doesn't collect
  `site-packages` by default, but don't rely on it — exclude them and scope the user's `testpaths` to
  *their* tests. NOTE the ownership line: the preferences tests are the exception — `preferences.py` is
  copied into and owned by the user, so `test_preferences.py`/`test_properties.py` DO ship and run (see
  §8). Holds in both modes — even greenfield scopes the user's gate to the user's own code + preferences.
- **No session-scoped `conftest.py` may ship or run in a consumer session** (the fitpick footgun: a
  `pytest_sessionstart` that re-invokes the toolchain).
- **Invariant:** the harness's own tests must always **fake the Popen seam** (`fake_popen`) — no real
  `pytest`/`ruff`/`semgrep` spawns. This is what prevents the slow recursive runs; keep it guarded.

---

## 8. `preferences.py` — user-owned, lives in the user's repo

- `install` **places `preferences.py` in the user's repo in a separate, clearly-named directory** (so
  its purpose is obvious), and `gate.py` imports it **from the user's project** (configurable path),
  not from the wheel — otherwise a pip-installed user can't edit it.
- **`test_preferences.py` and `test_properties.py` ship next to `preferences.py` AND run as part of the
  user's suite** — the user owns and edits `preferences.py`, so its tests are theirs. `preferences.py`
  is under the gate (its dir is added to `source_roots`), so an edit that breaks a check fails its test:
  the safety net that makes editing checks safe. This is NOT a contradiction with §7 — the line is
  OWNERSHIP. Machinery tests (§7) cover installed-package code the user doesn't own, so they stay out;
  preferences tests cover the user's own copied-in file, so they run.
- **`test_properties.py` earns its place as a real test, not just the Hypothesis example.** Its
  preferences property tests cover the user's `preferences.py`. Its gate property tests are NOT "testing
  internals" — they verify that the user's own `[tool.ralph]` containment config (forbidden
  patterns/files) is actually ENFORCED, a config-driven contract worth a regression net since the user
  edits that config (the banned-pattern property reads the resolved forbidden set, so it adapts to the
  user's config). The ownership line is LOGIC vs CONFIG+BEHAVIOR: the scan/eject *logic* is
  installed-package code (not in the user's coverage source, so they don't maintain it), but the
  *behavior of their config* is theirs to verify. It also doubles as the canonical Hypothesis example.
- **Messaging is the docstrings** in `preferences.py`/`test_preferences.py` — no extra copy. The module
  docstring splits checks into two buckets and says which may be softened.
- **Default check set:** every shipped check is additive (no tool already flags it) and is either a
  READABILITY check (safe to soften: `overcomplex_lambda`, `nested_ternary`, `complex_comprehension`,
  `pointless_class`, `redundant_trailing_continue`, `lazy_any_type_hints`, `lazy_assert`) or a SAFETY
  GUARD (deliberate, conservative, do not drop as "style": `continue_in_while_loop` = infinite loop,
  `dynamic_star_call` = runtime arity crash, `objects_injected_into_runtime_memory` = runtime-state
  mutation). No check ships commented out (that trips ruff ERA); unwanted ones are deleted, not hidden.

---

## 9. Governance — humans are the softening vector

Agents already can't weaken the gate (`pyproject.toml` is in `FORBIDDEN_FILES`; the loop ejects their
edits). Config-as-code driving CI is normal, but moving the gate definition into a high-traffic file
means a weakening blends into ordinary diffs. Guardrails:

- **Branch protection + required status check + required review.**
- **`CODEOWNERS` on `pyproject.toml` and `.github/`** with "require review from code owners" — anyone
  can *propose* a gate change; a maintainer must *approve* it. `install` scaffolds a `CODEOWNERS`
  entry; docs recommend the branch-protection setup.
- **Optional** (off by default): `ci.yml` keeps a tiny hardcoded floor (min coverage; required check
  names) as an independent trust boundary, at the cost of a little duplication — for paranoid repos.

---

## 10. Gate-weakening warning (informational)

A non-blocking nudge for **humans** who weaken the gate.

- **What:** at commit/push, compare the `[tool.ralph]` being committed against `HEAD`'s. Flag only
  well-defined deltas: a **check removed**, **`min_coverage` lowered**, a **`forbidden_*` entry
  removed**.
- **Where:** runs on **both** `preflight` and `gate`. Printed as **one of the last lines** — if it
  prints first it scrolls away under the check output. Non-blocking; the human can reconfigure if it
  wasn't intended.
- **Shows up in CI too:** because CI runs `harness gate`, the same warning lands in the PR/CI log next
  to the diff — the loud complement to CODEOWNERS-forced review.
- **Cost:** one extra `git show HEAD:pyproject.toml` + one `tomllib` parse + a set/number compare,
  ~20 lines in `gate.py`. Runs once per commit, not in a hot loop. No new file, no new dep.
- **Limits (stated, not oversold):** only catches deltas vs the prior committed config (no baseline on
  first commit / history rewrite); watches the modeled `[tool.ralph]` fields only, not arbitrary
  `[tool.ruff]` loosening. A changed check *command* (e.g. dropping `--error`) is informational at
  most, not judged "weaker."

---

## 11. Sequencing

1. **`gate.py` reads `[tool.ralph]`** (with built-in defaults) — self-contained; behavior identical.
2. **`ci.yml` → `harness gate`**; delete the parity tests.
3. **`harness install` / `adopt`**: bundled template, greenfield vs adopt, path remapping, conflict
   policy, deps, `source_roots` detection, `CODEOWNERS`, `preferences.py` placement.
4. **Wheel packaging**: exclude tests/.github/scratchpad; ship templates + `ralph.sh`/`ralph.ps1`.
5. **Weakening warning** on preflight + gate.

Each step leaves the template's own behavior byte-identical and is independently shippable.

---

## Non-goals
- No orchestration, scheduling, per-agent scoping, or worktrees — Ralph stays dumb.
- No auto-merging of a host's existing tool configs (fragile) — warn and defer to the human.
- No generic "is this `[tool.ruff]` change weaker?" detection — out of scope by design.
