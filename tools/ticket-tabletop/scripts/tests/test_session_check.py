from __future__ import annotations

import os
import subprocess
import sys

from helpers import SKILL, TabletopTestCase

SCRIPT = SKILL / "scripts" / "session_check.py"


class SessionCheckTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        (self.dir / ".control").mkdir()
        (self.dir / ".control" / "tabletop-settings.json").write_text("{}")

    def run_check(self, env_dir):
        env = {k: v for k, v in os.environ.items() if k != "TABLETOP_SESSION_DIR"}
        if env_dir is not None:
            env["TABLETOP_SESSION_DIR"] = env_dir
        return subprocess.run([sys.executable, str(SCRIPT), str(self.dir)], env=env, capture_output=True, text=True)

    def test_matching_env_passes(self):
        self.assertEqual(self.run_check(os.path.realpath(self.dir)).returncode, 0)

    def test_no_env_fails(self):
        proc = self.run_check(None)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("run this through the tabletop launcher", proc.stderr)

    def test_mismatched_env_fails(self):
        self.assertEqual(self.run_check(str(self.root)).returncode, 2)

    def test_missing_settings_fails(self):
        (self.dir / ".control" / "tabletop-settings.json").unlink()
        proc = self.run_check(os.path.realpath(self.dir))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("run this through the tabletop launcher", proc.stderr)
