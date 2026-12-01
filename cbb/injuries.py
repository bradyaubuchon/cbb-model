"""NBA player availability.

1. Player box scores come from ESPN game summaries (data/nba/players.csv).
2. Each player's value is his recent production per minute (Hollinger Game Score per 36,
   above a replacement level) times the minutes he usually plays - using only games before
   the one being predicted.
3. A team's 'missing value' for a game = value of its regular rotation players who didn't play.
   In past games that's read off the box score; for upcoming games, from ESPN's injury report.
4. The backtest fits how many points of margin one unit of missing value is worth (inj_k).
"""
import json

import numpy as np
import pandas as pd

from . import espn, store

PLAYER_COLS = ["game_id", "team_id", "player_id", "name", "dnp", "min", "pts", "fgm", "fga", "ftm", "fta",
               "oreb", "dreb", "ast", "stl", "blk", "to", "pf", "fg3m"]
REPL = 8.0       # Game Score per 36 minutes of a replacement-level player
ROTATION_MIN = 14.0
WINDOW = 15      # games used for a player's recent form


def players_file():
    return store.DATA / "players.csv"


def checked_file():
    return store.DATA / "players_checked.txt"


def _n(x):
    try:
        return float(str(x).split("-")[0]) if x not in (None, "", "--") else 0.0
    except ValueError:
        return 0.0


def parse_players(d, gid):
    rows = []
    for t in (d.get("boxscore") or {}).get("players") or []:
        tid = str((t.get("team") or {}).get("id"))
        st = (t.get("statistics") or [{}])[0]
        keys = st.get("keys") or []
        for a in st.get("athletes") or []:
            v = dict(zip(keys, a.get("stats") or []))
            fg = str(v.get("fieldGoalsMade-fieldGoalsAttempted", "0-0")).split("-")
            ft = str(v.get("freeThrowsMade-freeThrowsAttempted", "0-0")).split("-")
            tp = v.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted")
            ath = a.get("athlete") or {}
            rows.append({
                "game_id": gid, "team_id": tid, "player_id": str(ath.get("id")), "name": ath.get("displayName"),
                "dnp": int(bool(a.get("didNotPlay")) or not a.get("stats")),
                "min": _n(v.get("minutes")), "pts": _n(v.get("points")),
                "fgm": _n(fg[0]), "fga": _n(fg[1] if len(fg) > 1 else 0), "ftm": _n(ft[0]),
                "fta": _n(ft[1] if len(ft) > 1 else 0), "oreb": _n(v.get("offensiveRebounds")),
                "dreb": _n(v.get("defensiveRebounds")), "ast": _n(v.get("assists")), "stl": _n(v.get("steals")),
                "blk": _n(v.get("blocks")), "to": _n(v.get("turnovers")), "pf": _n(v.get("fouls")),
                "fg3m": _n(tp) if tp is not None else None,
            })
    return rows


def backfill(games, cur, budget):
    """Player box scores for finished games (this season and last two)."""
    import os
    import time
    ck = set(checked_file().read_text().split()) if checked_file().exists() else set()
    fin = store.finished(games)
    first = cur - 2 if store.SPORT.key == "nba" else cur - 1  # college: last season + this one is plenty
    allt = fin[(fin["season"] >= first) & ~fin["id"].isin(ck)]
    todo = allt.sort_values("date", ascending=False).head(budget)
    if todo.empty:
        return 0
    print(f"Player box scores: fetching {len(todo)} games", flush=True)
    rows = []
    for i, g in enumerate(todo.to_dict("records")):
        try:
            if os.environ.get("CBB_FAKE"):
                from tests.fake_espn import fake_players
                d = fake_players(g)
            else:
                d = espn._get_json(f"{espn.API}/{store.SPORT.espn}/summary?event={g['id']}")
            r = parse_players(d, g["id"])
        except Exception as e:
            print(f"  ! players {g['id']}: {e}", flush=True)
            if "404" in str(e):
                ck.add(g["id"])
            continue
        if r:
            rows += r
            ck.add(g["id"])
        elif (pd.Timestamp.now(tz="UTC") - pd.Timestamp(g["date"])).days > 3:
            ck.add(g["id"])
        if not os.environ.get("CBB_FAKE"):
            time.sleep(0.2)
        if (i + 1) % 500 == 0:
            _save(rows, ck)
            rows = []
            print(f"  ...{i + 1}", flush=True)
    _save(rows, ck)
    return max(0, len(allt) - len(todo))


def _save(rows, ck):
    if rows:
        new = pd.DataFrame(rows, columns=PLAYER_COLS)
        f = players_file()
        if f.exists():
            old = pd.read_csv(f, dtype={"game_id": str, "team_id": str, "player_id": str})
            new = pd.concat([old[~old["game_id"].isin(new["game_id"])], new])
        new.to_csv(f, index=False)
    checked_file().write_text("\n".join(sorted(ck)))


def load_players():
    f = players_file()
    if not f.exists():
        return pd.DataFrame(columns=PLAYER_COLS)
    return pd.read_csv(f, dtype={"game_id": str, "team_id": str, "player_id": str})


def _game_score(p):
    return (p["pts"] + 0.4 * p["fgm"] - 0.7 * p["fga"] - 0.4 * (p["fta"] - p["ftm"]) + 0.7 * p["oreb"]
            + 0.3 * p["dreb"] + p["stl"] + 0.7 * p["ast"] + 0.7 * p["blk"] - 0.4 * p["pf"] - p["to"])


def history(games):
    """One row per player per team game (including games he missed), in date order, with his
    value going INTO that game computed from earlier games only."""
    pl = load_players()
    if pl.empty:
        return pl
    dates = games.set_index("id")["date"]
    pl = pl[pl["game_id"].isin(dates.index)].copy()
    pl["t"] = pd.to_datetime(pl["game_id"].map(dates), utc=True)
    pl["played"] = (pl["dnp"] == 0) & (pl["min"] > 0)
    pl["gs"] = np.where(pl["played"], _game_score(pl), np.nan)
    pl["mn"] = np.where(pl["played"], pl["min"], 0.0)
    pl = pl.sort_values(["player_id", "t"])
    g = pl.groupby("player_id")
    # rolling over the previous WINDOW appearances on any team, shifted so a game never sees itself
    pl["min_avg"] = g["mn"].transform(lambda s: s.shift().rolling(WINDOW, min_periods=3).mean())
    gs_sum = g["gs"].transform(lambda s: s.fillna(0).shift().rolling(WINDOW, min_periods=3).sum())
    mn_sum = g["mn"].transform(lambda s: s.shift().rolling(WINDOW, min_periods=3).sum())
    pl["gs36"] = 36 * gs_sum / mn_sum.replace(0, np.nan)
    pl["value"] = (pl["gs36"] - REPL).clip(lower=0) * pl["min_avg"] / 48
    return pl


def missing_by_game(games):
    """{game_id: inj_f} where inj_f = away missing value - home missing value (positive helps
    the home team). Only rotation players (usual minutes >= ROTATION_MIN) count."""
    h = history(games)
    if h.empty:
        return {}
    rot = h[(h["min_avg"] >= ROTATION_MIN) & ~h["played"]]
    miss = rot.groupby(["game_id", "team_id"])["value"].sum()
    out = {}
    g = games[games["id"].isin(h["game_id"].unique())]
    for gid, hid, aid in zip(g["id"], g["home_id"], g["away_id"]):
        out[gid] = float(miss.get((gid, str(aid)), 0.0) - miss.get((gid, str(hid)), 0.0))
    return out


def fetch_report():
    """{team display name: [(player name, status)]} from ESPN's injury report."""
    import os
    if os.environ.get("CBB_FAKE"):
        from tests.fake_espn import fake_injuries
        d = fake_injuries()
    else:
        d = espn._get_json(f"{espn.API}/{store.SPORT.espn}/injuries")
    out = {}
    for t in d.get("injuries") or []:
        out[t.get("displayName")] = [((i.get("athlete") or {}).get("displayName"), i.get("status"))
                                     for i in t.get("injuries") or []]
    return out


STATUS_W = {"Out": 1.0, "Doubtful": 0.75, "Questionable": 0.4, "Day-To-Day": 0.4}


def upcoming_missing(games, upcoming):
    """For upcoming games: (inj_f per game id, {game id: [(team, player, status, value)]})."""
    h = history(games)
    if h.empty:
        return {}, {}
    try:
        report = fetch_report()
    except Exception as e:
        print(f"  ! injury report failed: {e}", flush=True)
        return {}, {}
    pl_all = h.sort_values("t")
    # current value: recompute from each player's most recent WINDOW appearances
    cur = {}
    for pid, grp in pl_all[pl_all["played"]].groupby("player_id"):
        grp = grp.tail(WINDOW)
        mins = grp["mn"].mean()
        gs36 = 36 * grp["gs"].sum() / max(1.0, grp["mn"].sum())
        cur[pid] = (max(0.0, gs36 - REPL) * mins / 48, mins, grp["team_id"].iloc[-1], grp["name"].iloc[-1])
    by_team_name = {}
    names = dict(zip(games["home_id"].astype(str), games.get("home_full", games["home"])))
    names.update(dict(zip(games["away_id"].astype(str), games.get("away_full", games["away"]))))
    for pid, (val, mins, tid, nm) in cur.items():
        if mins >= ROTATION_MIN:
            by_team_name.setdefault((names.get(tid), nm), (val, tid))
    f, detail = {}, {}
    for g in upcoming:
        tot = {"home": 0.0, "away": 0.0}
        rows = []
        for side in ("home", "away"):
            tname = g.get(f"{side}_full") or g[side]
            for player, status in report.get(tname, []):
                w = STATUS_W.get(status, 0.0)
                hit = by_team_name.get((tname, player))
                if hit and w > 0:
                    tot[side] += w * hit[0]
                    rows.append({"team": g[side], "player": player, "status": status, "value": round(hit[0], 2)})
        f[g["id"]] = tot["away"] - tot["home"]
        if rows:
            detail[g["id"]] = sorted(rows, key=lambda r: -r["value"])
    return f, detail


def prior_absence(games, lookback=2):
    """College has no injury report, so use the next best signal: rotation players who sat out
    the team's last `lookback` games are likely still out. Works the same for past games (to fit
    the effect) and upcoming ones (to apply it).
    Returns ({game_id: inj_f}, {game_id: [detail rows]}) with inj_f = away - home missing value."""
    h = history(games)
    if h.empty:
        return {}, {}
    order = games.sort_values("date")[["id", "date", "home_id", "away_id", "home", "away", "state"]]
    # team game sequence (finished and upcoming)
    seq = pd.concat([order.assign(team=order["home_id"].astype(str), side="home"),
                     order.assign(team=order["away_id"].astype(str), side="away")]).sort_values("date")
    played = h[h["played"]].groupby(["team_id", "game_id"])["player_id"].apply(set).to_dict()
    vals = h.set_index(["game_id", "player_id"])[["value", "min_avg"]]
    latest_val = {}  # player -> (value, min_avg, name) as of their latest game
    names = dict(zip(h["player_id"], h["name"]))
    missing, detail = {}, {}
    for team, grp in seq.groupby("team"):
        past = []  # game ids of this team's finished games so far
        for r in grp.itertuples():
            if len(past) >= lookback + 3:
                recent = past[-10:]
                rot = set().union(*[played.get((team, gid), set()) for gid in recent[:-lookback]])
                sat = [pid for pid in rot if all(pid not in played.get((team, gid), set()) for gid in past[-lookback:])]
                tot, rows = 0.0, []
                for pid in sat:
                    v = latest_val.get(pid)
                    if v and v[1] >= ROTATION_MIN:
                        tot += v[0]
                        rows.append({"team": r.home if r.side == "home" else r.away, "player": names.get(pid, pid),
                                     "status": f"Missed last {lookback} games", "value": round(v[0], 2)})
                missing[(r.id, r.side)] = (tot, rows)
            if r.state == "post" and (team, r.id) in played:
                past.append(r.id)
                for pid in played[(team, r.id)]:
                    if (r.id, pid) in vals.index:
                        v = vals.loc[(r.id, pid)]
                        if v["value"] == v["value"]:
                            latest_val[pid] = (float(v["value"]), float(v["min_avg"]))
    f, det = {}, {}
    for gid in order["id"]:
        hm, aw = missing.get((gid, "home"), (0.0, [])), missing.get((gid, "away"), (0.0, []))
        f[gid] = aw[0] - hm[0]
        if hm[1] or aw[1]:
            det[gid] = sorted(hm[1] + aw[1], key=lambda x: -x["value"])
    return f, det


NEWS_MIN_VALUE = 3.0   # roughly a starter; bench changes rarely move a line
NEWS_WINDOW_H = 12
BIG = {"Out", "Doubtful"}


def news(slate, now):
    """Status changes for key players in games starting soon, since the last run.
    Returns [(game_id, team, player, old_status, new_status)]. Used to re-check prices right away,
    since the slower books often trail the sharp line for a few minutes after news."""
    f = store.DATA / "injury_seen.json"
    seen = json.loads(f.read_text()) if f.exists() else {}
    t0 = pd.Timestamp(now)
    out, cur = [], {}
    for g in slate or []:
        t = pd.Timestamp(g["date"])
        if not (t0 < t <= t0 + pd.Timedelta(hours=NEWS_WINDOW_H)):
            continue
        gid = str(g["id"])
        now_st = {r["player"]: [r["status"], r["team"]] for r in g.get("injuries") or [] if r["value"] >= NEWS_MIN_VALUE}
        cur[gid] = now_st
        if gid not in seen:
            continue  # first look at this game: nothing to compare
        before = seen[gid]
        for pl in set(before) | set(now_st):
            a = (before.get(pl) or [None])[0]
            b = (now_st.get(pl) or [None])[0]
            if a == b:
                continue
            if (b in BIG) != (a in BIG):  # ruled out, or back in
                team = (now_st.get(pl) or before.get(pl))[1]
                out.append((gid, team, pl, a or "available", b or "off the report"))
    f.write_text(json.dumps(cur))
    return out
