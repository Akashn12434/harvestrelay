# HarvestRelay Phase 5 verification

## Clean installation and regression tests

The clean Windows installation used Python 3.11.9, Node.js 24.16.0, MCP Python SDK 1.27.0 and the pinned Blackboard MCP 1.0.0 bundle. A fresh virtual environment installed the pinned requirements and passed `pip check`. The 38 existing tests passed. After the reviewer input change, all 39 tests passed in the project environment, including the eight benchmarks and 19,600 exhaustive-reference comparisons.

The automated suite uses scripted responses. The real Blackboard server handles persistence, withdrawals, challenges, approval and export. Starlette emitted a deprecation warning for the HTTPX test client.

## Scripted browser verification

In Edge 159, the initial allocation fulfilled 20 of 24 kg. Changing the restaurant's substitute limit from 6 kg to 2 kg reopened the original decision. The restaurant dropped from 10 to 8 kg and the café rose from 2 to 4 kg. The application shut down and restarted with the same board at revision 15. Adding 2 kg of standard tomatoes raised fulfillment to 22 kg. Approval survived a page reload and the export receipt matched revision 22.

At 390 px, the allocation table fit without horizontal scrolling. A new run blocked approval for an ambiguous offer until coordinator confirmation. Run switching preserved the first run's approval. No JavaScript errors were observed.

## Live OpenAI verification

The first request for `gpt-5-mini` returned HTTP 404 with `model_not_found`. HarvestRelay returned 503 and retained an unreviewed proposal. The account's model list included `gpt-4.1-mini`, which was selected for a separate synthetic run. There was no scripted fallback.

| Step | Observed outcome |
|---|---|
| Initial review | Passed at 20 kg fulfilled. |
| Buyer intake and review | The agent extracted a 2 kg substitute limit. Blackboard withdrew the 6 kg limit and reopened decision r7. The revised allocation passed review. |
| Retry and recovery | Replaying the buyer message made no new model call. Stale approval was rejected. A fresh application recovered revision 15. |
| Grower intake and review | The agent recorded 2 kg of standard tomatoes. Python proposed 22 kg fulfilled. Review r18 challenged the plan at revision 21. |
| Follow-up | After coordinator clarification and a reviewer input change, the separately authorized review passed at revision 23. Approval at revision 24 survived restart. |

The reviewer incorrectly described the restaurant's 8 kg allocation after the buyer update as fulfilling all 10 kg. In the final review it gave conflicting totals for standard tomatoes and raised a concern about an unpacked order while concluding that there was no allocation conflict. The challenge blocked approval. Python independently validated the 22 kg proposal and reproduced it with the deterministic optimizer.

The revised reviewer input includes per-order totals and explains that packed stock is already included in the allocation. A new offline test checks these totals and verifies that an explicit challenge is preserved. The follow-up passed on this one case. This result does not establish general model accuracy.

| Buyer | Ordered | Packed | Standard | Substitute | Unmet |
|---|---:|---:|---:|---:|---:|
| Salad bar | 8 kg | 8 kg | 8 kg | 0 kg | 0 kg |
| Restaurant | 10 kg | 0 kg | 8 kg | 2 kg | 0 kg |
| Café | 6 kg | 0 kg | 0 kg | 4 kg | 2 kg |

Six completed `gpt-4.1-mini` calls reported 8,103 input tokens and 1,023 output tokens. The estimated cost was $0.004878 at [published text rates](https://developers.openai.com/api/docs/models/gpt-4.1-mini). This is an estimate from response usage, not a billing statement. The rejected request returned no usage. Automatic retries were disabled.

The [live evidence ZIP](harvestrelay-live-r24.zip) contains the Blackboard HTML and revision receipts for the approved synthetic run. The receipt digest matched the recovered packet at revision 24 with 21 records. The archive was checked for the configured API key. The live run was tested through the HTTP application, while the browser test used scripted fixtures.
