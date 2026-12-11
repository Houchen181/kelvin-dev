import pytest

import labharness
import simlab
from labharness import EventLog, RunEngine, RunStore, SafetyGate, ScriptedApprover, homelab
from simlab import build_virtual_lab, demo_envelope

# The tests' simulated lab (tests/simlab) has cards of its own, ids virtual/...: for the tests, Kelvin's own cards include
# them, as the app's did before it lost its virtual lab (2026-10-29). The app ships none of them (test_no_virtual_lab.py).
_KELVINS_OWN = homelab.builtin_registry


def _with_the_test_labs_cards():
    return simlab.lab_cards(_KELVINS_OWN())


homelab.builtin_registry = labharness.builtin_registry = _with_the_test_labs_cards
homelab._BUILTIN_IDS = None


@pytest.fixture(autouse=True)
def no_hung_bus():
    """Each test starts with no GPIB bus marked as hung (adapters.BUSES is the process's): one test's hung bus never
    makes another's instruments refuse every command."""
    yield
    from labharness.adapters import BUSES
    BUSES.hung.clear()


@pytest.fixture(autouse=True)
def kelvin_not_quitting():
    """Kelvin's "quitting" (drivers.begin_quit, which its real quit sets once, for good) is one test's own: a test that
    ran Kelvin's quit never makes another's LightField close itself again as it starts."""
    yield
    from labharness import drivers
    if hasattr(drivers, "_QUITTING"):
        drivers._QUITTING.clear()


@pytest.fixture(autouse=True)
def no_real_hub(monkeypatch):
    """Tests never reach the real Kelvin hub: one that needs a hub names its own. Nor models.dev: a test hub's
    catalog (hub/catalog.py) reads a list of its own, or none."""
    from labharness import central
    monkeypatch.setattr(central, "DEFAULT_HUB", "")
    try:
        from labharness.hub import catalog
    except ImportError:
        return
    monkeypatch.setattr(catalog, "_read_models_dev", lambda: {})
    from labharness.web import hubmodels
    hubmodels._SEEN.clear()   # what a hub said in one test is never another's


@pytest.fixture
def lab():
    return build_virtual_lab(seed=1)


@pytest.fixture
def make_gate(lab, tmp_path):
    """make_gate(answers) -> (gate, approver). An unexpected approval request fails the test."""
    def _make(answers=(), envelope=True):
        approver = ScriptedApprover(answers)
        log = EventLog(tmp_path / "events.jsonl", lab.clock)
        gate = SafetyGate(lab, approver, log, envelope=demo_envelope(lab) if envelope else None)
        return gate, approver
    return _make


@pytest.fixture
def make_engine(make_gate, tmp_path):
    def _make(answers=()):
        gate, approver = make_gate(answers)
        return RunEngine(gate, RunStore(tmp_path / "runs")), gate, approver
    return _make
