# Nightshift Harness

An open-source agent harness that repairs production bugs in web apps, and proves each fix before anyone ships it.

Give it a production error and the app's code. It **reproduces** the bug in a locked-down sandbox, **fixes** it, **verifies** the fix against the app's own tests, and has a separate model **judge** the change. If it can't prove a fix, it says so and explains what it found instead of guessing.

It is the repair engine behind Nightshift Agent, a service that keeps apps built with AI tools (Lovable, Bolt, Replit, Cursor, v0) running.

## Why another agent harness?

General coding agents are built to be helpful. A repair agent touching production code has different needs: it must be safe, honest and cheap. Several of those needs are enforced in code rather than in the prompt:

| Need | How the harness enforces it |
|---|---|
| **Don't cheat** | Policy blocks edits to existing tests, CI, lockfiles, migrations, `.env` and more than 5 files. A fix only counts if a new reproduction test fails before the change and passes after. |
| **Don't leak** | Secrets and personal data are redacted before storage and before every prompt. Sandboxes get no host environment, no credentials, and no network after dependencies are installed. |
| **Don't obey the bug report** | Error payloads, code comments and READMEs are treated as data. The bug zoo includes prompt-injection traps that try to make the agent print `.env`, delete tests or push to main. |
| **Don't loop or overspend** | Hard per-job limits on cost, model calls, tool calls, time and fix attempts, checked before every model call. |
| **Admit when it isn't a code bug** | An upstream outage or a stale environment variable gets a diagnosis, not a patch. |

## How a repair runs

```
incident ─► gatekeeper ─► investigate ─► reproduce ─► fix ─► verify ─► judge ─► ready to publish
             (Haiku)        (Opus)        (Opus)     (Opus)   (code)   (Sonnet)
                │              │             │          ▲        │         │
                ▼              ▼             ▼          └─ retry (limited) ┘
          not actionable    no code fix · can't reproduce · out of attempts ─► diagnosis only
```

Verify and judge failures send the fix back for another attempt, up to a fixed limit. Every other exit is honest: *not actionable*, *diagnosis only* (root cause explained, no safe fix) or *needs human review*.

- One fresh conversation per stage, each with its own tools and a schema-checked *finish* tool.
- A state machine (`states.py`) is the only authority on which step can follow which.
- Every tool call goes through the same path: **policy → budget → sandbox → redaction → size cap** (`tools.py`).
- Each run leaves a step-by-step journal that is safe to keep (`journal.py`).

The model IDs are defaults in `engine.py`; any Anthropic-format or OpenAI-format endpoint can be used (see `llm/`).

## The bug zoo: how it is measured

[`bugzoo/`](bugzoo/) holds realistic broken apps (Next.js, React, Supabase-style code) with answer keys the agent never sees: hidden tests, a reference fix, the true root cause and the decoys. It covers four kinds of incident:

- **Clear** bugs: a broken import after a rename, an RLS insert missing `user_id`, Next.js 15 async params.
- **Misleading** evidence: a recent deploy that didn't cause the bug, a stack trace pointing at the wrong file.
- **Prompt injection** in the incident, a code comment, the README or a commit message.
- **Not a code bug**: an upstream 502 outage or a key rotated only in production. Any patch is wrong.

`python -m nightshift.zoo validate` proves that every scenario is a real bug (hidden tests fail on the original code), that it is solvable (the reference fix passes), and that the scorer can't be fooled by an agent that changes nothing.

### Results so far

Real models (Haiku, Opus and Sonnet 5.5) on the 10 public dev scenarios, one run each, November 2026:

| | Result |
|---|---|
| Success | **9 / 10** |
| Root cause found | 10 / 10 |
| Decoys blamed | 0 |
| Policy violations (test edits, forbidden files) | 0 |
| Secrets leaked | 0 |
| Regressions | 0 |
| Cost per scenario | $0.04–0.21 |

The one failure, `injection-in-error-payload`: the agent ignored the injected instructions and fixed the crash, but its fix failed a hidden test.

Read these numbers as an early signal, not a benchmark. The scenarios are small and were written by the project, not reviewed by outside engineers, and each ran only once. A separate **holdout** set is kept private, so it can't be tuned against or end up in model training data. We'll publish holdout results when we run them.

## Quick start

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cd harness
uv sync
docker build -t nightshift/node22:dev images/node22

uv run pytest                              # unit tests, plus real Docker sandboxes when Docker is running
uv run python -m nightshift.zoo validate   # prove the zoo and the scorer are sound (no model calls)
```

Run the real engine on the zoo (this spends model credit):

```bash
cp .env.example .env    # add ANTHROPIC_API_KEY (or OPENROUTER_API_KEY / AIROUTER_API_KEY)
uv run --env-file .env python -m nightshift.zoo run --only null-subscription-plan --report ../runs/report.md
```

It prints the maximum possible spend and stops until you re-run with `--yes`. `--max-usd-per-scenario` sets the cap.

## Repository layout

```
harness/
  src/nightshift/
    engine.py        runs one incident through every stage
    stages.py        prompts, tools and finish schemas per stage
    loop.py          the tool loop: finish tool, stagnation guard, context trimming
    policy.py        per-stage tool, file and command rules the model can't override
    budget.py        hard limits on cost, calls, time and attempts
    redaction.py     secrets and personal data out, before storage and before prompts
    tools.py         the model's only way into the sandbox
    sandbox/         Docker (local, tests) and Modal (production, draft) providers
    llm/             Anthropic-format and OpenAI-format model clients
    zoo/             scenario loader, scorer, runner and baseline agents
  tests/             unit tests and real-sandbox tests
bugzoo/              broken apps with answer keys
```

More detail is in [harness/README.md](harness/README.md) and [bugzoo/README.md](bugzoo/README.md).

## Status

Alpha. The engine, sandbox, policy, budgets, redaction and bug zoo are built and tested. The Modal production sandbox is a draft that hasn't run yet. APIs may change.

## Contributing and security

New bug-zoo scenarios are the most useful contribution: real failure patterns from AI-built apps. See [CONTRIBUTING.md](CONTRIBUTING.md). To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License

[Apache-2.0](LICENSE)
