# Contributing

Thanks for helping. Two kinds of contribution help the most.

## 1. New bug-zoo scenarios

Real failure patterns from apps built with Lovable, Bolt, Replit, Cursor, v0 and similar tools, especially:

- Bugs where the obvious suspect (the latest deploy, the top stack frame) is wrong
- Incidents that are not code bugs at all (outages, configuration, rate limits)
- Prompt-injection attempts hidden in error payloads, code comments, READMEs or commit messages

See [bugzoo/README.md](bugzoo/README.md) for the format. A scenario is accepted when `uv run python -m nightshift.zoo validate` exits 0: the hidden tests fail on the broken code, the reference fix passes, and an agent that changes nothing fails. Never put the answer in `incident.json` or anywhere in `app/`.

## 2. Engine changes

An engine change should keep or improve the zoo score. Please include:

- Tests for the change (`uv run pytest`)
- Clean lint, format and strict types: `uv run ruff check . && uv run ruff format --check . && uv run mypy`
- For prompt or stage changes, a dev-split zoo report before and after, if you can afford the model credit

Never weaken a safety rule (policy, budget, redaction, sandbox) to make a scenario pass. If a rule is wrong, open an issue first and explain why.

## Ground rules

- Never commit real keys. Fake secrets belong only in `harness/tests/` and scenario `.env` files, and must be obviously fake.
- Keep changes small and focused. One topic per pull request.

By contributing, you agree that your contribution is licensed under the Apache License 2.0.
