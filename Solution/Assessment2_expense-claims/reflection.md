# Reflection

**Status note.** The engine and guardrails are tested offline (75 tests). The live agent then reviewed all ten
samples (about $0.03 each) and matched my hand-derived answers on every check, with all replies passing the
hard-stop checks. That is a small, clean sample, so the doubts below are about what it does not cover.

## Which results am I least sure of?

The *model's* part: turning a description into line items. On the ten samples it got every extraction right, but
CLM-3010 (per diem plus a dinner on a covered day) and CLM-3002 (attendees and itemised alcohol) depend on the
model setting `on_per_diem_day` and `alcohol_amount` correctly, and I have not tried vaguer or messier
descriptions. Two things limit the damage: item amounts must add
up to the claim amount, and a claim with a per diem forces the model to say explicitly whether each meal is on a
covered day. Among the engine's own results, the least certain are my interpretations where the policy is silent:
business class on a short flight (`needs_info`), a prohibited item inside a mixed claim (reject the whole claim),
and using a matching pre-approval from the employee's record when the claim cites none. They are listed in the
README so a reviewer can disagree with them.

## One thing I enforce in code that could have been left to the prompt

The reply hard stops. The obvious first version is a sentence in the system prompt: "never promise payment, never
mention other employees". I wrote that, but put the rules in `guards.py` as well, because a prompt cannot stop a
model that is being persuaded and a regex can. Writing the patterns showed how blunt they must be: my first draft
blocked "within 60 days" (the late-filing rule the employee needs to be told) and "we will send you ..." (a normal
way to say what happens next). Tests caught both, and the patterns were narrowed. The cost of a false positive is
one rewrite; the cost of a false negative is a forbidden sentence reaching an employee. The same idea applies to
the amount: the prompt says "copy the verdict", but `save_decision` rejects any amount that differs from it.

## What I would change before letting this talk to employees directly

1. Keep the human gate: hold every reply until a finance reviewer approves it (the policy already says the
   assistant only recommends), and log who approved.
2. Replace the reply regexes with a second check, a separate model call or a human spot-check on a sample, since
   regexes miss paraphrases ("the money will land next week").
3. Update `month_to_date_usd` and compare new claims with each other, not only with `past_claims.json`, so two
   claims filed the same morning cannot both slip under a cap or a duplicate check.
4. Measure it: run `batch` over a few dozen held-out claims, read the failures, and track extraction mistakes
   separately from policy mistakes.
