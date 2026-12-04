"""The controller's library of known hardware and labware, reusable by any cell.

  kinds.py      kinds of device and their commands (@device_type, @command): arm, balance, code reader, heater
  protocols.py  wire protocols: line request/reply, accept-then-complete
  hardware/     hardware modules: each implements a kind in its own protocol (@hardware), plus the simulator's
                admin channel
  labware.py    rack types (SBS96 ...)

A cell (`cells/<cell>/`) picks from here: which hardware modules it has and which racks stand in its bays.
"""
