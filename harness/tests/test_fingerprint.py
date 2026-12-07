from nightshift.fingerprint import compute_fingerprint, normalize_message, parse_in_app_frames

STACK_A = """TypeError: Cannot read properties of undefined (reading 'plan')
    at getPlan (https://app.example.com/_next/static/chunks/app/billing/page-3f2a9b1c4d.js:12:345)
    at CheckoutPage (https://app.example.com/_next/static/chunks/app/checkout/page-9e8d7c6b5a.js:88:21)
    at renderWithHooks (https://app.example.com/_next/static/chunks/node_modules/react-dom/cjs/react-dom.js:1:999)
"""

# Same bug, after a new deploy: different build hashes, line numbers, host and query string.
STACK_B = """TypeError: Cannot read properties of undefined (reading 'plan')
    at getPlan (https://my-app-git-main.vercel.app/_next/static/chunks/app/billing/page-0a1b2c3d4e.js:14:7?v=2)
    at CheckoutPage (https://my-app-git-main.vercel.app/_next/static/chunks/app/checkout/page-1234abcd99.js:90:3)
    at renderWithHooks (https://my-app-git-main.vercel.app/_next/static/chunks/node_modules/react-dom/cjs/react-dom.js:2:1)
"""

STACK_OTHER = """TypeError: Cannot read properties of undefined (reading 'plan')
    at getInvoice (https://app.example.com/_next/static/chunks/app/billing/page-3f2a9b1c4d.js:30:1)
"""


def test_same_bug_across_deploys_has_same_fingerprint():
    a = compute_fingerprint("TypeError", "Cannot read properties of undefined (reading 'plan')", STACK_A)
    b = compute_fingerprint("TypeError", "Cannot read properties of undefined (reading 'plan')", STACK_B)
    assert a.value == b.value


def test_different_function_gives_different_fingerprint():
    a = compute_fingerprint("TypeError", "x", STACK_A)
    c = compute_fingerprint("TypeError", "x", STACK_OTHER)
    assert a.value != c.value


def test_library_frames_are_ignored():
    frames = parse_in_app_frames(STACK_A)
    assert all("node_modules" not in f for f in frames)
    assert frames[0].startswith("getPlan@")


def test_message_normalization_strips_variable_parts():
    m1 = normalize_message('User 4821 not found: "alice" id=3fa85f64-5717-4562-b3fc-2c963f66afa6')
    m2 = normalize_message('User 77 not found: "bob" id=6ba7b810-9dad-11d1-80b4-00c04fd430c8')
    assert m1 == m2


def test_numbers_with_units_normalize_but_identifiers_do_not():
    assert normalize_message("timed out after 3000ms") == normalize_message("timed out after 45ms")
    assert normalize_message("reading k0") != normalize_message("reading k1")


def test_no_stack_falls_back_to_normalized_message():
    a = compute_fingerprint("FetchError", "request to /api/orders/123 failed, status 500", None)
    b = compute_fingerprint("FetchError", "request to /api/orders/987 failed, status 500", "")
    assert a.value == b.value


def test_fingerprint_is_stable_length_hex():
    fp = compute_fingerprint("Error", "boom", STACK_A)
    assert len(fp.value) == 32
    int(fp.value, 16)
