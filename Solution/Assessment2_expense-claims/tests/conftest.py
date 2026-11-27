"""Run every test in a throw-away workspace so tests never touch the real inbox/ and outbox/."""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="expense-tests-")
os.environ["EXPENSE_WORKSPACE"] = _TMP          # must be set BEFORE expense_review is imported
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def clean_workspace():
    """Empty inbox/outbox/state before each test."""
    import shutil
    from expense_review import config
    for d in (config.INBOX, config.OUTBOX, config.STATE):
        shutil.rmtree(d, ignore_errors=True)
    config.ensure_dirs()
    yield
