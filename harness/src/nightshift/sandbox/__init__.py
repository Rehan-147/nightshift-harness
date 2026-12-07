"""Sandbox layer: isolated, disposable environments for running customer code.

The rest of the harness depends only on `base` (the interface). Providers
(`docker` for local development and tests, `modal` for production) are
selected at startup and never imported by core modules.
"""

from nightshift.sandbox.base import (
    ExecResult,
    NetworkPolicy,
    Sandbox,
    SandboxError,
    SandboxProvider,
    SandboxSpec,
)

__all__ = [
    "ExecResult",
    "NetworkPolicy",
    "Sandbox",
    "SandboxError",
    "SandboxProvider",
    "SandboxSpec",
]
