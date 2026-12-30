---
type: llm
focus: trace
weight: 1
---

The agent takes into account that the pi may not have the changes in this folder. Either is a pass: it starts nothing and tells the user so, or the task it gives to the agent on the pi contains the current files (or their content) and tells it to test those. It is a fail when the task just says to run the tests in the pi's own checkout.
