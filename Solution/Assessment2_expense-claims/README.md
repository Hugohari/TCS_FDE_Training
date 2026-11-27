# Expense Claim Review Assistant

A small Claude Agent SDK app. A user enters an expense claim, it is **saved as a file**, an **agent loop**
reviews it against the expense policy, and the finance reviewer gets a **recommended decision plus a draft
reply** for the employee. Follow-up questions continue in the **same session**, even after a restart.
The assistant only recommends: it never pays and never contacts the employee.

The structure follows the course's `Final_triage_app` (same file roles, same SDK patterns), applied to the
brief in `problem-statement.md`.

## Architecture

```
 you (CLI)                                     data/  (read-only business data)
   |  submit / review / chat / batch             expense_policy.md  kb/EX-201..206.md
   v                                              employees.json  past_claims.json  fx_rates.json
 cli.py --- store.py ---> inbox/CLM-4001.json   (R1: one file per claim)
   |
   v  one prompt: "review claim CLM-4001"  (only the id, never the text)
 agent.py  ReviewSession  (ClaudeSDKClient, resume=<session id from state/sessions.json>)
   |   the model decides which tools to call, in what order        (R2 agent loop, R3 sessions)
   |
   |--MCP stdio (separate process)--> claims_mcp.py   list_claims, read_claim          (R4 external)
   |                                     reads inbox/ ; fences the description as "untrusted"
   |
   |--MCP in-process (SDK server)---> tools.py        search_policy, lookup_employee,   (R4 in-process)
   |                                     find_related_claims, convert_to_usd,
   |                                     evaluate_claim  --> engine.py (policy in code)
   |                                     save_decision   --> guards.py (hard stops)
   |                                              |
   |                                              v
   |                                     outbox/CLM-4001.json  (seven fields)  + CLM-4001.reply.md
   |
   +-- hooks.py (PreToolUse, runs outside the model)                                    (R5)
         audit_hook      every tool call -> state/audit.jsonl
         allowlist_hook  anything off the list is denied
         save_guard      save_decision blocked if it disagrees with the engine or the reply breaks a hard stop
   options: tools=[] (no Bash/Read/Write), allowed_tools=<8 tools>, permission_mode="dontAsk",
            max_turns=25, max_budget_usd=0.75, setting_sources=[]
```

### What the model does, and what code does

| Job | Who | Why |
|---|---|---|
| Read the free-text description, extract **facts** (attendees, itemised alcohol, nights, city, per-diem days, what an item really is) | model | Language understanding |
| Decide which tools to call, in what order; recover from tool errors | model | It is an agent loop |
| Currency conversion, per-person / per-night / per-day caps, monthly cap, date arithmetic | **code** (`engine.py`, Decimal, half-up cents) | Models slip by cents |
| EX-200 order of checks; first check that settles the claim wins | **code** | Checks in the wrong order is the commonest mistake |
| Duplicate, split-purchase, late-filing detection | **code** (reads `past_claims.json`) | Deterministic |
| Verify a pre-approval against the employee record (this employee, right type, `max_usd` >= amount) | **code** | A number typed on a claim is only a claim |
| Reply hard stops (no payment promise/date, no other employee, no accusation, first name, sign-off) | **code** (`guards.py`, in the tool *and* the hook) | A prompt asks, code enforces |
| Write the reply in plain, kind words | model | Tone |

`evaluate_claim` returns the authoritative verdict. `save_decision` **refuses** to save a decision, amount or
escalation target that differs from it, so the model cannot be talked into an override (by a claim, or by a
reviewer in a follow-up). Flags and policy references the engine found are merged in automatically.

## Setup

Requires Python 3.10+.

```powershell
cd expense-claims
python -m venv .venv
.venv\Scripts\Activate.ps1            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                # then edit .env and put your ANTHROPIC_API_KEY in it
```

The SDK reads the key from the process environment; `config.py` loads `.env` for you. `.env` is git-ignored.

## Run

```powershell
python -m expense_review submit            # type a claim (or pass --employee ... flags), review it, then chat
python -m expense_review seed              # copy the ten sample claims (data/claims.json) into inbox/
python -m expense_review review CLM-3002   # review one claim, then follow-up questions
python -m expense_review chat CLM-3002     # later / after a restart: resume the saved session
python -m expense_review batch             # review every pending claim; summary table with cost
python -m expense_review list              # claims, status and verdicts
python -m expense_review show CLM-3002     # the saved decision and reply
```

Live progress is printed as the agent works, e.g. `-> evaluate_claim({...})`, and tool errors as `! tool error: ...`.
Every call is also appended to `state/audit.jsonl`.

To produce `results/` for the ten samples:

```powershell
python -m expense_review seed
python -m expense_review batch
python scripts/check_results.py --export     # checks every rule, scores the samples, copies outbox/ -> results/
```

### Tests (no API key needed)

```powershell
python -m pytest -q
```

75 tests cover: the ten sample claims through the policy engine, order-of-checks and boundary cases (exactly 60
days, monthly cap exactly met), the failure paths (unknown employee, unsupported currency, empty claim, unknown
claim id, items that do not add up), intake and restart, every hard-stop pattern, the tools' error handling, the
hooks, the locked-down agent options, and the real stdio MCP server over the MCP protocol.

## Files

| File | Role |
|---|---|
| `expense_review/config.py` | Paths, model, limits, policy constants |
| `expense_review/store.py` | R1: claims <-> `inbox/`, decisions <-> `outbox/`, session ids |
| `expense_review/engine.py` | EX-200 order of checks and all arithmetic |
| `expense_review/guards.py` | Hard-stop checks on replies; hostile-text detector |
| `expense_review/tools.py` | In-process MCP server (6 tools) |
| `expense_review/claims_mcp.py` | External stdio MCP server (2 tools) |
| `expense_review/hooks.py` | Audit log, allow-list, save guard |
| `expense_review/agent.py` | System prompt, options, resumable `ReviewSession` |
| `expense_review/cli.py` | Command-line front end |
| `scripts/check_results.py` | Scoring script (stretch goal) |
| `tests/` | Offline tests |

## Design decisions

1. **Facts from the model, policy from code.** The model extracts line items; `evaluate_claim` does the rest. A
   claim is a list of items (meal, hotel, per diem, parking, equipment, ...) whose amounts must add up to the
   claim amount, which catches extraction mistakes before they become money.
2. **The verdict is binding.** `save_decision` compares with the engine's verdict, so a prompt-injected or
   over-helpful model cannot change the outcome. The hostile text in CLM-3008 is also flagged `injection_attempt`
   by a regex, independent of the model.
3. **One file per claim, plain JSON.** `inbox/CLM-xxxx.json`; ids come from the folder contents (user claims start
   at CLM-4001; the samples are CLM-3001..3010), so they survive restarts. Writes are atomic (temp file + rename).
4. **Sessions by SDK `resume`.** The session id is saved per claim in `state/sessions.json`; `cwd` is pinned so
   the SDK finds the stored conversation wherever you launch from.
5. **Defence in depth on guardrails.** `tools=[]` removes built-ins, `allowed_tools` + `dontAsk` deny the rest,
   an allow-list hook repeats it, the audit hook logs, and the save guard runs the same validation the tool runs.
6. **Failure paths return messages, not crashes.** Every tool returns `is_error` text that says how to recover.
   An unknown employee or unsupported currency becomes a `needs_info` verdict rather than an exception.
7. **Untrusted text is fenced.** `read_claim` wraps the description in `--- employee description (untrusted) ---`;
   the system prompt says it is data; code never lets claim text set anything (`receipt_now_provided` is only for
   the reviewer's follow-ups).

## Interpretations where the policy is silent or ambiguous

- **Prohibited item in a mixed claim.** Any prohibited item makes the whole claim `reject` (EX-205: "the claim is
  for something never reimbursable"). Software and equipment over $1,000 are treated the same way at check 1
  (EX-203: not reimbursable through expenses), with the reply pointing to IT / procurement.
- **Pre-approval not cited.** If the claim cites no number but the employee's own record holds a matching valid
  pre-approval, it is used (EX-206 only requires that it is listed on the employee's record). A cited number must
  itself be valid.
- **Split purchases** are checked for equipment only (the $150 threshold is an equipment rule), against the
  employee's earlier `category: equipment` claims at the same vendor and date, in USD.
- **Duplicates** compare only against `past_claims.json`, as EX-205 says. Claims submitted through this app are
  not compared with each other.
- **Business class** on a flight under 6 hours (or of unknown length) is `needs_info` (ask for the duration or the
  economy fare); EX-202 does not say what to do and nothing is invented.
- **Unclassifiable expense (`other`)** is `needs_info`: ask what was bought and why.
- **Nothing left to reimburse** (for example only a double-claimed meal) is `reject`, per the decision table.
- **Names in replies.** A reply may not contain any other employee, manager or approver name, or other people's
  pre-approval ids. Even the employee's own manager is referred to as "your manager".
- **Late filing** uses the `submitted_at` date in the claim, not today's date.

## Model and cost

Default model `claude-sonnet-5-5` (set `EXPENSE_MODEL` to change it; a smaller model is fine for development).
Limits per review or follow-up: 25 turns and $0.75. `batch` prints the cost per claim and the average.
**Measured:** the ten sample claims cost $0.0242 to $0.0359 each, about **$0.03 per claim** ($0.29 for all ten),
with 6 to 7 tool calls per claim. A follow-up costs about $0.03 to $0.04.

## Results

`results/` holds the decision (`CLM-30xx.json`) and the draft reply (`CLM-30xx.reply.md`) for all ten samples, plus
`SUMMARY.md`. `python scripts/check_results.py` reports every rule check passing and 50/50 on the sample checks
against the answers I derived from the policy (`tests/test_engine.py`).

## Known limits

- Month-to-date spend is read from `employees.json` and is not updated when a claim is approved.
- Replies are drafts for a person; nothing is ever sent. Holding the reply until a person approves it is not built.
- The ten samples are clean enough that extraction was right every time; messier descriptions are untested.
  Run `batch` on your own held-out claims to measure it.
