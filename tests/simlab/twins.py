"""Twins with simple physics for the test lab's common instruments (simlab: the tests' simulated lab).

The physics is a toy: it is there so procedures (limits, order, timing,
guards, data shape) can be exercised, not to predict a real sample.
"""
from __future__ import annotations

import math
from typing import Any, List

from labharness.sim.twin import Twin


class SourceMeterTwin(Twin):
    def measure_I(self) -> float:
        self.take_time(self.state["nplc"] / 60.0)
        if not self.state["output"]:
            return self.world.noise(1e-14)
        i = self.world.gate_leakage(self.state["V"]) + self.world.noise(2e-13)
        c = self.state["compliance_I"]
        return max(-c, min(c, i))


class LockInTwin(Twin):
    def _signal(self):
        v = self.state["amplitude"] / 1e7 * self.world.resistance()  # 10 MΩ series resistor
        sigma = 2e-9 / math.sqrt(max(self.state["tc"], 1e-5))
        s = self.state["sensitivity"]
        x = max(-s, min(s, v + self.world.noise(sigma)))
        y = max(-s, min(s, 0.02 * v + self.world.noise(sigma)))
        return x, y

    def measure_X(self) -> float:
        return self._signal()[0]

    def measure_Y(self) -> float:
        return self._signal()[1]

    def measure_R(self) -> float:
        return math.hypot(*self._signal())


class TemperatureControllerTwin(Twin):
    BASE = 1.6
    TAU = 15.0
    CEILING = {"off": 1.6, "low": 10.0, "medium": 60.0, "high": 325.0}

    def evolve(self, dt: float) -> None:
        rng = self.state["heater_range"]
        target = self.BASE if rng == "off" else max(self.BASE, min(self.state["setpoint"], self.CEILING[rng]))
        target += 0.02 * self.world.laser_on_sample()  # K per mW
        t = self.state["T_sample"]
        self.state["T_sample"] = t + (target - t) * (1 - math.exp(-dt / self.TAU))

    def measure_T_sample(self) -> float:
        return self.state["T_sample"] + self.world.noise(0.002)


class MagnetSupplyTwin(Twin):
    def evolve(self, dt: float) -> None:
        b, target = self.state["B_actual"], self.state["B"]
        step = self.state["rate"] / 60.0 * dt
        self.state["B_actual"] = target if abs(target - b) <= step else b + math.copysign(step, target - b)


class VNATwin(Twin):
    """A resonator seen in transmission at 4 GHz (pulled down by the field). S21 in dB is the toy's own Lorentzian in
    dB, unchanged since the tests began reading it; S21_phase (from the complex data, SDATA) is a transmission
    resonator's phase, its loaded Q matched to that trace's linewidth in power, with a cable delay. One sweep serves
    both readings of a point (as a VNA's formatted and complex data are of one sweep); a second reading of the same
    form, or a change of setting, takes a new sweep. The sweep is set by start and stop or by center and span."""

    KAPPA = 2e6               # the dB Lorentzian's width
    DELAY = 50e-9             # s, the cables' delay
    ALPHA = 0.3               # rad, the line's phase at 0 Hz
    FWHM = 0.37 * KAPPA       # the dB trace's width in linear power, where 10^(2.5/(1+u²)) halves: the phase's

    def reset(self) -> None:
        super().reset()
        self._sweep: Any = None   # (settings, when it ended, dB values, phases or None, the forms read from it)
        self._center_span()

    def _center_span(self) -> None:
        """Center and span as start and stop make them (kept in the state too, for whatever reads it whole)."""
        self.state["f_center"] = (self.state["f_start"] + self.state["f_stop"]) / 2
        self.state["f_span"] = self.state["f_stop"] - self.state["f_start"]

    def apply(self, param: str, value: Any) -> None:
        if param in ("f_center", "f_span"):   # start and stop follow, as an analyzer's do
            lo, hi = self.card.params["f_start"].limits
            center = value if param == "f_center" else (self.state["f_start"] + self.state["f_stop"]) / 2
            span = value if param == "f_span" else self.state["f_stop"] - self.state["f_start"]
            self.state["f_start"] = min(max(center - span / 2, lo), hi)
            self.state["f_stop"] = min(max(center + span / 2, lo), hi)
        else:
            super().apply(param, value)
        self._center_span()

    def measure_f_center(self) -> float:
        return (self.state["f_start"] + self.state["f_stop"]) / 2

    def measure_f_span(self) -> float:
        return self.state["f_stop"] - self.state["f_start"]

    def _settings(self) -> tuple:
        return tuple(self.state[k] for k in ("f_start", "f_stop", "points", "ifbw", "averages", "power", "rf")) + \
            (round(self.world.field(), 9),)

    def _taken(self, form: str) -> Any:
        """The sweep a reading of this form (FDATA: dB, SDATA: complex) reads: the last one, unless the settings
        changed, it is a while old or this form was read from it already."""
        n, ifbw, avg = self.state["points"], self.state["ifbw"], self.state["averages"]
        last = self._sweep
        if last is not None and last[0] == self._settings() and form not in last[4] and \
                self.world.clock.now() - last[1] <= max(1.0, 0.1 * n / ifbw * avg):
            last[4].add(form)
            return last
        self.take_time(n / ifbw * avg)
        if not self.state["rf"]:
            db = [-110 + self.world.noise(1.0) for _ in range(n)]
        else:
            f1, f2, f0 = self.state["f_start"], self.state["f_stop"], self._f0()
            sigma = self._sigma()
            db = []
            for k in range(n):
                f = f1 + (f2 - f1) * k / (n - 1) if n > 1 else f1
                db.append(-40 + 25 / (1 + (2 * (f - f0) / self.KAPPA) ** 2) + self.world.noise(sigma))
        self._sweep = [self._settings(), self.world.clock.now(), db, None, {form}]
        return self._sweep

    def _f0(self) -> float:
        b = self.world.field()
        return 4.0e9 * (1 - 3e-4 * b * b)

    def _sigma(self) -> float:
        ifbw, avg = self.state["ifbw"], self.state["averages"]
        return min(5.0, 0.05 * math.sqrt(1e3 / (ifbw * avg)) * 10 ** ((-10 - self.state["power"]) / 20))

    def measure_S21(self) -> List[float]:
        return list(self._taken("FDATA")[2])

    def measure_S21_phase(self) -> List[float]:
        """The complex data, (re, im) per point, as SDATA sends it: the magnitude of the same sweep's dB, and a
        transmission resonator's phase with the cable delay, its noise as the dB noise is (the same relative size)."""
        sweep = self._taken("SDATA")
        db = sweep[2]
        n = len(db)
        if sweep[3] is None:
            f1, f2, f0 = self.state["f_start"], self.state["f_stop"], self._f0()
            ql = f0 / self.FWHM
            if not self.state["rf"]:
                phases = [self.world.rng.uniform(-math.pi, math.pi) for _ in range(n)]
            else:
                noise = self._sigma() * math.log(10) / 20
                phases = []
                for k in range(n):
                    f = f1 + (f2 - f1) * k / (n - 1) if n > 1 else f1
                    phases.append(self.ALPHA - 2 * math.pi * f * self.DELAY - math.atan(2 * ql * (f - f0) / f0) +
                                  self.world.noise(noise))
            sweep[3] = phases
        out: List[float] = []
        for d, ph in zip(db, sweep[3]):
            amp = 10 ** (d / 20)
            out += [amp * math.cos(ph), amp * math.sin(ph)]
        return out


class LaserTwin(Twin):
    def measure_P_detected(self) -> float:
        return 0.5 * self.world.laser_on_sample() + self.world.noise(1e-3)


class MotionStageTwin(Twin):
    def evolve(self, dt: float) -> None:
        x, target = self.state["position_actual"], self.state["position"]
        step = self.state["velocity"] * dt
        self.state["position_actual"] = target if abs(target - x) <= step else x + math.copysign(step, target - x)
