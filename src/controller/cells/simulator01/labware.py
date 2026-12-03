"""simulator01's demo deck: what stands where when the simulator starts with demo racks (`make sim-reset`).

The simulator loads the same racks itself (src/simulator: `load_demo_racks`); this is the controller's copy, for
`DemoCell`, which serves the demo deck to the planning agent with no hardware behind it.
"""

DEMO_RACKS = {2: None, 3: None, 8: []}  # bay -> wells holding a vial; None: a full rack
