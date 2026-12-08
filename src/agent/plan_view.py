"""How the window shows a plan: its structure in a popup (PlanDetails, a tree of processes, steps, rules and the
deck the person stated) and the job size and deck check under a plan ready to run (job_html)."""

from __future__ import annotations

import html

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from .rack_dialogs import short_wells
from .planner.spec import Heat, WorkflowSpec
from .planner.validator import Report


class PlanDetails(QDialog):
    """A plan's structure, for whoever wants to see it: processes, steps, rules, routes and transit wells."""

    def __init__(self, spec: WorkflowSpec, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Details: {spec.name}")
        self.resize(560, 420)
        self.tree = QTreeWidget(headerHidden=True)
        self.tree.addTopLevelItem(spec_tree(spec))
        self.tree.expandAll()
        buttons = QDialogButtonBox(QDialogButtonBox.Close, rejected=self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tree)
        layout.addWidget(buttons)


def spec_tree(spec: WorkflowSpec) -> QTreeWidgetItem:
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
                + (f" ({short_wells(r.wells)})" if r.wells else "")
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


def job_html(spec: WorkflowSpec, report: Report) -> str:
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
