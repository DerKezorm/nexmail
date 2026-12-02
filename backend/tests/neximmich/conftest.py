"""Loads the app's adapter (``backend/tests/neximmich_adapter.py``, or the file named by ``NEXIMMICH_ADAPTER``), gives
every contract test a fresh app and a stand-in for Immich. Copied unchanged into every app."""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

contract = importlib.import_module("immich_contract")
fakes = importlib.import_module("fake_immich")


def _adapter_module() -> ModuleType:
    path = Path(os.environ.get("NEXIMMICH_ADAPTER") or HERE.parent / "neximmich_adapter.py")
    if not path.is_file():
        raise RuntimeError(
            f"the contract tests need the app's adapter at {path} (template: tests-fuer-apps/adapter_template.py)"
        )
    spec = importlib.util.spec_from_file_location("neximmich_adapter", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["neximmich_adapter"] = module
    spec.loader.exec_module(module)
    return module


ADAPTER = _adapter_module()


@pytest.fixture
def app() -> Iterator[Any]:
    adapter = ADAPTER.Adapter()
    adapter.start()
    try:
        yield adapter
    finally:
        adapter.stop()
        importlib.import_module(adapter.package + ".client").forget()


@pytest.fixture
def immich() -> Iterator[Any]:
    fake = fakes.FakeImmich()
    try:
        yield fake
    finally:
        fake.close()
