# Assumptions (invented or unverified)

The workcell is an imaginary design made up for this educational project; it does not describe any real
instrument. Everything below is invented for the simulator, or follows a public standard or published API.

- Deck layout (`simulator/config.py`): an invented benchtop arrangement. Square deck
  (840 x 840 mm) with the arm base near the middle of the back edge. Eight landscape bays in a 2 x 4 grid on the
  operator's left, numbered in reading order from the back-left (1 2 / 3 4 / 5 6 / 7 8). Code reader, heater and
  balance wells spread over the operator's right. Dimensions are rounded numbers, sized so a bay fits an SBS rack with
  clearance.
- The controller's deck, declared in code (`src/controller/cells/simulator01/deck.py`), repeats the bay, well and station
  positions as the controller's own copy, the way a real cell keeps taught positions. `tests/controller/test_deck.py`
  checks that it matches the simulated workcell. Safe, grip and dock heights live only in the controller's deck.
- Racks (`simulator/racks.py`) share the ANSI/SLAS 1-2004 footprint (127.76 x 85.48 mm) and come in six formats, each
  with its grid centred on the footprint (so the 96-position rack's A1 is 14.38 / 11.24 mm from the top-left corner)
  and one vial type. Pitches are picked inside common ranges; vial sizes, weights, rack heights and the widest vial
  each format takes are invented typical values: 96 (8 x 12, 9 mm, cryovial 8 x 45 mm, wells to 8.5 mm), 54 (6 x 9,
  13.5 mm, HPLC vial 11.6 x 32 mm, to 12 mm), 48 (6 x 8, 14 mm, 2 mL tube 12 x 48 mm, to 12.5 mm), 24 (4 x 6,
  19.5 mm, 8 mL vial 16.6 x 61 mm, to 17 mm), 12 (3 x 4, 28 mm, 20 mL scintillation vial 27.5 x 61 mm, to 28 mm),
  6 (2 x 3, 40 mm, 50 mL tube 29 x 115 mm, to 30 mm). A 2 x 4 rack at 35-40 mm pitch with 30 mm vials does not fit
  the footprint and is left out. Vials stand on the deck through the rack's open bottom.
- Vial codes (`simulator/world.py: vial_code`): 10 random digits and a Luhn check digit (`python-stdnum`), like sample
  tubes carry, decided by the simulator's seed and the rack barcode and well a vial was loaded in. Each vial carries
  it as a Code 128 barcode (`python-barcode`) on a white label on the front of its body, the bars running across the
  vial (a narrow vial has room for the code only that way); the code reader reads that label.
- Heights and the gripper (`simulator/config.py`): the fingers close 25 mm below a vial's top and take a vial with
  the tip at most 15 mm above it; a released vial lands upright if its bottom is at most 40 mm above its seat. A
  lateral move collides when the gripper tip, or the bottom of the vial it carries, is below 70 mm or below the
  tallest thing on the deck plus 25 mm. The quill reaches 300 mm, so a 50 mL tube can be carried over another.
  Station wells are recessed 15 mm and take vials up to 17 mm wide (code reader, heater) or 30 mm (balance pan);
  a wider vial strikes the rim 10 mm above the deck. The controller repeats these numbers (`labware.py`, the cell's
  `deck.py`) and plans travel more cautiously than the simulator checks: it assumes every rack is full, and a bay
  nobody has stated (`set_rack`) may hold the tallest rack it knows (50 mL tubes, 115 mm), so a plan that describes
  only the bays it uses still travels above tall tubes standing elsewhere.
- Arm links (2 x 330 mm), joint limits (J1 +/-135 deg, J2 +/-155 deg), heights, timings: invented so that every bay and
  well is reachable from the base, along every straight path between them.
- Arm command syntax follows DOBOT's public TCP/IP guide. Only the six-axis V4 version was checked; the guide for the
  4-axis arm (M1 Pro) has not been checked yet, so command details may differ. Error codes are placeholders.
- Balance, scanner and heater protocols are generic placeholders, framed accept-then-complete: `<id>,<command>`
  -> `<id>,ACK` at once, then `<id>,<reply>` when the command finishes; requests run concurrently. The
  controller gives up on an instrument that does not acknowledge within 5 s.
- The balance has one zero command (`Z`), so the balance kind's `zero` and `tare` (PyLabRobot's names) do the same
  thing on it.
- Heater well (`simulator/config.py:HeaterSpec`): every number is invented. Ambient 22 C; set range 25-100 C;
  heats or cools at most 2 C per simulated second, with a first-order lag (time constant 5 s) near the target;
  STABLE after 3 s within 0.5 C of the target; cools back toward ambient when off. The vial is set down in the
  well and released (like the balance), so the arm is free while it heats. Fault `heater_timeout` plateaus
  5 C short of the target, `heater_overshoot` peaks 8 C over and then settles. The vial records the hottest
  temperature it saw (`peak_c`), sampled whenever the heater state is read. `HEAT` is `SET` whose reply is the
  completion: it comes once the well is STABLE, or `ERR,TIMEOUT` after 180 simulated seconds; the controller's
  `heat` waits for it, so the scheduler does not poll.
- No doors/shutters yet; vials are lowered into open wells.
- RViz look (column height, link shapes, vial 8 x 45 mm, rack height, finger offsets, colours): cosmetic constants
  at the top of `ros2/workcell_sim_ros/workcell_sim_ros/scene.py`; they never affect the simulation.
- The controller's service rules (one operation at a time, fault latch, which errors latch) are this project's own design.
- Orca integration is verified against Orca 3.1.1 / cheshire-drivers 2.1.1 (see `docs/orca-integration.md`). The
  rack is declared to Orca as a deep-well 96 plate, the closest catalog entry with the same SBS footprint.
