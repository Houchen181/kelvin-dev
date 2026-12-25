# Quick starts

Six short walk-throughs: a first measurement, a first resonator measurement on a VNA, a scan from the page without the chat, your own scripts, a lab set up by its PI, and a trainee's first week. The other pages have the details. Short pages: [for the PI](governance.md), [for students](students.md).

## A first gate sweep with a lock-in

A device on a back gate, its gate on a source-meter (`smu`) and its resistance read by a lock-in (`lockin`). Your instruments may have other names: the **Lab** panel lists them.

1. **Instruments.** **Lab** → **Set up…** finds what is connected. **Limits…** beside each instrument sets the lab's own limits, tighter than the maker's.
2. **The device.** In the Lab panel, choose it under **Sample** (or **New device…**), then **Protect this device…**: each gate's dielectric and thickness give its limit (0.3 V/nm for hBN and SiO₂), and a gate stops and goes back to 0 once its leakage passes 1 nA. Nothing gets past these while it is mounted.
3. **The wiring.** Tell Kelvin how the sample is wired: "the lock-in's sine out, 100 mV rms, through 10 MΩ; lockin.X reads R_xx". Kelvin keeps it with the device, and its runs and reports give lockin.X as R_xx, the sample's resistance in ohms.
4. **Ask.** "Sweep the gate from -5 to 5 V in 0.05 V steps and record the lock-in." Kelvin writes a plan:

```yaml
plan: gate_sweep
setup: { lockin.amplitude: 0.1, smu.output: on }
sweep: { smu.V: { from: -5, to: 5, step: 0.05 } }
measure: [lockin.X, smu.I]
after: { smu.V: 0 }
```

5. **Approve.** One card, with **Approve** and **Decline**, shows each drive the run changes, its range and ramp, and how long it takes. Read its warnings: "smu.output is off, so smu.V won't reach the sample" means the gate never sees a volt. An excitation at 0 measures only noise: once the device's measurement chain names its excitation, the card and `validate_plan` say when the plan would read one of the chain's readings with it at 0.
6. **The result.** Kelvin fits what it measured (a peak: its center, width and height, each with its error) and writes the run's report, `report.pdf`, beside its data, `run.h5`. "No signal above the noise": check the excitation and the output first. On graphene the resistance peak is the Dirac point, where the channel is at charge neutrality: its center is the gate voltage there. For the mobility, ask for the `graphene` fit, which needs the gate's capacitance per area and the channel's length over width ([Fits](data.md#fits-figures-files-and-python)).

Before you touch the sample, press **Hands on the sample**. **Bring to safe** sets every instrument to its safe values. More: [Plans](data.md#plans), [Protecting the sample](safety.md#protecting-the-sample).

## A first resonator measurement (VNA)

A resonator's S21 read by a network analyzer (`vna`), at a few drive powers. Your analyzer may have another name: the **Lab** panel lists them.

1. **Its range.** **Lab** → **Set up…** → **Limits…** on the analyzer's row sets the drive powers it may use. Nothing passes them.
2. **Ask.** "Sweep the VNA power from -60 to -20 dBm in 10 dB steps and record S21 around 4 GHz with a 20 MHz span." Kelvin writes a plan:

```yaml
plan: vna_power_sweep
setup: { vna.f_center: 4.0e9, vna.f_span: 2.0e7, vna.points: 401, vna.ifbw: 1000, vna.rf: on }
sweep: { vna.power: { from: -60, to: -20, step: 10 } }
measure: [vna.S21]
after: { vna.rf: off }
```

3. **Approve** the card if one asks: it shows `vna.power` with its range and the time. Inside the project envelope none does ([The project envelope](safety.md#the-project-envelope)).
4. **The result.** Each power's trace is a row of the run. Ask for the `resonator` fit for Qi and Qc at each power ([Fits](data.md#fits-figures-files-and-python)).
5. **From your own script,** a whole trace at each step: [The script API](data.md#the-script-api).

## A scan from the page

No chat needed: the **Runs** pane builds a scan and runs it.

1. **Open the editor.** **Runs** (top bar) → **Scan** → **New scan**.
2. **The sweep.** **Loop 1** is what it changes: pick the instrument, then its setting (the gate's `smu`, its voltage), and how it steps: **Range** (from, to, and a step or a number of points), a **List** of values, or a **Ramp**. **+ Record** adds what it measures at each point (`lockin.X`). **+** beside **Loops** adds a loop outside it, for a map.
3. **Check it.** The editor checks the scan as you type: what is wrong shows under its loop, with the number of points and how long it takes.
4. **Run.** A scan that only reads runs at once. One that takes a drive away from safe asks first: a card with **Approve** and **Decline**, in the **Lab** panel, shows each drive with its range and the time. A trainee may approve; an operator or the owner then confirms it at the same card.
5. **While it runs,** the **Scan** tab shows it; **Stop run** stops it and its drives go back to safe.

**Add to sequence** puts it at the end of the queue instead, for later or for the night; **Save** keeps it among your scans. More: [A first gate sweep with a lock-in](#a-first-gate-sweep-with-a-lock-in), [The queue](data.md#the-queue).

## Your own Python scripts

1. **Where they are: your lab's scripts folders.** **Settings** → **Instruments** → **Your lab's scripts** → **Add folder…**. Kelvin runs scripts from these folders, or one you import in the **Runs** pane, and nowhere else.
2. **Run one.** "Run iv_sweep.py with VMAX at 2." Kelvin reads it first, without running it: the instruments it opens and the drives it sets. Its settings are its module constants (`VMAX = 5   # top of the sweep, V`) and its `main()`'s defaults; a value you change goes into a copy for that run, never into your file.
3. **Approve.** One card for each run, with the drives and their ranges. A drive whose values the script works out as it runs is approved within the range its settings give (`VMAX`), else anywhere within its limits, and the card says so: ask Kelvin to narrow it ("smu.V from 0 to 2 V only").
4. **It runs as it is,** in your lab's Python, and every command to a lab instrument goes through the safety gate. A change beyond what you approved asks again; one beyond the limits is refused, and the script gets an error (`KelvinRefused`; for a Stop, `KeyboardInterrupt`), so its `finally:` still runs. Its readings are the run's rows, plotted and fitted like a plan's.
5. **Overnight.** In **Runs** → **Sequence** a script is an item of the queue (`script: iv_sweep.py` with `params: { VMAX: 2 }`). The queue's one approval at its start covers its plans, steps and scripts for that night, each script by its file. One edited since, or going beyond its ranges, asks you then; when nobody answers at the computer, the question goes to your phone, email or webhook if you set one up; else it is declined after 5 minutes, and the queue pauses there unless you chose to go on.

More: [The kelvin API](scripts.md), [Your own scripts](data.md#your-own-scripts), [The queue](data.md#the-queue), [Your lab's own scripts](safety.md#your-labs-own-scripts).

## Setting up a lab as its PI

1. **The owner's PIN.** **Settings** → **Instruments** → **Lab owner's PIN** (4 to 12 digits). Until one is set, auto mode can't be turned on, anyone at this computer can widen limits and unlock **Hands on the sample**, and `lab_status` says so. Once it is set, those take the PIN; narrowing never does.
2. **Limits.** The lab's own in **Lab** → **Set up…** → **Limits…**; each device's with **Protect this device…**. Kelvin refuses anything beyond them, whoever asks.
3. **Roles, if you want them** (people sign in with their accounts). **Lab roles**, under the PIN: owner, operator or trainee for each account. A trainee's yes needs an operator or the owner to confirm it at the card; limits, the lab config and auto mode are not for trainees. With no operator, every trainee's yes waits for you: make a postdoc or a staff scientist an operator before students work on their own. Help's **Getting started** says so until there is one.
4. **Auto mode.** **Ask first** is the default and comes back at every start. **Auto for low risk** (under the message box) lets small changes and runs go ahead without asking: each drive within a quarter of the way from safe to its limit (`auto_fraction`), on instruments whose card a person reviewed, setting off no guard or watch. `auto: never` in the lab config keeps an instrument, such as a laser, out of it.
5. **Who changed what.** **Lab config history…** (Settings → **Instruments**) keeps every change to the lab config and the cards: who, when, why, and whether it widened Kelvin's reach; **Roll back** puts an earlier version back. **Where my notifications go** sends you each widening change, auto mode turned on and each unlock, whoever made it.

More: [The lab owner's PIN](safety.md#the-lab-owners-pin), [Lab roles](safety.md#lab-roles), [Auto mode](safety.md#auto-mode), [The lab config's history](safety.md#the-lab-configs-history).

## Your first week as a trainee

In a lab with roles, an account the owner made a trainee, or gave no role yet, is a trainee. Help's **Getting started** shows you your own list: what you may do, and who confirms your yes, by name. Without roles everyone at the computer is equal: ask your PI what they expect of you.

1. **On your own.** Read any instrument, look at runs and fit them, and run what needs no yes. **Stop**, **Decline** and **Hands on the sample** are always yours.
2. **With someone.** When a card asks for a yes (a drive away from safe, a run, a queue), you may approve it. An operator or the owner then confirms it at the same card, with their own password, or the owner with the lab owner's PIN.
3. **Not yours at all.** Limits, the lab config, a card's limits or review, auto mode, and lifting or changing a device's protection belong to an operator or the owner. Ask them; a trainee who learnt the PIN still can't change these.
4. **A first look that drives nothing.** Ask Kelvin "what is the lab doing?", or open the **Lab** panel. Reading never asks anyone.
5. **Your device.** Choose it under **Sample** in the Lab panel, then press **Protect this device…** before you sweep its gate: protecting only narrows, so it is yours. Once it is set, only an operator or the owner changes or lifts it, so ask one if you don't know its gates' dielectric and thickness.
6. **Your first sweep.** Follow [A first gate sweep with a lock-in](#a-first-gate-sweep-with-a-lock-in) from its step 3: its first two, the lab's limits and your device, are done. Its card lists every drive, with its range and how long the run takes; read it before you approve.
7. **Before you touch the sample,** press **Hands on the sample**. **Unlock…**, in the notice row under the top bar, ends it, and may ask for the lab owner's PIN ([who may unlock](safety.md#the-lab-owners-pin)); the Lab panel only says **Locked**.

More: [Lab roles](safety.md#lab-roles), [In short](safety.md#in-short).
