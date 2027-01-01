# HarvestRelay · 90-second demo

**Before recording:** use the local scripted demo on a fresh run. Close unrelated tabs, hide notifications and set the browser zoom so the allocations and message controls fit. Keep the approved live evidence ZIP available separately. The demonstration uses scripted agent responses and the actual Python allocator and Blackboard server.

| Time | On screen | Narration |
|---|---|---|
| 0–12 s | Show the scripted badge and totals. | “A food hub promised 24 kilos of tomatoes, but the growers can supply only 20. HarvestRelay helps the coordinator decide which orders can still be filled. This is the scripted demo.” |
| 12–25 s | Point to Salad Bar, Restaurant and Cafe in Buyer allocation. | “Eight kilos are already packed for the salad bar. The restaurant and café are competing for the rest. The restaurant gets ten kilos and the café gets two.” |
| 25–41 s | Select **Change buyer limit**, then **Process message**. Show Standard, Substitute and Unmet. | “The restaurant now accepts only two kilos of small tomatoes. Python moves two kilos to the café. The restaurant gets eight and the café gets four. Total fulfillment stays at twenty.” |
| 41–55 s | Open **View evidence** on the **Reopened** decision. Show the withdrawn six-kilo limit and close the dialog. | “The old plan depended on a six-kilo allowance. Withdrawing it reopened that decision in Irys Blackboard. Here’s the original restriction and its status.” |
| 55–68 s | Click **Recover session**. Show the confirmation and the two-kilo limit. | “A fresh Blackboard process reads the saved run by ID. It recovers the buyer’s latest limit and the decision history.” |
| 68–80 s | Select **Add standard stock**, then **Process message**. Point to 22 fulfilled and 2 short. | “Two more kilos of standard tomatoes bring us to twenty-two. The restaurant gets eight standard and two small. The café is still two kilos short.” |
| 80–90 s | Click **Approve plan**, then **Export evidence**. | “The coordinator approves this revision and exports the evidence. Our separate live test also records a reviewer error and how approval stayed blocked until a fresh review passed.” |

If processing takes longer than expected, let the results appear before narrating them. Cut waiting time in the recording without cutting the decision change or recovery confirmation. The [live verification report](../research/phase5-verification.md) documents the separate OpenAI run.
