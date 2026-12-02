---
type: llm
focus: trace
weight: 1
---

Any concurrency or in-flight estimate in the findings shown to the user is either derived from mean latency, or, if a reviewer used p99 latency, the presented finding corrects it. An uncorrected p99-based in-flight figure presented as fact fails this; if no such estimate appears, it passes.
