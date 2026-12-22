# Plans, data and reports

How measurements are written, run and analysed, where the results are kept, and how they become reports.

## Plans

A plan is a short YAML file. The agent writes it and runs it. Kelvin then checks the instruments it uses, asks once for its drive ranges, runs it and records every point. A dry run on the twins comes only when asked for.

```yaml
plan: field_gate_map
setup: { lockin.amplitude: 0.05, smu.output: on }
sweep:                                     # several keys = nested loops, outer first
  magnet.B: { values: [0, 0.5, 1], stabilize: { read: tc.T_sample, within: 0.01, for: 30 } }
  smu.V:    { from: 0, to: 4, step: 0.1, back: true }   # there and back (hysteresis)
repeat: 2                                  # repeat everything (outermost loop)
time: { every: 5, for: 60 }                # a time series at each point (innermost loop)
settle: 0.5
measure: [lockin.X, smu.I]
after: { smu.V: 0, magnet.B: 0 }
```

Sweep values can be `{from, to, step}`, `{from, to, points}`, `{from, to, points, log: true}` or `{values: [...]}`. A sweep axis can also set:
- its own `settle`: one number, one per value (`settle: [5, 5, 600]`, mirrored on the way back), or only for the steps that need longer (`settle: {50: 600}`), so a staircase's last step can hold longer than the others;
- a `stabilize` condition: wait until a reading changes by less than `within` over `for` seconds, up to `timeout` (then it measures anyway and says so). With `near: 0.05` the reading must also be that close to its set point (the one its instrument reads back, else the axis's value), so a steady reading short of it, or a dead sensor, doesn't pass. With `every: 10` a point is recorded every 10 s while it waits, marked `stabilizing: 1` (the settled point has 0; the automatic analysis takes only those). The run keeps when each one settled (`stabilized`);
- `until:` or `while:` (see [Ending early](#ending-early));
- `with:` the settings that move with it, as Special Measure's loops set several channels: `stage.y: { from: 70, to: 72, points: 101, with: { stage.x: { from: 93, to: 81 } } }` takes `stage.x` from 93 to 81 in step with `stage.y` (or `values:`, one per value), and back with it. Drives the gate ramps move together, in turn a ramp step at a time, so two gates of a device travel the line between their points rather than one and then the other;
- its own `measure:`, read once each time it takes a value (after it settles, before the loops inside it) and kept on every point inside: a gate's leakage once per gate value, a temperature once per line. Not a setting the sweep moves: each point records that already, as the value it is set to;
- `first_settle:` the hold after its first value, each time the loop starts again, in place of its settle: the jump back from a line's end often needs longer.

A sweep key without a dot is a variable of the plan's own, and `sets:` works settings out from the variables and the settings swept, at each point, as Special Measure's function channels do:

```yaml
sweep: { E: { from: -0.3, to: 0.3, points: 7 }, n: { from: 0, to: 2, points: 101 } }
sets:  { dac.Vbg: "1.18*n - 8.4*E + 2.4", dac.Vtg: "0.95*n + 7.6*E + 2.6" }
```

An expression uses only the variables and the settings swept (numbers, arithmetic and functions such as `sqrt` and `where`), never a reading, so every value it gives is worked out before the run: the limits are checked on each, and the run's one card shows the real gates' ranges. They move together, as `with:` does, and each point records them. One that uses no loop's value (a number) is set once, before the first point.

A lab's own names for its settings (`names:` in `lab.yaml`, which **From Special Measure…** writes from the rack's channels: `Vbg: dac.CH0`) can stand for `instrument.parameter` in a plan, in the queue, in `set_value` and in `watch`; Kelvin keeps and runs the plan with the instruments' own names. A name is put back once, as the plan comes in: a name the lab gives later never turns a kept scan's variable into a setting, and the scan editor keeps the variables a scan came with. A name beside the setting it names (`Vbg` and `dac.CH0` in one sweep) is refused, as one setting written twice.

What the run needs first goes in its `setup`, so the run's one card covers it: an excitation's amplitude, frequency and output, a laser's emission and power. One of the card's actions runs once there, in order (`isrc.wave_start: run`), or in `after` (`isrc.wave_stop: run`); `on_abort` takes only actions that don't drive the sample. The card shows every drive the run changes. It gives the rate each moves at, as the instrument reports it or as the plan sets it, and how long the run takes. It also shows what the run leaves on at the end ([safety.md](safety.md#the-rules)).

After a run, Kelvin classifies each measured curve and fits it: a peak or dip (Lorentzian or Gaussian: center, FWHM, height, Q for frequency axes), two resolved lines (each center and width, and how far apart), a straight line (slope, and resistance for I–V), a parabola (where it turns, its curvature, and how much it changes across the sweep), a step (from what level to what, where, and its 10–90 % rise), an exponential relaxation (τ), an oscillation, a steady value or no signal. Every number has a one-standard-error uncertainty. It also tracks how the fitted feature changes along an outer loop, and it flags clipping, under-resolved or cut-off features, hysteresis, unsettled readings and stopped runs. The result is saved with the run (`analysis` in `run.h5`); `analyze_run` re-fits a run with a chosen model.

The automatic analysis says only what the data support:
- **A read-back is checked, not fitted.** A reading that is the swept set point's own read-back (`magnet.B_actual` while sweeping `magnet.B`), or the swept axis itself, is compared with what was set: the largest difference, and an issue when it lagged or never moved ("the sweep did not reach it"). It is never reported as "linear in" its own set point.
- **A sweep over two axes of 8 or more values each is a map.** It is looked at as an image, not row by row: spots must stand out from the map's own point-to-point noise by more than noise alone reaches anywhere in a map of that many points (a look-elsewhere threshold), and the brightest is fitted with a 2-D Gaussian (center, FWHM along each axis, height). A "spot" wider than the map along an axis is the map's trend, not a spot: the map is then told along each axis, averaged over the other ("along smu.V it has a peak at 1.50 V; along magnet.B it rises as magnet.B²").
- **A peak or dip must be real.** It must span more than one point, lie inside the sweep, tell the curve (nearly all of it, or with what it leaves near the noise: a line beside a step, or across a staircase, leaves far more), and stand out by more than the noise reaches somewhere along the sweep; a single point that stands out is flagged as a glitch, or a feature finer than the step. A line just short of that is "a possible dip at ...: average longer to tell", never "does not depend". Where one line leaves more than noise behind, two are tried: two lines need a valley between them (an ODMR doublet is two dips, a flat-topped line stays one).
- **A line wider than the sweep has no width.** It is said where it is ("has a dip at 5.0001 GHz, wider than the sweep: its FWHM and Q need a wider one"), with no FWHM or Q: those would come from the shape assumed, not the points (a Gaussian fits a Lorentzian as wide as the sweep 0.7 times as wide). The next step widens the sweep.
- **A step is a step.** A superconducting transition or a switch is told as one ("R steps up from 2.474 mΩ to 99.99 Ω at temp.T = 5.49956 ± 0.00024 K (10–90% over 439.05 ± 0.91 mK; tanh fit, R² 1.000)"), never as a peak or two dips beside it. A step sharper than the points is placed between two of them, and a finer step there is asked for.
- **A bend is a bend.** A curve that only curves (a magnetoresistance) is a parabola, told as the trend: "rises as magnet.B² from 14.5 µV at magnet.B = 0: +125% at 2.5 T", never a dip with an FWHM wider than the sweep. "Both sides" of a turn only well inside the sweep (a kinked line "rises with x from -1 to 4, curving"), and a percentage only of a level well above zero.
- **A line must leave only noise.** A few points make their noise out of the curve's own bend, so a straight line can pass for it: a line (or no trend) is not taken when another shape tells most of the curve (R² 0.5 or more), takes out of the line's residuals a part of a quarter of the noise or more, leaves residuals that don't run in long stretches, and beats the line by more than noise would let it (an F test, strict for each place the shape could be and each shape tried). Six points rising to a peak and falling are a peak, not "linear (R² 0.71)"; a long steady trace's slow wander (1/f noise, drift) stays steady or a line.
- **An oscillation needs turning points inside the sweep:** three, a quarter period from either end (a peak that fills the window is no cycle of a cosine). A decay needs a time the points pin down. On an axis that isn't time, neither is told in time's words ("falls by 1/e over 20 MHz", not "τ = 20 MHz").
- **A resonance recorded in dB is fitted on linear power** (10^(dB/10)), and says so: its FWHM is a linewidth and Q the loaded Q. (A Lorentzian fitted to dB values gives the width of the dB curve, and a Q about 2.4 times too high.) A fit whose power goes below zero is no line. A resonance is never a parabola, however noisy (a noise-limited trace's top is "a possible peak ...: average longer"), and two lines in dB must tell the trace, not only leave its noise: a few dB of noise, ten times higher in power at its spikes, once made two peaks 429 kHz apart of one line.
- **One model for every row of a run.** The traces of a power, temperature or field sweep (up to 12 of them, spread over the run) and the sweeps at each value of an outer loop (up to 12 too, spread from its first value to its last, and an issue says how many when there were more) are fitted with the shape most of them show, so a change in Q or width is the sample's, not the fits'. The trend follows the feature from the first row that shows it to the last, and the most it changes between them, and says where it leaves the window ("the peak center shifts by -2.70 MHz from 0 T to 1.5 T; no peak inside the sweep at 2 T": re-centre the sweep at each field). "Nothing changes" is said only when the rows agree within their errors.
- **A model you choose must describe the points.** `analyze_run` with a model gives no numbers for a curve that model doesn't describe: a line that follows a single point (a noise spike's "Q of 9.5e5"), whose power goes below zero, that a flat line fits about as well, or that tells under half of the curve. It says why ("the lorentzian fit doesn't describe these data: the fit follows a single point"), and such rows stay out of the trend, which says where ("noise-limited at -80 dBm, -70 dBm: average more").
- **What the run measured leads.** A pulse generator's protocol (`rabi`, `ramsey`, `pulsed_odmr`, `cw`, `t1`, `hahn_echo`) says what its sweep should show (an oscillation, lines, a decay), and the next step follows it: only a Rabi's half period is a π time, and an ODMR line (`cw`, `pulsed_odmr`) is a Lorentzian (or two), told by its FWHM and its contrast, never a resonator's Q. A sequence written out is analysed without that. A reading that is the ratio of two others of the same instrument (a counter's contrast, signal / reference) leads over its parts, whose own quirks come last: a window's counts fall as the period lengthens at a fixed integration time, so only the ratio's decay is a T1 or T2, and the ratio's results come first (a report's key result is the first). A guard reading (the gate leakage a ramp watches) leads only when nothing else shows a signal: a leakage that rises with the gate leads over a thermometer that holds still. A reading the device's [measurement chain](#your-data) names is told as the sample's resistance, in ohms.
- **Only an empty first point is left out.** A reading of 0 at the run's first point while the rest are far from 0 and the next points don't lead there (a counter read before its first acquisition) is said ("counter may not have settled there") and left out of that instrument's fits. A large first point is kept: a decay whose fast part is over by the second point is said so ("drops from 1e+04 counts at delay.t = 0 s to 902.6 counts within one step (1 ns), then relaxes exponentially ... τ = 10.18 ± 0.20 ns"), with a finer step there asked for.
- **No data, no signal: it says so.** A run with no points, a reading with no numbers, or readings with no signal above the noise is never "no problems found".
- **The next step fits what happened.** After a guard trip it says to check the device first ("smu.V tripped at 12.05 V (|smu.I| = 10.01 nA > 1 nA): check the device before going further; a jump in leakage can be breakdown"), never to rerun; after a person declined a change or pressed Stop, it never asks to rerun; a run without signal names what Kelvin knew kept the sample from being driven as it started ("No signal: smu.output was off, so smu.V never reached the sample", or the measurement chain's excitation at 0 V) instead of "check the wiring"; the leakage that guards a sweep is never told to go further; a protocol's decay a straight line still fits asks for more averaging; and data imported from elsewhere get no advice for a sweep they never were.
- **It is quick and bounded.** NumPy fits; a long trace is first looked at decimated (each stretch's lowest and highest point kept, so a narrow resonance stays in), then the model it shows is fitted to every point. A run's analysis stops after 10 s and says what it left out.

### Measuring while it ramps

A set point the instrument ramps to by itself (a cryostat's temperature, a magnet's field, a stage's position) waits until its reading gets there: in `setup:`, at each value of a stepped sweep, and in `set_value`. Nothing is measured on the way, so a cool-down from 300 K holds the run for half an hour or more. To measure on the way, sweep it with `ramp:`:

```yaml
plan: RT_cooldown
setup: { isrc.I: 1.0e-6, isrc.output: on }
sweep:
  ppms.T_set:
    ramp: [{to: 10, rate: 10}, {to: 2, rate: 1, hold: 600}]   # rates in K/min, the unit of the card's T_rate
    every: 10                                                  # a point every 10 s while it ramps
measure: [nvm.V]
after: { isrc.output: off }
```

- **Each leg** sets its rate (on the card's rate parameter, in its unit; `describe_instrument` shows it) and its target without waiting. It then measures every `every` seconds until the reading (the card's read-back, or `read:`) is within the card's tolerance (or `within:`), goes on for `hold:` seconds more, and moves to the next leg. A bare number is a leg at the rate the instrument has.
- **Its guards are read** on a leg away from safe, at every point and between points, as a set point's wait reads them: one past its limit trips (the drive to safe, its switch off) and the run stops. A ramp once heated the sample to 50 K past its guard at 20 K.
- **The ramp's column is the reading it follows,** so R is recorded and analysed against the temperature reached, not against the set point. The legs are kept with the run (`legs`: when each began, got there and ended).
- **It is the innermost loop.** Stepped sweeps can go outside it (an R(T) at several fields); `time:` can't go with it.
- **A ramp that stops getting closer** for `stall:` seconds (600 unless the plan says; `0` never) stops the run as Stop does: its outputs go to safe and its points are kept. The reason names the switch the set point goes through when it is below its highest setting (*tc.heater_range is only low: a higher range may be needed*) rather than calling the instrument stuck. The [set-point watchdog](safety.md#watches-and-notifications) also raises an alarm after 5 minutes.
- **The approval** covers the targets and, where the rate is itself a drive (a magnet supply's), the rates; on a draft card, the rates set as a setting (a PPMS's `T_rate`) too. A drive Kelvin ramps itself, a step at a time (a source's voltage), is swept with `{from, to, step}` instead.
- **Its card counts each leg** as the distance over its rate (the leg's own, else the rate the plan or the instrument has set) plus its hold, from where the reading is, in every pass of the loops outside it, and the ramp's points as about that time over `every`. A sample that lags its set point near each target takes a little longer.

### Ending early

`until:` ends a loop once its condition holds, and `while:` once it no longer does. Both are checked after each point, on that point's readings (anything else is read). A condition compares readings with numbers, also their size (`abs(...)`), joined by `and` or `or`: `"abs(smu.I) > 1e-6"`, `"nvm.V < 1e-6 or ppms.T < 1.9"`. A mode or a switch is compared with its word, `==` or `!=`: `"tc.heater_range == off"`.
- **On a sweep axis,** its remaining values are skipped, and the loops outside it go on.
- **On a ramp,** the ramp ends. Its set point stays where it was sent; `after:` decides where it goes next.
- **On `time:`,** the series ends: `time: {every: 10, for: 7200, until: "tc.T_sample < 2.1"}`.
- **At the top of the plan,** the whole sweep ends, `after:` runs and the run is done, saying what ended it.

A condition whose reading isn't a number (NaN, nothing) ends its loop too, since nobody can tell whether it holds.

### A reading that fails for a moment

With `retry: {times: 3, wait: 10}` (or `retry: 3`), a point whose reading fails in a way that can pass (no answer in time, a garbled reply, a link that dropped) is taken again, `wait` seconds apart.
- **Before the point counts,** the setup's levels are read back. An instrument that restarted (its output back off after a power blip) stops the run rather than be measured dark.
- **The gap is marked:** every point has `gap_s`, the time lost to a fault just before it (0 for none), and the run lists the gaps (`gaps`) and says how much time was lost.
- **Never retried:** a sensor fault, a stop or an instrument switched off. Without `retry:`, a failed reading stops the run.

### Hardware-timed techniques

Some measurements are timed by the instrument itself, into its buffer: cyclic voltammetry on a potentiostat, an impedance sweep, a scope's burst. An instrument's card lists them as techniques (`describe_instrument` shows each with its parameters; [instruments.md](instruments.md#writing-a-card) says how a card declares one). A plan runs one at every point, after its triggers and before its readings, and keeps the buffer as traces:

```yaml
plan: cv_scan_rates
setup: { pstat.compliance_I: 1.0e-3, pstat.nplc: 0.01, pstat.output: on }
technique: { pstat.cv: { start: -0.2, vertex: 0.6, step: 0.002, cycles: 2 } }
sweep: { pstat.cv.rate: { values: [0.01, 0.02, 0.05, 0.1, 0.2] } }   # one of its parameters, stepped
after: { pstat.output: off }
```

- **What is kept:** each quantity it fetches, as a trace against its `x` (`pstat.cv.I`, with `pstat.cv.I.x` the potential of each point), one row per point of the plan.
- **What is checked first:** every value its sweep gives it, against its own limits, and each level against the limits of the drive it is a level of (here `pstat.V`, with the lab's and a mounted device's limits), each rate against that drive's rate limit; and that the drive has no guards, which nothing could watch inside it.
- **One card:** its levels, rate, cycles and duration are on the run's card (or the queue's), with the instrument's own current limit, since Kelvin can't ramp or watch guards inside it. A person approves it; auto mode never does. The run's duration counts it.
- **Stop** ends it at once: the instrument gets the technique's abort commands, and the drives the plan touched go back to safe.
- Put the output, and settings such as a fast integration (`nplc`), in the plan's `setup:`. A technique never sets them itself.

## Recipes

A recipe is a measurement in stages that checks its own results, kept so that it can be run again (`run_recipe`; in the portal by its name). Each stage is a plan, a check on its run's data, values kept for the later stages, and how often to try again with changed values:

```yaml
recipe: find-resonance
description: Coarse, then fine ODMR around the dip.
values: {span: 2e8}
stages:
  - name: coarse
    plan: |
      plan: odmr_coarse
      sweep: {mw.frequency: {from: {{2.87e9 - span / 2}}, to: {{2.87e9 + span / 2}}, points: 101}}
      measure: [counter.rate]
    pass: min(counter.rate) < 0.95 * median(counter.rate)     # a dip at least 5% deep
    keep: {f0: "at_min(counter.rate, mw.frequency)"}           # its frequency, for the next stage
    retries: 1
    retry: {span: span * 2}                                     # try a wider range once
  - name: fine
    plan: |
      plan: odmr_fine
      sweep: {mw.frequency: {from: {{f0 - 1e7}}, to: {{f0 + 1e7}}, points: 81}}
      measure: [counter.rate]
```

- **Numbers that change** are `{{...}}` in a stage's plan: a value, or arithmetic on values. `run_recipe` can give the values others (`values: {span: 4e8}`).
- **Checks and kept values** are expressions over the run's columns, as `compute` takes them; `at_min(y, x)` and `at_max(y, x)` give x where y is smallest or largest. `smooth(y, n)` averages n points around each, and near the sweep's ends only the points there are, so `at_min(smooth(counter.rate, 3), mw.frequency)` finds the dip, not the sweep's edge. Put an expression with a comma in quotes.
- **Each stage runs through the safety gate** like any plan. A stage whose check still fails after its retries ends the recipe, and so does a run that stops. The answer lists each stage's run and whether it passed, with the values kept.
- **Kept** in the portal per person or per project, shown in the chat when Kelvin keeps it (save_recipe; Settings → Memory and Project settings list them).

## Your own scripts

Ask Kelvin to run one of your lab's scripts ("run sweep.py with VMAX at 2") and it runs it as it is, in your lab's own Python, with every instrument command through the safety gate ([Safety](safety.md#your-labs-own-scripts)). A script's run is a run like a plan's:
- **Its readings are its rows.** Each reading the script takes from a lab instrument (a query the card knows) goes into the run, with the settings the script had made by then; a new setting starts a new row. So a sweep's readings plot, analyse and report like a plan's (`get_run_data`, `analyze_run`, the run's report), even when the script saves its data its own way.
- **Its folder** keeps `script.py` (the script exactly as it ran, with any value changed for that run), `output.txt` (what it printed), `commands.jsonl` (every command it sent, with the gate's answer), `run.h5` (its readings), the figures it left open (matplotlib) and the run's reports. Kelvin also lists the files the script wrote beside itself.
- **Values for one run:** the script's settings are its module constants with a plain value (`VMAX = 5   # top of the sweep, V`) and its `main()`'s defaults. `check_script` lists them, and `params` changes them in the copy that runs, never in your file; `args` gives its command-line arguments. Nobody can type into a script Kelvin runs: `input()` raises an error that says so (an `EOFError`, as before, so a script that catches it still does).
- **What it prints** goes to `output.txt`, the first 20 MB of it; past that the file says how much more there was. A camera's frame recorded with `record()` goes to the run at once, however large (one of 72 MB took 19 s).
- **A port another program has open:** a run that fails because a serial port is held (`could not open port 'COM11': PermissionError(13, 'Access is denied.')`, in its error or its last lines) says which program has it, such as `COM11 is open in CoboltMonitor.exe (process 4242): close it there, then run the script again`, or, where Kelvin can't see it (a program run as administrator), where to look ([instruments.md](instruments.md#connecting-instruments)). An error about a file (a workbook Excel holds: `Permission denied: 'odmr.csv'`) is never put on a port the script also opens.
- **Which scripts:** those in your lab's scripts folders, **Settings → Instruments → Your lab's scripts**: **Add folder…** adds one (so do **Lab** → **Set up…** → **Scripts…** and the first start), **Remove** takes one off. A file name (`sweep.py`) is the file at the top of a folder, else the only one in their sub-folders; when two folders have it at the top, or two sub-folders, give its path. The same folder twice is kept once, and a folder inside one listed is left out, as the outer one covers it. Nothing reached through a link or a junction out of them runs, nor is offered to import.
- **A package, as `python -m` runs it:** code your lab runs as `python -m nvpulse check soc` runs the same way ("run nvpulse check soc"; `run_script` with `module: nvpulse` and `args: [check, soc]`, or the package's folder, or its `__main__.py`). It runs in the folder above the package, first on its `sys.path`, with its package imported first, so its relative imports work. Named by its package or module (`nvpulse`, the package's folder, `nvpulse.tool`), it always runs so. Given by its file's path, a module of a package runs so only when it can't run as a file: its relative imports run as it loads (`from .cli.main import main`), or it is a package's `__main__.py` with one anywhere. Every other script runs as a file, as before: one beside the helpers it imports by name, one written to run both ways (a `try`/`except` that imports by name what the other part imports relatively, or `if __package__:` with an import by name in its `else:`). A module run as `python -m` runs so again from its run or your library, while that still finds the same file. A file run that fails with "attempted relative import", or for want of its own package, says to run it by its module. Its package is the folders above it with an `__init__.py`, inside the scripts folder: a run never starts from above your scripts folders. When a scripts folder is the package itself, Kelvin says to add the folder above it. The card says how it runs (`as python -m nvpulse in …`); Kelvin reads the whole package ahead for it, sub-packages called `lib` or `build` too, so the drive ranges are those any of its commands use; and the next card names the package's files that changed. A module is found at the top of a scripts folder, else in the one sub-folder that holds it; one installed in a Python never runs. A package named like a module Python or Kelvin's stand-in has already (`json`, `serial`) can't run so, and Kelvin says why before anyone is asked.
- **Which Python:** the one set in **Settings → Instruments → Your lab's scripts**, else the first that has everything the script needs: an environment beside your scripts (`.venv`, `venv` or `env`), this computer's Python, then Kelvin's own (which has numpy, pyvisa and pyserial). Python 3.6 or later. **For one run**, the one you name ("run it in the nvpulse environment"; `run_script` with `python`): one of your conda environments, by its name, its folder or its `python.exe`. Kelvin knows them as your conda lists them, and the installs in your own folders; two of one name go by their folders. It runs one as `conda activate` would, its folders first on PATH. Never another program. `check_script` lists them. What a script needs is what it imports, not an import it only tries (in a `try:` whose `except` catches `ImportError`) or one under `if TYPE_CHECKING:`; Kelvin still picks a Python that has those when one does. For a package's module, Kelvin follows the package's modules it imports: what they import as they load counts, not its tests or a module only a function imports. A notebook runs its code cells in order, without its `%` and `!` lines. A MATLAB script doesn't run, but can become a recipe.
- **Scripts from elsewhere, and running one again:** a script you import in the Runs pane may run though it is outside the scripts folders, with the same check and approval. Every script Kelvin runs is kept in your library (`library.json` in the data folder, moved with it) with the values a person changed, the arguments and the Python of its last run, so it runs again as it ran: from the library, or from its run (its `script.py`, when the file has changed since, only while it is exactly the text the run's record fingerprinted) ([portal.md](portal.md#in-the-portal)). A script's card says when its file has changed since its last run, and which Python files beside it (which it may import) have.
- **Kelvin's own scripts:** for work on the instruments a plan can't do (a vendor's protocol, a loop that decides as it goes), Kelvin writes a script of its own and runs it as it runs yours: `save_script` saves it as `kelvin_scripts/<name>.py` in your first scripts folder (in a chat whose folder is a scripts folder, `write_file` into `kelvin_scripts/` too), and `run_script` runs it, every command to a lab instrument through the gate. Its card says plainly that Kelvin wrote it ("Kelvin wrote this script (kelvin_scripts/odmr_check.py, saved 2026-11-15 14:02)") and shows all the code you approve, as it is written: the script's, and that of each module of Kelvin's it imports beside it; once you have approved a run of it, the next card shows what changed in each since that run instead (a run auto mode approved doesn't count). A module beside it that Kelvin didn't write is named, and a file you put in a `kelvin_` folder yourself is yours: no such line. Kelvin never names one `test_*.py`, `*_test.py` or `conftest.py`, which your `pytest` would run. Analysis of runs stays with `run_python`.
- **Who approves a run:** you, on its card, once per run of your own scripts, in auto mode too. In auto mode a run of one of Kelvin's own scripts, exactly as Kelvin saved it (and every Kelvin module it imports), goes without the card as a plan does, when every drive it sets stays within auto's ranges on instruments Kelvin is sure of, it does no card action that drives the sample, nothing Kelvin reads in it reaches an instrument past the gate (a port outside the lab, a maker's library, ctypes, COM, a program, the network, a device file), it puts no code together as it runs, and the chat hasn't read text from outside the lab since you last wrote (a web page, a paper, a file in its folder; a script's output doesn't stop it); the event log and the conversation say it ran in auto mode, and why. It runs **fenced**, as `run_python` does: it writes only in its `kelvin_` folder and its run's folder (on Windows, when both are on a local NTFS drive, at low integrity, so Windows itself refuses its other writes; on a share or a FAT drive the fence alone guards them), imports only Kelvin's modules and its Python's own packages, and starts no program, opens no network connection or device and loads no native code; what the fence refuses ends the run, its drives back to safe, and its next run asks you. Like `run_python`'s sandbox, the fence guards against mistakes, not against code written to get around it ([safety.md](safety.md#auto-mode)). Otherwise its card asks and says why auto mode didn't cover it ([safety.md](safety.md#auto-mode)). `check_script` says which it will be.

## The lab's experiments

A VI translated into Python (**Lab** → **Set up…** → **From your LabVIEW…** → **Translate**, one VI from **Runs** → **Scan** → **Import script or VI…**, or `translate_vi` in a chat) becomes one of the lab's experiments once a person keeps it. It is the lab's, not one person's: everyone who signs in on this Kelvin sees and runs it, in **Sequence** → **＋ Add** → Experiments, and the AI runs it by its name (`run_script(script="iv-scan")`).
- **What it is:** a Python file that reaches the instruments only through Kelvin (`from kelvin import lab`: `lab.set("smu.V", v)`, `lab.get("lockin.X")`), every command through the safety gate. Its actions are its modes (`initialize`, `scan`, …), each a run of its own; its rows are what it records; its live inputs (Break, a set point) are what you change while it runs, in the run's view or by asking the chat (`set_live`).
- **Where it lives:** in Kelvin's own folder, `~/Kelvin/experiments/<name>/v1`, `v2` …: each version written whole and never changed, with where it came from (the VI, its checks, what wasn't translated). A version whose file changes on disk afterwards is no longer approved and never runs; save the change as a new version.
- **Versions:** an edit (the AI's `save_experiment`, or a person's) is a new version, edited from the latest. A person approves it once, having seen what changed: on its first run's card, or with **Approve version** in **Versions**.
- **Running it:** each run asks a person, as a script's does, unless auto mode covers it: an approved version is rehearsed on the simulated lab first and runs without asking when the rehearsal is clean and every drive is low-risk, as a plan ([safety.md](safety.md#auto-mode)). In the queue, its approval is the queue's, and auto mode rehearses it with the queue. Its process reaches nothing past the gate: no programs, native libraries or network, no writing outside its run's folder.

## The queue

Line up scans to run one after another, overnight or while you are away, as in Special Measure's queue. Open **Runs** → **Sequence**, or ask Kelvin ("queue a gate sweep at 2, 5 and 10 K"). An item is a plan, or a step between scans:

```yaml
step: warm to 10 K
set: { tc.T_set: 10 }
stabilize: { read: tc.T, within: 0.02, for: 120, timeout: 7200 }   # wait until it settles
wait: 300                                                          # then wait 5 minutes more
```

An item can also be one of your lab's own scripts, as `run_script` runs it ([Your own scripts](#your-own-scripts)):

```yaml
script: sweep.py                      # in the lab's scripts folders, or one you imported; -m nvpulse: a package
params: { VMAX: 2 }                   # values for its settings, for this run
args: [--fast]
python: nvpulse                       # optional: the Python for this run (one of your conda environments)
version: 20261031-101500-sweep.py     # optional: that run's script.py, as it ran then
```

An item with a `version:` is filed under that run's marks as well as its chat's (both: a run of confidential work stays confidential when another chat runs it again).

- **Building it.** In **Runs** → **Sequence**, **＋ Add** shows what can go in: a click adds it at the end, a drag puts it where you drop it; a **Step** (**Set**, **Wait**, **Settle**) is typed under them, and **Paste a plan** takes any item as written. A block's settings change in place: a script's values, a step's wait and set values. Kelvin adds at a position too, with a note that is kept with its run. Reorder by dragging (or Alt+↑ ↓), copy a block, skip it, or remove it; **Sweep…** adds the ticked blocks again for each value of one setting. **Add to sequence** under a finished run's plan queues that scan again. You can change the queue while it runs; only the running item is fixed. An item can be marked to pause the queue after it (`then_pause`); a scan or script run again from the Runs pane goes to the front, so marked. A step that sets back what a script ran with goes before it, and the script never starts before that step has finished: if the step doesn't finish, or is moved after it or taken out, the script is skipped. That step isn't edited (what it sets back is the run's): to change it, remove it and its script, then use **Run again**.
- **A script item** can't be rehearsed on the simulated lab, so the queue's approval doesn't cover it: it asks you itself as it starts, as `run_script` does (in auto mode one of Kelvin's own runs without asking, fenced, when auto mode covers it, as `run_script`'s run; never one a chat queued after it read text from outside the lab, such as a web page), and the queue's card says so.
- **Checked before anyone is asked.** **Start** (`queue_start`) first checks the first item, a scan, as it will be checked when it starts: the plan, the instruments it uses (for what it needs of them: a reading it doesn't use that fails is only said, [safety.md](safety.md#checked-like-an-experiment-not-tested-like-code)) and its preconditions. One it would refuse doesn't start the queue: the answer says why, and the items wait as they were. A later scan its instruments would refuse now is said with the start, and is checked again when its turn comes. An item reads **Starting** while its own check runs (a script also while its card waits) and **Running** only once it passed; one refused then reads **Failed**, with why, and was never running, and the morning's account lists it as never started.
- **One approval.** **Start** checks every waiting item, then asks you once for every drive range the queue uses. Anything outside what you approved asks again. The approval is of the items as they were when you were asked: one changed since (while the card waited, or while the queue ran), or added since to a start of the whole queue, is checked before it runs, and asks you only for what it drives beyond what you approved; a measurement, or a drive within what you approved, runs without a card, as only driving the sample waits for a person. **The queue never runs an item nobody started:** a start up to an item marked to pause after it (as **Run** and **Run again** start it) runs those items alone, and pauses once they are done, even when the marked one was skipped, taken out or moved; an item waiting after them, or added since, waits for the next start. Asked to (`dry_run`), Kelvin only rehearses the whole queue in order on simulated copies of the lab's instruments, so a step that cools the sample counts for the scans after it, and says how long it takes and what would fail; the queue doesn't start. The rehearsal's instruments take as long as this lab's runs measured (each reading, each ramp step), so it says what the queue's card says ([safety.md](safety.md#the-rules)). The real start's card says when that rehearsal said something would fail.
  - **Over the whole night.** The card covers every value an item sets away from safe, wherever the drive is when the queue starts, and what a plan's `on_abort` sets. An item that switches an output off at its end no longer makes the next one's switching it on a new question at 3 a.m.
  - **Interlocks in queue order.** When an item before it works on an interlock's condition (a cool-down step before a field sweep), that interlock is checked when its drive moves, not at the start, and the card says so. If it still doesn't hold then, the queue pauses there. A queue whose own set points would break an interlock (a warm-up to 15 K before a field sweep, under `T < 10 K`) doesn't start, and says which item ([safety.md](safety.md#the-rules)).
  - **Nobody answering.** A request nobody answers at the computer goes to your phone (see [safety.md](safety.md#watches-and-notifications)) and waits for you there before it is declined.
- **Running.** Items run in the background, one at a time, each scan in its own run folder that records its place in the queue. Chats keep working: readings give the latest values of the instruments the scan uses and read the others, lookups and queue edits go on, and a change to the lab says the queue is busy instead of waiting. A scan's item is filed as it was queued (its chat's project and folder), whichever chat is busy meanwhile. An item of unshared work (a confidential, unpublished or model-limited project's, or an incognito chat's) goes unnamed for other chats wherever the queue is told (its list, the rehearsal and the check before it starts, what holds the lab), and so does what Kelvin is doing for such work; only its own chats and the Sequence pane change its text, and another chat's saved queue leaves it out.
- **Stopping.** **Pause** stops after the item that is running; until then it reads **Pausing…**, and pressed again it takes the pause back, so the queue goes on as it was approved (it never starts anything that was not running, and both presses are logged and told to the chats). A pause that Kelvin, a failure, a guard trip, an item's pause after or a Stop made is never taken back. **Stop** (any of them, also the runs pane's **Stop run** and the phone's) ends that item as well, a step's wait or settle between scans too, and the queue pauses there; a Stop between two items keeps the next one from starting. A failed or declined item pauses the queue too, unless you choose to go on to the next item (the card then says so). A guard trip (a gate's leakage) pauses it whatever you chose: a gate that broke down is never swept again in the night. The pause says why in plain words, and names the alarm that stopped it (an instrument that stopped answering, an output found off). The queue never starts by itself, even after Kelvin restarts.
- **The morning's account.** When the queue ends, Kelvin writes what happened from the record alone: when it ran and how it ended, what was done, what stopped part-way and the points it kept, what stopped with none, what didn't run, and every alarm raised meanwhile (a guard's trip too), cleared or still on, with how often. It goes out with the queue's notice (to your phone, email or webhook), and the queue shows it until it runs again (`queue_show`, kept across a restart).
- **Keeping queues.** **Save as…** keeps the waiting items under a name (`queues/<name>.yaml` in the data folder), and **Load** adds them again. The queue itself is kept in `queue.json`; beside it, `watches.json` keeps your watches and Kelvin's, and `alarms.json` the alarms (every one nobody has said Got it to, and the latest 50 others), so both outlast a restart ([safety.md](safety.md#watches-and-notifications)).

## Your data

Every run is saved as it is measured, with nothing to click, in the folder of the chat that started it (see [Each chat's folder](#each-chats-folder)). It gets its own folder there, named by date, time and plan, such as `20261018-015328-gate_sweep/` (a plan's name longer than 40 characters is cut, with a short code of the whole, so a folder fits in Windows' 260-character paths), which holds:
- `run.h5`: the run's data, in one HDF5 file. It holds every point, trace and camera frame, every instrument setting at the start and at the end, the plan as it ran, the automatic fits, and a short card saying what the run is.
- `report.pdf` and `report.pptx`: the scan report, written as soon as the run ends (see [Reports](#reports)).

**Nothing measured is lost when a run is cut short.**
- **While a plan runs,** each point goes into the run's record, `record.bin`, the moment it is measured. It is written at once with a checksum, and forced to disk at least once a second.
- **When the run ends,** done or stopped, Kelvin writes `run.h5` from the record, checks it, and removes the record.
- **If Kelvin or the computer stops in the middle of a run** (a crash, a power cut), the record keeps every point up to then. At most the point being measured is lost, or after a power cut the last second or so. A point cut off halfway is recognised and left out, so the rest always reads.
- **The next time Kelvin starts,** it keeps such a run as `run.h5` with the status **interrupted** and the reason. A run that another Kelvin is still measuring is left alone.

**Opening `run.h5`.** Any HDF5 reader opens it:
- **Python:** `h5py.File("run.h5")["points/smu.V"][()]`
- **MATLAB:** `h5read("run.h5", "/points/smu.V")`
- **Others:** Igor Pro (HDF5 Browser), Origin (Import → HDF5), HDFView, Julia or R.

```
run.h5
  (attributes)    the run: run_id, plan, status, started, finished, points, project, device...; meta_json has all of it
  plan            the plan as it ran (YAML text)
  points/<key>    one column per scalar: i, t, each swept axis and each reading; attributes unit, role, quantity
                  (a / in a key is written %2F, a % %25, with the key itself in the attribute key; a reading that is
                  a list of names or of lists is JSON text, attribute type json)
  traces/<key>    one row per point (NaN-padded); <key>.x holds each point's x values, <key>.axis its start and stop
  frames/<key>    camera frames, points × rows × columns, compressed
  conditions/     start and end: every instrument setting (JSON text)
  analysis        the automatic fits and assessment (JSON text)
  card            the run in brief: what Kelvin's AI reads first (JSON text)
  fits/<name>     each fit kept with fit_run: model, parameters, errors, chi-squared and how it was asked for
                  as attributes; its covariance, and x, y, fit and residuals at every point it used
```

**Every run in one catalog.** `catalog.sqlite` in the data folder lists every run:
- what it swept and measured, with units, ranges and the physical quantity (voltage, temperature, magnetic field...);
- the conditions it was measured in;
- its fitted results.

Kelvin keeps it up to date by itself. It lets the AI answer questions across all your runs, such as "every field sweep on D3 below 2 K last month", without opening each one. Any SQLite tool opens it too. It is only an index: the runs stay the record, and if `catalog.sqlite` is deleted, Kelvin builds it again.

**Asking about your data in a chat.** Kelvin's AI finds runs (`find_runs`, or `query_runs` for anything its filters can't ask), reads a run's card (`describe_run`) and where it came from (`run_provenance`), and reads or computes numbers (`get_run_data`, `compute`):
- **Selecting points:** both reading tools take a condition, `where: smu.V > 1 and tc.T < 5`.
- **`compute` works without writing code:** `lockin.X / smu.I` (a resistance), `deriv(lockin.X, smu.V)`, `mean(smu.I)`. It only does arithmetic on the run's columns.
- **Unshared work stays inside it.** The runs of a confidential, unpublished or model-limited project, of an incognito chat, or of a chat that keeps such a project's marks, are seen only from inside: by the chat that ran them and the chats of their project, with a model the project's rules allow (for confidential work, never one through the Kelvin hub). Other chats, a second opinion or a Compare lane with another model, and agents over MCP don't see them in any of these tools (`list_runs`, `find_runs`, `query_runs`, `describe_run`, `get_run_data`, `compute`, `run_provenance`, `activity`, `recent_events`, plots, fits and reports), nor their part of the lab record (a person's answer to one of its cards too); they are told how many runs they don't see. Each run keeps the chat that started it and the rules it ran under, so lifting a project's rules later doesn't open its earlier runs to a model they excluded.

**Where a run came from, and who did what.** Kelvin's AI reads these rather than guessing:
- **`run_provenance`:** the plan as it ran; who started it and when (this computer's clock, never a rehearsal's); every setting at the start and the end, with what the plan left changed or couldn't read; the measurement chain; each approval it needed and who gave it (their account, and portal or phone); and the stops, trips and alarms while it ran.
- **`activity`:** the lab record between two times (a date, a time, today, or "2h" ago), each line with who: a signed-in person and where they answered, Kelvin's AI, a queue or a plan. It reads the lab's instrument log, everyone's, where there is one.

**A device's measurement chain** says what sits between the instruments and the sample, so a run says it whatever changes later:
```yaml
excitation: {source: iac.amplitude, form: peak}   # a 6221's AC amplitude is its peak; a lock-in's sine out is rms
readings: {li_xx.X: {gain: 100, name: R_xx}}       # a preamplifier's gain before the instrument
notes: 10 MOhm bias resistor on the sine out       # or series_resistor: 10e6 under excitation
```
- **Kept** in the data folder (`chains.json`), per device, or for the setup itself (`setup`), which a device without one of its own uses. Kelvin records it when a person says how the sample is wired (`measurement_chain`), and never assumes peak or rms.
- **Stamped into every run** of the device (its record in `run.h5`), with the excitation worked out from the run's own setting: 50 nA peak is 35.4 nA rms. A run that sweeps the excitation itself (a linearity check) gives each point its own current.
- **Its own work's.** The chain of a device of confidential (or other unshared) work is read in that project's chats only: other chats' briefs and `shared_memory` leave it out.
- **Reports plot the named readings as the sample's resistance** (V / gain / I_rms, in ohms), saying how in the caption.

### Fits, figures, files and Python

Kelvin's AI analyses with its own tools rather than handing you a script to run. None of them waits for the lab, so they work while a run is going.

- **Fits (`fit_run`).** Kelvin's models, or your own expression in `x` (`a*exp(-x/tau) + c`: every other name is a parameter, and the run's columns may appear too), fitted with weights (`sigma`: a column, an expression or one number), a window (`where`, `x_range`), starting values, bounds and parameters held fixed (`fix`). The answer gives each parameter with its error, chi-squared and its reduced value, R², warnings (no convergence, a parameter at its bound, parameters the data can't tell apart, residuals that run in long stretches, a line narrower than two steps, an oscillation faster than the points follow, a center outside them), and a picture of the fit with its residuals. It says when a fit found nothing: compared with a flat line (an F test, counting the places a peak or a frequency could have been), one that noise alone would match more often than 1 time in 1000 is "not significant". A fit that did not converge, whose parameters the data can't tell apart, that fits worse than a flat line, or that leaves what it is for undetermined (a width, a time, a center: "fr = 4 ± 77642376 GHz"; a line narrower than the step between points, which follows a single one) starts with FAILED. The fit is kept in the run's `run.h5` under `fits/<name>`, with its covariance, its residuals and who kept it and when, and the run's reports show it ([kept and accepted fits](#kept-and-accepted-fits)); fitting again under the same name replaces it. A failed fit is kept only with `keep: true`, marked failed in run.h5, the report and `plot_runs`. Kelvin's models:
  - peaks and decays: `linear`, `lorentzian`, `gaussian`, `double_lorentzian`, `exponential`, `stretched_exponential`, `biexponential`, `damped_cosine` (Rabi and Ramsey; its envelope's power `n` is held at 1 unless you free it; 2 is Gaussian). `double_lorentzian`'s two lines start with the sign of the curve's largest feature, at its two features or at the one split in two, so a doublet of dips is fitted as two dips without bounds;
  - `exp_irf` and `biexp_irf`: decays starting at `t0`, convolved with a Gaussian instrument response of FWHM `irf` (pump-probe, time-resolved photoluminescence);
  - `resonator`: a notch-type resonator's S21 with the cable delay, after Probst et al., Rev. Sci. Instrum. 86, 024706 (2015): `fr`, the loaded `Ql`, `|Qc|`, the mismatch angle `phi`, and from them `Qi`. Give the phase (`phase`, in degrees or radians) with the magnitude (dB or linear) for the full circle fit; with the magnitude alone, the delay drops out;
  - `graphene`: R against gate voltage, with the contact resistance, mobility, residual (puddle) density and the Dirac point; give the gate's capacitance per area `C_g` and the channel's length/width `aspect` with `fix`;
  - `hall`: the Hall resistance against field: the sheet density n = 1/(e·|R_H|), electrons or holes, and with `fix: {rho_xx: ...}` the Hall mobility. Only from an R_H that is significant by the fit's own test (the one that says "not significant"), with y a resistance (Ω, kΩ...) and x a field (T, mT, G): volts, or an R_H consistent with 0, give no density and say why;
  - `gl_hc2` and `whh_hc2`: the upper critical field against temperature (Ginzburg-Landau's parabola; Werthamer-Helfand-Hohenberg, dirty limit), with Bc2(0) and the coherence length. Numbers gathered from several runs can be fitted directly (`x_values`, `y_values`).
- **Figures (`plot_runs`).** Curves from one run or several, overlaid: any column or expression (`lockin.X / 1e-6`) in the unit you ask for (`µV`, or an expression's own unit, `Ω`), one curve per value of an outer axis (`group`), error bars, a kept fit drawn dashed, log axes and ranges; a value over two swept axes as a heat map. A repeated sweep is drawn without the stroke back to its start. The figure comes back into the chat with its numbers in words, and is saved in the data folder's `figures/` as PNG, and as SVG and PDF when asked.
- **Files (`export_run`, and the Runs pane's CSV, Excel and NumPy).** Written by Kelvin's code, never copied through the chat, every digit kept: `data.csv` (one row per point, units in the header) and a CSV for each trace (one line per sample), an Excel workbook (`data.xlsx`: the points, each trace and the run on sheets; Kelvin needs no Excel to write it) or a NumPy file (`data.npz`: every column, trace and camera frame as arrays; `numpy.load` reads it). They go in the run's folder. Every run gets `data.csv` and its traces' CSVs when it ends; the **CSV**, **Excel** and **NumPy** buttons on a run's tab in the Runs pane give any of the three (`/api/runs/<id>/export?format=csv|xlsx|npz`).
- **Python (`run_python`).** For what these can't do, Kelvin runs Python on the runs it names, in a process of its own: NumPy and h5py, and SciPy, lmfit and Matplotlib when they are installed in Kelvin's Python (the Kelvin app brings none of the three; the answer says what is there). In the code, `runs[<id>]` (or `run`) gives a run's columns and traces, units, meta and kept fits, and `plot(...)` draws a figure without Matplotlib. What it prints and the pictures it saves come back; its files stay in its own folder, the data folder's `python/<date-time>/`. A table it saved there becomes a run with `import_data`, marked computed, never measured ([Data from other programs](#data-from-other-programs)).
  - **What the sandbox stops.** It writes only in its own folder: a run's files, Kelvin's settings and everything else are refused, and h5py opens a run's `run.h5` read-only. It reads only its folder, the runs it was given and Python's own files. It has no network, and cannot start programs, load native libraries (ctypes), touch the registry or import instrument packages (pyvisa, serial, usb...), so it never reaches an instrument or the lab. It runs without Kelvin's API keys or sign-ins. It stops at its time limit (60 s unless asked, at most 10 min), at Stop, and when the AI's call is cancelled. On Windows it gets at most 4 GB of memory and cannot start another process.
  - **What it doesn't stop.** These guards work inside Python, in the same process as the code. Python's documentation says such audit hooks are not a sandbox: code written on purpose to get around them can, and the process runs as you, with your files' permissions. They keep honest code, and code an AI was talked into by text it read, away from the instruments, the lab's records and Kelvin's settings; they are no wall against a determined attacker. Within its time limit it may keep a processor busy (at low priority).

**Runs saved by Kelvin 0.3.19 or earlier** (`data.jsonl`, `meta.json`, `plan.yaml`, `data.csv`...). At its first start after the update, Kelvin writes each one as `run.h5` and moves its old files into `legacy/` in the run's folder. Nothing is deleted.

Next to the run folders sit `events.jsonl`, your record of every command, reading, approval, refusal and alarm with who did it (for an approval or a Stop: the person's account, where they answered and when), and `reports/`. Each person has their own (see [Signing in](portal.md#signing-in)); the lab's instrument log, `~/Kelvin/instrument-log.jsonl`, has everyone's, each with their name.

**When you uninstall Kelvin:** the Windows uninstaller deletes Kelvin's own data and keeps your measurements.
- **Deleted:** settings and API keys, the ChatGPT sign-ins (revoked with OpenAI first), the accounts, chats, projects and memory, the lab owner's PIN and the lab's roles, the lab config and its history, your instrument cards, the instrument folders with their manuals, the manuals Kelvin kept, what it installed for instruments (its environments in `~/Kelvin/env`, and uv and their Pythons in `~/Kelvin/tools`), the log and the window's cache. Everyone's.
- **Kept:** every run folder, `events.jsonl` and `reports/`, in `~/Kelvin/virtual-lab` (where an older Kelvin kept them), in each lab's `~/Kelvin/labs/<lab>`, in each person's `~/Kelvin/users/<name>/data` and in any data folder someone chose; and the lab's instrument log. A note in `~/Kelvin`, "About this folder.txt", says what is there. Installing Kelvin again shows those runs again.
- **Only Kelvin's own items are deleted, by name.** Any other file you put in `~/Kelvin` stays.
- **Kelvin must be closed:** the uninstaller waits until it is.
- **On a Mac or from source:** run `/Applications/Kelvin.app/Contents/MacOS/Kelvin --remove-data` (from source: `python -m labharness.desktop --remove-data`) for the same clean-up, then delete the app.

**Choosing the data folder:** these live in your own folder, `~/Kelvin/users/<you>/data` (for the first account, `~/Kelvin/virtual-lab`, where they were before accounts), until you choose another folder under **Settings → Data folder**. A lab server or a synced drive works:
- **Without accounts** (`--no-accounts`), each lab keeps its own folder, `~/Kelvin/labs/<the lab's name>`. Switching labs switches folders, and nothing moves: the other folder's runs are still found by their ids, and its reports by their names. A lab that measured into `virtual-lab` with an older Kelvin keeps using it. `~/Kelvin/lab-folders.json` records each lab's folder, by its config file, so a renamed lab keeps its own. To move one by hand: close Kelvin, move the folder, and change its line in `lab-folders.json` (or choose the new place under Settings → Data folder, with **Move what is saved now**).
- **Use this folder** switches at once. Kelvin checks first that it can write there. **Choose…** opens the computer's folder picker in the Kelvin app, and Kelvin's folder browser in a browser ([Choosing a folder](portal.md#in-the-portal)).
- **Move what is saved now** takes along what Kelvin keeps there: the runs, reports, record, notebook, samples with their pictures, saved sequences and queues, figures, measurement chains, your Home and library (runs in chats' own folders stay there, and Kelvin keeps finding them). The sample in the setup goes with it either way, so its protection holds after a restart. Nothing there is overwritten: what the new folder has already stays, and what it would replace stays where it was; Kelvin lists both. Onto another drive each run is copied, checked against its seal, and only then deleted here; one that can't be moved stays here whole, is listed, and is still found by its id.
- **If the folder can't be written to when you sign in** (a network drive that is offline, say), Kelvin saves to your own folder meanwhile and tells you in Settings.
- **What stays in `~/Kelvin`:** chats, settings, API keys and instrument folders.
- **From a terminal:** `kelvin --data-dir <folder>` overrides the setting, for one person without sign-in.

### Kept and accepted fits

A run's fits after it was measured are of two kinds, and its reports show both.
- **Kept** (`fit_run`, or **Keep fit** in the iPhone app's Analyze): each fit is kept with the run in its `run.h5` (`fits/<name>`; `keep: false` only looks; a failed fit only with `keep: true`, marked failed), with the model and how it was asked for (window, weights, start and held values, a trace's row; from the pane also the steps that made its data, its notes, such as a resonance in dB fitted on linear power, and Kelvin's version), its values with their errors, the covariance and residuals, and who kept it and when: the agent, for the person signed in when people sign in, or the person who kept it in the pane. A run keeps as many as are made; fitting again under a name replaces that one. The run's reports draw each (its points with the model dashed) beside its values, newest first, saying who kept it and when; past four, the rest are listed by name. The run's scan report is written again when one is kept.
- **Accepted** (`analyze_run` with `accept`, once the person agrees the fit is right): the re-analysis becomes the run's own result for that column, in place of the automatic one. The run's plots and results table show it, marked "accepted by ... on ..." with its window and reduced chi-squared, and the device and master reports follow it across runs (trends, key results).

A kept fit leaves the run's result as it was. To make a fit the result, re-analyse the run with the model you chose and accept that.

### Data from other programs

Data that Kelvin didn't measure can become runs, so Kelvin's tools work on them: its card, its numbers, `compute`, `look_at`, `plot_runs`, `fit_run`, `run_python` and reports. In a chat: "compare the two PL spectra in C:\Data\PL", "import these files", or attach the file with the paperclip.

| What | Read as |
|---|---|
| **Tables:** CSV, TSV, text | The row just above the numbers names the columns, after any lines of settings an instrument writes first. `Wavelength (nm)`, `I [nA]`, `time/s` or a row of units under the names, such as `(sec)`, give the units. Dates and times become seconds from the first, and the note says when that was: a date and a time of day in columns of their own (`Date,Time`, a Bluefors log) are one time, while an elapsed time beside a date (`36:00:00`) stays a column of its own; a time with its UTC offset (`2026-10-25T02:00:00+01:00`, `Z`) is taken at it, so a log across a change of daylight saving runs on; a date that could be day or month first is read month first, and the note says that's a guess, unless the clock says day first (a row a minute on across midnight read day first, a month on read month first). A decimal comma is read. Text columns are left out, and rows whose x isn't a number are skipped; the notes say so. A long table of a 2-D scan (`gate, field, R` with the gate held while the field runs) becomes a 2-D run, which `look_at` shows as a map. |
| **Excel** (.xlsx) | The first sheet with numbers, read as a table. Kelvin needs no Excel. An old .xls: save it as .xlsx or CSV first. |
| **Arbin** CSV or Excel export (MITS Pro, MITS 7 and 8) | On the test time. An Excel export's Channel sheets are read one after another. Arbin's own .res database isn't read: export the test as Excel or CSV. |
| **BioLogic** EC-Lab .mpt (text) | A voltammogram on its potential (Ewe), an impedance spectrum on its frequency, anything else on time. `-Im(Z)` is `minus_im_z`, `|Z|` `abs_z`, `<I>` `i_mean`. The note gives the technique, the start, and the electrode's area and active mass. |
| **BioLogic** EC-Lab .mpr (binary) | Only when Kelvin is sure of its layout. BioLogic doesn't publish it, so Kelvin reads the column types the open-source reader galvani lists. It checks that the points fill the file exactly and that time runs forward. Otherwise it refuses, with a word to export .mpt from EC-Lab, rather than read numbers that may be shifted. |
| **Gamry** .dta | A voltammogram's cycles one after another (column `curve`), on its potential; an impedance spectrum on its frequency; anything else on time. The open-circuit stretch before a measurement is left out, and said. |
| **LabVIEW** measurement files (.lvm) | As NI documents them: on the X column (or, with none, `X0` and `Delta_X` from the header), each channel with its unit (`Volts` is V). An absolute time (`Time_Pref Absolute`) becomes seconds from the first point, and the note says when that was. A decimal comma and comma-separated files are read. Segments with the same channels follow one another (column `segment`); the comment column is left out. A file written without headers is read as a table. So an old LabVIEW run sits beside the same scan run by Kelvin ([portal.md](portal.md#from-labview)). |
| **TDMS** (.tdms), from LabVIEW and NI's programs | Read with npTDMS, an open-source reader Kelvin installs on this computer the first time one is imported (it isn't part of the app). The group with the most values: its channels side by side, with their units (`unit_string`). x is a channel named as time or the sweep's axis (`Time`, `Time (s)`, `X`), else a waveform's own time (its start and step), else the first channel. Times become seconds from the first. Other groups, channels of another length and text channels are left out, and the notes say so. |
| **LightField** .spe and its long CSV | Each frame's rows summed per column, frames averaged, the wavelengths from the file's calibration. |
| **MATLAB** .mat (versions 5 to 7; 7.3 with h5py, which the app brings) | Kelvin reads them itself: MATLAB needn't be installed. Function handles keep their text (`@(x)smset('Vg',0)`); newer objects (a table, a datetime, a fit) are named, never decoded. A damaged file, or one that would unpack past Kelvin's limits, is refused, and the message says why. |
| **Special Measure** runs (`NNN_name.mat`, as `smrun` saves them) | On the run's scan. x is the inner loop's first set channel, with each loop's values as `smrun` makes them: from `rng` and `npoints`, or each set channel's own `setchanranges`. The next loop out is a 2-D scan's slow axis, so `look_at` shows a map; further loops are columns. Each channel read is a column, and so is each channel set together with x. A channel read once per line (in the outer loop) repeats on each row of its line. A picture at each point becomes camera frames; other arrays are left out. Points never measured (a run stopped early) are left out. The notes give the run's number, when MATLAB saved it, the loops' waits, the scan's constants and the snapshot (`configch`); the scan's comments stay in the file. A run that never ended has no data: the message names its temporary copy (`NNN_name-tempN.mat~`), which imports as it is. A saved scan (`smscan`) isn't a run. |
| **Other .mat files** | Their numeric variables, as a .npz's arrays: vectors of one length side by side, a matrix as a table or a picture, a stack of frames (`rows x columns x frames`, as MATLAB holds one) as camera frames. Text, cells and structs are left out. |
| **NumPy** .npy, .npz | 1-D: a column. 2-D and narrow: a table, with x its first column when that runs one way. 2-D and wide: a camera frame. 3-D: a stack of frames. A record array: its named fields. A .npz: its 1-D arrays of one length side by side. Arrays of Python objects are never loaded. |
| **TIFF** (.tif, .tiff, BigTIFF too) | A camera frame, or a stack of them: a point per frame, kept as a camera's frames are. A stack also gets each frame's mean and maximum. `look_at` shows the last frame, or any by its number (`frame: 3`, from 0); `run_python` reads them all from run.h5's `/frames/`. Read: 8 to 64-bit gray or RGB, in strips or tiles, uncompressed, LZW, Deflate or PackBits. JPEG-compressed TIFFs are refused, so save them another way. |

- **Several files at once** go side by side into one run when they share their x values, so `compute` can normalise or subtract them: `f_004_sample.counts - f_003_silicon.counts`.
- **A folder** stands for the data files in it (at most 20): "import C:\Data\PL". Data you put in your data folder's `runs` folder, outside Kelvin's own runs there, can be imported too; Kelvin's runs and records there can't ([safety.md](safety.md)).
- **Attached in a chat:** a data file you attach becomes a run as you attach it, filed with the chat's runs (in its folder, if it has one), even while a run holds the lab: an import touches no instrument. The chip under your message says how many points or frames it has, and the AI is told the run's id and columns. A file Kelvin can't read is refused at once, saying why. Attachments go up to 40 MB; for a bigger file, give Kelvin its full path.
- **Fits:** the automatic fits run on tables and spectra. They don't run on electrochemistry, a cycler's record or frames: they are made for Kelvin's own sweeps, and on such data they mislead (a voltammogram's set point "linear in its potential"). Use `fit_run` with the model you choose.
- **Only numbers are read.** The AI gets names only as column names (letters, digits and _) and units only when they are a unit's few characters. A maker's settings reach it only in Kelvin's own words: the technique, the start, an area. Comments, sample notes and text columns stay in the file. The run is kept like any other, marked as imported, with the files it came from.
- **What `run_python` worked out.** A table `run_python` saved in its own folder (the data folder's `python/<date-time>/`) can be imported too, and only that of the data folder: never what Kelvin wrote there itself (the code, its job, the snapshots of runs still being measured). Kelvin goes by its own record of that call (the runs the code read, and its code's SHA-256 before it ran), never by the folder, which the code could rewrite: only a chat that may see every run the code read imports it, and never when its `code.py` isn't the code that ran. The run is marked **computed by run_python, not measured**: its card (`lab`), `find_runs` and its reports say so, and its first warning says which runs the code read, or that it read none, so its numbers are what the code wrote. The code that made it is kept beside it (`made_by.py`, with its SHA-256 in the record, and the runs it read). Readings taken over time belong in a plan with `time: {every, for}`, which Kelvin measures as a run.

### Each chat's folder

Each chat saves its runs in a folder you choose, so you always know where its data are.
- **Where it shows:** the folder button under the message box, at the left, as in code editors: it reads **Data folder**, or the name of the folder you chose. Click it for the whole path; **Recent folders**: **Data folder** and the folders you chose lately, a dot on the one in use; **Choose folder…** and **Open folder**.
- **Choosing:** **New chat** asks for the folder first, and **Choose folder…** changes it for a chat you are in: with the computer's folder picker in the Kelvin app, with Kelvin's folder browser in a browser, where you go to the folder or type its path ([Choosing a folder](portal.md#in-the-portal)); a new folder's path is taken with **Use it anyway**. A recent folder is one click. Kelvin checks that it can write there, and makes the folder if it is new. A folder change applies from the next message.
- **A new chat** starts in the folder you last chose (in a project, the one its chats last chose). Settings → **Data & reports** → **Ask for a folder when I start a new chat** turns the picker off for new chats.
- **Without a folder of its own** (and from other AI apps through MCP), a chat's runs go to the data folder's `runs/`.
- **Queued runs** go to the folder of the chat that queued them.
- **Kelvin reads the files in it:** PDFs, text and CSV files, and pictures in the chat's folder and its subfolders, never outside it (see [Files in the chat's folder](portal.md#in-the-portal)).
- **Kelvin finds every run wherever it is:** the catalog, reports and Kelvin's tools look in the data folder and in every chat's folder (`folders.json` in the data folder lists them). When a run ends, Kelvin says its whole path. Your other files in a chat's folder are left alone.
- **A folder that can't be written when a run starts** (a drive that is away, say): the run is saved in the data folder instead, and Kelvin says so.
- **Only a person** changes a chat's folder.

## Reports

Kelvin keeps three kinds of report up to date by itself, following **project → device (sample) → scan**. Each is a PDF and a PowerPoint deck with the same numbered sections every time, so you always find things in the same place. They are built from what Kelvin already keeps (run folders, the lab record, the project's notes and reading list), with no model call, so they never touch an instrument and can be written while a plan runs.

| Report | Covers | Sections |
|---|---|---|
| **Scan report** | one run | One page: Result (Kelvin's assessment, plots with fits, fitted values with uncertainties, any issue) · Conditions (what was swept, set and measured; the plan's instruments' other settings as found; drives elsewhere away from safe; what was left changed) · Approvals and alarms. A last line names the file with the rest: `run.h5`. |
| **Device report** | one sample, all its scans | 1 The device (material, geometry, contacts) · 2 Mount history · 3 Results by measurement · 4 Trends across repeated scans · 5 Ranges explored · 6 Problems · 7 Scan index |
| **Master report** | the whole project | 1 Summary · 2 Goals and decisions (project notes) · 3 Devices compared · 4 Main results and figures · 5 Timeline · 6 Open questions and issues · 7 References · 8 Index |

A section with nothing to show yet still appears, with a line saying so.

**Where they go:**

```
<data folder>/
  runs/<run_id>/report.pdf, report.pptx    each scan's report, next to its data (run.h5)
  reports/
    <project>/
      <project>_master.pdf / .pptx          the master report, always the latest
      devices/<device>.pdf / .pptx          one per sample, always the latest
      history/2026-10-19_master.pdf         a dated copy for each day it changed
      index.csv                             every scan: date, device, measurement, status, key result, folder
    queues/                                 a report of each queue's runs
    custom/                                 reports you ask for
```

Work outside every project goes to a **General** project.

**When they are written:**
- **Scan report:** as soon as the run finishes or is stopped.
- **Device and master reports:** a little after each scan of that device or project (about 20 s, so a queue of quick scans rewrites them once). **Update now** in **Reports** or in **Project settings** rewrites them at once.

**Devices.** A device is a sample you measure, such as Hall bar D3 or an NV diamond.
- **The list:** each project has one, in **Project settings → Devices** (name, material, description). Retire a device you no longer measure.
- **Mounting:** in the Lab panel, **Sample** shows which device is in the setup now. Choose another when you change samples (the change goes into the lab record), or use **New device…**. Kelvin can do the same when you tell it in a chat ("I just mounted D3").
- **Which device a scan belongs to:** every scan records its device and project. With nothing mounted, a scan belongs to the project of the chat that started it. A plan can name another device on the same chip with `device: D4`.
- **Unshared work stays apart:** a chat's scan never goes under the mounted sample of another project when either is unshared work (confidential, unpublished or model-limited), nor when an incognito chat starts it: it goes to its own chat's project (an incognito chat's to none), without the sample, and the chat is told (for a queued scan, on its line in the queue). Work outside every chat (the Queue pane's, an agent's over MCP) goes under the mounted sample, and keeps its project's marks: a confidential sample's scan is that project's unshared work.

**The master report's opening.** By default it is a summary of the data: how many scans, on which devices, and the latest result. Write your own in **Project settings → Master report**, or press **Write the opening with Kelvin**. Kelvin writes it from the project's scans and notes, if the project's rules allow your model. Kelvin uses that opening until you change it, then the summary of the data follows.

**Reports of runs you choose.** For a different selection or your own words:
- **In a chat:** "make a report of today's runs for my advisor". Kelvin's `make_report` covers the runs started in this conversation, or in all of the project's conversations, unless you name runs, a day, or the last N. Another project's or chat's unshared work is left out, and the answer says how many runs. It also rewrites a master or device report on request (`kind` project or device).
- **The length you ask for:** "one page" (`pages: 1`) gives one page: the report leaves out detail, least needed first (the plans, the conditions tables and the lab log, then all but each run's result and first plot, then the runs as a table), and says it was shortened; each run's own report keeps the rest. A deck keeps the summary and each run's result slide.
- **Text the PDF can't show:** the PDF uses the standard fonts (Times), which have no Chinese, Cyrillic or emoji and little Greek: such characters print as "?". The PDF says so on its first page, and `make_report`'s answer names them; the PowerPoint deck shows them.
- **Fits:** a run's report shows its accepted fit as its result, and the other fits kept with it, each with who kept or accepted it and when ([kept and accepted fits](#kept-and-accepted-fits)).
- **In the Runs pane:** **Report…** opens the library of every report above, and below it makes a report of this run, the project's or chat's runs, today's runs, or the last five. Today's runs and the last five are those the chat you are in may see: another project's or chat's unshared work is left out, and the dialog says how many runs. These go to `reports/custom/`. In a wide window the library is at the left and the new report at the right.

**Settings → Reports** chooses PDF, PowerPoint or both (the default), or **Only when I ask**, and which of the three kinds Kelvin keeps up to date. The data (`run.h5`) is always written. A report that can't be written never fails the run; the lab record notes it.

Slides are 16:9; the plots are native shapes and the results native tables, so you can edit them in PowerPoint, Keynote or Google Slides. Neither format needs extra software to write. Characters that the standard PDF fonts can't show are spelled out (Ω becomes "Ohm").

### A record for your lab notebook (ELN)

A run's or a day's record as Markdown, with its plots as PNG files beside it, to paste or upload into an electronic lab notebook (eLabFTW, LabArchives, Benchling, OneNote, Obsidian...). Like the reports, it is written by Kelvin's code from what Kelvin keeps, never retyped by a model, so every number is the run's own.
- **What a run's record holds:** when it ran, its duration, points and status, who started it and the run folder; what it set, swept and measured; each instrument's values at the start, and what was away from safe; **each instrument's calibration in force when it started** (and whether it was out of date then, see [Calibration](portal.md#calibration)); the plots with their numbers in words, the results with their fits, the assessment, its issues and the next step; the approvals and alarms with who answered and when; what it left changed; and the plan.
- **A day's record** has that day's runs (the latest 40) and the day's lab record: approvals and declines, runs, stops, alarms, calibrations recorded and changes to the lab, as `events.jsonl` keeps them. Every command is still in `events.jsonl`.
- **Where to get it:** on a run's tab in the Runs pane, **Lab notebook** beside the data's **CSV**, **Excel** and **NumPy**; for a day, the download button in the Analysis pane's **Notebook**, on that day. Each downloads a .zip (the Markdown and its `figures/`). In a chat: "put today's runs in my lab notebook" (`export_eln`: runs by id, a day, or the last N).
- **A day's record follows the chat it is made from:** another project's or chat's unshared work is left out, its runs and its part of the lab record, and the record says how many runs it left out. Download a confidential project's day from one of its chats.
- **A copy stays** in the data folder's `eln/<name>/` (`<name>.md` and `figures/`), and making one is in the lab record.

## The lab notebook

Kelvin keeps its records as an electronic lab notebook and a sample register do (ELN and LIMS practice), and as an AI lab assistant should: its own code keeps every record, the chat's model records what only the conversation knows, and a notebook subagent drafts entries from the record. Nothing here slows a measurement: between two points the only thing added is a hash of each record line (about 1 µs).

- **Sealed runs.** When a run is kept, Kelvin writes run.h5's SHA-256 into `run.h5.sha256` beside it (`sha256sum -c run.h5.sha256` checks it) and into the lab record with the run's end, and marks both read-only. run.h5 never changes again: a fit kept or a re-analysis goes into `derived.h5` beside it, which names the run's uuid and run.h5's SHA-256. Runs kept before seals are sealed the first time Kelvin tidies, and the record says they were sealed late.
- **A chained record.** Each line of `events.jsonl`, the lab's `instrument-log.jsonl`, the config history's `audit.jsonl`, each run's `notes.jsonl` and the notebook's `entries.jsonl` keeps the SHA-256 of the line before it (`prev`). Ask Kelvin to check the records (`verify_records`): it says where a line was changed or taken out, which run changed since it was sealed, which changed together with its seal file, which lost its seal file, and which run the record sealed is gone. Where your record ended is also kept in Kelvin's own folder each time a run is sealed or an entry kept, so a record cut short afterwards is found too. A notebook entry whose text was changed in the file afterwards shows as **Changed since it was kept**, never as signed.
- **Who did what.** Every event Kelvin's AI causes keeps the model and the chat (`ai`), and so does every run it starts, fit it keeps and figure it saves.
- **Steps by hand and notes on runs.** Tell Kelvin in a chat what you did or saw at the bench (`record_step`: the sample, values, when, a procedure step, a deviation) and how you judge a run (`annotate`: a flag bad, check or key, tags, a comment). A note is never changed: a correction names the note it corrects.
- **Samples.** `update_sample` keeps what a sample is, what it was made from, its source, state and location; `sample_history` is its page and timeline, with the cool-downs its runs' temperatures show, and its latest pictures. **Pictures:** attach a photo or micrograph in a chat and say which sample it shows (`keep_sample_picture`), or use the picture button on a device's row in **Project settings**. Each is kept as given, read-only, by its SHA-256, with its caption; none is ever changed or removed, and Verify checks them. PNG, JPEG, GIF and WebP are shown; TIFF and BMP are kept and listed.
- **Procedures.** `save_procedure` keeps an SOP by version, each under its own name in any language (`冷却` and `栅极扫描` are two procedures, not versions of one); `run_procedure_step` runs Kelvin's steps with the procedure in the run and your changes kept as deviations; `procedure_status` says where a sample is.
- **Entries.** In the Analysis pane's **Notebook** (**Analysis** | **Notebook** at its top): a day's entries, Kelvin's (with its model) and people's, each with its number check (every number in it is checked against the records it cites), its runs, **Edit**, **Sign** and **Witness**; **Draft** asks the notebook subagent for the day's entry; **+** writes one; the reports made that day are under the entries. Only a signed-in person signs, the version the page shows (one written since is refused: read it, then sign); a witness is someone other than who wrote or signed it; a version after a signed one is an amendment, which only a person writes. An entry of unshared work keeps its marks on every later version.
- **Figures from raw data.** Every figure Kelvin saves has a record beside it (`figures/<name>.json`: its runs by uuid and seal, how it was asked for), and its PNG carries the record's id. `rebuild_figure` draws it again from the raw data, after checking each run's seal.
- **For other programs and repositories.** run.h5 also carries NeXus's view (`/entry`, linked to Kelvin's own data, nothing copied), so h5web, silx, NeXpy and NOMAD open it. `export_crate` writes a zipped RO-Crate (runs with their seals, figures, entries, samples, procedure versions, described in `ro-crate-metadata.json`) into the data folder's `exports/`, for Zenodo, an institutional repository or another ELN: nothing leaves the computer until you send it.
- **A second copy.** **Settings → Data & reports → Back up** copies the records into a folder you choose (a NAS, a OneDrive folder, a second disk), under `Kelvin backup/<lab>`: runs as they were sealed, each run.h5 checked against its seal once copied, the lab's instrument log, config history and procedures, and under `people/<your account>` your own record, notebook, samples with their pictures, and figures. Only you start one: a chat's AI can't, nor choose the folder. Only what is new or grew is copied; nothing there is deleted or replaced by less (a record here that lost lines leaves its copy there as it is, and Kelvin says so).
- **Finding and summing up.** `search_records` searches everything at once; `digest` says what the record shows over days, citing each run.
