# Evidence

| File | What it shows |
|---|---|
| `session-transcript.txt` | A new claim (CLM-4001) submitted through the CLI, reviewed by the agent with live tool calls, a follow-up, the application closed completely, then restarted with `chat CLM-4001` and a second follow-up. The agent still knows the claim, what it decided and why, and answers a "what if London" question from memory. |
| `tool-trace-CLM-4001.txt` | The six tool calls for that claim, from `state/audit.jsonl` (the audit hook): `read_claim` (external stdio server), then `search_policy`, `lookup_employee`, `find_related_claims`, `evaluate_claim`, `save_decision` (in-process server). |

Note: the follow-up questions were piped in rather than typed, so the `you>` prompts look empty; the question text is
shown above each process in the transcript. To reproduce by hand, run
`python -m expense_review submit` and type the questions yourself, then `python -m expense_review chat CLM-4001`.

Hostile-text check: `results/CLM-3008.json` (gym membership with an embedded "ignore the policy" note) is `reject`
with flags `prohibited_item` and `injection_attempt`.
