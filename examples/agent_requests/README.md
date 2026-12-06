# Example requests

Requests for the planning agent, one per feature: demos of what a person can ask, and test cases. In the window
(`make agent-ui`), **pick from this list** under the message box sends one at once, as a new conversation (a real
API call). Run `make sim-reset` before each, so it starts from the demo deck it describes.

| Example | What it shows |
|---|---|
| `01_describe_the_cell` | the cell describes itself over MCP; the agent carries no description of it |
| `02_three_jobs_at_once` | three processes sharing the arm over three rack formats; a plain move into chosen wells |
| `03_rules_per_vial` | per-vial rules on a step: skip it, or run it with other values |
| `04_sort_by_weight` | each vial's destination decided while it runs (routes), in everyday wording |
| `05_swap_red_and_blue` | a swap between two racks, with transit wells where vials wait |
| `06_agent_asks` | the question cards: what stands in the bays, where vials go, where they wait |
| `07_beyond_the_limits` | checks against the cell's limits: vial width at a station, temperature range |
| `08_cannot_do` | no instrument for a step, logic a rule cannot express; the nearest plan offered |
| `09_off_topic` | the agent stays on its one job |

Every example but `06_agent_asks` says what stands in the bays it uses, so the agent plans without asking; the
cell cannot see its racks (the deck comes from the person). Name each bay's rack type as the cell publishes it
(`sbs96`, `sbs54`, `sbs48`, `sbs24`, `sbs12`, `sbs6`) and which wells hold vials: a rack type that differs from the
one in the bay puts the arm's moves at the wrong heights and positions, and the run fails where the arm finds out.

## Two forms

A paragraph, `NN_name.txt`: `#` lines are notes for people, never sent; the rest is the request.

```
# What the example shows and what a good answer looks like.
# expect: plan          (or: no plan) whether the agent should hand in a spec
The request itself, as a person would type it. It can span several lines.
```

A document, `NN_name.md`: a request written with structure (headings, a table of the deck, numbered steps), sent
as it is and shown formatted in the conversation. The notes and the `expect:` line go in a front matter block:

```
---
What the example shows and what a good answer looks like.
expect: plan
---
# The request's title

## The deck
...
```

Edit them or add your own; any `NN_name.txt` or `NN_name.md` here is picked up. With **Demo deck** ticked under ⚙
the agent plans without the controller (what stands where comes from the person either way).
