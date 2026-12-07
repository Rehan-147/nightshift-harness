"""The Modal provider can't run without an account; these tests only pin its offline behavior."""

import importlib.util

import pytest

from nightshift.sandbox.base import SandboxError

MODAL_INSTALLED = importlib.util.find_spec("modal") is not None


def test_module_imports_without_modal_sdk():
    import nightshift.sandbox.modal_provider as mp  # must not import `modal` at module load

    assert mp.APP_NAME == "nightshift-sandboxes"


@pytest.mark.skipif(MODAL_INSTALLED, reason="Modal SDK installed; this checks the missing-SDK path")
def test_clear_error_when_sdk_missing():
    from nightshift.sandbox.modal_provider import ModalSandboxProvider

    with pytest.raises(SandboxError, match="uv sync --group modal"):
        ModalSandboxProvider()
