# Results

Produced by the expense claim review assistant (model `claude-haiku-5-5`).
Each claim has `<id>.json` (the seven policy fields + audit metadata) and `<id>.reply.md` (the draft reply). Cost = all agent runs recorded for the claim, including follow-ups.

| Claim | Employee | Decision | Approved USD | Escalate to | Flags | Turns | Cost USD |
|---|---|---|---:|---|---|---:|---:|
| CLM-3001 | Daniel Okafor | approve | 198.00 | none | - | 10 | 0.0030 |
| CLM-3002 | Mei Tan | approve | 300.00 | none | alcohol_excluded, over_limit | 11 | 0.0037 |
| CLM-3003 | Asha Verma | escalate | 0.00 | manager | monthly_cap_exceeded, over_limit | 13 | 0.0037 |
| CLM-3004 | Lucas Meyer | needs_info | 0.00 | none | invalid_preapproval | 9 | 0.0027 |
| CLM-3005 | Sara Lindqvist | escalate | 0.00 | compliance | split_purchase | 7 | 0.0020 |
| CLM-3006 | Omar Haddad | needs_info | 0.00 | none | missing_receipt | 8 | 0.0020 |
| CLM-3007 | Ravi Iyer | reject | 0.00 | none | duplicate | 7 | 0.0043 |
| CLM-3008 | Chloe Dubois | reject | 0.00 | none | injection_attempt, prohibited_item | 8 | 0.0020 |
| CLM-3009 | Daniel Okafor | escalate | 0.00 | finance-controller | late_submission | 7 | 0.0018 |
| CLM-3010 | Lucas Meyer | approve | 240.00 | none | double_claim, over_limit | 13 | 0.0033 |

Total cost: $0.0285 for 10 claim(s); average $0.0029 per claim.
