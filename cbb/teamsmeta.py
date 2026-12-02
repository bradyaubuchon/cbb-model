"""Team abbreviations and colors for the app's team badges (from ESPN's public team list; no logos).

Saved to docs/teams.json as {sport: {short name: [abbr, "#color", "#alt color"]}}, refreshed weekly."""
import json
import os
import time

from . import espn, store
from .sports import ORDER, SPORTS


def _file():
    return store.ROOT / "docs" / "teams.json"


def refresh(force=False):
    f = _file()
    if os.environ.get("CBB_FAKE"):
        return
    if f.exists() and not force and time.time() - f.stat().st_mtime < 7 * 86400:
        return
    out = json.loads(f.read_text()) if f.exists() else {}
    for sp in ORDER:
        try:
            d = espn._get_json(f"{espn.API}/{SPORTS[sp].espn}/teams?limit=1000")
        except Exception as e:
            print(f"  ! team colors {sp}: {e}", flush=True)
            continue
        m = {}
        for lg in (d.get("sports") or [{}])[0].get("leagues") or []:
            for t in lg.get("teams") or []:
                t = t.get("team") or {}
                c, alt = t.get("color"), t.get("alternateColor")
                row = [t.get("abbreviation"), f"#{c}" if c else None, f"#{alt}" if alt else None]
                for k in {t.get("shortDisplayName"), t.get("displayName"), t.get("name"), t.get("location")}:
                    if k:
                        m.setdefault(k, row)
        if m:
            out[sp] = m
    f.write_text(json.dumps(out, separators=(",", ":")))
    print(f"Team colors: {', '.join(f'{k} {len(v)}' for k, v in out.items())}", flush=True)
