---
tags: [adversarial-review]
max_turns: 60
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Write, Edit, Bash, Agent]
---

/adversarial-review plan.md

Already caught in my self-review, and fixed: the DLQ originally had no maxReceiveCount, and the publish happened before the transaction committed. Don't re-raise those.

Input files: plan.md
