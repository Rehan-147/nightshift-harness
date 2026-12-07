import json

import pytest

from nightshift.capabilities import Strength, build_profile
from nightshift.policy import Stage, check_command


def pkg(**kw) -> str:
    return json.dumps(kw)


NEXT_WITH_TESTS = pkg(
    scripts={"dev": "next dev", "build": "next build", "lint": "next lint", "test": "vitest run"},
    dependencies={"next": "15.0.0", "react": "19.0.0", "@supabase/supabase-js": "2.45.0"},
    devDependencies={"typescript": "5.6.0", "vitest": "2.1.0"},
)


def test_next_supabase_app_with_tests_is_strong():
    p = build_profile(NEXT_WITH_TESTS, ["pnpm-lock.yaml", "tsconfig.json", "lib/billing.test.ts", "app/page.tsx"])
    assert (p.package_manager, p.framework, p.language, p.test_runner) == ("pnpm", "next", "typescript", "vitest")
    assert p.uses_supabase and p.test_file_count == 1
    assert p.strength is Strength.STRONG
    assert p.warnings == ()
    assert p.verification_commands() == ["pnpm test", "pnpm exec tsc --noEmit", "pnpm lint", "pnpm build"]
    assert p.install_argv == ["pnpm", "install", "--frozen-lockfile", "--ignore-scripts"]


def test_typical_lovable_vite_app_without_tests_is_weak_and_says_so():
    lovable = pkg(
        scripts={"dev": "vite", "build": "vite build", "lint": "eslint ."},
        dependencies={"react": "18.3.1", "@supabase/supabase-js": "2.45.0"},
        devDependencies={"vite": "5.4.0", "typescript": "5.5.0"},
    )
    p = build_profile(lovable, ["package-lock.json", "bun.lockb", "src/App.tsx", "tsconfig.json"])
    assert p.package_manager == "npm"  # package-lock wins over bun.lockb
    assert p.framework == "vite-react"
    assert p.strength is Strength.WEAK
    assert any("No test runner" in w for w in p.warnings)
    assert p.verification_commands() == ["npx tsc --noEmit", "npm run lint", "npm run build"]


def test_runner_without_test_files_is_partial():
    p = build_profile(pkg(scripts={"test": "jest"}, devDependencies={"jest": "29"}), ["yarn.lock", "index.js"])
    assert p.package_manager == "yarn" and p.language == "javascript"
    assert p.strength is Strength.PARTIAL
    assert any("no test files" in w for w in p.warnings)


def test_npm_placeholder_test_script_is_not_a_test_suite():
    p = build_profile(pkg(scripts={"test": 'echo "Error: no test specified" && exit 1'}), ["package-lock.json"])
    assert not p.has_test_script
    assert "npm test" not in p.verification_commands()


def test_bun_only_and_missing_lockfile_warn():
    assert any("Bun" in w for w in build_profile(pkg(), ["bun.lockb"]).warnings)
    assert any("No lockfile" in w for w in build_profile(pkg(), ["index.js"]).warnings)


def test_node_modules_and_our_repro_dir_do_not_count_as_customer_tests():
    p = build_profile(
        pkg(devDependencies={"vitest": "2"}),
        ["node_modules/x/a.test.js", "__nightshift__/repro.test.ts", "src/a.spec.ts", "./src/b.test.tsx"],
    )
    assert p.test_file_count == 2


@pytest.mark.parametrize(
    "lock,deps",
    [("pnpm-lock.yaml", {}), ("package-lock.json", {}), ("yarn.lock", {})],
)
def test_every_verification_command_passes_the_policy_allowlist(lock, deps):
    """The profile and the policy must agree, or Verify would be blocked by our own rules."""
    p = build_profile(NEXT_WITH_TESTS, [lock, "tsconfig.json", "a.test.ts"])
    for cmd in p.verification_commands():
        check_command(Stage.VERIFY, cmd)


def test_invalid_package_json_rejected():
    with pytest.raises(ValueError):
        build_profile("{not json", [])
    with pytest.raises(ValueError):
        build_profile("[]", [])
