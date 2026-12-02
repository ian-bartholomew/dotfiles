from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import SKILL

from tabletop_lib import SESSION_SCRIPTS

ENTRY_POINTS = [*SESSION_SCRIPTS, "verify_audit", "launch"]
LOCAL_IMPORT = re.compile(r"^(from|import) (tabletop_lib|world|validate_catalog|aws_readonly|tabletop_audit)\b", re.M)


class BytecodeTests(unittest.TestCase):
    def test_flag_set_before_local_imports(self):
        for name in ENTRY_POINTS:
            with self.subTest(name=name):
                text = (SKILL / "scripts" / f"{name}.py").read_text()
                flag = text.find("sys.dont_write_bytecode = True")
                first = LOCAL_IMPORT.search(text)
                self.assertNotEqual(flag, -1)
                self.assertTrue(first is None or flag < first.start())

    def test_scripts_leave_no_pycache(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            for sub in ("scripts", "hooks"):
                shutil.copytree(SKILL / sub, tmp / sub, ignore=shutil.ignore_patterns("__pycache__", "tests"))
            for name in ("kinds.txt", "severity.txt", "aws-allowlist.txt"):
                shutil.copy(SKILL / name, tmp / name)
            # Some interpreters cache bytecode under a global prefix; pin it here so any write shows up.
            env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
            env["PYTHONPYCACHEPREFIX"] = str(tmp / "pyc")
            for name in ENTRY_POINTS:
                subprocess.run([sys.executable, str(tmp / "scripts" / f"{name}.py")], env=env, capture_output=True,
                               cwd=tmp, timeout=30)
            subprocess.run([sys.executable, str(tmp / "hooks" / "tabletop_guard.py"), "--settings", str(tmp / "x")],
                           env=env, capture_output=True, input=b"{}", timeout=30)
            local = {p.stem for p in (tmp / "scripts").glob("*.py")} | {p.stem for p in (tmp / "hooks").glob("*.py")}
            written = [str(p.relative_to(tmp)) for p in tmp.rglob("*.pyc") if p.name.split(".")[0] in local]
            self.assertEqual(sorted(written), [])
            self.assertEqual(sorted(str(p.relative_to(tmp)) for p in tmp.rglob("__pycache__")), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
