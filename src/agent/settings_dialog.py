"""The window's settings and its connection check.

SettingsDialog   behind ⚙: the AI model (Claude, Gemini, or a local model with Ollama), an API key per cloud
                 provider and the Ollama URL (kept with Qt's QSettings, outside the repository), the controller's
                 host and port, and the demo deck
ConnectionCheck  asks every few seconds whether the controller answers, for the pill next to ⚙
"""

from __future__ import annotations

import json
import os

from PySide6.QtCore import QObject, QSettings, QTimer, Signal
from PySide6.QtNetwork import QTcpSocket
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QSpinBox,
)

from .planner.agent_loop import (
    KEY_ENV,
    MODEL,
    MODELS,
    OLLAMA_URL,
    PROVIDER_NAMES,
    local_models,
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
