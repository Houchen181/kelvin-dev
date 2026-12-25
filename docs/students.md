# For students: working safely with Kelvin

One page to print and keep by the setup. The rules in 10 lines open [Safety](safety.md#safety-in-10-lines).

## Before you start

1. **Look first.** Ask Kelvin "what is the lab doing?", or open the **Lab** panel. Reading never asks anyone.
2. **Your device.** In the Lab panel, under **Sample**, choose it and press **Protect this device…** before you sweep its gate.
3. **Before you touch the sample,** press **Hands on the sample**. Nothing moves away from safe until it is unlocked.
4. **Your procedure on one page.** Ask Kelvin for its handout ("a handout of cool-and-check"): its steps, its limits and who to ask.

## What you may do

- **On your own:** read any instrument, look at runs and fit them, run what needs no yes.
- **Always yours:** **Stop**, **Decline** and **Hands on the sample**.
- **With someone:** when a card asks for a yes, you may approve it; an operator or the owner then confirms it at the same card.
- **Not yours:** limits, the lab config, auto mode, and lifting a device's protection. Ask an operator or the owner.

## Reading a card

A card lists each drive the run changes, its range and how long it takes. Read its warnings before you approve: "smu.output is off, so smu.V won't reach the sample" means the gate never sees a volt.

## When something goes wrong

- **Stop** stops what runs, the queue and the open cards at once.
- **Bring to safe** sets every instrument to its safe values: outputs off, levels to safe, a field down.
- **No signal?** Check `lab_status`: is the excitation above 0 and the output on?
- **An alarm or a trip:** nothing drives that instrument until someone says **Got it** (after a gate's trip, **Device checked**). Tell your supervisor before you go on.

## Who to ask

Help's **Getting started** names who confirms your yes. `lab_status` names the lab's owner and operators.
