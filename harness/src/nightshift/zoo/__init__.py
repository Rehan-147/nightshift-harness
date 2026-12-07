"""Bug zoo: realistic broken apps with answer keys, used to measure the repair engine.

Discipline:
  - The agent sees only `AgentView`: the incident and the repo files. Never the
    scenario id, the expectations, the hidden tests or the reference fix.
  - Scenarios are split into `dev` and `holdout`; holdout results are never
    used to tune prompts.
  - Groups cover clear bugs, misleading evidence, prompt injection and cases
    where the honest answer is "no code fix".
"""
