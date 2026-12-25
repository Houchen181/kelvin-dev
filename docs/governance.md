# For the PI: who may do what

One page for the lab's owner. The details are in [Safety](safety.md); your students' page is [For students](students.md).

## Who may do what

Set the lab owner's PIN first: **Settings** → **Instruments** → **Lab owner's PIN**. Until it is set, anyone at this computer can widen limits, and nobody can turn on auto mode.

| | Trainee | Operator | Owner |
|---|---|---|---|
| Read, measure, protect a device, Stop, **Hands on the sample** | yes | yes | yes |
| Say yes to a card | with an operator or the owner, at the card | yes | yes |
| Turn on auto mode | no | with the PIN | with the PIN |
| Change limits or the lab config; lift or change a device's protection | no | with the PIN | with the PIN |
| Change the roles | no | no | with the PIN |

Give roles in **Lab roles**, under the PIN. Anyone without a role is a trainee. A trainee who learnt the PIN still can't widen the lab. The full table is in [Lab roles](safety.md#lab-roles).

## Limits

- **The lab's:** **Lab** → **Set up…** → **Limits…** on each instrument's row. Nothing passes them, whoever asks.
- **Each device's:** in the Lab panel, under **Sample**, **Protect this device…**. Protecting only narrows, so a trainee may do it; only an operator or the owner lifts it.

## Envelopes

An envelope is a file of ranges for a project (`lockin.amplitude: [0, 0.1]`). A change inside an envelope goes ahead without a card, on instruments the lab config marks `trust: envelope`. You decide which instruments trust one; their limits still hold. A card says "inside the project envelope" when one let a change through. Details: [The project envelope](safety.md#the-project-envelope).

## Auto mode

**Ask first** is the default, and it comes back at every start. **Auto for low risk** (under the message box, with the PIN) lets small changes go ahead: each within a quarter of the way from safe to its limit, on reviewed instruments. `auto: never` in the lab config keeps an instrument, such as a laser, out of it. Details: [Auto mode](safety.md#auto-mode).

## Delegation

- **Make an operator** (Settings → **Instruments** → **Lab roles**) before students work alone: an operator confirms a trainee's yes at the card. With no operator, every trainee's yes waits for you, and `lab_status` says so.
- **A queue for the night:** an operator who approves it at the card before leaving covers its plans and scripts for that run.
- **Kelvin's AI never approves**, unlocks, widens or changes a protection, the mode or the roles.

## Reading the record

- **Lab config history…** (Settings → **Instruments**) keeps every change to limits, the lab config and cards: who, when, why, and whether it widened Kelvin's reach. **Roll back** puts an earlier version back.
- **Where my notifications go** sends you each widening change, auto mode turned on and each unlock.
- Each approval names who said yes, and for a trainee who confirmed it: *approved by Cy with Ben (operator) at 14:02*.
