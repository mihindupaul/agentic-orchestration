PY ?= python3
DOCKER ?= docker
COMPOSE = $(DOCKER) compose -f ros2/docker/compose.yaml
VIEW_URL = http://localhost:6080/vnc.html?autoconnect=1&resize=scale
# address of the simulator: 127.0.0.1 for the container or a local run, the VM's address for the UTM VM
SIM_HOST ?= 127.0.0.1
# the controller service's port (make ctl serves it, make agent-ui connects to it)
CTL_PORT ?= 8700
# the controller's MCP endpoint, where the planning agent learns the cell (make ctl serves it too)
MCP_PORT ?= 8710
# the Python that runs the project: .venv-orca (everything, from make orca-install) if present, else .venv, else python3
RUN_PY ?= $(firstword $(wildcard .venv-orca/bin/python .venv/bin/python) python3)

.PHONY: install test orca-install orca-test sim-up sim-view sim-down sim-logs sim-record sim ctl cli agent-ui \
        sim-reset sim-rack
install:
	$(PY) -m pip install -e ".[dev,simulator,controller]"
test:
	$(RUN_PY) -m pytest -q
sim-up:         # simulator + RViz in a container (needs Docker: OrbStack or Docker Desktop)
	$(COMPOSE) up -d --build
	@echo "view: $(VIEW_URL)"
sim-view:       # open the RViz view in the browser
	open "$(VIEW_URL)" 2>/dev/null || xdg-open "$(VIEW_URL)"
sim-down:
	$(COMPOSE) down
sim-logs:
	$(COMPOSE) logs -f
sim-record:     # record the view straight from the container display: make sim-record SECS=60 NAME=take1
	ros2/docker/record.sh $(or $(SECS),30) $(or $(NAME),clip)
sim-reset:      # fresh demo deck in a running simulator (container or VM: SIM_HOST=...), no restart; then the controller is reset too
	@printf '{"cmd": "reset"}\n' | nc -w 3 $(SIM_HOST) 9000 | grep -q '"ok": true' \
	  && echo "simulator reset: full racks in bays 3 and 2 (red caps), empty rack in bay 8, heater off, arm home" \
	  || { echo "no simulator answered on $(SIM_HOST):9000"; exit 1; }
	@if nc -z 127.0.0.1 $(CTL_PORT) 2>/dev/null; then \
	  $(RUN_PY) -m controller --api-port $(CTL_PORT) do clear_fault >/dev/null && echo "controller on :$(CTL_PORT) ready"; \
	fi
sim-rack:       # put a rack in a bay of a running simulator: make sim-rack BAY=4 RACK=sbs24 COUNT=10 (no COUNT: full; RACK=none: take it out)
	@test -n "$(BAY)" || { echo "usage: make sim-rack BAY=<1-8> [RACK=sbs96|sbs54|sbs48|sbs24|sbs12|sbs6|none] [COUNT=<vials>]"; exit 2; }
	@if [ "$(RACK)" = "none" ]; then \
	  req='{"cmd": "remove_rack", "slot": $(BAY)}'; \
	else \
	  req=$$(printf '{"cmd": "load_rack", "slot": %d, "barcode": "RACK%03d", "rack_type": "%s"%s}' \
	    $(BAY) $(BAY) "$(or $(RACK),sbs96)" "$(if $(COUNT),$(comma) \"count\": $(COUNT))"); \
	fi; \
	printf '%s\n' "$$req" | nc -w 3 $(SIM_HOST) 9000
sim:            # no container, no view: the simulator alone on this machine, 20x faster than real time
	$(RUN_PY) -m simulator --time-scale 20 --demo-racks
comma := ,
UV ?= uv
ORCA_PY = .venv-orca/bin/python
orca-install:   # separate env for Orca (it installs its own PyLabRobot fork)
	$(UV) venv --python 3.12 .venv-orca
	$(UV) pip install --python $(ORCA_PY) "cheshire-orca @ git+https://github.com/Cheshire-Labs/orca.git@v2.3.0"
	$(UV) pip install --python $(ORCA_PY) -e ".[dev,simulator,controller,agent,ui]"
orca-test:      # the whole suite, including the tests that run inside Orca
	$(ORCA_PY) -m pytest -q
ctl:            # controller service: JSON API on :$(CTL_PORT) (e.g. python -m controller do pick 3 A1), MCP on :$(MCP_PORT)
	$(RUN_PY) -m controller --sim-host $(SIM_HOST) --api-port $(CTL_PORT) --mcp-port $(MCP_PORT) serve
cli:            # the interactive workcell shell, straight to the devices (stop make ctl first): help lists the commands
	$(RUN_PY) -m controller.cli --host $(SIM_HOST)
agent-ui:       # the planning agent's window (needs the controller running: make ctl); CTL_PORT=8701 for another port
	CONTROLLER_PORT=$(CTL_PORT) CONTROLLER_MCP_PORT=$(MCP_PORT) $(ORCA_PY) -m agent.ui
