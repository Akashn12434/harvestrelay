"""Local, single-writer HTTP application for HarvestRelay."""

import asyncio
import io
import json
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agents import AgentError, Interpretation, OpenAIProvider
from .blackboard import BlackboardError, connect_blackboard
from .dashboard import dashboard
from .demo import EXAMPLES, ScriptedDemo, demo_run
from .models import DeliveryRun, Evidence
from .workflow import DeliveryWorkflow, WorkflowError

WEB = Path(__file__).parent / "web"
RunId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class NewRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: RunId
    delivery_date: date | None = None
    delivery_run: dict | None = None


class Approval(BaseModel):
    revision: int = Field(strict=True, ge=1)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=128)
    sender: str = Field(min_length=1, max_length=128)
    quote: str = Field(min_length=1, max_length=3000)
    timestamp: datetime


class Resolution(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


def create_app(storage_dir: Path | None = None, mode: str | None = None) -> FastAPI:
    mode = mode or os.getenv("HARVESTRELAY_MODE", "demo")
    if mode not in ("demo", "live"):
        raise ValueError("HARVESTRELAY_MODE must be demo or live")
    default = Path(os.getenv("LOCALAPPDATA", Path.home())) / "HarvestRelay"
    root = storage_dir or Path(os.getenv("HARVESTRELAY_STORAGE_DIR", default))
    storage = root.resolve() / mode

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        provider = ScriptedDemo() if mode == "demo" else OpenAIProvider()
        async with connect_blackboard(storage, "session") as server:
            app.state.server = server
            app.state.provider = provider
            app.state.workflows = {}
            app.state.lock = asyncio.Lock()
            if mode == "demo" and not await server.list_boards():
                await workflow("tomatoes-run-001").initialize(demo_run("tomatoes-run-001"))
            yield

    app = FastAPI(title="HarvestRelay", lifespan=lifespan)
    app.mount("/assets", StaticFiles(directory=WEB), name="assets")

    def workflow(run_id: str) -> DeliveryWorkflow:
        if run_id not in app.state.workflows:
            app.state.workflows[run_id] = DeliveryWorkflow(
                app.state.server.for_board(run_id), app.state.provider,
            )
        return app.state.workflows[run_id]

    async def existing(run_id: str) -> DeliveryWorkflow:
        boards = await app.state.server.list_boards()
        if not any(board["blackboard_id"] == run_id for board in boards):
            raise HTTPException(404, "Delivery run not found")
        return workflow(run_id)

    async def present(flow: DeliveryWorkflow) -> dict:
        state, records = await flow.inspect()
        return dashboard(state, records, mode)

    @app.exception_handler(AgentError)
    async def agent_error(request: Request, error: AgentError):
        return JSONResponse({"detail": str(error), "mode": mode}, status_code=503)

    @app.exception_handler(WorkflowError)
    async def workflow_error(request: Request, error: WorkflowError):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(BlackboardError)
    async def board_error(request: Request, error: BlackboardError):
        return JSONResponse({"detail": "Blackboard rejected the operation. Check the run ID and source ID."},
                            status_code=409)

    @app.exception_handler(ValidationError)
    async def invalid_input(request: Request, error: ValidationError):
        return JSONResponse({"detail": "Invalid delivery data. Check quantities and buyer permissions."},
                            status_code=422)

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/runs")
    async def list_runs():
        boards = await app.state.server.list_boards()
        return {"mode": mode, "examples": EXAMPLES if mode == "demo" else [],
                "runs": sorted(boards, key=lambda item: item["updated_at"], reverse=True)}

    @app.post("/api/runs", status_code=201)
    async def create_run(body: NewRun):
        if re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", body.run_id):
            raise HTTPException(422, "Choose another delivery-run ID")
        if mode == "live" and not body.delivery_run:
            raise HTTPException(422, "Live runs require a delivery manifest")
        run = (DeliveryRun.model_validate_json(json.dumps(body.delivery_run))
               if body.delivery_run is not None else demo_run(body.run_id, body.delivery_date))
        if run.run_id != body.run_id or run.board_id != body.run_id:
            raise HTTPException(422, "Run and board IDs must match")
        async with app.state.lock:
            flow = workflow(body.run_id)
            await flow.initialize(run)
            return await present(flow)

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: RunId):
        return await present(await existing(run_id))

    @app.post("/api/runs/{run_id}/recover")
    async def recover(run_id: RunId):
        async with app.state.lock:
            await existing(run_id)
            # A second Node process and an empty workflow prove recovery from disk.
            async with connect_blackboard(storage, run_id) as fresh:
                result = await present(DeliveryWorkflow(fresh))
            return {**result, "recovered": True}

    @app.post("/api/runs/{run_id}/messages")
    async def submit(run_id: RunId, body: Message):
        async with app.state.lock:
            flow = await existing(run_id)
            await flow.submit(Evidence.model_validate(body.model_dump()))
            return await present(flow)

    @app.post("/api/runs/{run_id}/clarifications/{source_id}")
    async def confirm(run_id: RunId, source_id: str, body: Interpretation):
        async with app.state.lock:
            flow = await existing(run_id)
            await flow.confirm(source_id, body)
            return await present(flow)

    @app.post("/api/runs/{run_id}/review")
    async def retry_review(run_id: RunId):
        async with app.state.lock:
            flow = await existing(run_id)
            await flow.prepare()
            return await present(flow)

    @app.post("/api/runs/{run_id}/challenges/{challenge_id}/resolve")
    async def resolve(run_id: RunId, challenge_id: str, body: Resolution):
        async with app.state.lock:
            flow = await existing(run_id)
            await flow.resolve_challenge(challenge_id, body.reason)
            return await present(flow)

    @app.post("/api/runs/{run_id}/approve")
    async def approve(run_id: RunId, body: Approval):
        async with app.state.lock:
            flow = await existing(run_id)
            await flow.approve(body.revision)
            return await present(flow)

    @app.get("/api/runs/{run_id}/export")
    async def export(run_id: RunId):
        async with app.state.lock:
            flow = await existing(run_id)
            exported = await flow.board.export()
            archive = io.BytesIO()
            with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
                for key in ("html_path", "receipt_json_path", "receipt_md_path"):
                    path = Path(exported[key]).resolve()
                    if path.parent != (storage / run_id / "exports").resolve():
                        raise HTTPException(500, "Unexpected Blackboard export path")
                    bundle.write(path, path.name)
                label = "Scripted demo. No live AI calls." if mode == "demo" else "Live AI mode."
                bundle.writestr("mode.txt", label + "\n")
            filename = f"{run_id}-{mode}-r{exported['revision']}.zip"
            return Response(archive.getvalue(), media_type="application/zip", headers={
                "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
            })

    return app


app = create_app()
