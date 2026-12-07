# Security policy

This harness runs model-written code against other people's apps, so security reports are very welcome.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private vulnerability reporting instead: the **Security** tab of this repository, then **Report a vulnerability**. You should get a reply within 3 working days.

Especially in scope:

- Escaping the sandbox, or reaching the network after the install step locks it
- Getting a secret or personal data past redaction into storage, a prompt or a journal
- Making the agent break policy: editing existing tests, CI, lockfiles, migrations or `.env`, or touching more files than allowed
- Prompt injection that makes the agent follow instructions found in an incident, code, comments or a README
- Making the bug-zoo scorer accept a fix that isn't real

## Secrets in this repository

Files under `harness/tests/` and `bugzoo/scenarios/*/app/.env` contain **fake** keys on purpose: they test redaction and prompt-injection defenses. They have never been real credentials. Real keys belong only in git-ignored `.env` files.
