# Scripts: the kelvin API

A script Kelvin runs (`run_script`, `check_script`, a queued script item) is your own Python, run in your lab's Python. Every instrument command it sends goes through Kelvin's safety gate as it is sent, after one approval for the run. It can reach the instruments two ways:

- **By the lab's names**, with Kelvin's API: `from kelvin import lab`, then `lab.set("smu.V", 0.5)`. Kelvin checks, ramps and watches each change.
- **As at the bench**, with pyvisa, pyserial or a plain socket at an instrument's address. Kelvin's stand-ins open a lab instrument's address through the gate, so a plain pyvisa script works unchanged. `lab.address("smu")` gives the address.

The API is there only in a run Kelvin starts. A file of your own named `kelvin.py` can't be imported under that name in a run: rename it.

## A first script

```python
"""Gate sweep: smu.V 0 -> VMAX, reading leakage and the lock-in."""
from kelvin import lab, record, columns, live

VMAX = 2.0      # top of the sweep, V
STEPS = 21      # points

def main():
    columns(axes=("V",), units={"V": "V", "I": "A"})
    lab.set("smu.output", "on")
    try:
        for k in range(STEPS):
            if live("Break", False):
                break
            v = VMAX * k / (STEPS - 1)
            lab.set("smu.V", v)
            record(V=v, I=lab.get("smu.I"), X=lab.get("lockin.X"))
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")

if __name__ == "__main__":
    main()
```

`check_script` shows the card a person would answer: `smu.V: now 0 V, the script uses 0 … 2 V`. Settings at the top of the file (`VMAX = 2.0  # top of the sweep, V`) are the script's `params`: `run_script` with `params: {"VMAX": 1.0}` runs it with another value, and the card says so.

## The calls

### The lab's instruments

| Call | What it does | Example |
|---|---|---|
| `lab.set(key, value, wait=True)` | Changes a setting or a drive, through the gate (limits, ramp, guards). `wait`: until it gets there. Gives the value as set. | `lab.set("smu.V", 0.5)` |
| `lab.get(key)` | Reads a reading or a setting now. | `i = lab.get("smu.I")` |
| `lab.do(key)` | Does one of the instrument card's named actions. Gives the instrument's reply, or `None`. | `lab.do("stage.home")` |
| `lab.raw(instrument, command)` | Sends a command no parameter of the card covers. A command that sets a drive is checked as `lab.set` would be. Gives a query's reply, or `None`. | `lab.raw("smu", "SYST:BEEP")` |
| `lab.address(name)` | The instrument's address in this lab, for pyvisa or pyserial. | `rm.open_resource(lab.address("smu"))` |
| `lab.instruments()` | Every instrument of the lab, by name, with its address. | `{"smu": "GPIB0::24::INSTR", ...}` |

Keys are `instrument.parameter`, the lab's own names (`describe_instrument` lists them). A refusal ends the run with `KelvinRefused`; an instrument that doesn't answer raises `KelvinInstrumentError`.

### The run's data

| Call | What it does | Example |
|---|---|---|
| `record(**columns)` | One row of the run's data, its columns in the order given. Numbers, text, a list of numbers (a trace), or a list of lists (an image). `i` and `t` are Kelvin's own columns. | `record(V=v, I=lab.get("smu.I"))` |
| `trace(values, x=None, unit=None, x_unit=None)` | A trace for `record`, with its x values and units. A trace `lab.get` gave keeps its unit and its x unit. | `record(P=p, S21=trace(s21, x=freqs, x_unit="Hz"))` |
| `columns(axes=(), units=None, analysis=None)` | Names the run's axes and units, and what the run is for the automatic analysis ([data.md](data.md)). | `columns(axes=("V",), units={"V": "V", "I": "A"})` |

A column recorded from a value `lab.set` took or `lab.get` gave takes its unit, however the script carries it (`float(v)` too).

### While it runs

| Call | What it does | Example |
|---|---|---|
| `live(name, default=None)` | A live input's value now, which a person or the chat may change while it runs (`set_live`). Ask again each pass to see a change. | `if live("Break", False): break` |
| `stopped()` | Has Kelvin stopped the run? For the script's own threads; the main thread gets `KeyboardInterrupt`. | `while not stopped(): ...` |
| `@action`, `@action(name, main=False)` | Marks a function as one of the script's actions, each run on its own: `run_script` and `check_script` take `action`. | `@action("scan", main=True)` |

## Plain pyvisa, pyserial and sockets

A script written for the bench runs as it is. Kelvin's pyvisa opens a lab instrument's address through the gate, and its commands are checked as they are sent; an address outside the lab asks a person when it opens.

```python
import pyvisa
from kelvin import lab

smu = pyvisa.ResourceManager().open_resource(lab.address("smu"))   # or its address written out
smu.write("SOUR:VOLT 0.5")
print(smu.query("MEAS:CURR?"))
smu.write("SOUR:VOLT 0")
```

`lab.instruments()` lists every instrument's address, as the lab config's `address:` has it. pyserial (`serial.Serial("COM7")`) and a socket's `connect` to a lab instrument go through the gate the same way.

## What the card says

Kelvin reads the script before it runs, without running it, and its card says what it found:

- **Each drive's range.** Values written out are read, also when worked out from constants: `2.5 * VMAX`, `VTOP = VMAX * 3`, a name set once in a loop (`v = VMAX * k / (N - 1)`), f-strings and `%`/`format` of constants, `" ".join([...])`, and raw commands (`lab.raw("smu", "SOUR:VOLT 6")`, `smu.write(f"SOUR:VOLT {VMAX}")`). A list or a dict changed after it is set (`vals.append(12)`, `vals[2] = 9`), or a name a function sets again (`global`, `nonlocal`), is worked out as it runs. A value it can't read before the run is said so, and the range then comes from the script's own settings or the drive's limits.
- **A range you give.** `run_script` with `drives: {"smu.V": [0, 1]}` asks for that range only. The card shows it beside every value the code was read to set outside it (`its code also sets 6 V, 20 V, outside it: each asks again as it is sent`). Narrowing never approves more.
- **What reaches past the gate.** One line names each thing in the code that Kelvin can't check, with its line: programs (`subprocess`, `os.system`), native code (`ctypes`), network clients, device files, `exec`/`eval`, imports by names built as it runs (`importlib.import_module("sub" + "process")` is read as `subprocess`, under any name it is imported as; one reached by `getattr` is said as that), and a socket to an address it works out as it runs. A run a person approves runs as written. Its record (`commands.jsonl`, its warnings, the activity) names each program it started, socket it tried to connect, native library it loaded and file it wrote outside its folders.
- **The project envelope.** A drive the project envelope covers keeps its line, said as inside the envelope.

Every card's own rules (who approves a run, auto mode, rehearsal with `dry_run`) are in [agents.md](agents.md) and [safety.md](safety.md).
