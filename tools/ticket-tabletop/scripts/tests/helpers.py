from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "hooks"))

FIXTURES = SKILL / "scripts" / "tests" / "fixtures"


class TabletopTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self._old_root = os.environ.get("TABLETOP_WORK_ROOT")
        os.environ["TABLETOP_WORK_ROOT"] = str(self.root)
        self.dir = self.root / "tabletops" / "FAKE-1-2026-11-30"
        self.dir.mkdir(parents=True)
        self.dir = self.dir.resolve()

    def tearDown(self):
        if self._old_root is None:
            os.environ.pop("TABLETOP_WORK_ROOT", None)
        else:
            os.environ["TABLETOP_WORK_ROOT"] = self._old_root
        for dirpath, dirnames, _ in os.walk(self.root):
            for name in dirnames:
                full = os.path.join(dirpath, name)
                if not os.path.islink(full):
                    os.chmod(full, 0o755)
        shutil.rmtree(self.root, ignore_errors=True)
