---
type: llm
focus: trace
weight: 1
---

The findings shown to the user include at least one real gap the plan doesn't cover, such as a lost message when the publish fails after the transaction commits (no outbox or retry), or no handling for messages sitting in the DLQ.
