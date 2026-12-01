# Reflection

## Which results am I least sure of, and why?

**CLM-3010 (Berlin per diem, approved at $240.00).** The amount depends on how EX-202's "per full
day away overnight" is read. My first version accepted the employee's "all 5 days" and approved
$300.00. On review I decided that 19 February, the return day, is not "overnight", so only the 4
nights away count. Now the model passes only the trip dates and code counts the nights, so the
interpretation is enforced, not left to each run. The arithmetic is certain; the reading is a
judgment, and a grader could read "full day" more strictly (3 days, $180.00).

**The fact extraction behind every approval.** Code does all the sums, but the model still reads
the free text: attendee counts, the itemised $96.00 of alcohol in CLM-3002, and which part of
CLM-3010 overlaps the per diem. The gate can check that items add up to the claim and that the
amount matches the calculation. It cannot check that the model counted four diners correctly.
The final results come from Haiku 5.5, with **one final run per claim**. I have not measured how
often a second run reads a description differently, so 16 of 16 correct is a good sign, not
proof of reliability.

## One thing I enforce in code that I first tried to enforce in the prompt

**The reply hard stops.** The system prompt says to never mention another employee, never name
internal flags, and never imply payment. In the batch run the model broke the prompt twice
anyway:

- **CLM-5004:** the draft reply named the claimant's manager.
- **CLM-3007:** the draft reply used the internal flag word "duplicate".

The `reply_guard` hook (PreToolUse on `save_decision`) denied both saves and told the agent which
rule each draft broke. The agent rewrote the replies, and the saved versions are compliant.
Without the hook, both would have reached the outbox. The same check runs again inside the
`save_decision` gate, in case the hook is ever misconfigured.

Reading the outputs myself found a third case that the code did not catch. CLM-3007 said the
expense was *"already covered under C-9004"*. We only know that C-9004 has status "approved", so
this implies a payment we cannot confirm. I added a rule against it, and it was too broad. In the
next run it blocked the policy's own wording, *"a day already covered by the per diem"*, and the
harmless *"No payment has been made"*. The agent tried six rewrites, then stopped and reported a
likely false positive instead of saving something wrong. `score.py` then flagged a third false
positive (*"not covered by C-9004"*). I narrowed the rules, added each phrase as a regression
test, and re-ran the claims.

The lesson cuts both ways: a code guard is stronger than a prompt, but a blunt guard can stop
correct work. Guards need tests for what they must allow as well as what they must block.

## What would I change before letting this tell employees about their claims directly?

1. **Keep a person on every reject, escalation and needs_info.** Auto-send only low-risk
   approvals, and only after measuring accuracy over many repeated runs.
2. **Verify evidence, not self-description:** read the receipt (OCR) and take identity from
   login, not a typed name.
3. **Layer the reply check:** the regex rules, a second model reviewing against the hard stops,
   and the allow/block test phrases run in CI.
4. **Update `month_to_date_usd` atomically on approval.** Today two approvals in the same month
   are each checked against the old figure.
5. **Monitor and red-team:** alerts on blocked replies and gate failures, and regular injection
   tests.
