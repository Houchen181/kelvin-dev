# Safety in detail

The long parts of [Safety](safety.md), each under a heading of its own. Start with [Safety in 10 lines](safety.md#safety-in-10-lines); [The rules](safety.md#the-rules) has every rule.

## What a card shows

Each card shows the whole run, top to bottom, in the order below. The same card goes to the portal, the phone and the approval page.

### First, what ends it early

Where its foresight sees a guard fail or a lab watch stop the run, that heads the card, and its title says *foreseen to stop early* (it once sat 8th of 12 lines).

### Then what you approve

Each drive away from safe, with its range and its ramp, or the rate the instrument moves it at. That rate is read from the instrument, or taken as the plan sets it (a PPMS's `T_rate`). Its guard and interlock come with it, with the condition's reading now, and that the lab holds it where it is on a stop (`safe_actions`). A change that moves what another drive's interlock reads names that drive while it is up, with the condition now and how near its edge the change takes it (*magnet.B is -874 mT, and its interlock needs tc.T_sample < 10 (now 8 K); this takes tc.T_sample to 9.5 K, 500 mK from its edge*), a single change's card too; a laser whose guard reads that temperature says it can warm it.

A switch that lets something reach the sample (an output, an emission, a shutter) carries the guards of the levels it applies, and that interlock line for a level that warms what one reads: the shutter's card, where the light reaches the sample, says it as the power's does. A value after the sweep (`after:`) is said as its end (*plan uses -20 … 0 dBm, -90 dBm at the end*), never folded into the sweep's range; on an instrument the project envelope covers, a range that leaves it says so (*outside the project envelope (vna.power -90 … -10 dBm, project demo)*). An instrument with an alarm nobody has said **Got it** to says which alarm.

### Then what else the run changes

Drives moving toward safe (a cryostat cooling down) or inside the project envelope (the ranges the project lets go ahead without asking), a drive whose output stays off or whose light a closed shutter keeps from the sample ("won't reach the sample"), and a setting the run sweeps (*mw.frequency: now 2.87 GHz, plan uses 2.8 … 2.94 GHz*).

### Fix it

Where the card found an output its run never switches on, or a shutter it never opens, it offers to fix that (**Switch on smu Output first**). Pressing it declines the card, saying why, so nobody approves a card whose facts are about to change; then it asks for that change on its own, as your own change through the gate (a card of its own where it drives the sample harder). Run it again afterwards, and the new card says the lab as it is then. Whoever asked (Kelvin's AI, another agent) is told what you are fixing, to ask again.

### An output going on

The card says once what the output applies (a shutter's, what passes through it: *laser.emission is on, so laser.power 20 mW reaches the sample*, also when the laser was on before the run and the run only opens the shutter): its levels set to safe first, those the plan sets too (*smu.V (0 V, its safe value, as smu.output goes on, then as its own line says)*: a level set while the output was off never reaches the sample as the output goes on), each other drive it applies that the plan sets by its own line (*smu.compliance_I (as its own line says)*), and a compliance as it is now, as the instrument reads it, not as Kelvin last set it.

It also says how the instrument is set to apply it (its source function, its waveform). Auto mode judges an output going on by the same levels (not one it parks at safe first).

### The end

The card ends with what the run leaves away from safe and what is back at safe, and what of its instruments stays on as it was before the run (*as before the plan, still on: laser.emission on*), so "everything it changed is back at safe" is never read as all off.

### How long

The title gives the duration: ramps (each leg of a `ramp:` sweep at its rate, plus its hold), settling (a step's own `settle` where it has one), waits, and each point's readings. It counts what this lab takes, as its runs measured it: each reading at each point (a counter's integration, a VNA's sweep), each step of a ramp beyond its dwell (the exchanges with the instrument and, away from safe, its guard readings), a set that isn't ramped, and recording a point. A reading no run has timed at the settings the run uses is timed by the instrument's twin when its card has one that models it.

Each point is timed at its own settings (a VNA's ifbw the sweep steps, a counter's integration an outer loop changes), and one instrument's readings at a point are timed together, as the instrument takes them: one acquisition serves a counter's signal, reference and contrast, one sweep a VNA's S21 and its phase. The card, `validate_plan`, the queue's card and a run's time left all use this one estimate. Each real run keeps what it measured for the estimates after it (`timing.json`, next to the lab's memory), so the next card counts it.

A dry run, the queue's card and its dry run, `validate_plan`, a person's own ramp and a run's time left all count the same way, so they agree (a dry run's simulated lab holds the mounted device's protection too: its gate ramps at the device's rate, within its limits and guards), but for the queue's scripts: its dry run counts what each one's rehearsal took, and its card leaves them out, naming them. It says "at least" when something can't be counted, such as a script in the queue, a rate the instrument doesn't give, a stabilize (with `near:`, it may wait out its timeout), readings that take their own time and that no run or twin has timed, or readings taken again after a fault (`retry:`).

It says "at most" when an `until:` or `while:` may end the run sooner. The card's last lines name both. A script's card can't count its run, whose time is the script's own: it says what the script's rehearsal on the simulated lab found, when that very text was rehearsed (`run_script`'s `dry_run`, or the queue's), else that it isn't known before it runs.

### What could go wrong

Each guard with its reading now (where the lab's and a mounted device's guard watch one reading, the tighter, which trips first) and a current limit that holds its reading at the guard's own limit, and a level whose output is off ("smu.output is off, so smu.V won't reach the sample", said in the result too); a set point whose heater is off, that it is set back to where its reading is at once, as a set point is never left to go on unwatched (switch the heater on first, or set both in one plan's setup).

What a set point sets off: another drive's guard on the reading it drives while that drive is on, and a lab watch whose range it leaves, with what the watch switches off or the run it stops; for a sweep, at the first of its points that sets it off and how many points come before it, counted in the sweep's own points (never its setup's or `after`'s values; on a queue's card, in the scan's: *R_of_T's point 2 of 21*), or that its setup sets it off before its first point.

A set point at the edge, within its reading's tracking of it (its card's tolerance, or more as it reads now), may set it off already: said, with the first value that surely does (*at 20 K (point 9 of 14 …), where tc.T_sample reads within 50 mK of the edge, or else at 22 K (point 10 …)*).

These lines judge the run's own state, never only the lab's before it:

- A drive the plan sets is said as it sets it (*laser.power's guard … fails while laser.power is 20 mW in the run*, though it stood at 30 mW).
- A switch the plan leaves as it is moves nothing. One it switches on leaves the edge to the line of the set point the plan sets.
- A drive the plan raises counts as up (*magnet.B goes to 0.5 … 1 T, under its interlock tc.T_sample < 10 (now 2 K); this takes tc.T_sample to 9 K, 1 K from its edge*).
- A reading taken beyond the edge is said past it, not from it.
- A level a switch parks at safe as it goes on (a laser's power as its emission goes on) is judged from there, so the plan's one card covers it and nothing asks mid-run.

### What is already under way

A step a running plan's approval doesn't cover asks on a card that names the plan and says so (*Plan gate_map, mid-run: change smu?*). A set point still on its way is shown with its reading (*magnet.B: now 0 T, magnet.B_actual 380 mT*), and its move is timed from there. A watch whose reading is past its edge already as the run begins doesn't stop it (its alarm is up), and the card says so. A dry run of the same plan or queue that just went wrong, and a queue that goes on after a failed item. A single change, or a plan, whose guard reads past its limit already is refused before anything moves: it would trip at its first step, the level on the sample first.

### What would leave its readings empty or lagging

The measurement chain's excitation at 0 that the plan doesn't set, when it reads one of the chain's readings (*the measurement chain's excitation, lockin.amplitude, is 0 V and the plan doesn't set it, so what the run reads through it is noise alone*), and a settle shorter than 5 time constants of a lock-in it reads; `validate_plan` says both as notes, before the run.

A line that sets the chain's excitation says what the chain on record drives through the sample (*that is 100 nA rms through the sample (lockin.amplitude = 1 V rms through 10 MΩ = 100 nA rms)*), a single change's card too, and one inside the project envelope as well; and what that does to the sample: kT/e at the sample's temperature now, against I·R and I²R at the resistance the chain's reading gives now (*across the 9.7 kΩ the chain's reading gives now, I·R is 970 µV (7 × kT/e) and I²R 97 pW*), or without one the resistance above which I·R passes kT/e.

A lock-in whose reference source reads external (a chopper, a pump's modulation) is not taken for its own excitation, and with no chain on record its own sine out at 0 V is not said either where the run has a laser or a microwave on the sample (the plan's setup switches it on and opens its shutter, or it is on already), as the run's assessment judges it: a pump-probe plan's own pump is that other source.

### Meanwhile, outside the run

A set point on an instrument the run doesn't use that is still on its way where Kelvin set it (*magnet.B is still on its way to 0 T, its safe value (magnet.B_actual 480 mT now)*, after Bring to safe), only looked at; `validate_plan` says it too.

### Queues and single changes

A queue's card does the same for the whole queue, in order. A person's own drive change shows its rate and time too, that the lab holds it where it is on a stop (`safe_actions`), what a switch lets reach the sample with its guards, its interlock with the condition's reading now (with the digits that tell it from the edge: 9.9926 K, not 10 K, against `T_sample < 10`), and on an instrument the project envelope covers, that the change leaves the envelope and so asks (auto mode's yes says only that it leaves it).

The envelope covers an output going on only with what it applies, and a shutter opening only with what passes through it (the laser's power while its emission is on): switching vna.rf on into a vna.power outside the envelope asks, saying so, on a plan's card too.
