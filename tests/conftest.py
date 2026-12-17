import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))
FIXTURES = ROOT / "tests" / "fixtures"


def pytest_configure(config):
    """Keep throwaway git repositories in memory when possible: on a busy hard disk each git
    commit and push in the runs-branch tests otherwise costs seconds."""
    import os
    shm = Path("/dev/shm")
    if config.option.basetemp is None and shm.is_dir() and os.access(shm, os.W_OK):
        # A fixed folder: pytest empties a given basetemp at the start of each run, so memory
        # use stays at one run's worth.
        config.option.basetemp = str(shm / f"tcw-pytest-{os.getuid()}")
