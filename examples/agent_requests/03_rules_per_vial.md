---
Per-vial decisions as rules on a step, tested on values earlier steps measured: one rule skips a step, another
changes its temperature. On the demo deck A3 and A5 weigh under 2.05 g and are not heated, A2's code starts
with 1 and heats to 60 C, A1, A4 and A6 heat to 40 C.
Run `make sim-reset` first.
Look for: racks: bays 3 and 8 sbs96; one process, A1-A6 of bay 3 into bay 8; steps scan, weigh, heat 40 C / 5 s with two rules in this
order: grams < 2.05 -> skip, then code starts with "1" -> celsius 60.
expect: plan
---
# Heat with per-vial rules

## The deck

- Bay 3: an sbs96 rack (96 positions), full.
- Bay 8: an sbs96 rack (96 positions), empty.

## The vials

A1 to A6 of bay 3. Each ends in the same well of bay 8.

## The steps, in order

1. Scan.
2. Weigh.
3. Heat to 40 C and hold for 5 seconds.

## Rules for the heat step

The first rule that holds decides:

- A vial lighter than 2.05 g is not heated.
- A vial whose code starts with 1 is heated to 60 C instead.
