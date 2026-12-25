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
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

# the analysis' own fast fitters, by fitting's registry name; "step" is the analysis' own tanh step (no registry model)
NATIVE = {"lorentzian": "lorentzian", "gaussian": "gaussian", "double_lorentzian": "double_lorentzian",
          "exponential": "exponential", "damped_cosine": "oscillation", "linear": "linear", "quadratic": "quadratic",
          "step": "step"}
GENERIC = ("lorentzian", "gaussian", "step", "exponential", "damped_cosine", "double_lorentzian")
AMBIGUOUS_AICC = 10.0   # a model wins only by more than this in AICc; closer, the curve is ambiguous between them
PREFIXES = {"f", "p", "n", "u", "µ", "μ", "m", "k", "M", "G"}   # a unit's SI prefixes (context.quantity's too)


@dataclass(frozen=True)
class Recipe:
    name: str
    title: str                                   # in words, for the assessment ("CW ODMR")
    expect: str = ""                             # what its sweep shows first: lines, oscillation, decay ("" any)
    along: str = ""                              # the x unit it shows that along, any prefix ("" any): shows_along
    candidates: Tuple[str, ...] = GENERIC        # fitting's registry names or patterns, in order of preference
    never: Tuple[str, ...] = ()                  # models it never uses, whatever fits
    doublet: bool = False                        # two lines tried whatever one line leaves (an ODMR doublet)
    period: bool = False                         # its swept time changes the sequence's period: parts follow it
    resonance: bool = False                      # a resonance: never a parabola or the noise's extremes
    headline: Tuple[Tuple[str, str], ...] = ()   # (a result's name it starts with, the headline's name), in order
    transverse: Tuple[Tuple[str, str], ...] = ()  # the same, first, for a transverse reading (R_xy: a Hall slope)
    ratio_only: bool = False                     # its headline is a ratio's alone (a T1 from the contrast)
    no_line: str = ""                            # the next step where no line stands out (expect lines)
    general: bool = False                        # says nothing of its own: a curve in dB along Hz is a resonator's


LOW_END = "<low end>"   # a headline entry for a curve's level at the low end of its sweep (its result's "end": low)
_ODMR_NO_LINE = "No line stands out of the noise yet: raise the microwave power (mw.power) or average longer, and " \
                "step finer near where the line is expected; a wider range won't show a line the noise hides."
RECIPES: Dict[str, Recipe] = {r.name: r for r in (
    # its peak is a Dirac point only on a sample recorded as a Dirac material (analysis._headline): a gated oxide's or
    # superconductor's resistance peak is none (Prof. Haines, W066)
    Recipe("gate_sweep", "gate sweep", headline=(("center", "peak centre"), ("midpoint", "step at"))),
    Recipe("iv", "I-V (or leakage)", candidates=("linear", "quadratic", "step", "exponential", "lorentzian",
                                                  "gaussian"),
           headline=(("resistance", "resistance"), ("slope", "slope"))),
    Recipe("mr", "magnetoresistance (and Hall)",
           candidates=("quadratic", "linear", "lorentzian", "gaussian", "step", "double_lorentzian"),
           headline=(("change at", "magnetoresistance"), ("curvature", "curvature (half of d²y/dx²)"),
                     ("slope", "slope")),
           transverse=(("slope", "Hall slope"),)),
    # never an exponential: R(T) has no "final value" a decay heads toward, and one fitted to R0/(1 + T/T0) headed
    # Ngozi's import with "toward 960 ± 6 Ω" at R² 1.000 (F215); a curving R(T) is told by its ends, their ratio and
    # its mean slope (Hana, Q194), never a parabola's curvature
    Recipe("rt", "R(T)", candidates=("linear", "quadratic", "step", "lorentzian", "gaussian"),
           never=("exponential",),
           headline=(("midpoint", "transition temperature"), ("slope", "slope with temperature"),
                     (LOW_END, "R at base"), ("mean slope", "mean dR/dT"))),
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
    # a count rate against a laser's power saturates as P/(P + P_sat), never an exponential toward a 13 % low "final
    # value" (Lucas's NV saturation curve); a line or a parabola stand where it hasn't begun to saturate
    Recipe("saturation", "saturation curve", candidates=("saturation", "linear", "quadratic", "exponential"),
           headline=(("I_sat", "saturation count rate"), ("P_sat", "saturation power"), ("slope", "slope"))),
    Recipe("imported", "imported table", general=True),
    # a reading in time is looked at for every general shape: a lock-in's pick-up oscillation, a transient, a scope's
    # ringdown were "stable ... no problems found" while a line, a decay and a step were all it tried
    Recipe("time_series", "time series (monitoring)",
           headline=(("mean", "mean"), ("drift", "drift"), ("frequency", "frequency"))),
    Recipe("generic", "a sweep", general=True),
)}

# a pulse generator's protocol (pulses.PROTOCOLS) and the experiment it is
PROTOCOLS = {"cw": "cw_odmr", "pulsed_odmr": "pulsed_odmr", "rabi": "rabi", "ramsey": "ramsey", "t1": "t1",
             "hahn_echo": "hahn_echo"}


def get(name: Optional[str]) -> Recipe:
    """A recipe by its type's name (the generic one for any other)."""
    return RECIPES.get(str(name or ""), RECIPES["generic"])


def shows_along(recipe: Recipe, x_unit: Any) -> bool:
    """Whether a sweep in x_unit is one the recipe shows its shape along: its unit, with any prefix (a Rabi along
    pg.tau in s, or along a plan's own tau in µs; a CW ODMR line along a frequency in GHz)."""
    if not recipe.along:
        return True
    u = str(x_unit or "").strip()
    return u == recipe.along or (len(u) > 1 and u[0] in PREFIXES and u[1:] == recipe.along)


def for_protocol(protocol: Optional[str], x_unit: str = "") -> Optional[Recipe]:
    """The recipe a pulse protocol's run follows, where it sweeps the axis the protocol shows its shape along (a Rabi
    along pg.tau, never along a temperature); None otherwise."""
    r = RECIPES.get(PROTOCOLS.get(str(protocol or ""), ""))
    return r if r is not None and shows_along(r, x_unit) else None


def db_along_hz(x_unit: Any, y_unit: Any) -> bool:
    """A reading in dB along a frequency: a resonator's transmission, a Lorentzian on linear power or a notch, never a
    Gaussian (Priya's third Q). Decided here for a run's type (context) and for a curve no run's type says more of."""
    return str(y_unit or "").strip() == "dB" and str(x_unit or "").strip() == "Hz"


def for_curve(recipe: Optional[Recipe], protocol: Optional[str], x_unit: str, y_unit: str) -> Recipe:
    """What one curve is looked at for: its run's recipe, else its protocol's, else the generic one; where that says
    nothing of its own (a sweep, an imported table), a reading in dB along frequency is a resonator's (an imported
    S21 in dB got a Gaussian's Q where a measured one didn't)."""
    r = recipe or for_protocol(protocol, x_unit) or RECIPES["generic"]
    # a trace in dB along an x whose unit didn't reach the run (a script's trace(s21, x=freqs)): a line on power
    # still, never a parabola through a resonance beside "no problems found" (Aisha's script, W064); its Q needs Hz
    unknown_x = not str(x_unit or "").strip() and str(y_unit or "").strip() == "dB"
    return RECIPES["resonator"] if r.general and (db_along_hz(x_unit, y_unit) or unknown_x) else r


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


def headline_of(recipe: Recipe, results: Sequence[Dict[str, Any]], transverse: bool = False
                ) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(the headline's name, the result it is) for a curve's results: the first of the recipe's headline results it
    has with a number; None for none. transverse: the reading is a transverse one (R_xy), whose own names come first
    (its slope is a Hall slope; a longitudinal reading's slope never is)."""
    for prefix, name in (recipe.transverse if transverse else ()) + recipe.headline:
        for r in results:
            hit = r.get("end") == "low" if prefix == LOW_END else str(r.get("name", "")).startswith(prefix)
            if hit and isinstance(r.get("num"), (int, float)):
                return name, r
    return None


_DIRAC = re.compile(r"graphen|dirac|weyl|topological insulator|\bTI\b|Bi2Se3|Bi2Te3|HgTe", re.I)


def headline_name(recipe: Any, name: str, material: str = "") -> str:
    """The name a recipe gives a result, on this sample: a gate sweep's peak centre is a Dirac point only on a sample
    recorded as a Dirac material (Prof. Haines, W066). One rule for the automatic headline and a kept fit's lead, so
    a graphene run never says "Dirac point" in one place and "peak centre (x0)" in another."""
    r = recipe if isinstance(recipe, Recipe) else get(recipe)
    if r.name == "gate_sweep" and name == "peak centre" and _DIRAC.search(material or ""):
        return "Dirac point"
    return name


_ENDS = (("low", re.compile(r"\b(base|bottom|low(est)?( end)?|min(imum)?|start|first|cold(est)?)\b", re.I)),
         ("high", re.compile(r"\b(top|high(est)?( end)?|max(imum)?|end|last|warm(est)?|hot(test)?)\b", re.I)))


def declared(key: str, results: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The result a plan declares as its key (analysis: {key: R at base}), among a curve's results: a level at an end
    ("R at base", "at the top"), their ratio, else by name ("V0", "slope", "peak centre"); None where none matches."""
    want = str(key or "").strip().lower()
    numbered = [r for r in results if isinstance(r.get("num"), (int, float))]
    if not want or not numbered:
        return None
    if "ratio" in want:
        return next((r for r in numbered if str(r.get("name", "")).startswith("ratio")), None)
    for end, words in _ENDS:
        if words.search(want):
            hit = next((r for r in numbered if r.get("end") == end), None)
            if hit is not None:
                return hit
    names = [(str(r.get("name", "")).lower(), r) for r in numbered]
    bare = re.sub(r"^\S+\s+(?=\S)", "", want)   # "R_xx slope" is its slope
    for w in (want, bare):
        for name, r in names:
            if name == w or name.split(" (")[0] == w or "(%s)" % w in name:
                return r
        for name, r in names:
            if name.startswith(w + " ") or name.startswith(w + "("):
                return r
    return None
