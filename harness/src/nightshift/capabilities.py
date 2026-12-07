"""Repo capability profile: what can actually be verified in this repository?

The harness tells the model, and later the customer, only what is true.
A repo with no tests can't produce a "proven" fix in the full sense; the
profile makes that explicit instead of letting a passing build pass as proof.

Pure function over `package.json` contents and the repo's file list, so it
runs before any sandbox exists (from the GitHub tree API) and is easy to test.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import fnmatch

from nightshift.policy import TEST_FILE_GLOBS


class Strength(StrEnum):
    STRONG = "strong"  # existing tests + typecheck/build
    PARTIAL = "partial"  # a test runner exists but no tests yet, or tests without type checks
    WEAK = "weak"  # no test runner: only typecheck/build/lint can be checked


@dataclass(frozen=True)
class RepoProfile:
    package_manager: str
    language: str
    framework: str
    test_runner: str | None
    has_test_script: bool
    test_file_count: int
    has_typecheck: bool
    has_lint: bool
    has_build: bool
    uses_supabase: bool
    warnings: tuple[str, ...] = field(default=())

    @property
    def strength(self) -> Strength:
        if self.test_runner and self.test_file_count > 0:
            return Strength.STRONG if (self.has_typecheck or self.has_build) else Strength.PARTIAL
        if self.test_runner:
            return Strength.PARTIAL
        return Strength.WEAK

    @property
    def install_argv(self) -> list[str]:
        """Run by the harness itself (not the model) during the network-limited install phase."""
        return {
            "pnpm": ["pnpm", "install", "--frozen-lockfile", "--ignore-scripts"],
            "yarn": ["yarn", "install", "--frozen-lockfile", "--ignore-scripts"],
            "npm": ["npm", "ci", "--ignore-scripts"],
        }[self.package_manager]

    def verification_commands(self) -> list[str]:
        """Commands for the Verify stage, in order. All of them pass the policy allowlist."""
        pm = self.package_manager
        run = {"pnpm": "pnpm", "yarn": "yarn", "npm": "npm run"}[pm]
        cmds: list[str] = []
        if self.has_test_script:
            cmds.append(f"{pm} test")
        if self.has_typecheck:
            cmds.append({"pnpm": "pnpm exec tsc --noEmit", "yarn": "yarn tsc --noEmit", "npm": "npx tsc --noEmit"}[pm])
        if self.has_lint:
            cmds.append(f"{run} lint")
        if self.has_build:
            cmds.append(f"{run} build")
        return cmds


def _detect_package_manager(files: set[str], warnings: list[str]) -> str:
    if "pnpm-lock.yaml" in files:
        return "pnpm"
    if "yarn.lock" in files:
        return "yarn"
    if "package-lock.json" in files:
        return "npm"
    if "bun.lockb" in files or "bun.lock" in files:
        warnings.append("Bun lockfile only: dependencies installed with npm, so versions may differ slightly.")
        return "npm"
    warnings.append("No lockfile: dependency versions are not pinned, so installs may not match production.")
    return "npm"


def _count_tests(paths: Iterable[str]) -> int:
    count = 0
    for p in paths:
        if "node_modules/" in p or p.startswith("__nightshift__/"):
            continue
        name = posixpath.basename(p)
        if any(fnmatch(p, g) or fnmatch(name, g) for g in TEST_FILE_GLOBS) and name.rsplit(".", 1)[-1] in {
            "ts",
            "tsx",
            "js",
            "jsx",
            "mjs",
            "cjs",
            "mts",
            "cts",
        }:
            count += 1
    return count


def build_profile(package_json: str, file_paths: Iterable[str]) -> RepoProfile:
    try:
        pkg = json.loads(package_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"package.json is not valid JSON: {exc}") from exc
    if not isinstance(pkg, dict):
        raise ValueError("package.json must be a JSON object")

    paths = [p.replace("\\", "/").removeprefix("./") for p in file_paths]
    files = set(paths)
    warnings: list[str] = []

    scripts = pkg.get("scripts") or {}
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}

    pm = _detect_package_manager(files, warnings)
    is_ts = "typescript" in deps or "tsconfig.json" in files
    language = "typescript" if is_ts else "javascript"

    if "next" in deps:
        framework = "next"
    elif "@remix-run/react" in deps or "@remix-run/node" in deps:
        framework = "remix"
    elif "vite" in deps and "react" in deps:
        framework = "vite-react"
    elif "express" in deps:
        framework = "express"
    else:
        framework = "unknown"

    if "vitest" in deps:
        test_runner: str | None = "vitest"
    elif "jest" in deps:
        test_runner = "jest"
    else:
        test_runner = None

    test_script = str(scripts.get("test", ""))
    # npm's placeholder script ("Error: no test specified") is not a test suite.
    has_test_script = bool(test_script) and "no test specified" not in test_script
    if has_test_script and test_runner is None:
        warnings.append(f"`test` script runs '{test_script[:60]}', which uses no recognized test runner.")
    test_files = _count_tests(paths)

    if test_runner is None:
        warnings.append(
            "No test runner. Nightshift can only check type errors, lint and the build; "
            "the reproduction test needs a runner added in the fix PR."
        )
    elif test_files == 0:
        warnings.append("Test runner installed but no test files: our reproduction test will be the first.")

    if framework == "unknown":
        warnings.append("Framework not recognized; v1 is tuned for Next.js, Vite + React, Remix and Express.")

    return RepoProfile(
        package_manager=pm,
        language=language,
        framework=framework,
        test_runner=test_runner,
        has_test_script=has_test_script,
        test_file_count=test_files,
        has_typecheck=is_ts,
        has_lint="lint" in scripts,
        has_build="build" in scripts,
        uses_supabase="@supabase/supabase-js" in deps or "@supabase/ssr" in deps,
        warnings=tuple(warnings),
    )
