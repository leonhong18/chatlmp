"""Voltage controls for AC power flow: on-load tap changers (LTC) and switched shunts, on any AC solver.

An imported model's controls (`case.meta["controls"]`, written by `importers/psse.py`) each hold one bus voltage
inside a band. `loop.run` takes a solved network through a narrow interface (`loop.ACNetwork`: solve at given tap
ratios and shunt admittances; the bus admittance matrix, voltages and bus types of the solution; the two-port
admittances of the tap branches). `adapter.CaseNetwork` provides it over any solver of a `Case`, so the same algorithm
runs on whichever engine solves a session's AC: Chat LMP's Newton solver (`adapter.kernel_pf`) or PyPSA's
(`adapter.pypsa_pf`). `solve` is the entry point (the session's AC solve calls it). See docs/voltage-controls.md.

After the first solve, if a controlled voltage is outside its band, the loop moves the devices toward their bands
and re-solves, warm from the previous solution, until nothing moves (or `loop.MAX_ROUNDS`):

* A tap moves in whole steps between its limits. A switched shunt moves between the admittances its blocks can
  make: PSS/E's ADJM 0 switches blocks on in input order and off in reverse, ADJM 1 takes the next total above or
  below. A continuous shunt (MODSW 2) takes any value between its limits and stops within `loop.TOL_CONT` of the
  band.
* How far a discrete device moves comes from the solved network: dV/du at its controlled bus from the converged
  Jacobian (one adjoint solve per controlled bus). It takes the number of steps that covers `loop.SAFETY` of the
  gap, at least one, so it still stops at the first position inside the band, where one step per round would stop
  (pandapower's DiscreteTapControl and DiscreteShuntController), in a few rounds instead of one per step.
* A device whose controlled bus is held by a generator does not move. One that reverses direction twice is
  hunting (its band is narrower than one step) and stays where it is. One at a limit stays there. Every device ends
  with a status: ok, limit, held, hunting, outside, unsolved or out.

A network whose controlled voltages are all inside their bands gets its first solve back unchanged.
"""
from .adapter import CaseNetwork, apply, apply_positions, kernel_pf, positions, pypsa_pf, solve, solve_kernel
from .devices import STATUSES, ControlResult, Controls, ControlState, shunt_states
from .loop import ACNetwork, Solved, run, sensitivities

__all__ = ["ACNetwork", "CaseNetwork", "ControlResult", "ControlState", "Controls", "STATUSES", "Solved", "apply",
           "apply_positions", "kernel_pf", "positions", "pypsa_pf", "run", "sensitivities", "shunt_states", "solve",
           "solve_kernel"]
