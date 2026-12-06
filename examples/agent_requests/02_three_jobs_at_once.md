---
The showpiece: three processes at once over three rack formats, sharing the arm. While a vial heats, the arm
serves the other jobs, so three jobs take not much longer than the heat job alone. Red caps draw a diagonal
across the empty rack in bay 8.
Run `make sim-reset` first: the request describes the demo deck.
Look for: racks: bays 2, 3, 8 sbs96 and bay 4 sbs24 with 10 vials; three processes; heat A12-D12 of bay 3 at 35 C / 5 s into bay 8; scan and weigh A1-D1 of bay 4 back
to their own wells; a plain move of column 1 of bay 2 into the wells A1, B2 ... H8 of bay 8, in that order.
expect: plan
---
# Three jobs at once

## The deck

| Bay | Rack type | Vials |
|---|---|---|
| 2 | sbs96 (96 positions), red caps | full |
| 3 | sbs96 (96 positions) | full |
| 4 | sbs24 (24 positions) | 10, filled column by column from A1 |
| 8 | sbs96 (96 positions) | empty |

## The jobs

Run all three at the same time.

1. **Heat**: A12 to D12 of bay 3, to 35 C, holding each for 5 seconds, then into the same wells of bay 8.
2. **Check**: scan and weigh column 1 of bay 4, then put each vial back where it was.
3. **Draw a diagonal**: move column 1 of bay 2 into bay 8 at A1, B2, C3, D4, E5, F6, G7 and H8, in that order.
