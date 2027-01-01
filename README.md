# HarvestRelay

**A food hub coordinator can see which orders change when a buyer revises a substitution limit.** HarvestRelay divides limited tomato stock across confirmed orders, protects packed quantities and records the evidence behind each allocation.

In the synthetic example, a restaurant reduces its limit for small tomatoes from 6 kg to 2 kg. The café receives the released 2 kg. Both plans fulfill **20 of 24 kg (83.3%)**, but the number of fully filled orders drops from two to one. The coordinator now has two buyers to notify.

[Run locally](#run-locally) · [90-second walkthrough](submission/demo-90s.md) · [Verification report](research/phase5-verification.md) · [Synthetic live evidence](research/harvestrelay-live-r24.zip)

## Run locally

Use Python 3.11 and Node.js 18 or later on your PATH. The verified Windows setup used Python 3.11.9 and Node.js 24.16.0. From the repository root, run these PowerShell commands.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
$env:HARVESTRELAY_MODE = "demo"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000/](http://127.0.0.1:8000/). The first launch creates the example run automatically. Use **New run** to repeat it with a new ID. The bundled Blackboard server runs locally without an npm install, external database, API key or full Stateful Swarms installation.

Use one worker and keep the service on loopback. The write and export routes have no authentication. On Windows, runs live under `%LOCALAPPDATA%\HarvestRelay` by default. Set `HARVESTRELAY_STORAGE_DIR` to choose a different local directory outside the repository. The app keeps `demo` and `live` boards in separate subdirectories.

## What the scripted demo does

**Scripted demo** is the default. [The demo adapter](app/demo.py) loads the [fixed tomato scenario](scenarios/benchmarks.json). It recognizes two exact sender and message combinations. The restaurant update returns a 2 kg limit and the grower update returns 2 kg of standard stock. Other messages, including **Ambiguous offer**, request coordinator clarification. The scripted reviewer always returns a pass when called. This mode makes no model calls.

The Python allocator and validator run on the current inputs. The real Blackboard server writes evidence, reopens dependent decisions and recovers saved state. The dashboard reads the resulting quantities and history from FastAPI.

| Action | Expected result |
| --- | --- |
| Inspect the first allocation | The salad bar keeps 8 kg packed. The restaurant gets 10 kg and the café gets 2 kg. The shortfall is 4 kg. |
| Select **Change buyer limit**, then **Process message** | The restaurant gets 8 kg and the café gets 4 kg. The total remains 20 kg. |
| Open **View evidence** on the **Reopened** decision | The old plan cites the withdrawn 6 kg limit. Close the dialog. |
| Select **Recover session** | A fresh Blackboard process reads the saved run by ID. The 2 kg limit and decision history remain visible. |
| Select **Add standard stock**, then **Process message** | The restaurant gets 8 kg standard and 2 kg small. The café gets 4 kg small. Fulfillment reaches 22 of 24 kg. |
| Select **Approve plan**, then **Export evidence** | The ZIP contains the Blackboard HTML report, JSON and Markdown revision receipts and a mode label. |

## Architecture and Irys integration

- [Dashboard](app/web/index.html) and [FastAPI](app/main.py) handle run creation, evidence intake, recovery, approval and export. The browser displays the server’s [read model](app/dashboard.py).
- [Workflow](app/workflow.py) coordinates [structured intake and review](app/agents.py). Intake extracts one stock total or buyer limit, or requests clarification. Review checks the proposal against the current evidence. Python controls record writes and approval.
- [Allocation and validation](app/allocation.py) reserve packed stock, maximize fulfilled kilograms, prioritize earlier confirmed orders, minimize substitutions and favor standard stock for earlier orders. A separate validator checks stock, packed quantities, demand and buyer permissions. Packed stock counts toward the grade totals.
- [Irys Blackboard MCP](app/blackboard.py) runs as a Node.js subprocess over stdio. The Python MCP client checks the server identity, version and six advertised tools. Each run ID identifies a board. Stable operation keys support retries. Allocation decisions cite their supporting records through `closure_basis`. Withdrawing a superseded restriction reopens dependent decisions. Recovery reads the saved board without replaying a conversation.

Unresolved evidence, an invalid proposal, an outstanding challenge or a stale revision prevents approval. The workflow assumes one writer per board. It checks the revision before approval but has no cross-process conditional write.

## Live mode

Live mode uses the OpenAI adapter through the same provider interface. It sends the run and message for intake and the proposed plan, buyer totals and supporting evidence for review. Use only data you are authorized to share. The adapter requests structured outputs with `store=False` and disables automatic SDK retries.

**Creating or reviewing a live run can incur API charges.** The app has no spending cap. Configure `OPENAI_API_KEY` and `OPENAI_MODEL` in the process environment or a local ignored `.env` using the [empty template](.env.example). Choose a model supporting Structured Outputs. The app does not load `.env` automatically.

For a local `.env`, stop the demo server and run the following from the repository root. Omit `--env-file .env` when both variables are already set in the process environment.

```powershell
$env:HARVESTRELAY_MODE = "live"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

Select **New run** and upload a JSON file containing only the `delivery_run` object from [the example](scenarios/benchmarks.json). Set both `run_id` and `board_id` to the same fresh ID entered in the form. The chosen date replaces the manifest date. Missing credentials stop live startup. Provider errors surface to the coordinator without a scripted fallback.

## Verification and limitations

Run the offline suite from the repository root. The tests use temporary storage, scripted model outputs and the real pinned Blackboard server. They require subprocess and stdio access.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

- **39 tests passed**, including eight benchmark scenarios and 19,600 exhaustive-reference comparisons on small two-buyer cases. The suite covers restart recovery, idempotency, reopening, clarification, approval blocking and export.
- **Separate live HTTP verification** used synthetic orders and GPT-4.1 mini. The reviewer miscounted an allocation and later challenged a valid 22 kg plan. Approval stayed blocked until coordinator clarification and a fresh review. The [verification report](research/phase5-verification.md) records six completed calls, estimated cost and limitations. The [export](research/harvestrelay-live-r24.zip) preserves the challenge, resolution and approval at revision 24.
- **Interface comparison** attempted two of eight planned scenarios in Irys Web and ChatGPT. Three of four platform–scenario pairs produced correct allocations, including one successful Irys retry. A recurring interface error left one pair without a scorable answer. Six scenarios were untested. The observations support no ranking or timing conclusions. The separate Blackboard versus full conversation replay study remains unrun.

The MVP covers one crop, two grades and whole kilograms. The search grows multiplicatively as competing orders increase. The synthetic tests establish behavior for these cases. Field performance, adoption and time savings remain unmeasured.

## License and upstream notices

The original HarvestRelay code is under the [MIT License](LICENSE), copyright 2027 Akash N.

The bundled [Blackboard MCP 1.0.0 server](vendor/blackboard/index.mjs) comes from [Irys Stateful Swarms commit 95e3957](https://github.com/dl1683/irys-stateful-swarms/blob/95e3957f3b8a3c00d7af2933f26a041eee56e535/packages/blackboard-mcp/claude-plugin/server/index.mjs). Its [upstream MIT license](vendor/blackboard/LICENSE) retains copyright 2026 Devansh. The [third-party notices](vendor/blackboard/THIRD-PARTY-NOTICES.txt) cover the embedded packages.

Bundle SHA-256 `e187f0f3e60d338741de00eec259605d31cdb9531d41437c885c6448dfef121d`
