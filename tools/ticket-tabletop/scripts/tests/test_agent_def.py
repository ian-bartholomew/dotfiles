from __future__ import annotations

import unittest

from helpers import SKILL

AGENT = SKILL / "agents" / "tabletop-engineer.md"


def parse_frontmatter(text: str) -> dict:
    head = text.split("---\n", 2)[1]
    out = {}
    for line in head.splitlines():
        name, _, value = line.partition(":")
        out[name.strip()] = value.strip()
    return out


class AgentDefTest(unittest.TestCase):
    def test_frontmatter(self):
        fm = parse_frontmatter(AGENT.read_text())
        self.assertEqual(fm["name"], "tabletop-engineer")
        self.assertEqual(fm["tools"], "Read, Grep, Glob")
        self.assertEqual(fm["model"], "sonnet")
        self.assertEqual(fm["color"], "cyan")
        self.assertEqual(fm["maxTurns"], "25")
        self.assertIn("never changes anything real", fm["description"])

    def test_brief_version_and_schema(self):
        body = AGENT.read_text()
        self.assertIn("brief_version: 1", body)
        self.assertIn('"estimate_points"', body)

    def test_no_em_dash(self):
        self.assertNotIn("—", AGENT.read_text())


if __name__ == "__main__":
    unittest.main()
