"""The agent's window: plan with the AI in a chat, run the plan on the cell, watch it, stop it.

    .venv-orca/bin/python -m agent.ui

Two steps, one page each, with a step bar on top:

  1 Describe  a chat with the AI: say what should happen (or pick one of examples/agent_requests/) and Send.
              The AI plans against the deck (the live controller, or the demo deck); its replies, questions and
              tool calls show in the conversation, and an answer is just the next message. A plan ready to run
              shows in green with the job size and the deck check, Details (the plan's structure, in a popup)
              and Run this
  2 Run       asks for approval, checks the deck once more, then compiles the plan and runs it through Orca and
              the controller; shown: Orca's phase for the run, every vial's status, and a feed of what Orca
              does. Stop is Orca's operator stop (pause, then a confirmed abort); the heater is switched off
  ⚙         the AI model (Claude, Gemini, or a local model with Ollama), your API key for each cloud provider
            and the Ollama URL (kept on this computer with Qt's QSettings), the controller's host and port,
            and the demo deck; the pill next to it shows whether the controller answers (checked every few
            seconds)

Planning and running each happen in a QThread of their own, so the window stays responsive: the planner waits
on the API, and the run needs its own asyncio event loop for Orca. They report back through Qt signals.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import logging
import os
import sys
import time

from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtNetwork import QTcpSocket
from PySide6.QtGui import QAction, QColor, QFont, QPalette, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QFormLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .examples import all_examples
from .inventory import ControllerInventory, DemoInventory
from .planner import (
    KEY_ENV,
    MODEL,
    MODELS,
    OLLAMA_URL,
    PROVIDER_NAMES,
    PlanningError,
    local_models,
    needs_key,
    plan_workflow,
    provider_of,
)
from .spec import Heat, WorkflowSpec
from .validator import Report, validate

COLUMNS = ["Vial", "Process", "Status", "Code", "Grams", "°C", "Rules"]
APP_NAME = (
    "Agentic lab automation"  # the title bar: the project's name, as in the README
)
DESCRIBE, RUN = range(2)  # the steps, in order
STEP_NAMES = ["Describe", "Run"]
FIRST_MESSAGE_HINT = (
    "Message the AI, e.g. Scan and weigh row C of bay 3, then put the vials in the same wells of "
    "bay 8.  (Shift+Enter: new line)"
)


# ------------------------------------------------------------------------------------------- workers
class PlanWorker(QThread):
    """Runs the planner (a blocking conversation with the model's API) off the window's thread."""

    tool_call = Signal(str)
    planned = Signal(object)
    failed = Signal(str)
    # The AI asks the person about a bay: the window shows the rack dialog on its own thread and writes the answer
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
        from .compiler import compile_spec, run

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


class ClickableLabel(QLabel):
    """A label that acts on a click (the gear: a symbol, not a button with a frame), with a hand cursor."""

    clicked = Signal()

    def __init__(self, text: str = "", **kwargs):
        super().__init__(text, **kwargs)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def click(self) -> None:
        self.clicked.emit()


class StepBar(QWidget):
    """1 Describe  >  2 Plan  >  3 Run: the current step highlighted; a step that can be shown is a button, a
    step that cannot yet (no plan to review, no plan ready to run) is greyed out."""

    def __init__(self, names: list, on_click, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        self.buttons = []
        for i, name in enumerate(names):
            if i:
                arrow = QLabel("›")
                arrow.setStyleSheet("color: gray; font-size: 16pt")
                layout.addWidget(arrow)
            button = QPushButton(
                f"{i + 1}  {name}",
                flat=True,
                clicked=lambda _=False, step=i: on_click(step),
            )
            button.setCursor(Qt.PointingHandCursor)
            self.buttons.append(button)
            layout.addWidget(button)
        layout.addStretch()

    def show_steps(self, current: int, reachable: set) -> None:
        for i, button in enumerate(self.buttons):
            button.setEnabled(i in reachable)
            if i == current:
                style = "background: #1565c0; color: white; font-weight: 600"
            elif i in reachable:
                style = "color: #1565c0"
            else:
                style = "color: #9e9e9e"
            button.setStyleSheet(
                f"QPushButton {{ {style}; border-radius: 12px; padding: 4px 14px; "
                f"font-size: 13pt }}"
            )


class SettingsDialog(QDialog):
    """The gear's dialog: the AI model, an API key per cloud provider and where a local Ollama answers, where the
    controller is, and whether to plan against the demo deck instead. Model, keys and the Ollama URL are kept with
    QSettings (this user, this computer; never in the repository)."""

    KEYS = {"anthropic": "anthropic_api_key", "google": "google_api_key"}
    PLACEHOLDERS = {"anthropic": "sk-ant-...", "google": "AIza..."}

    def __init__(self, store: QSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.store = store
        self.model = QComboBox(editable=True)
        self.model.addItems(MODELS)
        self.model.setToolTip(
            "provider:model, e.g. anthropic:claude-sonnet-5-5, google:gemini-3.8-flash or ollama:gemma4:26b; "
            "the models a local Ollama has are listed too"
        )
        self.keys = {
            provider: QLineEdit(
                echoMode=QLineEdit.Password, placeholderText=self.PLACEHOLDERS[provider]
            )
            for provider in self.KEYS
        }
        self.ollama_url = QLineEdit(placeholderText=OLLAMA_URL)
        self.restore()
        self.host = QLineEdit(os.environ.get("CONTROLLER_HOST", "127.0.0.1"))
        self.port = QSpinBox(
            minimum=1,
            maximum=65535,
            value=int(os.environ.get("CONTROLLER_PORT", "8700")),
        )
        self.mcp_port = QSpinBox(
            minimum=1,
            maximum=65535,
            value=int(os.environ.get("CONTROLLER_MCP_PORT", "8710")),
        )
        self.mcp_port.setToolTip(
            "where the controller describes the cell to the AI (MCP); make ctl serves it"
        )
        self.demo_deck = QCheckBox("Demo deck (plan only, no controller)")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("AI model", self.model)
        for provider, field in self.keys.items():
            form.addRow(f"{PROVIDER_NAMES[provider]} API key", field)
        form.addRow("Ollama URL", self.ollama_url)
        form.addRow("Controller host", self.host)
        form.addRow("Controller port", self.port)
        form.addRow("Controller MCP port", self.mcp_port)
        form.addRow(self.demo_deck)
        form.addRow(buttons)

    def values(self) -> tuple:
        return self.host.text().strip(), self.port.value(), self.demo_deck.isChecked()

    def mcp_url(self) -> str:
        """The controller's MCP endpoint, where the AI learns the cell."""
        return f"http://{self.host.text().strip()}:{self.mcp_port.value()}/mcp/"

    def set_values(self, host: str, port: int, demo: bool) -> None:
        self.host.setText(host)
        self.port.setValue(port)
        self.demo_deck.setChecked(demo)

    def saved_model(self) -> str:
        return str(self.store.value("model", "") or MODEL)

    def saved_key(self, provider: str) -> str:
        return str(self.store.value(self.KEYS[provider], "") or "")

    def saved_ollama_url(self) -> str:
        return str(self.store.value("ollama_url", "") or OLLAMA_URL)

    def list_local_models(self) -> None:
        """Add the models the local Ollama has to the picker (asked each time the dialog opens)."""
        known = {self.model.itemText(i) for i in range(self.model.count())}
        current = self.model.currentText()
        self.model.addItems(
            [m for m in local_models(self.saved_ollama_url()) if m not in known]
        )
        self.model.setCurrentText(current)

    def restore(self) -> None:
        """The fields as saved (on opening, and on Cancel)."""
        self.model.setCurrentText(self.saved_model())
        for provider, field in self.keys.items():
            field.setText(self.saved_key(provider))
        url = self.saved_ollama_url()
        self.ollama_url.setText("" if url == OLLAMA_URL else url)  # empty: the default

    def save(self) -> None:
        """Keep the model and the keys; an empty key field forgets that key."""
        self.store.setValue("model", self.model.currentText().strip() or MODEL)
        for provider, field in self.keys.items():
            key = field.text().strip()
            if key:
                self.store.setValue(self.KEYS[provider], key)
            else:
                self.store.remove(self.KEYS[provider])
        url = self.ollama_url.text().strip()
        if url:
            self.store.setValue("ollama_url", url)
        else:
            self.store.remove("ollama_url")
        self.store.sync()

    def model_name(self) -> str:
        return self.saved_model()

    def key(self, provider: str) -> str:
        """The saved key, else the provider's environment variable (a key exported in the shell still works).
        Empty for a provider that needs none (Ollama)."""
        if provider not in self.KEYS:
            return ""
        return self.saved_key(provider) or next(
            (os.environ[name] for name in KEY_ENV[provider] if os.environ.get(name)), ""
        )


class ConnectionCheck(QObject):
    """Asks the controller for its status without blocking the window: a Qt socket, signals, a time limit.
    Reports "connected", "fault" (it answers, with a fault latched) or "offline", and a detail for the tooltip."""

    result = Signal(str, str)
    TIMEOUT_MS = 1500

    def __init__(self, parent=None):
        super().__init__(parent)
        self.socket = None
        self.timer = QTimer(
            self, singleShot=True, interval=self.TIMEOUT_MS, timeout=self._timed_out
        )

    def check(self, host: str, port: int) -> None:
        address = f"{host}:{port}"
        if self.socket is not None:
            if address == self.address:
                return  # the last check is still waiting for its answer
            self._drop()  # the address changed: its answer no longer matters
        self.address = address
        self.socket, self.buffer = QTcpSocket(self), b""
        self.socket.connected.connect(
            lambda: self.socket.write(b'{"id": 1, "cmd": "status"}\n')
        )
        self.socket.readyRead.connect(self._read)
        self.socket.errorOccurred.connect(
            lambda _: self._done("offline", f"no controller at {self.address}")
        )
        self.timer.start()
        self.socket.connectToHost(host, port)

    def _read(self) -> None:
        self.buffer += bytes(self.socket.readAll())
        if b"\n" not in self.buffer:
            return
        try:
            reply = json.loads(self.buffer.split(b"\n", 1)[0])
            fault = reply["status"]["fault"]
        except (ValueError, KeyError, TypeError):
            self._done(
                "offline", f"{self.address} answered, but not like the controller"
            )
            return
        if fault:
            self._done(
                "fault",
                f"controller at {self.address}: fault: {fault} (make sim-reset clears it)",
            )
        else:
            self._done("connected", f"controller at {self.address}")

    def _timed_out(self) -> None:
        self._done("offline", f"no answer from {self.address}")

    def _done(self, state: str, detail: str) -> None:
        if self.socket is None:
            return  # already reported (an error after the answer, say)
        self._drop()
        self.result.emit(state, detail)

    def _drop(self) -> None:
        self.timer.stop()
        socket, self.socket = self.socket, None
        for signal in (socket.connected, socket.readyRead, socket.errorOccurred):
            signal.disconnect()  # an aborted socket must not report back
        socket.abort()
        socket.deleteLater()


class Feed(QObject, logging.Handler):
    """Orca's log, filtered to what an operator wants to see, as a Qt signal (safe from any thread)."""

    line = Signal(str)
    KEEP = (" picked", " placed", "Action completed", "registered ")

    def __init__(self):
        QObject.__init__(self)
        logging.Handler.__init__(self, level=logging.INFO)

    def emit(self, record: logging.LogRecord) -> None:  # logging.Handler.emit
        text = record.getMessage()
        if record.levelno >= logging.WARNING or any(k in text for k in self.KEEP):
            self.line.emit(f"{record.levelname[0]} {text}")


# ------------------------------------------------------------------------------------------- window
class Window(QMainWindow):
    def __init__(self, store: QSettings | None = None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(760, 900)
        self.result = self.report = self.planner = self.runner = None
        self.demo_mcp = None  # the demo deck's MCP endpoint, once the demo deck has been planned against
        self.conversation: list = []  # the turns so far, to continue with an answer
        self.answers: dict = {}  # what the person said in the dialogs so far in this conversation
        self.activity: list = []  # what the conversation view shows, in order: (kind, text)
        self.plans: list = []  # each confirmed plan of the conversation, in order
        self.abandoned: list = []  # planners of conversations left while the AI was working
        self.closing = False  # the window is closing: no more dialogs
        self.rows: dict[str, int] = {}

        # The window walks through two steps, one page at a time, with a step bar on top:
        #   1 Describe: a chat with the AI: the conversation, the message box, Send, the examples. A plan marked
        #               ready shows in the chat in green, with Details (a popup) and Run this
        #   2 Run:      run it on the cell, watch every vial, stop it

        # step 1: describe, as a chat: the conversation above, the message box and Send below. The conversation
        # shows everything that happens while the AI plans, in order: your messages, each tool call as the AI makes
        # it, the AI's replies. Planning is the only time the AI is involved; the Run step's feed is Orca's alone.
        self.reply = QTextBrowser(openLinks=False)
        self.reply.anchorClicked.connect(
            self._link
        )  # "Details" and "Run this" under a confirmed plan
        self.reply.setPlaceholderText(
            "Describe what you want to do, or pick an example. The AI plans with you here; "
            "a plan ready to run shows here with Run this."
        )
        self.message = QPlainTextEdit(
            placeholderText=FIRST_MESSAGE_HINT
        )  # cleared once the conversation starts
        self.message.setFixedHeight(self.message.fontMetrics().lineSpacing() * 3 + 16)
        self.message.installEventFilter(self)  # Enter sends
        self.send_button = QPushButton("Send", clicked=self.send)
        self.send_button.setDefault(True)
        self.load_button = QPushButton("pick from this list")
        self.load_button.setMenu(self._examples_menu())
        self.new_button = QPushButton(
            "New conversation", flat=True, clicked=lambda: self.new_conversation()
        )
        # one row under the message box: the examples and New conversation on the left, Send on the right
        buttons_row = QHBoxLayout()
        buttons_row.addWidget(QLabel("Type in what you want, or"))
        for button in (self.load_button, self.new_button):
            buttons_row.addWidget(button)
        buttons_row.addStretch()
        buttons_row.addWidget(self.send_button)
        # where the controller is and the demo deck: behind the gear in the header
        self.settings = SettingsDialog(
            store or QSettings("agentic-orchestration", "agent"), self
        )
        self.demo_deck = self.settings.demo_deck
        describe_page = self._page(self.reply, self.message, buttons_row)
        describe_page.layout().setStretch(0, 1)  # extra height goes to the conversation

        # step 2: run
        self.run_button = QPushButton(
            "Run on the cell", enabled=False, clicked=self.run
        )
        self.stop_button = QPushButton("Stop", enabled=False, clicked=self.stop)
        # the run clock: elapsed time, vials at their destination, throughput (counted from Orca's start)
        self.clock = QLabel("")
        self.clock.setFont(QFont("Menlo", 13))
        self.run_started = self.run_finished = None
        buttons = QHBoxLayout()
        for w in (self.run_button, self.stop_button):
            buttons.addWidget(w)
        buttons.addStretch()
        buttons.addWidget(self.clock)
        # the state and Orca's phase live in the status bar; the state ignores its text width (a long message is
        # cut at the window's edge), so it never makes the window wider
        self.state = QLabel("idle")
        bold = QFont()
        bold.setBold(True)
        self.state.setFont(bold)
        self.state.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.phase = QLabel("Orca: -")
        self.statusBar().addWidget(self.state, 1)
        self.statusBar().addPermanentWidget(self.phase)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.feed = QPlainTextEdit(readOnly=True, maximumBlockCount=3000)
        self.feed.setFont(QFont("Menlo", 11))
        run_page = self._page(buttons, self.table, self.feed)  # no frame, like Describe
        run_page.layout().setStretch(1, 1)

        self.pages = QStackedWidget()
        for page in (describe_page, run_page):
            self.pages.addWidget(page)
        self.step_bar = StepBar(STEP_NAMES, self.go_to)

        # on top: the step bar on the left; top right: whether the controller answers, and the gear for its settings
        self.connection = QLabel()
        self.gear = ClickableLabel(
            "⚙", toolTip="AI model, API keys, controller and demo deck"
        )  # just the symbol, no button frame
        self.gear.clicked.connect(self.open_settings)
        self.gear.setStyleSheet("font-size: 20pt")
        top = QHBoxLayout()
        top.addWidget(self.step_bar)
        top.addStretch()
        self.connection.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        top.addWidget(self.connection, 0, Qt.AlignVCenter)
        top.addSpacing(8)
        top.addWidget(self.gear, 0, Qt.AlignVCenter)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addLayout(top)
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(page)
        self.update_steps()

        self.timer = QTimer(self, interval=500, timeout=self.refresh)
        self.log_feed = Feed()
        self.log_feed.line.connect(self.say)
        logging.getLogger("orca").addHandler(self.log_feed)

        self.connection_state = None  # connected / fault / offline / demo, once checked
        # the scheduler's driver layer, built once from the controller's declaration when a connection is made
        self.layer = self.layer_address = self.layer_worker = None
        self.layer_error = ""
        self.checker = ConnectionCheck(self)
        self.checker.result.connect(self.show_connection)
        self.check_timer = QTimer(self, interval=3000, timeout=self.check_connection)
        self.check_timer.start()
        self.check_connection()

    # ---------------------------------------------------------------- helpers
    def show_centered(self, dialog: QDialog) -> int:
        """Show a dialog or message box modal, centred on the window. The platform places a dialog when it
        appears (macOS: the middle of the screen), so it is centred again just after it is shown."""

        def centre() -> None:
            frame = dialog.frameGeometry()
            frame.moveCenter(self.frameGeometry().center())
            screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
            # a dialog wider or taller than the window must not hang off the screen's edge
            x = min(
                max(frame.left(), screen.left()),
                max(screen.left(), screen.right() - frame.width()),
            )
            y = min(
                max(frame.top(), screen.top()),
                max(screen.top(), screen.bottom() - frame.height()),
            )
            dialog.move(x, y)

        dialog.adjustSize()
        centre()
        QTimer.singleShot(0, centre)  # runs inside exec(), once the dialog is on screen
        return dialog.exec()

    def _page(self, *parts) -> QWidget:
        page, layout = QWidget(), QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        for part in parts:
            (layout.addLayout if isinstance(part, QHBoxLayout) else layout.addWidget)(
                part
            )
        page.setLayout(layout)
        return page

    # ---------------------------------------------------------------- the steps
    def reachable_steps(self) -> set:
        """Describe always; Run once a plan is ready to run on the cell (or while a run is going, so it can be
        watched)."""
        steps = {DESCRIBE}
        if (
            self.result is not None
            and self.result.ready
            and not self.demo_deck.isChecked()
        ):
            steps.add(RUN)
        if self.runner is not None and (self.runner.isRunning() or self.rows):
            steps.add(RUN)
        return steps

    def go_to(self, step: int) -> None:
        if step not in self.reachable_steps():
            return
        self.pages.setCurrentIndex(step)
        self.update_steps()
        if step == RUN and self.state.text().startswith("planned"):
            self.set_state(
                "ready: Run on the cell asks for approval, checks the deck, then runs"
            )

    def update_steps(self) -> None:
        """The step bar and the buttons that move between steps, after anything that changes what can be shown."""
        reachable = self.reachable_steps()
        if self.pages.currentIndex() not in reachable:
            self.pages.setCurrentIndex(DESCRIBE)
        self.step_bar.show_steps(self.pages.currentIndex(), reachable)
        running = self.runner is not None and self.runner.isRunning()
        self.run_button.setEnabled(
            RUN in reachable
            and self.result is not None
            and self.result.ready
            and not running
        )

    def _examples_menu(self) -> QMenu:
        menu = QMenu(self)
        for example in all_examples():
            action = QAction(
                f"{example.name}   ({'plan' if example.expect_plan else 'no plan'} expected)",
                menu,
            )
            action.setToolTip(example.notes)
            action.triggered.connect(
                lambda _=False, e=example: self.send_example(e.request)
            )
            menu.addAction(action)
        menu.setToolTipsVisible(True)
        return menu

    def _address(self) -> tuple[str, int]:
        host, port, _ = self.settings.values()
        return host, port

    # ---------------------------------------------------------------- the controller: settings and connection
    PILL = {
        "connected": ("● Connected", "#2e7d32"),
        "fault": ("● Controller fault", "#ef6c00"),
        "offline": ("● Not connected", "#c62828"),
        "demo": ("● Demo deck", "#757575"),
    }

    def open_settings(self) -> None:
        self.settings.list_local_models()
        before = self.settings.values()
        if self.show_centered(self.settings) != QDialog.Accepted:
            self.settings.set_values(*before)  # Cancel: nothing changes
            self.settings.restore()
            return
        self.settings.save()
        if self.settings.values() != before:
            self.check_connection()

    def check_connection(self) -> None:
        if self.demo_deck.isChecked():
            self.show_connection(
                "demo", "planning against the demo deck; the controller is not used"
            )
        else:
            self.checker.check(*self._address())

    def show_connection(self, state: str, detail: str) -> None:
        if state != "demo" and self.demo_deck.isChecked():
            return  # an answer that arrived after switching to the demo deck
        text, colour = self.PILL[state]
        self.connection.setText(text)
        if state in ("connected", "fault"):
            self._build_layer()
            if self.layer is not None and self.layer_address == self._address():
                detail += f"\ndrivers: {self.layer.summary()}"
            elif self.layer_error:
                detail += f"\ndrivers not built: {self.layer_error}"
        self.connection.setToolTip(detail)
        self.connection.setStyleSheet(
            f"color: white; background: {colour}; border-radius: 9px; "
            f"padding: 2px 10px; font-weight: 600"
        )
        self.connection_state = state

    def _build_layer(self) -> None:
        """Build the driver layer the first time the controller at the current address answers (again only when
        the address changes)."""
        address = self._address()
        if self.layer is not None and self.layer_address == address:
            return
        if self.layer_worker is not None and self.layer_worker.isRunning():
            return
        self.layer_worker = LayerWorker(*address)
        self.layer_worker.built.connect(self._layer_built)
        self.layer_worker.failed.connect(self._layer_failed)
        self.layer_worker.start()

    def _layer_built(self, layer, address) -> None:
        self.layer, self.layer_address, self.layer_error = layer, address, ""
        self.say(
            f"driver layer built from the controller's declaration: {layer.summary()}"
        )

    def _layer_failed(self, error: str) -> None:
        self.layer_error = error
        self.say(f"driver layer not built: {error}")

    def _inventory(self):
        return (
            DemoInventory()
            if self.demo_deck.isChecked()
            else ControllerInventory(*self._address())
        )

    def _mcp_url(self) -> str:
        """Where the AI learns the cell: the controller's MCP endpoint, or with the demo deck an endpoint this window
        serves itself (the controller's MCP app over the demo deck, started the first time it is needed)."""
        if not self.demo_deck.isChecked():
            return self.settings.mcp_url()
        if self.demo_mcp is None:
            from controller.cell import DemoCell
            from controller.mcp_server import Background

            self.demo_mcp = Background(DemoCell())
            self.demo_mcp.start()
        return self.demo_mcp.url

    def closeEvent(self, event) -> None:
        """Closing the window ends its threads first: a QThread destroyed while it runs aborts the whole process.
        A run is asked to stop (Orca aborts it); the planner, the driver-layer build and planners of left
        conversations are only ever waiting on the network, so they are given a moment, then ended."""
        self.closing = True  # a rack question arriving now gets no dialog
        if self.runner is not None and self.runner.isRunning():
            self.runner.stop()
        workers = [self.runner, self.planner, self.layer_worker, *self.abandoned]
        for worker in workers:
            if worker is not None and worker.isRunning():
                worker.wait(3000)
                if worker.isRunning():
                    worker.terminate()
                    worker.wait(1000)
        if self.demo_mcp is not None:
            self.demo_mcp.stop()
        super().closeEvent(event)

    def send_example(self, request: str) -> None:
        """An example picked from the list: sent at once, as a new conversation."""
        self.new_conversation(request)
        self.send()

    def new_conversation(self, text: str = "") -> None:
        """Start again (New conversation, or an example picked): forget the conversation and the plan, and clear
        their views, back on the Describe step. The AI may still be working on the old conversation: its answer
        is dropped when it comes (the API call cannot be taken back). A run still going keeps its Run step."""
        if self.planning():
            self.abandoned.append(
                self.planner
            )  # kept until it ends: Qt must not delete a running thread
        self.abandoned = [p for p in self.abandoned if p.isRunning()]
        self.planner = None
        self.message.setPlainText(text)
        self.message.setFocus()
        self._chat_buttons(not self.planning())
        self.conversation, self.result, self.report = [], None, None
        self.answers = {}
        self.reply.clear()
        self.activity, self.plans = [], []
        self.message.setPlaceholderText(FIRST_MESSAGE_HINT)
        if self.runner is None or not self.runner.isRunning():
            self.table.setRowCount(0)
            self.rows = {}
            self.feed.clear()
            self.phase.setText("Orca: -")
            self.set_state("idle")
        self.pages.setCurrentIndex(DESCRIBE)
        self.update_steps()

    def say(self, text: str) -> None:
        self.feed.appendPlainText(text)

    def set_state(self, text: str) -> None:
        self.state.setText(text)
        self.state.setToolTip(text)  # the whole message, when the status bar cuts it

    # ---------------------------------------------------------------- plan
    def eventFilter(self, obj, event) -> bool:
        """Enter in the message box sends it; Shift+Enter starts a new line."""
        if (
            obj is self.message
            and event.type() == QEvent.KeyPress
            and event.key() in (Qt.Key_Return, Qt.Key_Enter)
            and not event.modifiers() & Qt.ShiftModifier
        ):
            self.send()
            return True
        return super().eventFilter(obj, event)

    def send(self) -> None:
        """Send the message box's text: it continues the conversation, whether the AI asked something or a plan
        is ready already (then it refines that plan)."""
        text = self.message.toPlainText().strip()
        if not text or self.planning():
            return
        self.message.clear()
        self._ask(text)

    def planning(self) -> bool:
        return self.planner is not None and self.planner.isRunning()

    def _chat_buttons(self, enabled: bool) -> None:
        """Send waits while the AI is planning; an example or New conversation starts again at any time."""
        self.send_button.setEnabled(enabled)

    def _from_abandoned(self) -> bool:
        """A signal from the planner of a conversation that was left: ignored."""
        return self.sender() is not None and self.sender() in self.abandoned

    def _ask(self, text: str) -> None:
        self.result = self.report = None
        self.activity.append(("you", text))
        model = self.settings.model_name()
        try:
            provider = provider_of(model)
        except PlanningError as exc:  # a model name the planner cannot use
            return self._cannot_plan(f"{exc}. Choose the AI model under ⚙ (top right).")
        key = self.settings.key(provider)
        if (
            needs_key(model) and not key
        ):  # no key: say where it goes, without calling the API
            name = PROVIDER_NAMES[provider]
            return self._cannot_plan(
                f"No {name} API key for {model}: add yours under ⚙ (top right), then send again."
            )
        self._show_conversation(planning=True)
        self._chat_buttons(False)
        self.set_state(f"planning with {model}")
        self.pages.setCurrentIndex(DESCRIBE)  # the conversation is where planning shows
        self.update_steps()
        self.planner = PlanWorker(
            text,
            self._inventory(),
            history=self.conversation,
            answers=self.answers,
            model=model,
            api_key=key,
            ollama_url=self.settings.saved_ollama_url(),
            mcp_url=self._mcp_url(),
        )
        self.planner.tool_call.connect(self.tool_called)
        self.planner.ask_rack.connect(self.answer_rack, Qt.BlockingQueuedConnection)
        self.planner.planned.connect(self.planned)
        self.planner.failed.connect(self.planning_failed)
        self.planner.start()

    def answer_rack(self, box: dict) -> None:
        """The AI asks about the deck: what stands in some bays (all in one dialog, a tab per bay) or which of a
        bay's vials to work on. Show the dialog and put the person's answer into `box` (nothing when they cancel).
        Runs on the window's thread; the planner waits."""
        if self._from_abandoned() or self.closing:
            return
        choosing = box.get("purpose") == "select"
        dialog = RackSetupDialog(box, self) if choosing else RackDeckDialog(box, self)
        bays = [box["bay"]] if choosing else [b["bay"] for b in box["bays"]]
        if self.show_centered(dialog) != QDialog.Accepted:
            self.activity.append(
                (
                    "you",
                    f"(no answer about bay{'s' if len(bays) > 1 else ''} {', '.join(map(str, bays))})",
                )
            )
            return
        box["answer"] = answer = dialog.answer()
        if choosing:  # a choice, not what the rack holds
            wells, role = answer["wells"], box.get("role") or "source"
            shown = f": {_short_wells(wells)}" if wells else ""
            said = {
                "source": f"work on {len(wells)} vial(s) of bay {box['bay']}{shown}",
                "destination": f"put the vials into bay {box['bay']}{shown}",
                "transit": f"vials may wait in bay {box['bay']}{shown}",
            }[role]
        else:
            said = "; ".join(
                f"bay {bay} holds a {a['rack_type']} rack with {len(a['wells'])} vial(s)"
                + (f" ({_short_wells(a['wells'])})" if a["wells"] else "")
                for bay, a in answer.items()
            )
        self.activity.append(("you", said))
        self._show_conversation(planning=True)

    def _cannot_plan(self, message: str) -> None:
        self.activity.append(("failed", message))
        self._show_conversation()
        self.set_state("cannot plan: see the conversation")

    def tool_called(self, call: str) -> None:
        if self._from_abandoned():
            return
        self.activity.append(("tool", call))
        self._show_conversation(planning=True)

    def planning_failed(self, message: str) -> None:
        if self._from_abandoned():
            return
        self.activity.append(("failed", message))
        self._show_conversation()
        self._chat_buttons(True)
        self.set_state("idle")
        self.update_steps()

    def planned(self, result) -> None:
        if self._from_abandoned():
            return
        self.result, self.report, self.conversation = (
            result,
            result.report,
            result.conversation,
        )
        self.answers = getattr(result, "answers", None) or self.answers
        self.activity.append(
            ("plan" if result.ready else "ai", result.reply)
        )  # "plan": a confirmed plan
        if result.ready:
            self.plans.append(result)
        self._show_conversation()
        self._chat_buttons(True)
        self.update_steps()
        if not result.ready:
            # Not ready to run: the AI asked something, explained what is in the way, or wants a choice confirmed
            # before it marks its plan ready. The reply is in the conversation; the next message answers it.
            self.set_state("the AI is waiting for your answer")
            self.message.setFocus()
            return
        self.run_button.setText("Run on the cell")
        # The plan is in the conversation, in green: the AI's words, the job size and the deck check, with
        # Details (its structure, in a popup) and Run this. The window stays on the chat.
        self.set_state(
            "planned: Run this to run it"
            if not self.demo_deck.isChecked()
            else "planned against the demo deck: connect a controller (⚙) and plan again to run it"
        )

    def _link(self, url) -> None:
        """The links under a confirmed plan: Details shows its structure in a popup; Run this takes that plan (an
        earlier one too, after refining) to the Run step."""
        if url.scheme() == "details":
            self.show_centered(PlanDetails(self.plans[int(url.path())].spec, self))
            return
        if url.scheme() != "run" or self.planning():
            return
        if (
            self.runner is None or not self.runner.isRunning()
        ):  # a run going keeps its plan; just show it
            result = self.plans[int(url.path())]
            if result is not self.result:
                self.result, self.report = result, result.report
                self.update_steps()
        self.go_to(RUN)

    def _show_conversation(self, planning: bool = False) -> None:
        """Everything so far, in order, newest last, as a chat: your messages on the right, the AI's replies on the
        left, its tool calls as small grey lines between them. `planning`: the AI is still working."""
        palette = self.reply.palette()
        base, accent = palette.color(QPalette.Base), palette.color(QPalette.Highlight)
        mine = _mix(base, accent, 0.25).name()  # a light (or dark) tint of the accent
        theirs = palette.color(QPalette.AlternateBase).name()
        confirmed = _mix(
            base, QColor("#2e7d32"), 0.25
        ).name()  # a plan marked ready: the pill's green, light
        blocks, plans = [], 0
        runnable = (
            not self.demo_deck.isChecked()
        )  # a demo-deck plan can be reviewed, not run
        for kind, text in self.activity:
            if kind == "you":
                blocks.append(
                    _bubble(html.escape(text).replace("\n", "<br>"), mine, right=True)
                )
            elif (
                kind == "plan"
            ):  # a confirmed plan: green, its size, Details and Run this
                result = self.plans[plans]
                run = (
                    (
                        f'&nbsp;&nbsp; <a href="run:{plans}" style="color: white; background-color: #2e7d32; '
                        f'text-decoration: none; font-weight: 600">&nbsp; Run this ▶ &nbsp;</a>'
                    )
                    if runnable
                    else ""
                )
                links = (
                    f'<p align="right"><a href="details:{plans}">Details</a>{run}</p>'
                )
                job = f'<p style="font-size: small">{_job_html(result.spec, result.report)}</p>'
                blocks.append(
                    _bubble(_markdown_html(text) + job + links, confirmed, right=False)
                )
                plans += 1
            elif kind == "ai":
                blocks.append(_bubble(_markdown_html(text), theirs, right=False))
            elif kind == "tool":
                blocks.append(
                    f'<p style="color: gray; font-size: small; margin: 2px 10px">AI calls '
                    f"<code>{html.escape(text)}</code></p>"
                )
            else:
                blocks.append(
                    f'<p style="color: #c62828; margin: 6px 10px"><b>Planning failed:</b> '
                    f"{html.escape(text)}</p>"
                )
        if planning:
            blocks.append(
                '<p style="color: gray; margin: 6px 10px"><i>AI is planning ...</i></p>'
            )
        self.reply.setHtml("".join(blocks))
        self.message.setPlaceholderText(
            "" if self.activity else FIRST_MESSAGE_HINT
        )  # the hint only before it starts
        self.reply.verticalScrollBar().setValue(
            self.reply.verticalScrollBar().maximum()
        )

    # ---------------------------------------------------------------- run
    def run(self) -> None:
        spec = self.result.spec
        host, port = self._address()
        if self.layer is None or self.layer_address != (host, port):
            self.show_centered(
                QMessageBox(
                    QMessageBox.Warning,
                    "Not run",
                    f"The drivers for the cell at {host}:{port} are not built yet: they are built from the "
                    "controller's declaration once it answers."
                    + (f"\n\n{self.layer_error}" if self.layer_error else ""),
                    parent=self,
                )
            )
            self._build_layer()
            return
        report = validate(
            spec, ControllerInventory(host, port)
        )  # the deck may have changed since planning
        if not report.ok:
            self.show_centered(
                QMessageBox(
                    QMessageBox.Warning,
                    "Not run",
                    "The deck no longer fits the plan:\n\n" + report.text(),
                    parent=self,
                )
            )
            return
        vials = sum(len(v) for v in report.vials.values())
        approve = QMessageBox(
            QMessageBox.Question,
            "Approve the plan",
            f"Run '{spec.name}' on the cell at {host}:{port}?\n\n{spec.summary}\n\n"
            f"{vials} vials will be moved.",
            QMessageBox.Yes | QMessageBox.No,
            self,
        )
        if self.show_centered(approve) != QMessageBox.Yes:
            return
        self._fill_table(spec, report)
        self.feed.clear()
        self.say(f"approved: {spec.name} ({vials} vials)")
        self.run_button.setEnabled(False)
        self.send_button.setEnabled(False)  # the plan stays as it is while it runs
        self.stop_button.setEnabled(True)
        self.runner = RunWorker(spec, report, self.layer)
        self.run_started = self.run_finished = None
        self.clock.setText("")
        self.runner.state.connect(self._run_state)
        self.runner.ended.connect(self.run_ended)
        self.runner.start()
        self.timer.start()
        self.update_steps()

    def _run_state(self, state: str) -> None:
        if state == "running":
            self.run_started = (
                time.monotonic()
            )  # the clock starts when Orca starts, not while it builds
        if state == "finished" and self.run_started and not self.run_finished:
            self.run_finished = time.monotonic()
        self.set_state(
            {
                "building": "building the Orca system (arm routes)",
                "running": "running",
            }.get(state, state)
        )

    def _show_clock(self) -> None:
        if not self.run_started:
            return
        elapsed = (self.run_finished or time.monotonic()) - self.run_started
        done = self.runner.vials_finished()
        rate = done / (elapsed / 60) if elapsed > 1 else 0.0
        self.clock.setText(
            f"{int(elapsed // 60)}:{int(elapsed % 60):02d}   {done}/{len(self.rows)} vials   "
            f"{rate:.1f} vials/min"
        )

    def _fill_table(self, spec: WorkflowSpec, report: Report) -> None:
        from .compiler import vial_name

        self.table.setRowCount(0)
        self.rows = {}
        for p in spec.processes:
            for well, target in report.moves[p.id]:
                name = vial_name(p.source.bay, well)
                via = report.routes.get((p.source.bay, well))
                path = (
                    f"bay {p.source.bay} {well}"
                    + (f" -> (bay {via[0]} {via[1]})" if via else "")
                    + (
                        " -> (a route decides)"
                        if p.routes
                        else f" -> bay {p.destination.bay} {target}"
                    )
                )
                self.rows[name] = self.table.rowCount()
                self.table.insertRow(self.table.rowCount())
                for col, text in enumerate([path, p.id, "waiting"]):
                    self.table.setItem(self.rows[name], col, QTableWidgetItem(text))

    def refresh(self) -> None:
        """Every half second while running: Orca's phase and every vial's record."""
        if not self.runner:
            return
        self.phase.setText(f"Orca: {self.runner.orca_phase()}")
        results = self.runner.plan.results if self.runner.plan else {}
        done = 0
        for name, record in list(results.items()):
            row = self.rows.get(name)
            if row is None:
                continue
            done += record["status"] in ("done", "no_read")
            if (
                record.get("to", "").startswith("bay")
                and "route decides" in self.table.item(row, 0).text()
            ):
                start = self.table.item(row, 0).text().split(" -> ")[0]
                self.table.setItem(
                    row, 0, QTableWidgetItem(f"{start} -> {record['to']}")
                )  # decided mid-flight
            values = [
                record["status"],
                record.get("code") or "",
                _num(record.get("grams"), 3),
                _num(record.get("celsius"), 1),
                "; ".join(record.get("rules", [])),
            ]
            for col, text in enumerate(values, start=2):
                self.table.setItem(row, col, QTableWidgetItem(str(text)))
        if self.state.text().startswith("running"):
            self.set_state(
                f"running: {done} of {len(self.rows)} vials through their steps"
            )
        self._show_clock()

    def stop(self) -> None:
        if self.runner:
            self.stop_button.setEnabled(False)
            self.set_state("stopping")
            self.say("stop requested: pausing, then aborting the Orca run")
            self.runner.stop()

    def run_ended(self, outcome: str, detail: str) -> None:
        self.timer.stop()
        if self.run_started and not self.run_finished:
            self.run_finished = time.monotonic()
        self.refresh()
        self.phase.setText(f"Orca: {self.runner.orca_phase()}")
        self.set_state(
            {
                "completed": "completed",
                "stopped": "stopped: the heater is off; vials in an instrument "
                "or the gripper stay there",
                "failed": f"failed: {detail}",
            }[outcome]
        )
        self.say(f"run {outcome}" + (f": {detail}" if detail else ""))
        self.stop_button.setEnabled(False)
        self.send_button.setEnabled(True)
        self.update_steps()
        # The plan can run again (a swap undoes itself the second time): Run checks the deck again first and
        # refuses with the reason if the plan no longer fits, e.g. the source wells are now empty.
        self.run_button.setEnabled(self.result is not None and self.result.ready)
        self.run_button.setText(
            "Run again" if outcome == "completed" else "Run on the cell"
        )


# A well button: light and quiet when empty, a strong green with bold white text when it holds a vial, the same in
# light and dark mode so a filled well is never mistaken for an empty one.
WELL_STYLE = """
QPushButton { background: #eceff1; color: #455a64; border: none; border-right: 1px solid #b0bec5;
              border-bottom: 1px solid #b0bec5; margin: 0; padding: 0; }
QPushButton:hover { background: #c8e6c9; }
QPushButton:checked { background: #2e7d32; color: white; font-weight: bold; border-right: 1px solid #1b5e20;
                      border-bottom: 1px solid #1b5e20; }
QPushButton:disabled { background: #fafafa; color: #cfd8dc; }
QPushButton[edge_top="true"] { border-top: 1px solid #b0bec5; }
QPushButton[edge_left="true"] { border-left: 1px solid #b0bec5; }
"""
# The AI's question at the top of the rack dialog: a blue banner with dark text, the same in light and dark mode.
QUESTION_STYLE = """
QLabel { background: #e3f2fd; color: #0d47a1; border: 2px solid #1e88e5; border-radius: 6px; padding: 10px; }
"""
# A row or column header: plain text that tints green under the pointer, to show it can be clicked.
HEADER_STYLE = """
QPushButton { border: none; font-weight: bold; margin: 0; padding: 0; }
QPushButton:hover { background: #c8e6c9; color: #1b5e20; }
"""


def _banner(lead: str, asked: str) -> QLabel:
    """The AI's question at the top of a rack dialog, first and prominent: the dialog opens in the middle of a
    conversation, so the person sees at once what is being asked."""
    label = QLabel(
        f"<div style='font-size:11pt'>{lead}</div>"
        f"<div style='font-size:14pt; font-weight:bold'>{html.escape(asked)}</div>"
    )
    label.setWordWrap(True)
    label.setStyleSheet(QUESTION_STYLE)
    label.setMinimumWidth(420)
    return label


def _sorted_types(types: dict) -> dict:
    """name -> the rack type as the cell publishes it, the most wells first (96, 54, ... 6)."""
    return dict(sorted(types.items(), key=lambda kv: -kv[1]["rows"] * kv[1]["cols"]))


class RackPanel(QWidget):
    """One bay's rack as a grid of wells to click, for one of two questions (`purpose`), which mean different things:

      setup   what stands in the bay (`ask_rack_setup`): the person picks the rack type and the wells holding a
              vial. The answer is the rack's contents: the deck a plan relies on (the cell cannot see it).
      select  which of the bay's vials to work on (`ask_vial_selection`): the rack type is fixed and only wells
              holding a vial can be picked. The answer is a choice, not the rack's contents.

    A drop-down shows the rack type (none chosen unless the conversation named it); the grid shows its wells, A1 at
    the top left, one button per well, green when picked. A row letter or column number picks or clears that row or
    column; Select all, Select none and Invert act on many at once (in select mode, only on wells holding a vial).
    `changed` fires on every change."""

    changed = Signal()

    def __init__(
        self,
        types: dict,
        purpose: str = "setup",
        rack_type=None,
        wells=None,
        available=None,
        role: str = "source",
        taken=(),
        count: int | None = None,
        paired_with=None,
    ):
        super().__init__()
        self.purpose = purpose
        choosing = purpose == "select"
        # destination or transit wells: exactly `count` of them, in the order clicked (a destination pairs with its
        # vial in order); `taken` wells (holding a vial, or used by the plan) cannot be picked
        self.role = role if choosing else "setup"
        self.placing = self.role in ("destination", "transit")
        self.taken = {w.upper() for w in taken or ()}
        self.need = (
            count if choosing else None
        )  # a number the request stated, or the wells to place
        self.paired_with = list(paired_with or [])
        self.order: list = []  # picked wells, in the order clicked
        # select: only these wells (the ones holding a vial) can be picked; setup: any well
        self.available = (
            {w.upper() for w in available}
            if choosing and available is not None
            else None
        )
        self.types = _sorted_types(types)
        self.buttons: dict = {}  # well name -> its button, for the rack type shown
        self.headers: dict = {}
        self.kind = QComboBox()
        for name, t in self.types.items():
            vial = t["vial"]
            self.kind.addItem(
                f"{name}: {t['rows']} x {t['cols']}, {vial['name']} ({vial['diameter']:g} mm)",
                name,
            )
        if rack_type in self.types:  # named in the conversation: open with it chosen
            self.kind.setCurrentIndex(list(self.types).index(rack_type))
        else:  # nobody named it: nothing is chosen for the person
            self.kind.insertItem(0, "— choose the rack type —", None)
            self.kind.setCurrentIndex(0)
        # choosing vials in a bay already described: its rack is what was said; otherwise the person says it here
        self.kind.setEnabled(
            not (choosing and rack_type in self.types and available is not None)
        )
        self.grid_box = QWidget()
        self.grid = QGridLayout(self.grid_box)
        self.grid.setSpacing(0)  # wells side by side, like the rack
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSizeConstraint(
            QGridLayout.SetFixedSize
        )  # the grid keeps its size, not the dialog's
        self.count = QLabel()
        self.pairs = (
            QLabel()
        )  # destination: which vial goes to which picked well, as the person picks
        self.pairs.setWordWrap(True)
        self.pairs.setVisible(self.placing)
        tools = QHBoxLayout()
        for text, action in (
            ("Select all", self.select_all),
            ("Select none", self.select_none),
            ("Invert", self.invert),
        ):
            button = QPushButton(text)
            button.clicked.connect(action)
            tools.addWidget(button)
        tools.addStretch(1)
        tools.addWidget(self.count)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("Rack type", self.kind)
        layout.addLayout(form)
        layout.addWidget(
            QLabel(
                (
                    f"Pick {count} well(s) in the order the vials go there: the first for the first vial, and so on."
                    if self.role == "destination"
                    else f"Pick {count} free well(s) where vials can wait (grey wells hold a vial or are used by "
                    "the plan)."
                    if self.role == "transit"
                    else "Vials to work on (grey wells are empty): click a vial to pick it, a row letter or column "
                    "number for the whole line."
                    if self.available is not None
                    else "Vials to work on: click a well to pick it, a row letter or column number for the whole line."
                )
                if choosing
                else "Wells holding a vial: click a well to change it, a row letter or column number for the whole"
                " line."
            )
        )
        layout.addWidget(self.grid_box, alignment=Qt.AlignHCenter)
        layout.addLayout(tools)
        layout.addWidget(self.pairs)
        self.kind.currentIndexChanged.connect(lambda _: self._build_grid())
        self.order = [w.upper() for w in wells or []]
        self._build_grid(set(self.order))

    def rack_type(self) -> str:
        return self.kind.currentData()

    def _build_grid(self, selected: set | None = None) -> None:
        """Lay out the chosen rack type's wells; wells still on the grid keep their state."""
        if selected is None:
            selected = set(self.selected())
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().setParent(
                    None
                )  # off the dialog now, not only when the deletion runs
                item.widget().deleteLater()
        self.buttons = {}
        self.headers = {}
        if self.rack_type() is None:  # no rack type yet: no grid, and nothing to answer
            self._update_count()
            return
        placeholder = self.kind.findData(None)
        if placeholder >= 0:  # a rack type is chosen: the placeholder has done its job
            self.kind.blockSignals(True)
            self.kind.removeItem(placeholder)
            self.kind.blockSignals(False)
        t = self.types[self.rack_type()]
        letters = "ABCDEFGHIJKLMNOP"[: t["rows"]]
        size = max(26, min(48, 360 // max(t["cols"], 1)))  # fewer wells, bigger buttons
        # Row letters and column numbers are buttons too: a click fills that row or column, or empties it when it
        # is full already.
        for col in range(t["cols"]):
            head = self._header(str(col + 1), [f"{r}{col + 1}" for r in letters], size)
            self.grid.addWidget(head, 0, col + 1)
        for row, letter in enumerate(letters):
            head = self._header(
                letter, [f"{letter}{c + 1}" for c in range(t["cols"])], size
            )
            self.grid.addWidget(head, row + 1, 0)
            for col in range(t["cols"]):
                name = f"{letter}{col + 1}"
                button = QPushButton(name, checkable=True)
                button.setFixedSize(size, size)
                button.setProperty("edge_top", row == 0)  # the matrix's outer lines
                button.setProperty("edge_left", col == 0)
                button.setStyleSheet(WELL_STYLE)
                pickable = (
                    self.available is None or name in self.available
                ) and name not in self.taken
                button.setEnabled(pickable)
                button.setChecked(pickable and name in selected)
                button.toggled.connect(lambda on, name=name: self._toggled(name, on))
                self.grid.addWidget(button, row + 1, col + 1)
                self.buttons[name] = button
        self._update_count()

    def _header(self, text: str, wells: list, size: int) -> QPushButton:
        """A row or column header that toggles its wells as one."""
        head = QPushButton(text)
        head.setFixedSize(size, size)
        head.setFlat(True)
        head.setCursor(Qt.PointingHandCursor)
        head.setStyleSheet(HEADER_STYLE)
        head.setToolTip(
            f"select or clear {'row' if text.isalpha() else 'column'} {text}"
        )
        head.clicked.connect(lambda _=False: self.toggle_line(wells))
        self.headers[text] = head
        return head

    def toggle_line(self, wells: list) -> None:
        """Pick every well of a row or column that can be picked, or clear them if all are picked already."""
        line = [self.buttons[w] for w in wells if self.buttons[w].isEnabled()]
        full = all(b.isChecked() for b in line)
        for b in line:
            b.setChecked(not full)

    def _toggled(self, name: str, on: bool) -> None:
        if on and name not in self.order:
            self.order.append(name)
        elif not on and name in self.order:
            self.order.remove(name)
        self._update_count()

    def selected(self) -> list:
        """The picked wells: destination and transit wells in the order clicked, others column by column (A1, B1,
        ..., A2, ...)."""
        names = [n for n, b in self.buttons.items() if b.isChecked()]
        if self.placing:
            return [w for w in self.order if w in names]
        return sorted(names, key=lambda w: (int(w[1:]), w[0]))

    def complete(self) -> bool:
        """A rack type, and for destination or transit wells exactly as many as asked for."""
        return self.rack_type() is not None and (
            self.need is None or len(self.selected()) == self.need
        )

    def _set(self, state) -> None:
        for button in self.buttons.values():
            if (
                button.isEnabled()
            ):  # an empty well cannot be picked as a vial to work on
                button.setChecked(state(button.isChecked()))

    def select_all(self) -> None:
        self._set(lambda _: True)

    def select_none(self) -> None:
        self._set(lambda _: False)

    def invert(self) -> None:
        self._set(lambda on: not on)

    def _update_count(self) -> None:
        self.changed.emit()
        if self.placing and self.paired_with:
            picked = self.selected()
            self.pairs.setText(
                "  ".join(
                    f"{vial} → {picked[i] if i < len(picked) else '?'}"
                    for i, vial in enumerate(self.paired_with)
                )
            )
        if self.rack_type() is None:
            self.count.setText("choose the rack type first")
        elif self.need is not None:
            self.count.setText(f"{len(self.selected())} of {self.need} wells picked")
        elif self.available is None:
            what = "picked" if self.purpose == "select" else "wells"
            self.count.setText(f"{len(self.selected())} of {len(self.buttons)} {what}")
        else:
            self.count.setText(f"{len(self.selected())} of {len(self.available)} vials")

    def answer(self) -> dict:
        return {"rack_type": self.rack_type(), "wells": self.selected()}


class RackSetupDialog(QDialog):
    """One bay's rack panel (`RackPanel`) under the AI's question, with OK and Cancel: the window asks it to choose
    which of a bay's vials to work on (`ask_vial_selection`). The panel's controls are reachable on the dialog."""

    def __init__(self, question: dict, parent=None):
        super().__init__(parent)
        bay = question["bay"]
        choosing = question.get("purpose", "setup") == "select"
        role = question.get("role") or "source"
        title, lead = {
            "source": (
                "choose vials",
                f"Choose the vials to work on in <b>bay {bay}</b>:",
            ),
            "destination": (
                "where the vials go",
                f"Choose where the vials go in <b>bay {bay}</b>:",
            ),
            "transit": (
                "where vials wait",
                f"Choose free wells in <b>bay {bay}</b> where vials can wait:",
            ),
        }[role]
        self.setWindowTitle(f"Bay {bay}: " + (title if choosing else "rack and vials"))
        self.panel = RackPanel(
            question["rack_types"],
            question.get("purpose", "setup"),
            question.get("rack_type"),
            question.get("wells"),
            question.get("available"),
            role=role,
            taken=question.get("taken") or (),
            count=question.get("count"),
            paired_with=question.get("paired_with"),
        )
        done = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel,
            accepted=self.accept,
            rejected=self.reject,
        )
        self.ok = done.button(QDialogButtonBox.Ok)
        asked = question.get("question") or (
            f"Which vials of bay {bay}?"
            if choosing
            else f"Which rack stands in bay {bay}?"
        )
        if not choosing:
            lead = f"Say what stands in <b>bay {bay}</b>:"
        self.ask = _banner(lead, asked)
        layout = QVBoxLayout(self)
        layout.addWidget(self.ask)
        layout.addWidget(self.panel)
        layout.addWidget(done)
        self.panel.changed.connect(self._ready)
        self._ready()

    def __getattr__(self, name):  # the panel's controls, as if they were the dialog's
        panel = self.__dict__.get("panel")
        if panel is None:
            raise AttributeError(name)
        return getattr(panel, name)

    def _ready(self) -> None:
        self.ok.setEnabled(self.panel.complete())

    def answer(self) -> dict:
        return self.panel.answer()


class RackDeckDialog(QDialog):
    """What stands in several bays, asked once (`ask_rack_setup`): the AI's question on top, one tab per bay, each a
    rack panel (`RackPanel`: rack type and the wells holding a vial). A tab shows a tick once its bay has a rack
    type; OK is enabled when every bay has one, so the person answers them all at once."""

    def __init__(self, question: dict, parent=None):
        super().__init__(parent)
        bays = question["bays"]
        names = ", ".join(str(b["bay"]) for b in bays)
        self.setWindowTitle(
            f"Bay{'s' if len(bays) > 1 else ''} {names}: racks and vials"
        )
        self.tabs = QTabWidget()
        self.panels: dict = {}  # bay -> its panel
        for b in bays:
            panel = RackPanel(
                question["rack_types"], "setup", b.get("rack_type"), b.get("wells")
            )
            panel.changed.connect(self._ready)
            self.panels[b["bay"]] = panel
            self.tabs.addTab(panel, f"Bay {b['bay']}")
        done = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel,
            accepted=self.accept,
            rejected=self.reject,
        )
        self.ok = done.button(QDialogButtonBox.Ok)
        lead = f"Say what stands in <b>bay{'s' if len(bays) > 1 else ''} {names}</b>:"
        self.ask = _banner(
            lead, question.get("question") or f"Which racks stand in bays {names}?"
        )
        layout = QVBoxLayout(self)
        layout.addWidget(self.ask)
        layout.addWidget(self.tabs)
        layout.addWidget(done)
        self._ready()

    def _ready(self) -> None:
        """Tick each bay with a rack type; OK only when every bay has one."""
        for i, (bay, panel) in enumerate(self.panels.items()):
            done = panel.rack_type() is not None
            self.tabs.setTabText(i, f"Bay {bay}" + (" ✓" if done else ""))
        self.ok.setEnabled(all(p.rack_type() is not None for p in self.panels.values()))

    def answer(self) -> dict:
        """{bay: {"rack_type", "wells"}} for every bay."""
        return {bay: panel.answer() for bay, panel in self.panels.items()}


def _short_wells(wells: list) -> str:
    return ", ".join(wells[:8]) + (" ..." if len(wells) > 8 else "")


class PlanDetails(QDialog):
    """A plan's structure, for whoever wants to see it: processes, steps, rules, routes and transit wells."""

    def __init__(self, spec: WorkflowSpec, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Details: {spec.name}")
        self.resize(560, 420)
        self.tree = QTreeWidget(headerHidden=True)
        self.tree.addTopLevelItem(_spec_tree(spec))
        self.tree.expandAll()
        buttons = QDialogButtonBox(QDialogButtonBox.Close, rejected=self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tree)
        layout.addWidget(buttons)


def _spec_tree(spec: WorkflowSpec) -> QTreeWidgetItem:
    root = QTreeWidgetItem([f"{spec.name}: {spec.summary}"])
    if (
        spec.racks
    ):  # what the person said stands on the deck: the deck the plan relies on
        stated = QTreeWidgetItem(["racks, as stated"])
        for r in spec.racks:
            vials = (
                ""
                if r.wells is None
                else f", {len(r.wells)} vial(s)"
                + (f" ({_short_wells(r.wells)})" if r.wells else "")
            )
            stated.addChild(QTreeWidgetItem([f"bay {r.bay}: {r.rack_type}{vials}"]))
        root.addChild(stated)
    for p in spec.processes:
        where = "routes below, otherwise " if p.routes else ""
        item = QTreeWidgetItem(
            [
                f"{p.id}: bay {p.source.bay} {p.source.describe()} -> {where}{p.destination.describe()}"
            ]
        )
        for step in p.steps:
            values = ", ".join(
                f"{k} {v}" for k, v in step.model_dump(exclude={"op", "rules"}).items()
            )
            s = QTreeWidgetItem([f"{step.op}" + (f" ({values})" if values else "")])
            for rule in step.rules:
                then = (
                    rule.then
                    if rule.then == "skip"
                    else rule.then.model_dump(exclude_none=True)
                )
                s.addChild(QTreeWidgetItem([f"if {rule.when.describe()}: {then}"]))
            item.addChild(s)
        for route in p.routes:
            item.addChild(
                QTreeWidgetItem(
                    [f"route: if {route.when.describe()}: {route.then.describe()}"]
                )
            )
        root.addChild(item)
    if spec.transit:
        root.addChild(
            QTreeWidgetItem(
                [
                    "transit wells (one vial of each swap waits there): "
                    + ", ".join(t.describe() for t in spec.transit)
                ]
            )
        )
    return root


def _job_html(spec: WorkflowSpec, report: Report) -> str:
    """The size of the job and the deck check, for the confirmed plan's reply."""
    lines, moves, heater = [], 0, [0, 0]
    for p in spec.processes:
        n = len(report.vials.get(p.id, []))
        heats = [s for s in p.steps if isinstance(s, Heat)]
        optional = sum(1 for s in heats if any(r.then == "skip" for r in s.rules))
        moves += n * (len(p.steps) + 1)
        heater[0] += n * (len(heats) - optional)
        heater[1] += n * len(heats)
        lines.append(
            f"{html.escape(p.id)}: {n} vials, "
            + (f"{len(p.steps)} step(s)" if p.steps else "rack-to-rack move")
        )
    moves += len(report.routes)  # a vial going via a transit well moves once more
    size = f"Job size: {sum(len(v) for v in report.vials.values())} vials, up to {moves} arm moves"
    if heater[1]:
        size += (
            f", {heater[0]}"
            + (f" to {heater[1]}" if heater[1] != heater[0] else "")
            + " heater visits"
        )
    checks = (
        "<br>".join(f"⚠ {html.escape(w)}" for w in report.warnings)
        or "Deck check: no problems found."
    )
    return "<br>".join(lines) + f"<br><b>{size}</b><br>{checks}"


def _mix(a: QColor, b: QColor, share: float) -> QColor:
    return QColor(
        *(round(x + (y - x) * share) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))
    )


def _markdown_html(text: str) -> str:
    """The AI's Markdown as an HTML fragment (Qt's own Markdown reader), to sit inside a chat bubble."""
    doc = QTextDocument()
    doc.setMarkdown(text)
    body = re.search(r"<body[^>]*>(.*)</body>", doc.toHtml(), re.S)
    return body.group(1) if body else html.escape(text)


def _bubble(inner: str, colour: str, right: bool) -> str:
    """One chat message: a full-width row with the message in a coloured cell, pushed to the right (yours) or
    left (the AI's) by an empty cell."""
    cell = f'<td bgcolor="{colour}" style="padding: 8px">{inner}</td>'
    gap = '<td width="18%"></td>'
    return (
        f'<table width="100%" cellspacing="6" cellpadding="8"><tr>{gap + cell if right else cell + gap}'
        f"</tr></table>"
    )


def _num(value, digits: int) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def main() -> None:
    logging.getLogger("orca").setLevel(logging.INFO)
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
