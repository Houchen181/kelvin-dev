"""What each kind of experiment looks for, as data: one recipe per experiment type, read by the automatic analysis
(analysis.analyze_run) through the run's context (context.build_context decides the type). Not to be confused with
recipes.py, a measurement in stages.

A recipe names the shape its sweep shows first (expect: lines, an oscillation, a decay) along the x unit it shows it
in, its candidate models by fitting's registry names (a pattern such as "transmission*" takes in any model of that name
the registry gains later, so a new model joins a recipe without the analysis changing), the models it never uses (a
resonator is never a Gaussian: its Q would be the Gaussian's), its priors (an ODMR line may be a doublet, so two lines
are always tried; a pulse sequence along a time changes its period, so its parts' counts follow it), the quantity that
heads its report (the first of its headline results the leading curve has) and its own next step where no line stands
out. The analysis compares the candidates that pass their own checks by AICc and says "ambiguous" without a clear
winner (AMBIGUOUS_AICC)."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

# the analysis' own fast fitters, by fitting's registry name; "step" is the analysis' own tanh step (no registry model)
NATIVE = {"lorentzian": "lorentzian", "gaussian": "gaussian", "double_lorentzian": "double_lorentzian",
          "exponential": "exponential", "damped_cosine": "oscillation", "linear": "linear", "quadratic": "quadratic",
          "step": "step"}
GENERIC = ("lorentzian", "gaussian", "step", "exponential", "damped_cosine", "double_lorentzian")
AMBIGUOUS_AICC = 10.0   # a model wins only by more than this in AICc; closer, the curve is ambiguous between them


@dataclass(frozen=True)
class Recipe:
    name: str
    title: str                                   # in words, for the assessment ("CW ODMR")
    expect: str = ""                             # what its sweep shows first: lines, oscillation, decay ("" any)
    along: str = ""                              # the x unit it shows that along ("" any)
    candidates: Tuple[str, ...] = GENERIC        # fitting's registry names or patterns, in order of preference
    never: Tuple[str, ...] = ()                  # models it never uses, whatever fits
    doublet: bool = False                        # two lines tried whatever one line leaves (an ODMR doublet)
    period: bool = False                         # its swept time changes the sequence's period: parts follow it
    resonance: bool = False                      # a resonance: never a parabola or the noise's extremes
    headline: Tuple[Tuple[str, str], ...] = ()   # (a result's name it starts with, the headline's name), in order
    ratio_only: bool = False                     # its headline is a ratio's alone (a T1 from the contrast)
    no_line: str = ""                            # the next step where no line stands out (expect lines)


_ODMR_NO_LINE = "No line stands out of the noise yet: raise the microwave power (mw.power) or average longer, and " \
                "step finer near where the line is expected; a wider range won't show a line the noise hides."
RECIPES: Dict[str, Recipe] = {r.name: r for r in (
    Recipe("gate_sweep", "gate sweep (Dirac point)", headline=(("center", "Dirac point"), ("midpoint", "step at"))),
    Recipe("iv", "I-V (or leakage)", candidates=("linear", "quadratic", "step", "exponential", "lorentzian",
                                                  "gaussian"),
           headline=(("resistance", "resistance"), ("slope", "slope"))),
    Recipe("mr", "magnetoresistance (and Hall)",
           candidates=("quadratic", "linear", "lorentzian", "gaussian", "step", "double_lorentzian"),
           headline=(("change at", "magnetoresistance"), ("curvature", "curvature"), ("slope", "Hall slope"))),
    Recipe("rt", "R(T)", candidates=("linear", "quadratic", "step", "exponential", "lorentzian", "gaussian"),
           headline=(("midpoint", "transition temperature"), ("slope", "slope with temperature"))),
    Recipe("cw_odmr", "CW ODMR", expect="lines", along="Hz", candidates=("lorentzian", "double_lorentzian"),
           never=("gaussian",), doublet=True, resonance=True,
           headline=(("center 1", "lower line centre"), ("center", "line centre")), no_line=_ODMR_NO_LINE),
    Recipe("pulsed_odmr", "pulsed ODMR", expect="lines", along="Hz", candidates=("lorentzian", "double_lorentzian"),
           never=("gaussian",), doublet=True, resonance=True,
           headline=(("center 1", "lower line centre"), ("center", "line centre")),
           no_line="No line stands out of the noise yet: check the π pulse (a Rabi at this power), average longer, "
                   "and step finer near where the line is expected."),
    Recipe("rabi", "Rabi", expect="oscillation", along="s", period=True,
           candidates=("damped_cosine", "lorentzian", "gaussian", "exponential"), headline=(("π time", "π time"),)),
    Recipe("ramsey", "Ramsey", expect="oscillation", along="s", period=True,
           candidates=("damped_cosine", "lorentzian", "gaussian", "exponential"),
           headline=(("frequency", "detuning"),)),
    Recipe("t1", "T1", expect="decay", along="s", period=True,
           candidates=("exponential", "damped_cosine", "lorentzian", "gaussian"),
           headline=(("time constant τ (T1)", "T1"),), ratio_only=True),
    Recipe("hahn_echo", "Hahn echo (T2)", expect="decay", along="s", period=True,
           candidates=("exponential", "damped_cosine", "lorentzian", "gaussian"),
           headline=(("time constant τ (T2)", "T2"),), ratio_only=True),
    Recipe("written_sequence", "a written pulse sequence along a time", along="s", period=True,
           candidates=("exponential", "damped_cosine", "lorentzian", "gaussian", "step"),
           headline=(("time constant τ", "decay time"), ("frequency", "frequency")), ratio_only=True),
    # (a resonator's lines are no ODMR line's: no expect "lines", which tells a line by its contrast and never its Q)
    Recipe("resonator", "resonator trace", along="Hz", resonance=True,
           candidates=("lorentzian", "double_lorentzian", "transmission*", "resonator_magnitude*"),
           never=("gaussian",),
           headline=(("Q loaded", "Q loaded"), ("Q (center/FWHM)", "Q"), ("center", "resonance frequency"))),
    Recipe("resonator_power", "resonator power sweep", along="Hz", resonance=True,
           candidates=("lorentzian", "double_lorentzian", "transmission*", "resonator_magnitude*"),
           never=("gaussian",),
           headline=(("Q loaded", "Q loaded"), ("Q (center/FWHM)", "Q"), ("center", "resonance frequency"))),
    Recipe("pump_probe", "pump-probe transient",
           candidates=("exponential", "exp_irf", "biexp_irf", "lorentzian", "gaussian", "step", "damped_cosine"),
           headline=(("time constant τ", "decay time"), ("1/e over", "1/e delay"), ("tau", "decay time"))),
    Recipe("imported", "imported table"),
    Recipe("time_series", "time series (monitoring)", candidates=("linear", "exponential", "step"),
           headline=(("mean", "mean"), ("drift", "drift"))),
    Recipe("generic", "a sweep"),
)}

# a pulse generator's protocol (pulses.PROTOCOLS) and the experiment it is
PROTOCOLS = {"cw": "cw_odmr", "pulsed_odmr": "pulsed_odmr", "rabi": "rabi", "ramsey": "ramsey", "t1": "t1",
             "hahn_echo": "hahn_echo"}


def get(name: Optional[str]) -> Recipe:
    """A recipe by its type's name (the generic one for any other)."""
    return RECIPES.get(str(name or ""), RECIPES["generic"])


def for_protocol(protocol: Optional[str], x_unit: str = "") -> Optional[Recipe]:
    """The recipe a pulse protocol's run follows, where it sweeps the axis the protocol shows its shape along (a Rabi
    along pg.tau, never along a temperature); None otherwise."""
    r = RECIPES.get(PROTOCOLS.get(str(protocol or ""), ""))
    return r if r is not None and (not r.along or r.along == x_unit) else None


def models(recipe: Recipe, registry: Optional[Dict[str, Any]] = None) -> List[str]:
    """A recipe's candidates as model names, in order: the analysis' own (lorentzian, oscillation, step...) and
    fitting's registry models by name or pattern (a pattern matches each registry model of that name, so one added
    later joins), never one the recipe rules out."""
    if registry is None:
        from .fitting import MODELS as registry
    out: List[str] = []
    for c in recipe.candidates:
        if c in NATIVE:
            names = [c]
        elif any(ch in c for ch in "*?["):
            names = sorted(m for m in registry if fnmatch.fnmatchcase(m, c))
        else:
            names = [c] if c in registry else []
        for name in names:
            native = NATIVE.get(name, name)
            if name in recipe.never or native in recipe.never or native in out:
                continue
            out.append(native)
    return out


def headline_of(recipe: Recipe, results: Sequence[Dict[str, Any]]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(the headline's name, the result it is) for a curve's results: the first of the recipe's headline results it
    has with a number; None for none."""
    for prefix, name in recipe.headline:
        for r in results:
            if str(r.get("name", "")).startswith(prefix) and isinstance(r.get("num"), (int, float)):
                return name, r
    return None
