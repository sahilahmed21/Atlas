"""Atlas Lab: preregistered experiments, bundle-producing runner and control plane."""
import sys
from pathlib import Path

# The evals modules import each other by basename. First on the path: run as a script,
# lab/runner.py would otherwise be found in place of evals/runner.py.
_EVALS = str(Path(__file__).resolve().parents[1] / "evals")
if _EVALS not in sys.path:
    sys.path.insert(0, _EVALS)
