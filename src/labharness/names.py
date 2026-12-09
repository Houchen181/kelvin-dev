"""A name a person (or the agent) gave, matched to what exists: exactly; else whatever the case; else whatever the case,
spaces and punctuation ("experiment 7" is Experiment7, "lock-in" is lockin). One match is taken, and said; several, or
none, are for the person to choose from, with the close ones named. A close name alone is never taken (Experiment1 for
Experiment7). The troubleshooting plan the person approved (2026-12-09): Kelvin acted on names it never checked."""
from __future__ import annotations

import difflib
import re
from typing import Iterable, List, Optional, Tuple


def plain(name: str) -> str:
    """A name without its case, spaces and punctuation."""
    return re.sub(r"[\W_]+", "", str(name)).casefold()


def resolve(wanted: str, have: Iterable[str]) -> Tuple[Optional[str], List[str]]:
    """(the one it means, []) when one matches; else (None, the ones it may be: several that match so, or the closest
    names)."""
    have = [str(h) for h in have]
    if wanted in have:
        return wanted, []
    for same in (lambda s: s.casefold() == wanted.casefold(), lambda s: plain(s) == plain(wanted)):
        hits = [s for s in have if same(s)]
        if len(hits) == 1:
            return hits[0], []
        if hits:
            return None, hits
    by = {s.casefold(): s for s in have}
    return None, [by[n] for n in difflib.get_close_matches(wanted.casefold(), list(by), n=5, cutoff=0.6)]
