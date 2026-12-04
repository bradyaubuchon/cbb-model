"""Shared picks for friends.

Each run publishes every qualifying edge at every US book a friend can pick (docs/picks.json)
plus recent final scores and prop stat lines (docs/results.json). A friend's phone keeps its own
bankroll and builds its own card from these, with the same rules as yours. Nothing about your
bankroll is in either file.
"""
import hashlib
import json

import pandas as pd

from . import bankroll, odds, props, store
from .sports import ORDER

KEEP = ("id", "skip_key", "sport", "game_id", "date", "home", "away", "market", "side", "line", "odds", "book",
        "book_title", "ev", "p", "push", "label", "snap_time", "price_age_h", "stale", "play_to", "player", "stat")
RESULT_DAYS = 14
LAST = []


def _docs(name):
    return store.ROOT / "docs" / name


def _prop_games_file():
    return store.ROOT / "data" / "friends" / "prop_games.json"


def prop_games():
    """(sport, game_id) of games whose props were published recently, so their box scores get saved."""
    f = _prop_games_file()
    if not f.exists():
        return set()
    return {(sp, gid) for sp, d in json.loads(f.read_text()).items() for gid in d}


def candidates(slates, now, min_ev_fn=None, filt=None):
    out = []
    books = sorted(odds.FRIEND_BOOKS | set(props.FRIEND_PROP_BOOKS))
    for bk in books:
        per = {}
        for sp, slate in slates.items():
            gs = []
            for g in slate or []:
                m = g.get("market")
                g2 = dict(g)
                if m:
                    g2["market"] = {**m, "best": (g.get("market_books") or {}).get(bk, {})}
                g2["props"] = [x for x in (g.get("props_all") or []) if x["book"] == bk]
                if g2["props"] and not m:
                    g2["market"] = {"fair": {}, "best": {}, "snap_time": g.get("props_time")}
                gs.append(g2)
            per[sp] = gs
        out += bankroll.candidates(per, now, min_ev_fn)
    if filt:
        out = filt(out)
    for c in out:
        c["skip_key"] = bankroll.skip_key(c)
        c["why"] = bankroll._skip_reason(c, now)
        c["day"] = bankroll.card_day(c["date"], now)
    return out


def publish(slates, now, min_ev_fn=None, filt=None, finals=None):
    cands = candidates(slates, now, min_ev_fn, filt)
    global LAST
    LAST = cands
    rows = []
    for c in cands:
        r = {k: c.get(k) for k in KEEP if c.get(k) is not None or k in ("line",)}
        F = c.get("fair") or {}
        r["fair"] = {k: F.get(k) for k in ("margin", "total", "home_p", "source", "n_books") if F.get(k) is not None}
        r["why"], r["day"] = c["why"], c["day"]
        rows.append(r)
    picks = {"updated": now.isoformat(),
             "rules": {"unit_pct": bankroll.UNIT_PCT, "max_bet_pct": bankroll.MAX_BET_PCT,
                       "max_open_pct": bankroll.MAX_OPEN_PCT, "fav_cap": bankroll.FAV_CAP,
                       "pause_at": bankroll.PAUSE_AT, "pause_days": bankroll.PAUSE_DAYS},
             "books": {b: t for b, t in BOOK_TITLES.items()},
             "cands": rows}
    _docs("picks.json").write_text(json.dumps(picks, default=str, separators=(",", ":")))

    # remember which games had props on offer, so their stat lines get saved for grading
    f = _prop_games_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    pg = json.loads(f.read_text()) if f.exists() else {}
    for c in cands:
        if c["market"] == "prop":
            pg.setdefault(c["sport"], {})[str(c["game_id"])] = c["date"]
    cut = now - pd.Timedelta(days=RESULT_DAYS)
    pg = {sp: {g: d for g, d in v.items() if pd.Timestamp(d) > cut} for sp, v in pg.items()}
    f.write_text(json.dumps(pg))

    # recent finals and prop stat lines, for grading on the phone
    finals = finals if finals is not None else bankroll.load_finals()
    res = {"updated": now.isoformat(), "games": {}, "props": {}}
    for (sp, gid), (state, hs, as_, date) in finals.items():
        try:
            t = pd.Timestamp(date)
            t = t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")
        except Exception:
            continue
        if cut <= t <= now + pd.Timedelta(days=1) and state in ("post", "canceled"):
            res["games"].setdefault(sp, {})[str(gid)] = [state, None if hs != hs else float(hs),
                                                         None if as_ != as_ else float(as_)]
    for sp in ("nba", "nfl"):
        sf = props.stats_file(sp)
        if sf.exists():
            st = json.loads(sf.read_text())
            keep = res["games"].get(sp, {})
            res["props"][sp] = {g: v for g, v in st.items() if g in keep}
    _docs("results.json").write_text(json.dumps(res, separators=(",", ":")))
    v = hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()[:10]
    return v, len(rows)


BOOK_TITLES = {"draftkings": "DraftKings", "fanduel": "FanDuel", "betmgm": "BetMGM", "williamhill_us": "Caesars",
               "betrivers": "BetRivers", "espnbet": "theScore Bet", "novig": "Novig", "fanatics": "Fanatics"}
