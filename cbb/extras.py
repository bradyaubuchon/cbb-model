"""Team totals (NBA, college basketball): TRACKING ONLY, nothing goes on the card.

Started Dec 15, 2026 at Brady's request, to see whether these lines give more good bets than full-game lines.
1st-half spreads/totals were tracked too until Dec 20, 2026: 0 edges in 230 games (grading still supports them).
Same method as the main model: Pinnacle's price (vig removed) is the fair price; a price at one of Brady's
books that beats it by 2%+ is logged. Each game is pulled once when it comes within an hour of tip-off and,
if it had an edge, once more just before tip-off for the closing price (CLV). Graded from ESPN period scores.

Log: data/learn/extras_log.csv. Summary: docs/extras.json (read by the morning check).
Cost: one event-odds call per pull, 1 credit per market returned (<= 1). Capped per day; skipped when credits are low.
"""
import datetime as dt
import json
import os
import time
import urllib.request

import pandas as pd

from . import espn, model, odds, store

SPORTS = ["nba", "ncaam"]
MARKETS = "team_totals"   # add "spreads_h1,totals_h1" to track 1st halves again
BOOKS = ["pinnacle", "draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet", "novig"]
BETTABLE = BOOKS[1:]
MIN_EV = 0.02
OPEN_H = 1.0          # first pull: game starts within this many hours (same as the card window)
CLOSE_MIN = 13        # closing pull: game starts within this many minutes
DAILY_CAP = 110       # credits/day for this experiment
MIN_PER_DAY = 450     # skip if remaining credits / days left in the month is below this
COLS = ["key", "sport", "game_id", "date", "market", "side", "team", "line", "book", "first_t", "first_odds",
        "first_ev", "fair_open", "hours_to_start", "close_t", "fair_close", "clv", "result", "profit", "h1", "final"]


def _log_file():
    return store.ROOT / "data" / "learn" / "extras_log.csv"


def _state_file():
    return store.ROOT / "data" / "extras_state.json"


def _load_log():
    f = _log_file()
    txt = {c: object for c in ("key", "sport", "game_id", "date", "market", "side", "team", "book", "first_t",
                               "close_t", "result", "h1", "final")}
    d = pd.read_csv(f, dtype=txt) if f.exists() else pd.DataFrame(columns=COLS)
    return d.reindex(columns=COLS).astype({c: object for c in txt})


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "personal-betting-model"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r), r.headers.get("x-requests-remaining"), r.headers.get("x-requests-last")


def _dec(o):
    o = float(o)
    return 1 + o / 100 if o > 0 else 1 + 100 / -o


def _fair(ev):
    """{(market, side, team, line): fair chance} from Pinnacle, vig removed."""
    out = {}
    for b in ev.get("bookmakers", []):
        if b["key"] != "pinnacle":
            continue
        for m in b.get("markets", []):
            groups = {}
            for o in m.get("outcomes", []):
                if o.get("point") is None or o.get("price") is None:
                    continue
                team = (o.get("description") or "") if m["key"] == "team_totals" else ""
                groups.setdefault(team, []).append(o)
            for team, oc in groups.items():
                if len(oc) != 2:
                    continue
                a, b2 = oc
                pa = odds._devig(float(a["price"]), float(b2["price"]))
                for o, p in ((a, pa), (b2, 1 - pa)):
                    out[(m["key"], o["name"], team, float(o["point"]))] = p
    return out


def _edges(ev):
    fair = _fair(ev)
    out = []
    for b in ev.get("bookmakers", []):
        if b["key"] not in BETTABLE:
            continue
        for m in b.get("markets", []):
            for o in m.get("outcomes", []):
                if o.get("point") is None or o.get("price") is None or abs(float(o["price"])) < 100:
                    continue
                team = (o.get("description") or "") if m["key"] == "team_totals" else ""
                k = (m["key"], o["name"], team, float(o["point"]))
                if k not in fair:
                    continue   # Pinnacle has a different number (or none): no fair price
                p = fair[k]
                out.append({"market": m["key"], "side": o["name"], "team": team, "line": float(o["point"]),
                            "book": b["key"], "odds": float(o["price"]), "p": p, "ev": p * _dec(o["price"]) - 1})
    return out, fair


def run(slates, now):
    """Pull and log. slates: {sport: [game dicts]} from this update."""
    if not os.environ.get("ODDS_API_KEY") or os.environ.get("CBB_FAKE"):
        return "skipped (no key)"
    now = pd.Timestamp(now)
    rem = odds.load_state().get("remaining")
    if rem is None or rem / odds._days_left(now.to_pydatetime()) < MIN_PER_DAY:
        return f"skipped (credits: {rem})"
    stf = _state_file()
    st = json.loads(stf.read_text()) if stf.exists() else {}
    day = store.now_et().date().isoformat()
    if st.get("day") != day:
        st = {"day": day, "used": 0, "pulled": {k: v for k, v in st.get("pulled", {}).items()
                                                  if pd.Timestamp(v.get("date")) > now - pd.Timedelta(hours=12)}}
    log = _load_log()
    have = set(log["key"]) if len(log) else set()
    per = len(MARKETS.split(","))   # most credits one pull can cost
    api, n_open, n_close, n_new = os.environ["ODDS_API_KEY"], 0, 0, 0
    for sport in SPORTS:
        slate = slates.get(sport) or []
        due = []
        for g in slate:
            t = pd.Timestamp(g["date"])
            mins = (t - now).total_seconds() / 60
            ps = st["pulled"].get(f"{sport}:{g['id']}", {})
            if 0 < mins <= OPEN_H * 60 and not ps.get("open"):
                due.append((g, "open"))
            elif 0 < mins <= CLOSE_MIN and ps.get("open") and ps.get("edges") and not ps.get("close"):
                due.append((g, "close"))
        if not due:
            continue
        key = store.SPORTS[sport].odds_key
        try:
            events, _, _ = _get(f"{odds.API}/{key}/events?apiKey={api}")   # free
        except Exception as e:
            print(f"  ! extras {sport} events: {e}", flush=True)
            continue
        m = odds.match([g for g, _ in due], events)
        for g, kind in due:
            if st["used"] + per > DAILY_CAP:
                break
            e = m.get(g["id"])
            ps = st["pulled"].setdefault(f"{sport}:{g['id']}", {"date": g["date"]})
            if not e:
                ps[kind] = "no match"
                continue
            try:
                d, rem, last = _get(f"{odds.API}/{key}/events/{e['id']}/odds?apiKey={api}&bookmakers={','.join(BOOKS)}"
                                    f"&markets={MARKETS}&oddsFormat=american&dateFormat=iso")
                odds.novig_net(d)
            except Exception as ex:
                print(f"  ! extras {g.get('home')}: {ex}", flush=True)
                continue
            st["used"] += int(float(last or per))
            ps[kind] = now.isoformat()
            eds, fair = _edges(d)
            hrs = (pd.Timestamp(g["date"]) - now).total_seconds() / 3600
            if kind == "open":
                n_open += 1
                rows = []
                for c in eds:
                    if c["ev"] < MIN_EV:
                        continue
                    k = f"{sport}|{g['id']}|{c['market']}|{c['side']}|{c['team']}|{c['line']}|{c['book']}"
                    if k in have:
                        continue
                    have.add(k)
                    rows.append({"key": k, "sport": sport, "game_id": str(g["id"]), "date": g["date"], "market": c["market"],
                                 "side": c["side"], "team": c["team"], "line": c["line"], "book": c["book"],
                                 "first_t": now.isoformat(), "first_odds": c["odds"], "first_ev": round(c["ev"], 4),
                                 "fair_open": round(c["p"], 4), "hours_to_start": round(hrs, 3)})
                ps["edges"] = len(rows)
                n_new += len(rows)
                if rows:
                    log = pd.concat([log, pd.DataFrame(rows)], ignore_index=True)
            else:
                n_close += 1
                sel = (log["sport"] == sport) & (log["game_id"].astype(str) == str(g["id"]))
                for i in log.index[sel]:
                    r = log.loc[i]
                    team = "" if pd.isna(r["team"]) else r["team"]
                    p = fair.get((r["market"], r["side"], team, float(r["line"])))
                    log.loc[i, "close_t"] = now.isoformat()
                    if p is not None:
                        log.loc[i, "fair_close"] = round(p, 4)
                        log.loc[i, "clv"] = round(p * _dec(r["first_odds"]) - 1, 4)
            time.sleep(0.3)
    log = log.reindex(columns=COLS)
    _log_file().parent.mkdir(parents=True, exist_ok=True)
    log.to_csv(_log_file(), index=False)
    stf.write_text(json.dumps(st, indent=1))
    return f"{n_open} games opened, {n_close} closed, {n_new} new edges ({st['used']} credits today)"


def _scores(sport, day):
    """{espn_id: (home_h1, away_h1, home_final, away_final)} for finished games on an ET day."""
    store.set_sport(sport)
    out = {}
    for e in espn.scoreboard(day.replace("-", "")):
        comp = (e.get("competitions") or [{}])[0]
        st = ((comp.get("status") or {}).get("type") or {})
        if not st.get("completed"):
            continue
        t = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        h, a = t.get("home"), t.get("away")
        if not h or not a:
            continue
        def h1(c):
            ls = [float(x.get("value", x.get("displayValue", 0)) or 0) for x in c.get("linescores") or []]
            n = 2 if sport == "nba" else 1
            return sum(ls[:n]) if len(ls) >= n * 2 else None
        try:
            out[str(e["id"])] = (h1(h), h1(a), float(h["score"]), float(a["score"]),
                                 (h.get("team") or {}).get("displayName"), (a.get("team") or {}).get("displayName"))
        except Exception:
            continue
    return out


def grade(now):
    log = _load_log()
    if not len(log):
        return 0
    now = pd.Timestamp(now)
    todo = log[log["result"].isna() & (pd.to_datetime(log["date"], utc=True) < now - pd.Timedelta(hours=3))]
    if not len(todo):
        return 0
    cur = store.SPORT.key
    n = 0
    try:
        days = todo.assign(d=pd.to_datetime(todo["date"], utc=True).dt.tz_convert("America/New_York").dt.date.astype(str))
        for (sport, day), grp in days.groupby(["sport", "d"]):
            try:
                sc = _scores(sport, day)
            except Exception as e:
                print(f"  ! extras grade {sport} {day}: {e}", flush=True)
                continue
            for i, r in grp.iterrows():
                s = sc.get(str(r["game_id"]))
                if not s or s[0] is None:
                    continue
                hh, ah, hf, af, hname, aname = s
                line, side = float(r["line"]), r["side"]
                if r["market"] == "totals_h1":
                    tot = hh + ah
                    diff = (tot - line) if side == "Over" else (line - tot)
                elif r["market"] == "spreads_h1":
                    sh, sa = odds._sim(side, hname or ""), odds._sim(side, aname or "")
                    if max(sh, sa) < 0.5:
                        continue
                    mine, theirs = (hh, ah) if sh >= sa else (ah, hh)
                    diff = mine + line - theirs
                else:  # team_totals: full game, overtime included
                    team = r["team"]
                    sh, sa = odds._sim(team, hname or ""), odds._sim(team, aname or "")
                    if max(sh, sa) < 0.5:
                        continue
                    pts = hf if sh >= sa else af
                    diff = (pts - line) if side == "Over" else (line - pts)
                res = "win" if diff > 0 else "loss" if diff < 0 else "push"
                log.loc[i, "result"] = res
                log.loc[i, "profit"] = round(_dec(r["first_odds"]) - 1, 4) if res == "win" else (-1.0 if res == "loss" else 0.0)
                log.loc[i, "h1"] = f"{ah:g}-{hh:g}"
                log.loc[i, "final"] = f"{af:g}-{hf:g}"
                n += 1
    finally:
        store.set_sport(cur)
    log.to_csv(_log_file(), index=False)
    return n


def report(now):
    """docs/extras.json: how each market is doing (one row per book's edge, and one bet per game)."""
    log = _load_log()
    def agg(x):
        g = x[x["result"].isin(["win", "loss", "push"])]
        c = x[x["clv"].notna()]
        return {"edges": int(len(x)), "graded": int(len(g)), "w": int((g["result"] == "win").sum()),
                "l": int((g["result"] == "loss").sum()), "units": round(float(g["profit"].sum()), 2) if len(g) else 0.0,
                "roi": round(float(g["profit"].mean()), 4) if len(g) else None,
                "with_close": int(len(c)), "beat_close": round(float((c["clv"] > 0).mean()), 3) if len(c) else None,
                "avg_clv": round(float(c["clv"].mean()), 4) if len(c) else None}
    out = {"updated": pd.Timestamp(now).isoformat(), "tracking_only": True, "since": "2026-12-15",
           "all": agg(log) if len(log) else None, "by_market": {}, "by_sport": {}, "by_book": {}}
    if len(log):
        for col, k in (("market", "by_market"), ("sport", "by_sport"), ("book", "by_book")):
            out[k] = {str(v): agg(g) for v, g in log.groupby(col)}
        best = log.sort_values("first_ev").groupby(["sport", "game_id", "market"]).tail(1)
        out["one_per_game_market"] = agg(best)
    (store.ROOT / "docs" / "extras.json").write_text(json.dumps(out, indent=1))
    return out
