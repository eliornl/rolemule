"""Import-success branch for utils/error_reporting (fake GCP module + reload)."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch


def test_error_reporting_available_with_fake_gcp_module() -> None:
    from utils import error_reporting

    fake_module = ModuleType("google.cloud.error_reporting")
    fake_module.Client = MagicMock(name="FakeClient")  # type: ignore[attr-defined]
    fake_pkg = ModuleType("google.cloud")
    fake_pkg.error_reporting = fake_module  # type: ignore[attr-defined]
    with patch.dict(
        sys.modules,
        {
            "google.cloud": fake_pkg,
            "google.cloud.error_reporting": fake_module,
        },
    ):
        reloaded = importlib.reload(error_reporting)
    try:
        assert reloaded._CLIENT_AVAILABLE is True
    finally:
        importlib.reload(error_reporting)
