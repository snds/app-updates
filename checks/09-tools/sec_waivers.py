"""sec_waivers.py — shared reader for a repo's `.security-waivers.json` (framework 16: waivers expire).

A waiver says "we know about this finding, here is why it is acceptable, who decided, and until
when". The native security checks (agent-setup-scan.py, new-deps-check.py) read it. An expired
waiver stops hiding its finding, so the gate fails again on the day it lapses; that is the point.

File shape (in the root of the scanned repo):

    {
      "waivers": [
        {"check": "agent-setup", "rule": "agent.unrestricted-shell", "path": ".claude/settings.json",
         "reason": "python3 is the workspace's own tool runner", "owner": "Sean", "expires": "2027-02-28"},
        {"check": "new-deps", "package": "npm:some-new-lib",
         "reason": "read the source; maintainer is a known colleague", "owner": "Sean", "expires": "2026-12-31"}
      ]
    }

Every field is required. `expires` is an ISO date no more than 180 days ahead: a waiver is a
dated decision, never a permanent mute. Stdlib only.
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import List, Tuple

FILE = ".security-waivers.json"
MAX_DAYS = 180
REQUIRED = ("check", "reason", "owner", "expires")


def load(repo: Path, check: str, today: _dt.date | None = None) -> Tuple[List[dict], List[str]]:
    """(active waivers for this check, notices about expired or malformed ones)."""
    today = today or _dt.date.today()
    p = Path(repo) / FILE
    if not p.is_file():
        return [], []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{FILE} is not valid JSON ({exc}); no waiver applies"]
    active: List[dict] = []
    notes: List[str] = []
    for i, w in enumerate((data or {}).get("waivers") or []):
        if not isinstance(w, dict) or w.get("check") != check:
            continue
        missing = [k for k in REQUIRED if not str(w.get(k) or "").strip()]
        if missing:
            notes.append(f"{FILE} waiver #{i + 1} is missing {', '.join(missing)}; it is ignored")
            continue
        try:
            exp = _dt.date.fromisoformat(str(w["expires"]))
        except ValueError:
            notes.append(f"{FILE} waiver #{i + 1} has a bad expires date; it is ignored")
            continue
        if exp < today:
            notes.append(f"{FILE} waiver #{i + 1} ({w.get('rule') or w.get('package')}) expired {exp}; "
                         "its finding is back. Fix it, or renew the waiver with a fresh reason")
            continue
        if (exp - today).days > MAX_DAYS:
            notes.append(f"{FILE} waiver #{i + 1} expires more than {MAX_DAYS} days out; it is ignored")
            continue
        active.append(w)
    return active, notes
