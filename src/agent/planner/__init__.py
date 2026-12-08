"""Making and checking a plan: from the person's words to a validated WorkflowSpec, without Qt.

  spec.py        the WorkflowSpec: the only shape a plan can take
  agent_loop.py  the model call (Pydantic AI's agent loop) and the checks on its result
  tools.py       the agent's own tools the model calls while it plans
  prompts/       the system prompt
  validator.py   the spec against the cell's capability model and the deck the person stated

The window (agent/ui.py and its parts) uses these, and the scheduler's compiler turns an approved spec into an
Orca workflow; nothing here imports the window or Orca.
"""
