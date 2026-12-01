"""Point the app at a throw-away workspace BEFORE expense_app is imported."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["EXPENSE_HOME"] = tempfile.mkdtemp(prefix="expense_test_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from expense_app import store  # noqa: E402

store.seed_sample_claims()
