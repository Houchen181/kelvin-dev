"""The automatic assessment of a run, as ten simulated researchers met it on the virtual lab (UX test 2026-12-22,
second round): a 240σ resonance "noise-limited: average longer", a 39σ ODMR dip "steady"; hysteresis made of a
repeat: without back:, and worded against the signal's level; a stage's read-back of a sets: target fitted as the
result; a thermometer still settling under "no problems found"; a gate's breakdown asked for a finer step; a parabola
on a peak's flank asked about its curvature; a gate map told by its dullest slice; an import's swept field fitted
against the clock; and the next step after pulsed ODMR."""
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run, hysteresis  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")
    r.auto_report = "off"
    return r


def ran(rt, plan):
    """A plan run on the virtual lab: (its reply, its analysis), the run named by its reply."""
    pytest.importorskip("h5py")
    from labharness import rundata
    out = rt.run(plan)
    run_id = re.match(r"run (\S+) ", out).group(1)
    return out, rundata.load(rt._run_dir(run_id)).analysis


def assessment(out):
    return re.search(r"^assessment: (.*)$", out, re.M).group(1)


def next_step(out):
    return re.search(r"^next: (.*)$", out, re.M).group(1)

# ------------------------------------------------------------------ hysteresis


def test_a_sweep_repeated_without_back_has_no_hysteresis(rt):
    """Kenji's pp_delay_nonuniform (F025, F051): delay_ps swept 4 times (repeat: 4, no back:) read "lockin.X:
    hysteresis: up and down sweeps differ by up to 13.14 nV (78% of the signal)": the jump back to the start was
    taken for a way down, and one repeat's noise paired with another's."""
    out, a = ran(rt, "plan: pp_delay_nonuniform\nsetup: {laser.power: 20 mW, laser.shutter: open, lockin.tc: 300 ms}\n"
                     "sweep:\n  delay_ps: {values: [-2, -1, -0.5, -0.25, 0, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 4, "
                     "6, 8, 10, 15, 20, 30, 40, 50]}\nsets: {stage.position: \"25 + delay_ps/6.6713\"}\nrepeat: 4\n"
                     "settle: 1.5\nmeasure: [lockin.X, lockin.Y, stage.position_actual]\n"
                     "after: {laser.shutter: closed, laser.power: 0 mW}\n")
    assert "hysteresis" not in out, out
    x = [-2, -1, 0, 1, 2, 3, 4, 5]   # the same in plain numbers: four repeats of one way, drifting from one to the next
    assert hysteresis(x * 4, [math.exp(-max(v, 0) / 10) + 0.05 * k for k in range(4) for v in x], "ps", "V") is None
    there_and_back = x + x[-2::-1]
    assert "hysteresis" in hysteresis(there_and_back, [math.exp(-max(v, 0) / 10) + 0.05 * (i > 7) for i, v in
                                                       enumerate(there_and_back)], "ps", "V")


def test_hysteresis_needs_more_than_noise_makes_somewhere_and_is_told_against_the_change():
    """Tomás's MR_gate_map_2K (F141): 'up and down sweeps differ by up to 15.79 nV (7% of the signal)' on a 1.2 µV
    reading, 7% only of how much it changes; and the same run's 2 mK thermometer read 'hysteresis ... 8.473 mK (79% of
    the signal)', the largest of 60 noisy differences."""
    b = np.linspace(0, 2, 61)
    xs = b.tolist() + b[-2::-1].tolist()
    rng = np.random.default_rng(4)
    noisy = [hysteresis(xs, (2.0 + rng.normal(0, 0.002, len(xs))).tolist(), "T", "K") for _ in range(30)]
    assert noisy == [None] * 30, [n for n in noisy if n]
    level = 1.2e-6 + 0.2e-6 * (np.array(xs) / 2) ** 2
    late = level + np.where(np.arange(len(xs)) > 60, 0.03e-6 * np.sin(np.pi * np.array(xs) / 2), 0.0)
    said = hysteresis(xs, late.tolist(), "T", "V")
    assert said and re.search(r"differ by up to 30 nV at 1 T \(15% of the 200(\.\d+)? nV it changes over the "
                              r"sweep\)", said), said


def test_a_sweep_there_and_back_says_its_ways_agree(rt):
    """Mei's dirac_fine_updown (F119): a back: sweep fitted both ways at once, 'no problems found', and nothing said
    about whether up and down agreed; she split it by row index (where: i < 141) to find out."""
    out, a = ran(rt, "plan: dirac_updown\nsetup: {lockin.amplitude: 0.1, smu.output: on, lockin.tc: 0.1}\n"
                     "sweep: {smu.V: {from: -2, to: 5, step: 0.1, back: true}}\nsettle: 0.5\n"
                     "measure: [lockin.X, smu.I]\nafter: {smu.V: 0}\n")
    head = assessment(out)
    assert head.startswith("lockin.X has a peak at smu.V = ") and "its up and down sweeps agree" in head, head
    assert "hysteresis" not in out
