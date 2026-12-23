"""Data, imports, plots, units, labels and exports: what ten simulated researchers ran into on the virtual lab with
Kelvin 0.3.59 (2026-12-22, second round), kept fixed."""
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, imports, plotting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1), out


def ran(rt, plan):
    return re.search(r"run (\S+) done", rt.run(plan)).group(1)


# ------------------------------------------------------------------ F003, F012: a tab log after a line of words

def _us_log():
    from datetime import datetime, timedelta
    lines = ["Persistent photoconductivity relaxation, sample B12, T = 10 K, LED off at 12:40:00 PM",
             "Timestamp\tR (Ohm)\tT (K)"]
    t0 = datetime(2018, 3, 12, 12, 40, 0)
    for k in range(121):
        t = t0 + timedelta(seconds=30 * k)
        stamp = "%d/%d/%d %d:%02d:%02d %s" % (t.month, t.day, t.year, t.hour % 12 or 12, t.minute, t.second,
                                              "AM" if t.hour < 12 else "PM")
        lines.append("%s\t%.2f\t%.3f" % (stamp, 1850 + 420 * np.exp(-30 * k / 900.0), 10.0))
    return "\n".join(lines) + "\n"


def test_a_tab_log_after_a_line_of_words_is_split_at_its_tabs(rt, tmp_path):
    """Ngozi: pc_relax_log_US_afternoon.txt (a line of words with '10 K' and '12:40:00 PM' in it, then a tab-separated
    log with US dates across 1 PM) was split at its spaces: the timestamp in three cells, its PM lost, the header's
    names on the wrong columns (r in seconds, t her resistance), and the assessment said 'r rises monotonically from
    0 s to -39.6 ks over timestamp 0 s to 0 s'. The line of words had outvoted every row of the log."""
    (tmp_path / "log.txt").write_text(_us_log(), encoding="utf-8")
    t = imports.read(tmp_path / "log.txt")
    assert (t.x_key, t.x_unit) == ("timestamp", "s") and t.x[-1] == 3600.0   # one hour on, across 1 PM
    assert {k: u for k, (u, _) in t.columns.items()} == {"log.r": "Ohm", "log.temperature": "K"}
    assert t.columns["log.r"][1][0] == pytest.approx(2270.0)
    assert not any("text column" in n for n in t.notes), t.notes
    _, out = imported(rt, tmp_path, "pc_relax_log_US_afternoon.txt", _us_log())
    assert "pc_relax_log_us_afternoon.r relaxes exponentially" in out, out


def test_an_import_whose_x_never_changes_says_its_columns_may_be_misread(rt, tmp_path):
    """Ngozi: the analysis reported nonsense ('over timestamp 0 s to 0 s') without a word that the import looked
    broken. An x the same on every row is said first, so the assessment carries it."""
    flat = "day,R (Ohm)\n5,100\n5,101\n5,102\n5,103\n"
    (tmp_path / "flat.csv").write_text(flat, encoding="utf-8")
    t = imports.read(tmp_path / "flat.csv")
    said = "flat.csv: x (day) is the same on all 4 rows, so its columns may be misread: check the file's layout " \
           "(its separator, its header) before using these numbers"
    assert t.notes[0] == said
    _, out = imported(rt, tmp_path, "flat.csv", flat)
    assert said in out.split("\nassessment: ")[1].split("\n")[0], out
    (tmp_path / "ok.csv").write_text("day,R (Ohm)\n5,100\n6,101\n7,102\n", encoding="utf-8")
    assert not imports.read(tmp_path / "ok.csv").notes
