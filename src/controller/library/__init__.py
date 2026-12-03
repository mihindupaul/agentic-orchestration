"""The controller's library of known hardware and labware, reusable by any cell.

  hardware/   device types: for each kind of device, the client that speaks its protocol, marked with
              @device_type (arm, balance, code reader, heater, and the simulator's admin channel)
  labware.py  rack types (SBS96 ...)

A cell (`cells/<cell>/`) picks from here: which devices it has and which racks stand in its bays.
"""
