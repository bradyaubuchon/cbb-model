"""Sharpline's agents report what they're doing here; Sharpline HQ > Agents shows it.

    python3 -m cbb.agent_status <agent> working "Checking last night's games"
    python3 -m cbb.agent_status <agent> idle "No changes recommended" --finding "NBA near-game: +0.8% at close (120 bets)"
    python3 -m cbb.agent_status <agent> needs_you "2 changes to approve" --finding "..." --finding "..."
    add --push to commit and push data/agents.json (retries if the update bot pushed first)

Agents: analyst, researcher, watchdog, scout. Status: working | idle | needs_you | error.
"""
import argparse
import datetime as dt
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "data" / "agents.json"
AGENTS = {
    "analyst": {"name": "Analyst", "schedule": "Every morning, 8:17 AM",
                "job": "Last night's results, whether the current rules still hold, and changes worth making."},
    "researcher": {"name": "Researcher", "schedule": "Mon and Thu, 10:43 AM",
                   "job": "Tests one new idea at a time on past bets; pitches it only if it holds on games it wasn't built on."},
    "watchdog": {"name": "Watchdog", "schedule": "Every 4 hours, 8 AM to midnight",
                 "job": "Stuck updates, credit problems and errors. Fixes the plumbing; never touches betting rules."},
    "scout": {"name": "Scout", "schedule": "Sundays, 11:21 AM",
              "job": "Experiments being tracked (1st-half lines, early 8%+ edges): keep, drop or keep watching."},
}


def load():
    d = json.loads(FILE.read_text()) if FILE.exists() else {}
    d.setdefault("agents", {})
    for k, meta in AGENTS.items():
        a = d["agents"].setdefault(k, {"status": "idle", "summary": "Hasn't run yet.", "findings": [], "last_run": None})
        a.update(meta)
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("agent", choices=list(AGENTS))
    ap.add_argument("status", choices=["working", "idle", "needs_you", "error"])
    ap.add_argument("summary")
    ap.add_argument("--finding", action="append", default=[])
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    if a.push:
        subprocess.run(["git", "pull", "-q", "--rebase"], cwd=ROOT)
    d = load()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    e = d["agents"][a.agent]
    e["status"], e["summary"] = a.status, a.summary
    if a.status == "working":
        e["started"] = now
    else:
        e["last_run"] = now
        e["findings"] = a.finding[:5]
        hist = e.setdefault("history", [])
        hist.insert(0, {"t": now, "status": a.status, "summary": a.summary})
        del hist[12:]
    d["updated"] = now
    FILE.write_text(json.dumps(d, indent=1))
    if a.push:
        subprocess.run(["git", "add", str(FILE)], cwd=ROOT, check=True)
        subprocess.run(["git", "commit", "-qm", f"{e['name']}: {a.summary[:60]}"], cwd=ROOT)
        for i in range(5):
            if subprocess.run(["git", "pull", "-q", "--rebase"], cwd=ROOT).returncode == 0 and \
                    subprocess.run(["git", "push", "-q"], cwd=ROOT).returncode == 0:
                break
            time.sleep(10 * (i + 1))
    print(f"{e['name']}: {a.status} - {a.summary}")


if __name__ == "__main__":
    main()
