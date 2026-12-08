"""The agent's window, headless (Qt's offscreen platform): it builds, loads examples, shows a plan, filters
Orca's log into the feed. Planning and running are tested elsewhere; no API, no cell here."""

import logging
import os

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pydantic_ai")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from types import SimpleNamespace  # noqa: E402

from PySide6.QtWidgets import QApplication, QLabel, QTextBrowser  # noqa: E402

from agent.inventory import DemoInventory  # noqa: E402
from agent.planner.spec import WorkflowSpec  # noqa: E402
from agent.ui import PlanWorker as RealPlanWorker  # noqa: E402  (no_api replaces ui.PlanWorker)
from agent.ui import Window  # noqa: E402
from agent.planner.validator import validate  # noqa: E402
from deck import described  # noqa: E402


def _store(path):
    """Settings in a file of the test's own, never the person's real ones."""
    from PySide6.QtCore import QSettings

    return QSettings(str(path), QSettings.IniFormat)


@pytest.fixture(scope="module")
def window(tmp_path_factory):
    app = QApplication.instance() or QApplication([])
    store = _store(tmp_path_factory.mktemp("settings") / "agent.ini")
    store.setValue(
        "anthropic_api_key", "sk-ant-test"
    )  # a stand-in: the planner never calls the API here
    # a controller port nothing listens on: a controller running on this machine (make ctl, a container on
    # :8700) must not answer the window's connection check and write into its feed mid-test
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = str(s.getsockname()[1])
    before = os.environ.get("CONTROLLER_PORT")
    os.environ["CONTROLLER_PORT"] = free
    w = Window(store)
    if before is None:
        os.environ.pop("CONTROLLER_PORT")
    else:
        os.environ["CONTROLLER_PORT"] = before
    yield w, app
    logging.getLogger("orca").removeHandler(w.log_feed)


@pytest.fixture(autouse=True)
def no_api(monkeypatch):
    """Picking an example sends it: every test gets a planner that never calls the API (a test may put its own)."""
    from agent import settings_dialog, ui

    class Silent(ui.PlanWorker):
        def run(self):
            pass

    monkeypatch.setattr(ui, "PlanWorker", Silent)
    monkeypatch.setattr(
        settings_dialog, "local_models", lambda url=None: []
    )  # never the local Ollama of whoever runs the tests


def _settle(w, app):
    """Let the planner (a stand-in) finish and its signals arrive."""
    if w.planner is not None:
        w.planner.wait(2000)
    app.processEvents()


def test_picking_an_example_sends_it_as_a_new_conversation(window):
    w, app = window
    actions = w.load_button.menu().actions()
    assert len(actions) >= 5
    w.new_conversation()
    w.activity = [("you", "an older request")]
    actions[0].trigger()
    _settle(w, app)
    assert w.activity[0] == ("you", "Describe the workcell and how it is configured.")
    assert (
        len(w.activity) == 1 and w.message.toPlainText() == ""
    )  # sent, the old one gone


def test_an_example_picked_while_the_ai_plans_drops_the_old_conversation(
    window, monkeypatch
):
    import threading

    from agent import ui

    w, app = window
    w.new_conversation()
    release = threading.Event()

    class Slow(ui.PlanWorker):  # answers only when released
        def run(self):
            release.wait(2)
            self.planned.emit(_plan_result(ready=True))

    monkeypatch.setattr(ui, "PlanWorker", Slow)
    w.message.setPlainText("the old request")
    w.send()
    old = w.planner
    assert (
        w.load_button.isEnabled()
        and w.new_button.isEnabled()
        and not w.send_button.isEnabled()
    )

    class Quiet(ui.PlanWorker):
        def run(self):
            pass

    monkeypatch.setattr(ui, "PlanWorker", Quiet)
    w.load_button.menu().actions()[
        0
    ].trigger()  # a new conversation while the AI still works
    assert old in w.abandoned and w.planner is not old
    release.set()
    old.wait(2000)
    app.processEvents()
    assert (
        w.plans == [] and "the old request" not in w.reply.toPlainText()
    )  # the old answer is dropped
    assert w.reply.toPlainText().strip().startswith("Describe the workcell")


def test_a_confirmed_plan_shows_its_size_and_deck_check_and_its_structure_in_details(
    window, monkeypatch
):
    from PySide6.QtCore import QUrl

    from agent.plan_view import PlanDetails

    w, _ = window
    spec = WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "s",
            "processes": [
                {
                    "id": "p",
                    "source": {"bay": 3, "rows": "C"},
                    "destination": {"bay": 8},
                    "steps": [
                        {"op": "scan"},
                        {"op": "weigh"},
                        {
                            "op": "heat",
                            "celsius": 40,
                            "hold_s": 5,
                            "rules": [
                                {"when": {"value": "grams", "lt": 2}, "then": "skip"}
                            ],
                        },
                    ],
                }
            ],
        }
    )
    report = validate(described(spec), DemoInventory())
    w.new_conversation()
    w.planned(
        SimpleNamespace(
            spec=spec, ready=True, report=report, reply="Planned.", conversation=[]
        )
    )
    text = w.reply.toPlainText()
    assert (
        "12 vials, up to 48 arm moves, 0 to 12 heater visits" in text
        and "Deck check: no problems found." in text
    )
    shown = []
    monkeypatch.setattr(w, "show_centered", lambda dialog: shown.append(dialog) or 0)
    w.reply.anchorClicked.emit(QUrl("details:0"))  # Details: the structure, in a popup
    assert isinstance(shown[0], PlanDetails)
    assert (
        shown[0].tree.topLevelItem(0).child(0).child(2).child(0).text(0)
        == "if grams < 2.0: skip"
    )
    w._fill_table(spec, report)
    assert (
        w.table.rowCount() == 12 and w.table.item(0, 0).text() == "bay 3 C1 -> bay 8 C1"
    )


def test_the_feed_shows_moves_and_warnings_but_not_orca_noise(window):
    w, app = window
    w.feed.clear()
    logging.getLogger("orca").setLevel(logging.INFO)
    log = logging.getLogger("orca.test")
    log.info("arm pick vial_x from Location: bay3_C1: picked")
    log.info("Reservation abc granted for bay3_C1")
    log.warning("heater slow")
    app.processEvents()
    assert w.feed.toPlainText().splitlines() == [
        "I arm pick vial_x from Location: bay3_C1: picked",
        "W heater slow",
    ]


QUESTION = SimpleNamespace(
    spec=None,
    ready=False,
    report=None,
    reply="Which temperature?",
    conversation=[
        {"role": "user", "content": "Heat row E"},
        {"role": "assistant", "content": "Which temperature?"},
    ],
)


def test_a_question_from_the_ai_stays_in_the_conversation_and_the_next_message_answers_it(
    window, monkeypatch
):
    from agent import ui

    w, app = window
    w.new_conversation()
    w.planned(QUESTION)
    assert (
        w.pages.currentIndex() == ui.DESCRIBE
        and w.state.text() == "the AI is waiting for your answer"
    )
    assert "Which temperature?" in w.reply.toPlainText() and w.send_button.isEnabled()
    assert not w.run_button.isEnabled() and 'href="run:' not in w.reply.toHtml()

    histories = []

    class Planner(ui.PlanWorker):  # records what it was given, then asks again
        def run(self):
            histories.append((self.request, self.history))
            self.planned.emit(QUESTION)

    monkeypatch.setattr(ui, "PlanWorker", Planner)
    w.message.setPlainText("50 C, 10 s")
    w.send()
    w.planner.wait(2000)
    app.processEvents()
    assert histories == [
        ("50 C, 10 s", QUESTION.conversation)
    ]  # the same conversation goes on
    assert w.message.toPlainText() == ""
    assert w.reply.toPlainText().index(
        "Which temperature?"
    ) < w.reply.toPlainText().index("50 C, 10 s")


def test_enter_sends_and_shift_enter_starts_a_new_line(window, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    w, app = window
    sent = []
    monkeypatch.setattr(w, "send", lambda: sent.append(w.message.toPlainText()))
    w.message.setPlainText("first line")
    w.message.moveCursor(w.message.textCursor().MoveOperation.End)
    app.sendEvent(
        w.message, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.ShiftModifier, "\r")
    )
    assert (
        sent == [] and w.message.toPlainText().count("\n") == 1
    )  # a new line, nothing sent
    app.sendEvent(
        w.message, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r")
    )
    assert sent == ["first line\n"]


def test_send_waits_while_the_ai_is_planning(window, monkeypatch):
    import threading

    from agent import ui

    w, app = window
    w.new_conversation()
    go = threading.Event()

    class Planner(ui.PlanWorker):
        def run(self):
            go.wait(2)
            self.planned.emit(QUESTION)

    monkeypatch.setattr(ui, "PlanWorker", Planner)
    w.message.setPlainText("Heat row E")
    w.send()
    try:
        assert (
            not w.send_button.isEnabled() and w.new_button.isEnabled() and w.planning()
        )
        w.message.setPlainText("again")
        w.send()  # ignored while planning
        assert w.message.toPlainText() == "again"
        assert w.reply.toPlainText().strip().endswith("AI is planning ...")
    finally:
        go.set()
        w.planner.wait(2000)
        app.processEvents()
    assert w.send_button.isEnabled() and not w.planning()


def test_picking_an_example_clears_the_previous_plan_and_run(window):
    w, app = window
    w.reply.setPlainText("old conversation")
    w.feed.appendPlainText("old feed line")
    w.table.setRowCount(3)
    w.run_button.setEnabled(True)
    w.conversation = [{"role": "user", "content": "old"}]
    w.load_button.menu().actions()[
        1
    ].trigger()  # 02_three_jobs_at_once.md: a request written as a document
    _settle(w, app)
    assert w.activity[0][0] == "you_doc" and w.activity[0][1].startswith(
        "# Three jobs at once"
    )
    text = w.reply.toPlainText()
    assert (
        "Three jobs at once" in text
        and "Draw a diagonal" in text
        and "old conversation" not in text
    )
    assert (
        "##" not in text and "**" not in text
    )  # shown formatted, not as Markdown source
    assert (
        not w.feed.toPlainText()
        and w.table.rowCount() == 0
        and not w.run_button.isEnabled()
    )
    assert w.conversation == []


def _plan_result(ready: bool):
    spec = WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "s",
            "processes": [
                {
                    "id": "p",
                    "source": {"bay": 3, "rows": "C"},
                    "destination": {"bay": 8},
                    "steps": [{"op": "scan"}],
                }
            ],
        }
    )
    return SimpleNamespace(
        spec=spec,
        ready=ready,
        report=validate(described(spec), DemoInventory()),
        reply="Planned.",
        conversation=[
            {"role": "user", "content": "r"},
            {"role": "assistant", "content": "Planned."},
        ],
    )


def test_run_is_offered_only_for_a_plan_marked_ready_and_the_window_stays_on_the_chat(
    window,
):
    from agent.ui import DESCRIBE, RUN

    w, _ = window
    w.demo_deck.setChecked(False)
    w.new_conversation()
    w.planned(
        _plan_result(ready=False)
    )  # accepted but not ready: the AI wants an answer
    assert not w.run_button.isEnabled() and RUN not in w.reachable_steps()
    w.planned(_plan_result(ready=True))
    assert (
        w.run_button.isEnabled()
        and w.state.text().startswith("planned")
        and w.pages.currentIndex() == DESCRIBE
    )


def test_a_message_after_a_ready_plan_refines_it_in_the_same_conversation(
    window, monkeypatch
):
    from agent import ui

    w, app = window
    w.new_conversation()
    w.planned(_plan_result(ready=True))
    w.step_bar.buttons[ui.DESCRIBE].click()
    histories = []

    class Planner(ui.PlanWorker):
        def run(self):
            histories.append(self.history)

    monkeypatch.setattr(ui, "PlanWorker", Planner)
    w.message.setPlainText("make it 50 C")
    w.send()
    assert w.reachable_steps() == {
        ui.DESCRIBE
    }  # the old plan is gone until the new one
    w.planner.wait(2000)
    app.processEvents()
    assert histories == [_plan_result(ready=True).conversation]
    w.new_conversation()  # the AI never answered: start again


def test_the_message_hint_shows_only_before_the_conversation_starts(window):
    w, _ = window
    w.new_conversation()
    assert w.message.placeholderText().startswith("Message the AI")
    w.planned(QUESTION)
    assert w.message.placeholderText() == ""
    w.new_conversation()
    assert w.message.placeholderText().startswith("Message the AI")


def test_new_conversation_clears_the_chat_and_the_plan(window):
    w, _ = window
    w.planned(_plan_result(ready=True))
    w.message.setPlainText("half typed")
    w.new_button.click()
    assert (
        w.activity == []
        and w.reply.toPlainText() == ""
        and w.message.toPlainText() == ""
    )
    assert (
        w.result is None
        and w.plans == []
        and w.reachable_steps() == {w.pages.currentIndex()}
    )


def test_the_window_shows_its_name_in_the_title_bar_and_the_steps_on_top(window):
    w, _ = window
    assert w.windowTitle() == "Agentic lab automation"
    top = w.centralWidget().layout().itemAt(0).layout()  # the first row of the window
    assert (
        top.itemAt(0).widget() is w.step_bar and top.indexOf(w.gear) == top.count() - 1
    )


def test_the_window_walks_through_describe_and_run(window):
    from PySide6.QtCore import QUrl

    from agent.ui import DESCRIBE, RUN, STEP_NAMES

    w, app = window
    assert STEP_NAMES == ["Describe", "Run"]
    w.demo_deck.setChecked(False)
    w.load_button.menu().actions()[0].trigger()
    _settle(w, app)
    assert w.pages.currentIndex() == DESCRIBE and w.reachable_steps() == {DESCRIBE}
    assert not w.step_bar.buttons[RUN].isEnabled()

    w.planned(_plan_result(ready=False))  # a question: still describing
    assert w.pages.currentIndex() == DESCRIBE and w.reachable_steps() == {DESCRIBE}

    w.planned(_plan_result(ready=True))  # a plan ready: in the chat, with Run this
    assert w.pages.currentIndex() == DESCRIBE and w.step_bar.buttons[RUN].isEnabled()
    w.reply.anchorClicked.emit(QUrl("run:0"))
    assert w.pages.currentIndex() == RUN and w.run_button.isEnabled()
    w.step_bar.buttons[DESCRIBE].click()  # back: the step bar
    assert w.pages.currentIndex() == DESCRIBE
    w.step_bar.buttons[RUN].click()
    assert w.pages.currentIndex() == RUN


def test_a_plan_on_the_demo_deck_can_be_seen_but_not_run(window):
    from agent.ui import RUN

    w, _ = window
    w.demo_deck.setChecked(True)
    try:
        w.new_conversation()
        w.planned(_plan_result(ready=True))
        assert RUN not in w.reachable_steps() and 'href="run:' not in w.reply.toHtml()
        assert 'href="details:0"' in w.reply.toHtml() and "demo deck" in w.state.text()
    finally:
        w.demo_deck.setChecked(False)


def test_a_long_status_does_not_make_the_window_wider(window):
    w, app = window
    w.set_state("idle")
    app.processEvents()
    narrow = w.minimumSizeHint().width()
    w.set_state(
        "failed: "
        + "the controller refused the request because something long happened " * 5
    )
    app.processEvents()
    assert w.minimumSizeHint().width() == narrow
    assert w.state.toolTip().startswith(
        "failed: the controller refused"
    )  # readable in full on hover
    assert w.statusBar().isAncestorOf(w.state) and w.statusBar().isAncestorOf(w.phase)


def test_the_run_clock_shows_elapsed_time_vials_and_throughput(window, monkeypatch):
    w, _ = window
    w.rows = {f"v{i}": i for i in range(36)}
    w.runner = SimpleNamespace(vials_finished=lambda: 18)
    w.run_started, w.run_finished = 100.0, 100.0 + 150.0  # 2:30 run
    w._show_clock()
    assert w.clock.text() == "2:30   18/36 vials   7.2 vials/min"
    w.runner = None


def test_a_completed_run_can_run_again(window):
    """A swap undoes itself on a second run; Run checks the deck again before each run anyway."""
    w, _ = window
    w.result = _plan_result(ready=True)
    w.runner = SimpleNamespace(
        plan=None,
        orca_phase=lambda: "completed",
        vials_finished=lambda: 8,
        isRunning=lambda: False,
    )
    w.run_started, w.run_finished = 100.0, 160.0
    try:
        w.run_ended("completed", "")
        assert w.run_button.isEnabled() and w.run_button.text() == "Run again"
        w.run_ended("failed", "the controller refused")
        assert w.run_button.isEnabled() and w.run_button.text() == "Run on the cell"
    finally:
        w.runner = None


def test_routes_show_in_the_plan_and_the_route_fills_in_when_decided(window):
    w, _ = window
    spec = WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "s",
            "processes": [
                {
                    "id": "sort",
                    "source": {"bay": 3, "wells": ["C1"]},
                    "steps": [{"op": "weigh"}],
                    "routes": [
                        {"when": {"value": "grams", "gt": 2}, "then": {"bay": 8}}
                    ],
                    "destination": {"bay": 3},
                }
            ],
        }
    )
    report = validate(described(spec), DemoInventory())
    from agent.plan_view import spec_tree

    w._fill_table(spec, report)
    root = spec_tree(spec)  # kept: Qt deletes an unreferenced item
    process = root.child(0)
    assert (
        process.text(0)
        == "sort: bay 3 wells C1 -> routes below, otherwise bay 3, same wells"
    )
    assert process.child(1).text(0) == "route: if grams > 2.0: bay 8, same wells"
    assert w.table.item(0, 0).text() == "bay 3 C1 -> (a route decides)"
    record = {
        "process": "sort",
        "well": "C1",
        "status": "done",
        "grams": 2.3,
        "to": "bay 8 C1",
    }
    w.runner = SimpleNamespace(
        plan=SimpleNamespace(results={"vial_bay3_C1": record}),
        orca_phase=lambda: "running",
        vials_finished=lambda: 1,
    )
    w.refresh()
    assert w.table.item(0, 0).text() == "bay 3 C1 -> bay 8 C1"
    w.runner = None


# ------------------------------------------------------------------------- the gear and the connection pill
def _fake_controller(fault=None):
    """A one-thread TCP server that answers every line with the controller's status reply."""
    import json
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                if conn.recv(1024):
                    conn.sendall(
                        json.dumps(
                            {"id": 1, "ok": True, "status": {"fault": fault}}
                        ).encode()
                        + b"\n"
                    )

    threading.Thread(target=serve, daemon=True).start()
    return server


def _check_until(w, app, port, demo=False):
    import time

    w.settings.set_values("127.0.0.1", port, demo)
    w.connection_state = None
    w.check_connection()
    deadline = time.monotonic() + 5
    while w.connection_state is None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    return w.connection_state, w.connection.text()


def test_the_pill_shows_whether_the_controller_answers(window):
    w, app = window
    w.check_timer.stop()  # only the checks this test asks for
    ok, faulted = _fake_controller(), _fake_controller(fault="arm collision")
    try:
        assert _check_until(w, app, ok.getsockname()[1]) == ("connected", "● Connected")
        assert _check_until(w, app, faulted.getsockname()[1]) == (
            "fault",
            "● Controller fault",
        )
        assert "arm collision" in w.connection.toolTip()
        closed = ok.getsockname()[1]
        ok.close()
        assert _check_until(w, app, closed) == ("offline", "● Not connected")
        assert _check_until(w, app, closed, demo=True) == ("demo", "● Demo deck")
    finally:
        ok.close()
        faulted.close()
        w.settings.set_values("127.0.0.1", 8700, False)


def test_the_gear_sits_top_right_and_holds_the_controller_settings(window):
    w, _ = window
    assert w.gear.text() == "⚙" and w.connection.parent() is w.gear.parent()
    w.settings.set_values("192.168.64.4", 8701, False)
    assert w._address() == ("192.168.64.4", 8701)
    assert w.demo_deck is w.settings.demo_deck
    w.settings.set_values("127.0.0.1", 8700, False)


def test_a_new_address_replaces_a_check_still_waiting(window):
    """Changing the port while a check is under way: the answer shown is the new address's, at once."""
    import time

    w, app = window
    w.check_timer.stop()
    ok = _fake_controller()
    try:
        w.checker.check("192.0.2.1", 9)  # an address that never answers (TEST-NET-1)
        state, text = _check_until(w, app, ok.getsockname()[1])
        assert (state, text) == ("connected", "● Connected")
        time.sleep(0.1)
        app.processEvents()
        assert w.connection_state == "connected"  # the dropped check never reports back
    finally:
        ok.close()
        w.settings.set_values("127.0.0.1", 8700, False)


def test_the_conversation_shows_requests_tool_calls_and_replies_in_order(
    window, monkeypatch
):
    from agent import ui

    w, app = window
    w.feed.clear()

    class Planner(ui.PlanWorker):  # two tool calls, then a plan ready
        def run(self):
            self.tool_call.emit("describe_cell({})")
            self.tool_call.emit('rack_inventory({"bay": 3})')
            self.planned.emit(_plan_result(ready=True))

    monkeypatch.setattr(ui, "PlanWorker", Planner)
    w.load_button.menu().actions()[0].trigger()  # an example: sent at once
    _settle(w, app)
    text = w.reply.toPlainText()
    order = [
        text.index(s)
        for s in (
            "Describe the workcell",
            "AI calls describe_cell({})",
            'AI calls rack_inventory({"bay": 3})',
            "Planned.",
        )
    ]
    assert order == sorted(order) and "planning ..." not in text
    assert w.feed.toPlainText() == ""  # the AI's activity stays out of the Run feed
    w.new_button.click()  # a new conversation
    assert w.reply.toPlainText() == "" and w.activity == []


def test_dialogs_open_centred_on_the_window(window):
    from PySide6.QtWidgets import QMessageBox

    w, _ = window
    w.move(200, 150)
    box = QMessageBox(
        QMessageBox.Question,
        "Approve the plan",
        "Run it?",
        QMessageBox.Yes | QMessageBox.No,
        w,
    )
    box.exec = lambda: QMessageBox.Yes  # do not block the test
    assert w.show_centered(box) == QMessageBox.Yes
    centre = box.geometry().center()
    assert abs(centre.x() - w.frameGeometry().center().x()) <= 2
    assert abs(centre.y() - w.frameGeometry().center().y()) <= 2


def test_the_gear_is_a_plain_symbol_that_opens_the_settings_on_a_click(
    window, monkeypatch
):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QAbstractButton, QApplication

    w, _ = window
    assert (
        not isinstance(w.gear, QAbstractButton)
        and w.gear.cursor().shape() == Qt.PointingHandCursor
    )
    opened = []
    monkeypatch.setattr(w, "show_centered", lambda dialog: opened.append(dialog) or 0)
    centre = QPointF(w.gear.rect().center())
    for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
        QApplication.sendEvent(
            w.gear,
            QMouseEvent(
                kind, centre, centre, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier
            ),
        )
    assert opened == [w.settings]


def test_a_confirmed_plan_shows_green_in_the_conversation(window):
    w, _ = window
    w.new_conversation()
    w.planned(QUESTION)
    w.planned(_plan_result(ready=True))
    assert [kind for kind, _ in w.activity] == ["ai", "plan"]
    html = w.reply.toHtml()
    from PySide6.QtGui import QColor
    from agent.ui import _mix

    green = _mix(w.reply.palette().base().color(), QColor("#2e7d32"), 0.25).name()
    assert green in html
    w.activity = w.activity[:-1]  # the question alone: no green
    w._show_conversation()
    assert green not in w.reply.toHtml()


def test_run_this_under_a_confirmed_plan_goes_to_the_run_step_with_that_plan(window):
    from PySide6.QtCore import QUrl

    from agent.ui import RUN

    w, _ = window
    w.demo_deck.setChecked(False)
    w.new_conversation()
    first, second = _plan_result(ready=True), _plan_result(ready=True)
    w.planned(first)
    w.planned(second)  # refined: a second confirmed plan
    assert w.reply.toHtml().count('href="run:') == 2
    w.reply.anchorClicked.emit(QUrl("run:0"))  # the earlier one
    assert (
        w.pages.currentIndex() == RUN and w.result is first and w.run_button.isEnabled()
    )
    w.reply.anchorClicked.emit(QUrl("run:1"))
    assert w.result is second
    w.demo_deck.setChecked(True)  # a demo-deck plan cannot run
    try:
        w._show_conversation()
        assert 'href="run:' not in w.reply.toHtml()
    finally:
        w.demo_deck.setChecked(False)


def test_the_model_and_a_key_per_provider_are_set_under_the_gear_and_kept_in_qt_settings(
    window, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QDialog, QLineEdit

    from agent.planner.agent_loop import MODEL, MODELS

    _, app = window
    store = _store(tmp_path / "agent.ini")
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    w = Window(store)
    try:
        s = w.settings
        assert (
            s.model.currentText() == MODEL
            and [s.model.itemText(i) for i in range(s.model.count())] == MODELS
        )
        assert set(s.keys) == {"anthropic", "google"}
        assert all(
            f.echoMode() == QLineEdit.Password and f.text() == ""
            for f in s.keys.values()
        )
        s.model.setCurrentText("google:gemini-3.8-flash")
        s.keys["anthropic"].setText("  sk-ant-new  ")
        s.keys["google"].setText("AIza-new")
        monkeypatch.setattr(w, "show_centered", lambda dialog: QDialog.Accepted)
        w.open_settings()
        saved = _store(tmp_path / "agent.ini")
        assert saved.value("model") == "google:gemini-3.8-flash"
        assert (
            saved.value("anthropic_api_key") == "sk-ant-new"
            and saved.value("google_api_key") == "AIza-new"
        )
        again = Window(store).settings  # there again in the next window
        assert (
            again.model.currentText() == "google:gemini-3.8-flash"
            and again.keys["google"].text() == "AIza-new"
        )

        s.model.setCurrentText("anthropic:claude-opus-5-5")  # typed, then Cancel
        s.keys["google"].setText("typed, then Cancel")
        monkeypatch.setattr(w, "show_centered", lambda dialog: QDialog.Rejected)
        w.open_settings()
        assert (
            s.model.currentText() == "google:gemini-3.8-flash"
            and s.keys["google"].text() == "AIza-new"
        )
        assert (
            s.model_name() == "google:gemini-3.8-flash"
            and s.key("google") == "AIza-new"
        )

        s.keys["anthropic"].setText("")  # an empty field forgets that key
        monkeypatch.setattr(w, "show_centered", lambda dialog: QDialog.Accepted)
        w.open_settings()
        assert _store(tmp_path / "agent.ini").value("anthropic_api_key") is None
        assert _store(tmp_path / "agent.ini").value("google_api_key") == "AIza-new"
    finally:
        logging.getLogger("orca").removeHandler(w.log_feed)


def test_without_the_models_key_sending_says_which_key_and_calls_nothing(
    window, tmp_path, monkeypatch
):
    _, app = window
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    store = _store(tmp_path / "agent.ini")
    store.setValue(
        "anthropic_api_key", "sk-ant-only"
    )  # a Claude key, but Gemini chosen
    store.setValue("model", "google:gemini-3.8-flash")
    w = Window(store)
    try:
        w.message.setPlainText("weigh row A of bay 3")
        w.send()
        assert w.planner is None and w.send_button.isEnabled()
        kind, text = w.activity[-1]
        assert kind == "failed" and "No Google API key" in text and "⚙" in text
        monkeypatch.setenv(
            "GEMINI_API_KEY", "AIza-from-the-shell"
        )  # an exported key still works
        assert w.settings.key("google") == "AIza-from-the-shell"

        store.setValue(
            "model", "openai:gpt-5"
        )  # a provider this project does not install
        w.settings.restore()
        w.message.setPlainText("weigh row A of bay 3")
        w.send()
        assert w.planner is None and "unknown model" in w.activity[-1][1]
    finally:
        logging.getLogger("orca").removeHandler(w.log_feed)


def test_the_planner_gets_the_model_and_its_key_and_reports_tool_calls(monkeypatch):
    from agent import workers

    seen, calls = {}, []

    def fake_plan(
        request,
        inventory,
        history=None,
        model=None,
        api_key=None,
        ollama_url=None,
        mcp_url=None,
        on_tool_call=None,
        ask_rack=None,
        answers=None,
    ):
        seen.update(model=model, key=api_key, mcp=mcp_url)
        assert callable(ask_rack)  # the window can show the rack dialog
        on_tool_call("rack_inventory", {"bay": 3})
        return SimpleNamespace()

    monkeypatch.setattr(workers, "plan_workflow", fake_plan)
    worker = RealPlanWorker(
        "anything",
        DemoInventory(),
        model="google:gemini-3.8-flash",
        api_key="AIza-settings",
        mcp_url="http://127.0.0.1:8710/mcp/",
    )
    worker.tool_call.connect(calls.append)
    worker.run()
    assert seen == {
        "model": "google:gemini-3.8-flash",
        "key": "AIza-settings",
        "mcp": "http://127.0.0.1:8710/mcp/",
    }
    assert calls == ['rack_inventory({"bay": 3})']


def test_a_local_ollama_model_needs_no_key_and_is_listed_from_ollama(
    window, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QDialog

    from agent import settings_dialog
    from agent.planner.agent_loop import OLLAMA_URL

    _, app = window
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    asked = []
    monkeypatch.setattr(
        settings_dialog,
        "local_models",
        lambda url=None: asked.append(url) or ["ollama:gemma4:26b"],
    )
    store = _store(tmp_path / "agent.ini")
    w = Window(store)
    try:
        s = w.settings
        assert (
            s.ollama_url.text() == "" and s.ollama_url.placeholderText() == OLLAMA_URL
        )  # empty: the default
        monkeypatch.setattr(w, "show_centered", lambda dialog: QDialog.Accepted)
        w.open_settings()  # opening asks Ollama which models it has
        assert asked == [OLLAMA_URL] and "ollama:gemma4:26b" in [
            s.model.itemText(i) for i in range(s.model.count())
        ]
        s.model.setCurrentText("ollama:gemma4:26b")
        s.ollama_url.setText("http://192.168.64.1:11434/v1")
        w.open_settings()
        assert (
            store.value("model") == "ollama:gemma4:26b"
            and store.value("ollama_url") == "http://192.168.64.1:11434/v1"
        )

        w.message.setPlainText("weigh row A of bay 3")
        w.send()  # no key anywhere, and it still plans
        _settle(w, app)
        assert w.planner is not None and w.activity[-1][0] != "failed"
        assert (w.planner.model, w.planner.api_key, w.planner.ollama_url) == (
            "ollama:gemma4:26b",
            "",
            "http://192.168.64.1:11434/v1",
        )
    finally:
        logging.getLogger("orca").removeHandler(w.log_feed)


def test_with_the_demo_deck_the_window_serves_the_cell_over_mcp_itself(window):
    import json
    import urllib.request

    w, _app = window
    w.demo_deck.setChecked(True)
    try:
        url = w._mcp_url()
        assert w._mcp_url() == url  # started once, then reused
        with urllib.request.urlopen(url.removesuffix("mcp/") + "describe") as reply:
            assert json.load(reply)["rack_bays"]["bays"] == list(
                range(1, 9)
            )  # the declared cell
    finally:
        w.demo_deck.setChecked(False)
    assert w._mcp_url() == w.settings.mcp_url() == "http://127.0.0.1:8710/mcp/"


def test_the_connection_shows_the_drivers_built_from_the_declaration(
    window, monkeypatch
):
    pytest.importorskip("orca.driver_management.device_factory_context")  # Orca 3
    from agent.scheduler.cell import DriverLayer
    from controller.cell import capabilities
    from controller.deck import Deck

    w, _app = window
    monkeypatch.setattr(
        w, "_build_layer", lambda: None
    )  # no connection to a real controller here
    w.demo_deck.setChecked(False)
    w._layer_built(DriverLayer(capabilities()), w._address())
    w.show_connection("connected", "controller answers")
    assert "drivers: arm + balance, scanner, heater" in w.connection.toolTip()
    w.layer = w.layer_address = None


# ------------------------------------------------------------------------------- the rack dialog
def _rack_question(**over):
    from controller.cell import DemoCell

    q = {
        "bay": 4,
        "question": "Which rack stands in bay 4?",
        "rack_type": "sbs24",
        "wells": ["A1", "b2"],
        "rack_types": DemoCell().capabilities()["deck"]["rack_types"],
    }
    return {**q, **over}


def _deck_question(*bays, question="Which racks stand in bays 4 and 6?"):
    """What ask_rack_setup sends the window: several bays, each with the AI's guess."""
    from controller.cell import DemoCell

    return {
        "purpose": "setup",
        "question": question,
        "bays": [{"bay": b, "rack_type": t, "wells": w} for b, t, w in bays],
        "rack_types": DemoCell().capabilities()["deck"]["rack_types"],
    }


def test_the_rack_dialog_offers_every_rack_type_and_a_grid_of_wells(window):
    from agent.rack_dialogs import RackSetupDialog

    w, app = window
    d = RackSetupDialog(_rack_question(), w)
    assert (
        d.kind.count() == 6 and d.rack_type() == "sbs24"
    )  # the AI's guess, preselected
    assert len(d.buttons) == 24 and d.answer()["wells"] == ["A1", "B2"]
    assert d.count.text() == "2 of 24 wells"
    d.buttons["C3"].click()  # click a well: it now holds a vial
    assert d.answer()["wells"] == ["A1", "B2", "C3"]
    d.invert()
    assert len(d.selected()) == 21 and "A1" not in d.selected()
    d.select_all()
    assert len(d.selected()) == 24 and d.count.text() == "24 of 24 wells"
    d.select_none()
    assert d.answer() == {"rack_type": "sbs24", "wells": []}
    d.buttons["A6"].click()
    d.kind.setCurrentIndex(
        list(d.types).index("sbs96")
    )  # another rack type: a new grid, A6 kept
    assert len(d.buttons) == 96 and d.answer() == {
        "rack_type": "sbs96",
        "wells": ["A6"],
    }
    d.kind.setCurrentIndex(list(d.types).index("sbs6"))  # 2 x 3: A6 is not on it
    assert len(d.buttons) == 6 and d.selected() == []
    unknown = RackSetupDialog(_rack_question(rack_type=None, wells=None), w)
    assert (
        unknown.rack_type() is None and unknown.selected() == []
    )  # nothing chosen for the person


def test_the_planner_waits_for_the_persons_answer_in_the_rack_dialog(
    window, monkeypatch
):
    """The AI asks from the planner's thread; the window shows the dialog on its own thread, the planner waits,
    and gets the answer back. The person's answer shows in the conversation."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog

    from agent import workers
    from agent.planner.agent_loop import PlanningError

    w, app = window
    answers = []

    def planner(request, inventory, **kw):
        answers.append(kw["ask_rack"](_deck_question((4, "sbs24", ["A1", "b2"]))))
        raise PlanningError("stop here")

    def person(dialog):
        dialog.panels[4].buttons["C1"].click()
        return QDialog.Accepted

    monkeypatch.setattr(workers, "plan_workflow", planner)
    monkeypatch.setattr(w, "ask_in_chat", person)
    worker = RealPlanWorker("which rack?", DemoInventory(), model="anthropic:test")
    worker.ask_rack.connect(w.answer_rack, Qt.BlockingQueuedConnection)
    worker.start()
    for _ in range(500):
        if worker.isFinished():
            break
        app.processEvents()
        worker.wait(10)
    assert answers == [{4: {"rack_type": "sbs24", "wells": ["A1", "C1", "B2"]}}]
    assert w.activity[-1] == (
        "you",
        "bay 4 holds a sbs24 rack with 3 vial(s) (A1, C1, B2)",
    )

    monkeypatch.setattr(w, "ask_in_chat", lambda dialog: QDialog.Rejected)
    box = _deck_question((4, None, None), (6, None, None))
    w.answer_rack(box)  # the person cancels: no answer
    assert "answer" not in box and w.activity[-1] == (
        "you",
        "(no answer about bays 4, 6)",
    )


def test_a_row_or_column_header_fills_or_empties_its_line(window):
    from agent.rack_dialogs import WELL_STYLE, RackSetupDialog

    w, app = window
    d = RackSetupDialog(_rack_question(wells=["A1"]), w)  # 4 x 6
    assert set(d.headers) == {"A", "B", "C", "D", "1", "2", "3", "4", "5", "6"}
    d.headers["C"].click()  # row C: filled
    assert {"C1", "C2", "C3", "C4", "C5", "C6"} <= set(d.selected())
    d.headers["C"].click()  # full already: emptied
    assert not any(w.startswith("C") for w in d.selected())
    d.headers["1"].click()  # column 1, with A1 already in it: filled
    assert {"A1", "B1", "C1", "D1"} <= set(d.selected())
    d.headers["1"].click()
    assert d.selected() == [] and d.count.text() == "0 of 24 wells"
    assert d.buttons["B2"].styleSheet() == WELL_STYLE and "checked" in WELL_STYLE


def test_closing_the_window_while_the_planner_works_ends_it_first(
    tmp_path, monkeypatch
):
    """A QThread destroyed while it runs aborts the process: closing waits for the planner, and ends it if it does
    not finish (here it would wait forever on the AI), and a rack question arriving while closing gets no dialog."""
    import threading

    from agent import ui

    app = QApplication.instance() or QApplication([])
    w = Window(_store(tmp_path / "agent.ini"))
    forever = threading.Event()

    class Stuck(ui.PlanWorker):
        def run(self):
            forever.wait()

    w.planner = Stuck("anything", DemoInventory())
    w.planner.start()
    shown = []
    monkeypatch.setattr(w, "ask_in_chat", lambda dialog: shown.append(dialog) or 0)
    w.close()
    assert not w.planner.isRunning()
    box = _deck_question((4, None, None))
    w.answer_rack(box)
    assert shown == [] and "answer" not in box
    logging.getLogger("orca").removeHandler(w.log_feed)


def test_the_ais_question_heads_the_rack_dialog_and_switching_types_leaves_no_old_wells(
    window,
):
    from PySide6.QtWidgets import QPushButton

    from agent.rack_dialogs import QUESTION_STYLE, RackSetupDialog

    w, app = window
    d = RackSetupDialog(_rack_question(question="How many <vials> are in bay 4?"), w)
    assert (
        "bay 4" in d.ask.text()
        and "How many &lt;vials&gt; are in bay 4?" in d.ask.text()
    )
    assert d.ask.styleSheet() == QUESTION_STYLE
    d.kind.setCurrentIndex(list(d.types).index("sbs96"))
    d.kind.setCurrentIndex(list(d.types).index("sbs6"))
    left = d.grid_box.findChildren(QPushButton)
    assert (
        len(left) == 6 + 2 + 3
    )  # the 2 x 3 wells and their headers, nothing of the 96-well grid


def test_choosing_vials_picks_only_wells_that_hold_a_vial_and_is_told_apart_from_a_setup(
    window, monkeypatch
):
    """The same grid, for a choice: the rack type is fixed, empty wells are grey and cannot be picked, the
    shortcuts and headers act on vials only, and the conversation says it is a choice, not the rack's contents."""
    from PySide6.QtWidgets import QDialog

    from agent.rack_dialogs import RackSetupDialog

    w, app = window
    vials = ["A1", "B1", "C1", "D1", "A2", "B2"]
    q = _rack_question(
        purpose="select",
        wells=["A1", "C3"],
        available=vials,
        question="Which vials to weigh?",
    )
    d = RackSetupDialog(q, w)
    assert not d.kind.isEnabled() and d.rack_type() == "sbs24"
    assert "Choose the vials to work on in <b>bay 4</b>" in d.ask.text()
    assert d.selected() == ["A1"]  # C3 is empty: not pickable, so not picked
    assert not d.buttons["C3"].isEnabled() and d.count.text() == "1 of 6 vials"
    d.select_all()
    assert d.selected() == vials
    d.invert()
    assert d.selected() == []
    d.headers["A"].click()  # row A: only its vials (A1, A2)
    assert d.selected() == ["A1", "A2"]
    d.headers["1"].click()  # column 1: A1-D1 hold vials
    assert d.selected() == ["A1", "B1", "C1", "D1", "A2"]

    monkeypatch.setattr(w, "ask_in_chat", lambda dialog: QDialog.Accepted)
    box = dict(q)
    w.answer_rack(box)
    assert box["answer"]["wells"] == ["A1"]
    assert w.activity[-1] == ("you", "work on 1 vial(s) of bay 4: A1")


def test_a_dialog_wider_than_the_window_stays_on_the_screen(window):
    """Centred on a window near the screen's left edge, a wide dialog is kept inside the screen."""
    from PySide6.QtWidgets import QDialog

    w, app = window
    screen = (w.screen() or QApplication.primaryScreen()).availableGeometry()
    w.move(screen.left(), screen.top() + 100)
    wide = QDialog(w)
    wide.resize(min(1000, screen.width() - 20), 150)
    wide.exec = lambda: 0  # do not block the test
    w.show_centered(wide)
    app.processEvents()
    assert wide.frameGeometry().left() >= screen.left()
    assert wide.frameGeometry().right() <= screen.right()


def test_a_rack_type_nobody_named_opens_undefined_and_must_be_chosen(window):
    """No rack type named in the conversation: the dialog opens with none chosen, no grid, and OK disabled; choosing
    one draws its grid, enables OK and drops the placeholder. A named one opens chosen."""
    from agent.rack_dialogs import RackSetupDialog

    w, app = window
    d = RackSetupDialog(_rack_question(rack_type=None, wells=None), w)
    assert d.rack_type() is None and d.buttons == {} and not d.ok.isEnabled()
    assert d.kind.itemText(0) == "— choose the rack type —"
    assert d.count.text() == "choose the rack type first"
    d.kind.setCurrentIndex(d.kind.findData("sbs24"))
    assert d.rack_type() == "sbs24" and len(d.buttons) == 24 and d.ok.isEnabled()
    assert d.kind.findData(None) == -1  # the placeholder is gone
    named = RackSetupDialog(_rack_question(rack_type="sbs24"), w)
    assert (
        named.rack_type() == "sbs24"
        and named.ok.isEnabled()
        and named.kind.findData(None) == -1
    )


def test_one_dialog_asks_about_every_bay_at_once(window, monkeypatch):
    """Several bays in one question: one dialog, a tab per bay. A tab is ticked once its bay has a rack type; OK
    waits for every bay; the answer and the conversation cover them all."""
    from PySide6.QtWidgets import QDialog

    from agent.rack_dialogs import RackDeckDialog

    w, app = window
    q = _deck_question((4, "sbs24", ["A1"]), (6, None, None), (8, None, None))
    d = RackDeckDialog(q, w)
    assert [d.tabs.tabText(i) for i in range(3)] == ["Bay 4 ✓", "Bay 6", "Bay 8"]
    assert "bays 4, 6, 8" in d.ask.text() and "Which racks stand" in d.ask.text()
    assert not d.ok.isEnabled()
    d.panels[6].kind.setCurrentIndex(d.panels[6].kind.findData("sbs12"))
    assert d.tabs.tabText(1) == "Bay 6 ✓" and not d.ok.isEnabled()  # bay 8 still open
    d.panels[8].kind.setCurrentIndex(d.panels[8].kind.findData("sbs96"))
    assert d.ok.isEnabled()
    d.panels[6].select_all()
    assert (
        d.answer()
        == {
            4: {"rack_type": "sbs24", "wells": ["A1"]},
            6: {"rack_type": "sbs12", "wells": d.panels[6].selected()},
            8: {"rack_type": "sbs96", "wells": []},
        }
        and len(d.panels[6].selected()) == 12
    )

    def person(dialog):
        assert isinstance(dialog, RackDeckDialog)
        for bay, kind in ((6, "sbs12"), (8, "sbs96")):
            dialog.panels[bay].kind.setCurrentIndex(
                dialog.panels[bay].kind.findData(kind)
            )
        return QDialog.Accepted

    monkeypatch.setattr(w, "ask_in_chat", person)
    box = dict(q)
    w.answer_rack(box)
    assert set(box["answer"]) == {4, 6, 8}
    assert w.activity[-1] == (
        "you",
        "bay 4 holds a sbs24 rack with 1 vial(s) (A1); bay 6 holds a sbs12 rack with 0 vial(s); "
        "bay 8 holds a sbs96 rack with 0 vial(s)",
    )


def test_destination_and_transit_wells_are_picked_in_order_and_counted(
    window, monkeypatch
):
    """Destination: OK only with exactly `count` wells, kept in the order clicked, each shown next to its vial.
    Transit: wells holding a vial or used by the plan are grey."""
    from PySide6.QtWidgets import QDialog

    from agent.rack_dialogs import RackSetupDialog

    w, app = window
    q = _rack_question(
        purpose="select",
        role="destination",
        rack_type="sbs24",
        wells=None,
        count=2,
        paired_with=["3 A1", "3 B1"],
        question="Where in bay 4 do the vials go?",
    )
    d = RackSetupDialog(q, w)
    assert "where the vials go" in d.windowTitle() and not d.ok.isEnabled()
    d.buttons["D6"].click()
    assert d.pairs.text() == "3 A1 → D6  3 B1 → ?" and not d.ok.isEnabled()
    d.buttons["A2"].click()
    assert d.selected() == ["D6", "A2"] and d.ok.isEnabled()  # click order
    assert d.count.text() == "2 of 2 wells picked"
    d.buttons["B3"].click()
    assert not d.ok.isEnabled()  # one too many
    d.buttons["B3"].click()

    def person(dialog):
        dialog.buttons["C2"].click()
        dialog.buttons["A1"].click()
        return QDialog.Accepted

    monkeypatch.setattr(w, "ask_in_chat", person)
    box = dict(q)
    w.answer_rack(box)
    assert box["answer"]["wells"] == ["C2", "A1"]
    assert w.activity[-1] == ("you", "put the vials into bay 4: C2, A1")
    t = RackSetupDialog(
        _rack_question(
            purpose="select", role="transit", wells=None, count=1, taken=["A1", "b1"]
        ),
        w,
    )
    assert not t.buttons["A1"].isEnabled() and not t.buttons["B1"].isEnabled()
    assert t.buttons["C1"].isEnabled() and "where vials wait" in t.windowTitle()
    t.buttons["C1"].click()
    assert t.ok.isEnabled() and t.answer() == {"rack_type": "sbs24", "wells": ["C1"]}


def test_a_stated_number_of_vials_is_what_the_person_picks(window):
    """The request said 3 vials: the vial dialog takes exactly 3."""
    from agent.rack_dialogs import RackSetupDialog

    w, app = window
    d = RackSetupDialog(_rack_question(purpose="select", wells=None, count=3), w)
    for well in ("A1", "B1"):
        d.buttons[well].click()
    assert not d.ok.isEnabled() and d.count.text() == "2 of 3 wells picked"
    d.buttons["C1"].click()
    assert d.ok.isEnabled() and d.selected() == ["A1", "B1", "C1"]


def test_a_rack_question_opens_as_a_card_in_the_conversation(window):
    """No popup: the question is a card in the conversation pane with Answer and Skip; the window waits for it,
    and the card leaves the page once answered. Closing the window skips an open card."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog, QDialogButtonBox

    from agent.rack_dialogs import RackDeckDialog

    w, app = window
    seen = {}

    def person(press):
        def act():
            card = w.card
            buttons = card.findChild(QDialogButtonBox)
            seen.update(
                in_page=card.parent() is w.card_slot,
                window=card.isWindow(),
                labels=(
                    buttons.button(QDialogButtonBox.Ok).text(),
                    buttons.button(QDialogButtonBox.Cancel).text(),
                ),
            )
            if press == "answer":
                card.panels[4].kind.setCurrentIndex(
                    card.panels[4].kind.findData("sbs24")
                )
                buttons.button(QDialogButtonBox.Ok).click()
            else:
                buttons.button(QDialogButtonBox.Cancel).click()

        QTimer.singleShot(0, act)

    person("answer")
    card = RackDeckDialog(_deck_question((4, None, None)), w)
    assert w.ask_in_chat(card) == QDialog.Accepted
    assert seen == {"in_page": True, "window": False, "labels": ("Answer", "Skip")}
    assert card.answer()[4]["rack_type"] == "sbs24"
    assert w.card is None and card.parent() is None  # off the page

    person("skip")
    assert (
        w.ask_in_chat(RackDeckDialog(_deck_question((4, None, None)), w))
        == QDialog.Rejected
    )

    QTimer.singleShot(0, w.close)  # the window closes while the card waits: skipped
    assert (
        w.ask_in_chat(RackDeckDialog(_deck_question((4, None, None)), w))
        == QDialog.Rejected
    )
