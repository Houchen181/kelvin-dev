"""One Kelvin, however it is started: the app (web/app.create_app), the MCP server (agent/server.main), the tests and
the persona harness wire their LabRuntime here, so each has what an installation has: the lab owner's PIN, the lab's
roles and accounts, the lab's memory, experiments and LabVIEW map in Kelvin's own folder, the sample left in the
setup, and (start) the watches running. A harness that built its own once ran with no monitor, no owner and no
roles, and three rounds of findings measured that instead of Kelvin (interlocks unchecked, "asked by agent")."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from .. import expstore
from ..accounts import LabRoles, OwnerPin
from ..configversions import ConfigVersions
from .runtime import LabRuntime


def wire(rt: LabRuntime, home: Any, accounts: Any = None, cards_dir: Any = None,
         keeps_config: bool = False) -> LabRuntime:
    """What the app and kelvin-mcp both take from Kelvin's own folder (home, ~/Kelvin): the lab's cards, experiments
    and LabVIEW map, its memory, the owner's PIN, the roles on top of it, the accounts (an operator confirms a
    trainee's yes with their password; None: nobody signs in), and the sample another person left in the setup.
    keeps_config: this Kelvin keeps the lab config, as the app does (kelvin-mcp leaves it to the app): each
    instrument's folder, add_instrument and change_instrument, calibration notes on cards, and every version of the
    lab config and cards with the safety changes that are no file (ConfigVersions)."""
    home = Path(home)
    if keeps_config:
        rt.home = home                                       # each instrument's folder: ~/Kelvin/instruments/<name>
        # every version of the lab config and the lab's cards, its ranges in the drives' units
        rt.versions = ConfigVersions(home, unit_of=lambda key: getattr(rt._spec(key), "unit", "") or "")
    rt.cards_dir = Path(cards_dir) if cards_dir is not None else home / "cards"
    rt.experiments = expstore.Store(home / "experiments")   # the lab's experiments, from its VIs: everyone's
    rt.labview_map = home / "labview-map.yaml"               # what the lab's LabVIEW calls become (vimap.py)
    rt.lab_memory_dir = home                                 # the lab's memory, everyone's (labmemory.py)
    rt.owner = OwnerPin(home)                                # the lab owner's PIN, when one is set
    rt.roles = LabRoles(home)                                # the lab's roles on top of it, if the owner gave any
    rt.accounts = accounts
    rt.sample_in_setup()                                     # the sample in the setup, whoever mounted it
    return rt


def start(rt: LabRuntime) -> LabRuntime:
    """The watches (interlocks, guards, alarms, the stall watchdog), what a restart left, outputs left on idle; and runs
    a crash ended, and runs from before run.h5, kept as run.h5 and catalogued."""
    rt.start_watching()
    rt.tidy_later()
    return rt


def build_runtime(lab: Any, approver: Any, data_dir: Any, home: Any, envelope: Any = None, *, accounts: Any = None,
                  cards_dir: Any = None, lab_info: Optional[dict] = None, watch: bool = True,
                  keeps_config: bool = True) -> LabRuntime:
    """A LabRuntime as an installation has it (wire): as the app has it unless keeps_config is False (kelvin-mcp's,
    which leaves the lab config to the app), its watches running unless watch is False (the app starts them once
    its event loop runs: start). Call stop_watching when done with it. The app's Settings-held parts (a hands-on
    lock kept across restarts, the instrument collection switched on or off) are the app's own."""
    rt = LabRuntime(lab, approver, data_dir, envelope)
    if lab_info:
        rt.lab_info = lab_info
    wire(rt, home, accounts, cards_dir, keeps_config)
    return start(rt) if watch else rt
