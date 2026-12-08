"""What the person says stands on the deck, for the agent's tests: the cell cannot see its racks, so a plan carries
it (`spec.racks`). `DEMO` is the 96-position part of the simulator's demo deck (`make sim-reset`): full racks in bays
2 and 3, an empty one in bay 8."""

from agent.planner.spec import RackSetup, WorkflowSpec
from controller.labware import RACK_TYPES

DEMO = {2: None, 3: None, 8: []}  # bay -> wells holding a vial; None: a full rack


def described(spec, deck: dict | None = None, kind: str = "sbs96"):
    """`spec` (a WorkflowSpec or its dict) with `deck` ({bay: wells, None for full}, default DEMO) as what the
    person said stands there; bays it already describes are kept."""
    deck = DEMO if deck is None else deck
    racks = [
        RackSetup(
            bay=b,
            rack_type=kind,
            wells=RACK_TYPES[kind].wells() if w is None else list(w),
        )
        for b, w in deck.items()
    ]
    if isinstance(spec, dict):
        said = {r["bay"] for r in spec.get("racks", [])}
        extra = [r.model_dump() for r in racks if r.bay not in said]
        return {**spec, "racks": [*spec.get("racks", []), *extra]}
    said = {r.bay for r in spec.racks}
    return spec.model_copy(
        update={"racks": [*spec.racks, *(r for r in racks if r.bay not in said)]}
    )


def check(spec, deck: dict | None = None):
    """The validator's report on `spec` with `deck` said to stand there (default: the demo deck)."""
    from agent.inventory import DemoInventory
    from agent.planner.validator import validate

    if isinstance(spec, dict):
        spec = WorkflowSpec.model_validate(spec)
    return validate(described(spec, deck), DemoInventory())
