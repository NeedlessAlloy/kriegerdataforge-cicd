"""
Unit tests for the tenant entry-point scripts.

Tiffany's `tiffanys-space/db_backup.py` is a 3-line wrapper that calls run_backup(app_name="tiffanys-space"). These
tests verify the correct app_name is passed by running it via runpy.run_path() (which triggers the
if __name__ == "__main__" block) with common.db_backup_base mocked so nothing actually runs.

The hub's and fitness's wrappers, `auth/db_backup.py` and `fitness-app/db_backup.py`, are retired (D-119), since
their databases are backed up and restored by the reusable `db-backup.yml` and `db-restore.yml` (D-111), so these
tests also hold that neither comes back.
"""

from __future__ import annotations

import runpy
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


def _run_script_as_main(script_path: Path) -> MagicMock:
    """
    Execute script_path as __main__ with common.db_backup_base mocked.
    Returns the mock for run_backup so callers can assert on it.
    """
    mock_run_backup        = MagicMock()
    mock_module            = MagicMock()
    mock_module.run_backup = mock_run_backup

    with patch.dict(
        "sys.modules",
        {
            "common": MagicMock(),
            "common.db_backup_base": mock_module,
        },
    ):
        runpy.run_path(str(script_path), run_name = "__main__")

    return mock_run_backup


@pytest.mark.parametrize("tenant", ["auth", "fitness-app"])
def test_the_retired_wrappers_and_their_templates_are_gone(tenant: str) -> None:
    # the hub's and fitness's databases are backed up by the reusable workflows alone (D-111, D-119), so neither the
    # wrapper nor the env file template that pointed it at a database comes back
    folder = SCRIPTS_DIR / tenant
    assert not (folder / "db_backup.py").exists()
    assert not (folder / ".env.backup.example").exists()


class TestTiffanysSpaceDbBackup:
    def test_calls_run_backup_with_tiffanys_space_app_name(self):
        mock_run = _run_script_as_main(SCRIPTS_DIR / "tiffanys-space" / "db_backup.py")
        mock_run.assert_called_once_with(app_name = "tiffanys-space")


    def test_called_exactly_once(self):
        mock_run = _run_script_as_main(SCRIPTS_DIR / "tiffanys-space" / "db_backup.py")
        assert mock_run.call_count == 1


    def test_not_called_when_imported_not_as_main(self):
        mock_run_backup        = MagicMock()
        mock_module            = MagicMock()
        mock_module.run_backup = mock_run_backup

        with patch.dict(
            "sys.modules",
            {"common": MagicMock(), "common.db_backup_base": mock_module},
        ):
            runpy.run_path(
                str(SCRIPTS_DIR / "tiffanys-space" / "db_backup.py"),
                run_name = "not_main",
            )

        mock_run_backup.assert_not_called()
