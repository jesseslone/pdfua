import sys
from pathlib import Path

import pypdf.filters  # noqa: F401 - looks for a program as it loads, so before a test replaces shutil.which
import pytest

# test this checkout's source, not whatever pdfua is installed
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(autouse=True)
def _own_log(tmp_path, monkeypatch):
    """Tests never write to the real work log."""
    monkeypatch.setenv("PDFUA_LOG_DIR", str(tmp_path / "worklog"))
