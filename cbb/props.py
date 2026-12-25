"""Player props (NBA, NFL) from The Odds API, valued against a consensus fair price.

Pinnacle's props aren't in the feed, so the fair price for a prop is the median vig-free
chance across 4+ US books quoting the same player, stat and number. A DraftKings/FanDuel price
that beats it by 4%+ is a candidate. Props are checked shortly before games, when lineups
and injury news are settled and soft books are slowest to adjust.

Grading reads each player's final stat line from ESPN's box score.
"""
import datetime as dt
import json
import os
import re
import time
import urllib.request

import pandas as pd

from . import espn, model, odds, store

MIN_EV = 0.04
MIN_BOOKS = 4
PROP_BOOKS = ["draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet", "betrivers", "fanatics",
              "bovada", "betonlineag", "ballybet"]
FRIEND_PROP_BOOKS = ["draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet", "betrivers", "fanatics"]
MARKETS = {
    "nba": {"player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
            "player_threes": "threes"},
    "nfl": {"player_pass_yds": "passing yards", "player_rush_yds": "rushing yards",
            "player_reception_yds": "receiving yards", "player_receptions": "receptions"},
}
# when to check (Eastern), and how far ahead games must start
SCHEDULE = {
    "nba": [(None, "15:00"), (None, "18:00")],
    "nfl": [({6}, "10:30"), ({6}, "11:50"), ({6}, "15:15"), ({5}, "15:15"), ({3}, "19:15"), ({0}, "19:15")],
}
WINDOW_H = {"nba": 9, "nfl": 6}
# Dec 25, 2026: props are pulled once per game, NEAR_MIN minutes before it starts, instead of at the fixed times
# above (those left late NBA games and holiday NFL games with stale or no prices by the time the 1-hour card
# window opened). About 4 credits per game.
NEAR_MIN = (25, 60)
RESERVE = 1500  # never let props push monthly credits below this


def _norm(name):
    s = re.sub(r"[^a-z ]", "", str(name or "").lower().replace(".", "").replace("'", ""))
    s = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", s)
    return " ".join(s.split())


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "personal-betting-model"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r), r.headers.get("x-requests-remaining")


FORCE = {}  # sport -> set of game ids to re-pull now (injury news)


def due(sport, now):
    if sport not in SCHEDULE or not os.environ.get("ODDS_API_KEY"):
        return False
    st = odds.load_state()
    rem = st.get("remaining")
    if rem is not None and rem < RESERVE:
        return False
    if os.environ.get("CBB_FAKE_FORCE_ODDS"):
        return True
    last = st.get("props_last", {}).get(sport)
    saved = odds.SCHEDULE
    odds.SCHEDULE = SCHEDULE  # reuse the slot logic
    try:
        slot = odds.due_slot(sport, now, dt.datetime.fromisoformat(last) if last else None)
    finally:
        odds.SCHEDULE = saved
    return slot is not None


def fetch(sport, slate, now, only=None):
    """Pull props for games starting soon (or just the `only` game ids). Returns {espn_game_id: event_json}."""
    key, mk = store.SPORT.odds_key, ",".join(MARKETS[sport])
    if os.environ.get("CBB_FAKE"):
        from tests.fake_espn import fake_props
        evs = fake_props(slate, MARKETS[sport])
        return {g: e for g, e in evs.items()}, None
    api = os.environ["ODDS_API_KEY"]
    events, _ = _get(f"{odds.API}/{key}/events?apiKey={api}")  # free call
    soon = [e for e in events if pd.Timestamp(e["commence_time"]) > pd.Timestamp(now)
            and pd.Timestamp(e["commence_time"]) <= pd.Timestamp(now) + pd.Timedelta(hours=WINDOW_H[sport])]
    m = odds.match(slate, soon)
    by_event = {e["id"]: gid for gid, e in m.items()}
    out, rem = {}, None
    for e in soon:
        if e["id"] not in by_event or (only and str(by_event[e["id"]]) not in only):
            continue
        try:
            d, rem = _get(f"{odds.API}/{key}/events/{e['id']}/odds?apiKey={api}&bookmakers={','.join(PROP_BOOKS)}"
                          f"&markets={mk}&oddsFormat=american&dateFormat=iso")
            out[by_event[e["id"]]] = odds.novig_net(d)
        except Exception as ex:
            print(f"  ! props {e['home_team']}: {ex}", flush=True)
        time.sleep(0.3)
    return out, (int(float(rem)) if rem is not None else None)


def edges(event, sport, mp=None, w=0.0):
    """Best DraftKings/FanDuel price for each player/stat/number, valued at the consensus fair chance."""
    quotes = {}  # (player, stat, point) -> {book: (over_price, under_price, title)}
    for b in event.get("bookmakers", []):
        for m in b.get("markets", []):
            stat = MARKETS[sport].get(m["key"])
            if not stat:
                continue
            for o in m.get("outcomes", []):
                if o.get("point") is None or o.get("description") is None:
                    continue
                k = (o["description"], stat, float(o["point"]))
                if abs(float(o.get("price") or 0)) < 100:
                    continue  # not a real American price
                q = quotes.setdefault(k, {}).setdefault(b["key"], [None, None, b["title"]])
                q[0 if o["name"] == "Over" else 1] = float(o["price"])
    out = []
    for (player, stat, point), bk in quotes.items():
        if float(point).is_integer():
            continue  # integer numbers can push; keep it simple
        fair = [odds._devig(o, u) for o, u, _ in bk.values() if o is not None and u is not None]
        if len(fair) < MIN_BOOKS:
            continue
        p_over = float(pd.Series(fair).median())
        if w and mp and (player, stat, point) in mp:  # props model, once it has earned a say
            p_over = (1 - w) * p_over + w * mp[(player, stat, point)]
        for book in FRIEND_PROP_BOOKS:
            if book not in bk:
                continue
            o, u, title = bk[book]
            for side, price, p in (("over", o, p_over), ("under", u, 1 - p_over)):
                if price is None:
                    continue
                out.append({"market": "prop", "player": player, "stat": stat, "side": side, "line": point,
                            "odds": price, "p": p, "push": 0.0, "ev": model.ev(p, 0.0, price), "book": book,
                            "book_title": title, "n_books": len(fair)})
    return sorted(out, key=lambda x: -x["ev"])


def apply(slate, now, proj=None):
    """Attach prop edges to slate games (g['props']); fetch at scheduled times, else reuse the last pull."""
    sport = store.SPORT.key
    if sport not in MARKETS:
        return
    f = store.DATA / "props_latest.json"
    st0 = odds.load_state()
    rem0 = st0.get("remaining")
    pulled = {k: v for k, v in st0.get("props_near", {}).get(sport, {}).items()
              if pd.Timestamp(v) > pd.Timestamp(now) - pd.Timedelta(days=1)}
    mins = lambda g: (pd.Timestamp(g["date"]) - pd.Timestamp(now)).total_seconds() / 60
    near = {str(g["id"]) for g in slate if NEAR_MIN[0] <= mins(g) <= NEAR_MIN[1] and str(g["id"]) not in pulled}
    news = {str(x) for x in FORCE.get(sport) or []}
    only = near | news
    if os.environ.get("CBB_FAKE_FORCE_ODDS"):
        only = {str(g["id"]) for g in slate}
    if only and not os.environ.get("ODDS_API_KEY") and not os.environ.get("CBB_FAKE"):
        only = set()
    if only and rem0 is not None and rem0 < (RESERVE if not news - near else RESERVE // 3):
        print("Props: no pull (credits below reserve)", flush=True)
        only = set()
    if not only:
        print("Props: no game in the pre-game props window", flush=True)
    else:
        try:
            evs, rem = fetch(sport, slate, now, only)
            st = odds.load_state()
            old = json.loads(f.read_text()) if f.exists() else {"time": now.isoformat(), "events": {}}
            start = {str(g["id"]): g["date"] for g in slate}
            keep = {k: v for k, v in old["events"].items()   # drop games that started 6+ hours ago
                    if k not in start or pd.Timestamp(start[k]) > pd.Timestamp(now) - pd.Timedelta(hours=6)}
            times = {**{k: old.get("times", {}).get(k, old["time"]) for k in keep}, **{str(k): now.isoformat() for k in evs}}
            evs = {**keep, **{str(k): v for k, v in evs.items()}}
            for k in near:
                pulled[k] = now.isoformat()
            st.setdefault("props_near", {})[sport] = pulled
            st.setdefault("props_last", {})[sport] = now.isoformat()
            if rem is not None:
                st["remaining"] = rem
            odds.save_state(st)
            f.write_text(json.dumps({"time": now.isoformat(), "events": evs, "times": times}))
            print(f"Props: pulled {len(only)} game(s) {'~45 min before start' if near else ''}{' + after injury news' if news else ''} ({rem} credits left)", flush=True)
        except Exception as e:
            print(f"  ! props fetch failed: {e}", flush=True)
    if not f.exists():
        return
    snap = json.loads(f.read_text())
    n = 0
    for g in slate:
        e = snap["events"].get(str(g["id"]))
        if not e:
            continue
        t_pull = snap.get("times", {}).get(str(g["id"]), snap["time"])
        mp = proj.probs(g, e, t_pull) if proj is not None else None
        allp = [x for x in edges(e, sport, mp, proj.w if proj is not None and proj.ok else 0.0) if x["ev"] >= 0.0]
        g["props"] = [x for x in allp if x["book"] in odds.BETTABLE][:20]
        g["props_all"] = [x for x in allp if x["ev"] >= 0.02][:120]  # friends' books too
        g["props_time"] = snap.get("times", {}).get(str(g["id"]), snap["time"])
        n += sum(1 for x in g["props"] if x["ev"] >= MIN_EV)
    print(f"Props: {n} prices at {MIN_EV:.0%}+ over the consensus", flush=True)


# ---------- grading ----------

def stats_file(sport):
    return store.ROOT / "data" / sport / "prop_stats.json"


NBA_KEYS = {"points": "points", "rebounds": "rebounds", "assists": "assists"}


def parse_stats(d, sport):
    """{normalized player name: {stat: value}} from an ESPN game summary."""
    out = {}
    for t in (d.get("boxscore") or {}).get("players") or []:
        for cat in t.get("statistics") or []:
            keys = cat.get("keys") or []
            for a in cat.get("athletes") or []:
                if a.get("didNotPlay") or not a.get("stats"):
                    continue
                name = _norm((a.get("athlete") or {}).get("displayName"))
                v = dict(zip(keys, a["stats"]))
                rec = out.setdefault(name, {})
                if sport == "nba":
                    for k, stat in NBA_KEYS.items():
                        if k in v:
                            rec[stat] = espn._num(v[k])
                    tp = v.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted")
                    if tp:
                        rec["threes"] = espn._num(str(tp).split("-")[0])
                else:
                    if "passingYards" in v:
                        rec["passing yards"] = espn._num(v["passingYards"])
                    if "rushingYards" in v:
                        rec["rushing yards"] = espn._num(v["rushingYards"])
                    if "receivingYards" in v:
                        rec["receiving yards"] = espn._num(v["receivingYards"])
                    if "receptions" in v:
                        rec["receptions"] = espn._num(v["receptions"])
    return out


def collect(finals, needed):
    """Fetch box scores for finished games that have ungraded props. needed: {(sport, game_id)}."""
    for sport in ("nba", "nfl"):
        f = stats_file(sport)
        have = json.loads(f.read_text()) if f.exists() else {}
        todo = [gid for sp, gid in needed if sp == sport and gid not in have
                and (finals.get((sp, gid)) or ("",))[0] in ("post", "canceled")]
        for gid in todo[:60]:
            try:
                if os.environ.get("CBB_FAKE"):
                    from tests.fake_espn import fake_prop_box
                    d = fake_prop_box(gid)
                else:
                    d = espn._get_json(f"{espn.API}/{SPORTS_PATH[sport]}/summary?event={gid}")
                have[gid] = parse_stats(d, sport)
            except Exception as e:
                print(f"  ! prop box {gid}: {e}", flush=True)
        if todo:
            f.write_text(json.dumps(have))


SPORTS_PATH = {"nba": "basketball/nba", "nfl": "football/nfl"}
_CACHE = {}


def actual(leg):
    """The player's final number for a prop leg (None if unknown or didn't play)."""
    sp = leg["sport"]
    if sp not in _CACHE:
        f = stats_file(sp)
        _CACHE[sp] = json.loads(f.read_text()) if f.exists() else {}
    rec = (_CACHE[sp].get(str(leg["game_id"])) or {}).get(_norm(leg["player"]))
    return None if rec is None else _stat(rec, leg)


def _stat(rec, leg):
    """NFL box scores only list a player under the stats he recorded: one who played (he's in the box
    somewhere) but caught or ran nothing had 0, and books grade the bet (Jaylen Wright, Dec 2026)."""
    v = rec.get(leg["stat"])
    return 0.0 if v is None and leg["sport"] == "nfl" else v


def result(leg):
    """'win' | 'loss' | 'void' | None for a prop leg."""
    sp = leg["sport"]
    if sp not in _CACHE:
        f = stats_file(sp)
        _CACHE[sp] = json.loads(f.read_text()) if f.exists() else {}
    box = _CACHE[sp].get(str(leg["game_id"]))
    if box is None:
        return None
    rec = box.get(_norm(leg["player"]))
    v = None if rec is None else _stat(rec, leg)
    if v is None:
        return "void"  # didn't play (books void these)
    res = (v - leg["line"]) * (1 if leg["side"] == "over" else -1)
    return "win" if res > 0 else "loss" if res < 0 else "push"
