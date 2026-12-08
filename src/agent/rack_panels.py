"""The window's rack panels: the questions the planning agent asks the person about the deck
(`tools.RackAsker`), each a card in the conversation pane with a bay's rack as a grid of wells to click.

  RackGrid            one bay: a rack-type drop-down (none chosen unless the conversation named one) and its wells
                      as a gapless grid, with clickable row and column headers, Select all / none / Invert
  QuestionPanel       what every question card shares: the AI's question in a banner on top, Answer (enabled once
                      the answer is complete) and Skip, and `finished` when either is pressed
  RackSetupPanel      what stands in several bays (ask_rack_setup): a tab per bay, Answer when every bay has a
                      rack type
  VialSelectionPanel  one bay's wells to pick (ask_vial_selection): which vials to work on, where they go (in
                      order, each shown next to its vial) or where they wait during a swap

The window shows a panel under the last message (`Window.ask_in_chat`) and waits for `finished`; the rest of the
window stays live meanwhile.
"""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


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
# A question card in the conversation pane: framed, so it reads as one block under the messages.
CARD_STYLE = """
#card { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
"""
# The AI's question at the top of a question card: a blue banner with dark text, the same in light and dark mode.
QUESTION_STYLE = """
QLabel { background: #e3f2fd; color: #0d47a1; border: 2px solid #1e88e5; border-radius: 6px; padding: 10px; }
"""
# A row or column header: plain text that tints green under the pointer, to show it can be clicked.
HEADER_STYLE = """
QPushButton { border: none; font-weight: bold; margin: 0; padding: 0; }
QPushButton:hover { background: #c8e6c9; color: #1b5e20; }
"""


def _banner(lead: str, asked: str) -> QLabel:
    """The AI's question at the top of a question card, first and prominent: the card opens in the middle of a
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


class RackGrid(QWidget):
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
        )  # the grid keeps its size, not the card's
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
                )  # off the card now, not only when the deletion runs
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


class QuestionPanel(QWidget):
    """One of the AI's questions as a card in the conversation pane: the question in a banner on top, the panel's
    own content under it, and Answer and Skip. Answer is enabled once the answer is complete (`_ready`). Pressing
    either, or `skip()` (the window closing), sets `answered` and fires `finished` once."""

    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(CARD_STYLE)
        self.answered = False
        self._done = False
        # bound methods, not lambdas: a lambda holding the panel would keep it alive after the window lets it go
        self.ok = QPushButton("Answer", clicked=self._answer)
        self.skip_button = QPushButton("Skip", clicked=self.skip)

    def _lay_out(self, banner: QLabel, content: QWidget) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(banner)
        layout.addWidget(content)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.skip_button)
        row.addWidget(self.ok)
        layout.addLayout(row)

    def skip(self) -> None:
        self._finish(False)

    def _answer(self) -> None:
        self._finish(True)

    def _finish(self, answered: bool) -> None:
        if self._done:
            return
        self._done, self.answered = True, answered
        self.finished.emit()


class VialSelectionPanel(QuestionPanel):
    """One bay's rack grid (`RackGrid`) under the AI's question: the window asks it to choose which of a bay's vials
    to work on, where they go or where they wait (`ask_vial_selection`). The grid's controls are reachable on the
    panel."""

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
        self.title = f"Bay {bay}: " + (title if choosing else "rack and vials")
        self.rack = RackGrid(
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
        asked = question.get("question") or (
            f"Which vials of bay {bay}?"
            if choosing
            else f"Which rack stands in bay {bay}?"
        )
        if not choosing:
            lead = f"Say what stands in <b>bay {bay}</b>:"
        self.ask = _banner(lead, asked)
        self._lay_out(self.ask, self.rack)
        self.rack.changed.connect(self._ready)
        self._ready()

    def __getattr__(self, name):  # the grid's controls, as if they were the panel's
        rack = self.__dict__.get("rack")
        if rack is None:
            raise AttributeError(name)
        return getattr(rack, name)

    def _ready(self) -> None:
        self.ok.setEnabled(self.rack.complete())

    def answer(self) -> dict:
        return self.rack.answer()


class RackSetupPanel(QuestionPanel):
    """What stands in several bays, asked once (`ask_rack_setup`): the AI's question on top, one tab per bay, each a
    rack grid (`RackGrid`: rack type and the wells holding a vial). A tab shows a tick once its bay has a rack
    type; Answer is enabled when every bay has one, so the person answers them all at once."""

    def __init__(self, question: dict, parent=None):
        super().__init__(parent)
        bays = question["bays"]
        names = ", ".join(str(b["bay"]) for b in bays)
        self.title = f"Bay{'s' if len(bays) > 1 else ''} {names}: racks and vials"
        self.tabs = QTabWidget()
        self.racks: dict = {}  # bay -> its grid
        for b in bays:
            rack = RackGrid(
                question["rack_types"], "setup", b.get("rack_type"), b.get("wells")
            )
            rack.changed.connect(self._ready)
            self.racks[b["bay"]] = rack
            self.tabs.addTab(rack, f"Bay {b['bay']}")
        lead = f"Say what stands in <b>bay{'s' if len(bays) > 1 else ''} {names}</b>:"
        self.ask = _banner(
            lead, question.get("question") or f"Which racks stand in bays {names}?"
        )
        self._lay_out(self.ask, self.tabs)
        self._ready()

    def _ready(self) -> None:
        """Tick each bay with a rack type; Answer only when every bay has one."""
        for i, (bay, rack) in enumerate(self.racks.items()):
            done = rack.rack_type() is not None
            self.tabs.setTabText(i, f"Bay {bay}" + (" ✓" if done else ""))
        self.ok.setEnabled(all(r.rack_type() is not None for r in self.racks.values()))

    def answer(self) -> dict:
        """{bay: {"rack_type", "wells"}} for every bay."""
        return {bay: rack.answer() for bay, rack in self.racks.items()}


def short_wells(wells: list) -> str:
    return ", ".join(wells[:8]) + (" ..." if len(wells) > 8 else "")
