"""The window's background work, each in a QThread of its own so the window stays responsive; they report back
through Qt signals.

  PlanWorker   one turn with the planning agent (it waits on the AI's API); a question for the person about the deck
               goes to the window through `ask_rack`, and the planner waits for the answer
  LayerWorker  builds Orca's driver layer from the controller's declaration, once a controller answers
  RunWorker    compiles an approved plan and runs it through Orca and the controller, in an asyncio loop of its own
"""

from __future__ import annotations

import asyncio
import json

from PySide6.QtCore import QThread, Signal

from .planner.agent_loop import (
    MODEL,
    PROVIDER_NAMES,
    PlanningError,
    plan_workflow,
)
from .planner.spec import WorkflowSpec
from .planner.validator import Report


class PlanWorker(QThread):
    """Runs the planner (a blocking conversation with the model's API) off the window's thread."""

    tool_call = Signal(str)
    planned = Signal(object)
    failed = Signal(str)
    # The AI asks the person about a bay: the window shows the question as a card in the conversation, on its own thread, and writes the answer
    # into the dict ("answer"); connected blocking, so the planner waits here until the person has answered.
    ask_rack = Signal(object)

    def __init__(
        self,
        request: str,
        inventory,
        history: list | None = None,
        model: str = MODEL,
        api_key: str = "",
        ollama_url: str = "",
        mcp_url: str | None = None,
        answers: dict | None = None,
    ):
        super().__init__()
        self.request, self.inventory, self.history = request, inventory, history
        self.answers = (
            answers  # what the person said in the dialogs earlier in the conversation
        )
        self.model, self.api_key, self.ollama_url = model, api_key, ollama_url
        self.mcp_url = mcp_url

    def run(self) -> None:
        def show(name: str, args: dict) -> None:
            self.tool_call.emit(f"{name}({json.dumps(args)[:90]})")

        def ask(question: dict) -> dict | None:
            box = dict(question)
            self.ask_rack.emit(box)  # returns once the window has answered
            return box.get("answer")

        try:
            self.planned.emit(
                plan_workflow(
                    self.request,
                    self.inventory,
                    history=self.history,
                    model=self.model,
                    api_key=self.api_key or None,
                    ollama_url=self.ollama_url or None,
                    mcp_url=self.mcp_url,
                    on_tool_call=show,
                    ask_rack=ask,
                    answers=self.answers,
                )
            )
        except PlanningError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # network, credentials, controller not reachable ...
            provider = self.model.partition(":")[0]
            check = (
                "Is Ollama running, with this model pulled, at the Ollama URL under ⚙?"
                if provider == "ollama"
                else f"Is the {PROVIDER_NAMES.get(provider, 'model')} API key under ⚙ right?"
            )
            self.failed.emit(f"{type(exc).__name__}: {exc}. {check}")


class LayerWorker(QThread):
    """Builds the scheduler's driver layer from the controller's declaration, once a connection is made. Plain
    initialisation of the declared cell: no plan and no model has a part in it."""

    built = Signal(object, object)  # the DriverLayer, the address it was built for
    failed = Signal(str)

    def __init__(self, host: str, port: int):
        super().__init__()
        self.address = (host, port)

    def run(self) -> None:
        try:
            from .scheduler.cell import DriverLayer
            from .scheduler.core import ControllerConfig

            config = ControllerConfig(
                ctl_host=self.address[0], ctl_port=self.address[1]
            )
            self.built.emit(asyncio.run(DriverLayer.connect(config)), self.address)
        except Exception as exc:  # Orca missing, a declaration the layer cannot use, the controller gone
            self.failed.emit(str(exc))


class RunWorker(QThread):
    """Compiles the plan on the cell's driver layer and runs it through Orca, in an asyncio event loop of its own."""

    state = Signal(str)  # building / running / finished
    ended = Signal(str, str)  # outcome (completed / stopped / failed), detail

    def __init__(self, spec: WorkflowSpec, report: Report, layer):
        super().__init__()
        self.spec, self.report, self.layer = spec, report, layer
        self.plan = self.loop = self.task = self.runtime = self.execution_id = None
        self.stopping = False

    def run(self) -> None:
        from .scheduler.compiler import compile_spec, run

        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.plan = compile_spec(self.spec, self.layer, self.report)
            self.task = self.loop.create_task(
                run(self.plan, on_state=self.state.emit, on_submitted=self._submitted)
            )
            self.loop.run_until_complete(self.task)
            self.ended.emit("completed", "")
        except asyncio.CancelledError:
            self.ended.emit("stopped", "stopped before Orca started the run")
        except Exception as exc:
            self.ended.emit("stopped" if self.stopping else "failed", str(exc))
        finally:
            self.loop.close()

    def _submitted(self, runtime, execution_id: str) -> None:
        self.runtime, self.execution_id = runtime, execution_id

    def vials_finished(self) -> int:
        """Vials that reached their destination: Orca reports their threads as completed."""
        if self.runner_ready():
            try:
                return sum(
                    t.status == "COMPLETED"
                    for t in self.runtime.threads.list(self.execution_id)
                )
            except Exception:
                pass
        return 0

    def runner_ready(self) -> bool:
        return self.runtime is not None and self.execution_id is not None

    def orca_phase(self) -> str:
        """Orca's own phase for this run (accepting, draining, stopping, completed, failed, aborted)."""
        if self.runtime is None:
            return "-"
        try:
            status = self.runtime.get_execution_status(self.execution_id)
        except Exception:
            return "-"
        return status.status.value + (" (paused)" if status.paused else "")

    def stop(self) -> None:
        """Orca's operator stop takes two calls: the first pauses the run and arms the abort, the second
        (confirmed) aborts it. Before Orca has started the run, the build is cancelled instead."""
        self.stopping = True
        if self.runtime is None:
            if self.loop and self.task:
                self.loop.call_soon_threadsafe(self.task.cancel)
            return

        async def stop_run():
            await self.runtime.stop_execution(self.execution_id)
            await self.runtime.stop_execution(self.execution_id, confirm=True)

        asyncio.run_coroutine_threadsafe(stop_run(), self.loop)
