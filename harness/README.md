# Nightshift Harness

The repair engine: an agent harness in Python. Development and tests use local Docker sandboxes; a Modal provider for production is drafted.

The modules below are listed in the order they were built.

## Stage 1: Safety core (no AI yet)

| Module | Purpose |
|---|---|
| `states.py` | Repair job state machine; the only authority on legal state changes |
| `redaction.py` | Removes secrets and personal data before storing and before every prompt |
| `fingerprint.py` | Stable error fingerprints so one bug becomes one incident |
| `policy.py` | Per-stage tool, file-write and command rules the model cannot override |
| `budget.py` | Hard per-job limits on cost, tool calls, model calls, time and fix attempts |

## Stage 1.5: Evidence and redaction upgrades

| Module | Purpose |
|---|---|
| `redaction.py` | Labeled placeholders (`[REDACTED:github_token]`), redact/block/audit rules, card-number detection, consistent `[EMAIL_n]`/`[IP_n]` placeholders per job, value-free match report |
| `evidence.py` | Groups noisy logs into counted, time-ranged groups with an error-type taxonomy, so one rare real error is never hidden by a burst of common ones |

Order of use: **redact first, then compact.** `evidence.py` assumes its input is already redacted.

## Stage 2: Sandbox layer

| Module | Purpose |
|---|---|
| `sandbox/base.py` | Provider-neutral interface and security contract (no host env, no credentials, one-way network lock, hard lifetime, safe paths, capped output) |
| `sandbox/docker.py` | Local provider for development and tests: no network, read-only root, non-root, no capabilities, resource limits |
| `sandbox/modal_provider.py` | Production provider. **Draft, not yet run**; needs a Modal account (`uv sync --group modal`) |
| `tools.py` | The model's only route into a sandbox: policy, then budget, then sandbox, then redaction and size cap |
| `capabilities.py` | Repo profile: package manager, framework, test runner, and an honest verification strength |

## Stage 3: Bug zoo

| Module | Purpose |
|---|---|
| `workspace.py` | Builds the repo tar, installs dependencies with network, then locks the network |
| `zoo/scenario.py` | Loads scenarios; gives the agent only the incident and repo files |
| `zoo/scoring.py` | Scores one agent output: reproduction, hidden tests, regressions, policy, secret leaks |
| `zoo/runner.py` | Runs an agent over the zoo; oracle, null and cheater baseline agents; Markdown report |

```bash
docker build -t nightshift/node22:dev images/node22
uv run python -m nightshift.zoo validate
```

See [../bugzoo/README.md](../bugzoo/README.md) for the scenario format.

## Stage 4: Agent loop and repair engine

| Module | Purpose |
|---|---|
| `llm/base.py` | Provider-neutral model interface, tool specs, stable error kinds |
| `llm/anthropic_client.py` | Anthropic SDK client: per-stage effort, strict tools, refusal fallbacks, prompt caching |
| `loop.py` | Our tool loop: finish tool per stage, stagnation guard, context trimming, budget checks |
| `stages.py` | Prompts, tool and finish schemas, the case file, and the code check that a reproduction matches production |
| `engine.py` | Runs one incident through every stage with the state machine; stops at "ready to publish" |
| `journal.py` | Step-by-step record of a run, safe to keep (no customer code) |

Live run against the bug zoo (spends API credit; dev split only unless `--include-holdout`):

```bash
cp .env.example .env   # then add one model key
uv run --env-file .env python -m nightshift.zoo run --journals ../runs/journals --report ../runs/report.md
```

It prints the maximum possible spend and stops until you re-run with `--yes`.

Docker tests run automatically when Docker Desktop is running and are skipped otherwise:

```bash
uv run pytest -m docker
```

## Run the tests and checks

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

CI runs all of these on every push and pull request.
