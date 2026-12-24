"""Brady's bankroll challenge: ledger, grading, unit size, and today's suggested bets.

The phone app writes only data/bankroll/actions.json (deposits, placed bets, cancels,
pause overrides). Every update run reads it, grades finished bets against final scores,
and publishes docs/bankroll.json, which includes today's suggested singles and parlays.

Rules (agreed Nov 28, 2026):
  unit      = 5% of the bankroll at the start of today (ET)
  card      = the app's picks; Brady bets all of them. A DraftKings/FanDuel edge makes the card if
              its price is fresh (<= 2h), Pinnacle set the fair price, odds are -200 or better, the
              game starts within 24h, and it clears the market's minimum edge. One per game, no
              limit on count. Sized 0.5x-2x units by edge (favorites bet to WIN the amount,
              underdogs RISK it), max 10% of bankroll per bet.
  big slates = if open bets + the card would exceed 100% of the bankroll (the cash you have), every card stake
              shrinks evenly to fit (no bet is dropped)
  parlays   = only from good edges that did NOT make the card, 2-3 legs, same book,
              different games, fresh prices, combined edge >= 8%, 0.5-1% of bankroll each
  loss limit= if the bankroll falls to 50% of its high point, pause suggestions for 3 days
"""
import datetime as dt
import itertools
import json
import math

import pandas as pd

from . import model, props, secure, store
from .sports import ORDER, SPORTS

UNIT_PCT = 0.05
MAX_BET_PCT = 0.10
MAX_OPEN_PCT = 1.00  # no daily cap: stakes only trimmed if they'd exceed the cash you have
PARLAY_PCT = (0.005, 0.01)
FAV_CAP = -200          # no favorite longer than this on the card
# Card timing (Dec 8, 2026): only bet when the game starts within this many hours. From 1,470 graded edges,
# 72% of those found within an hour beat the closing line vs ~45% found earlier, at every edge size.
# Earlier edges wait in "coming up" and join the card if they're still good once inside the window.
CARD_WINDOW_H = 1.0
# Per-book minimum edge for the card (Dec 10, 2026). Novig, fee counted: ~200 near-game bets under 5% were
# break-even at the close (-0.5%); 5%+ held +3.3%. Other books: under ~30 bets each, no change yet.
BOOK_MIN_EV = {}  # was {"novig": 0.05} until Dec 24, 2026 (Novig is now in BOOK_BLOCK)
# Books kept off the card but still logged and graded (Dec 24, 2026). Novig, fee counted: 424 near-game edges,
# 40% beat the close, -1.3% avg; bigger edges did worse (5%+: 13% beat, -2.1%).
BOOK_BLOCK = {"novig": "Novig is off the card for now (still tracked)"}
# Bet types kept off the card but still logged and graded in data/learn/booklog.csv (Dec 23, 2026).
# College unders: 110 near-game bets, 28% beat the close, -2.8% avg (overs were break-even, so they stay).
CARD_BLOCK = {("ncaam", "total", "under"): "college unders are off the card for now (still tracked)"}
CARD_CUTOFF_HOUR = 6    # games before 6 AM ET count as the previous day's card
PARLAY_MIN_EV = 0.08
MIN_EV = 0.015          # lowest minimum any market can have (per-market minimums live in learn.py)
CONSENSUS_MIN_EV = 0.03 # games Pinnacle doesn't price: fair line from 5+ other books, bigger edge needed
CONSENSUS_MIN_BOOKS = 5
STALE_H = 2.0           # games starting soon: price must be this fresh
STALE_H_FAR = 8.0       # games more than 12h away move slowly; their prices stay valid longer
FAR_H = 12.0
PARLAY_FRESH_H = 2.0
PAUSE_AT = 0.0      # loss pause turned off (by request)
PAUSE_DAYS = 3
PREVIEW_BANKROLL = 100.0  # used for stake sizes before the first deposit


def actions_file():
    return store.ROOT / "data" / "bankroll" / "actions.json"


def out_file():
    return store.ROOT / "docs" / "bankroll.json"


def load_actions():
    f = actions_file()
    if not f.exists():
        return []
    try:
        obj = json.loads(f.read_text())
    except Exception:
        return []
    if secure.is_enc(obj):  # saved by your phone with your passcode
        if not secure.key():
            raise RuntimeError("actions.json is passcode-protected but the BANKROLL_KEY secret isn't set")
        obj = secure.decrypt(obj, secure.key())  # a wrong key raises: better no update than an empty bankroll
    return obj.get("actions", [])


def _dec(odds):
    return 1 + (odds / 100 if odds > 0 else 100 / -odds)


def _american(dec):
    return round((dec - 1) * 100) if dec >= 2 else round(-100 / (dec - 1))


def _ts(x):
    return pd.Timestamp(x).tz_convert("UTC") if pd.Timestamp(x).tzinfo else pd.Timestamp(x, tz="UTC")


def _r2(x):
    return round(float(x) + 1e-9, 2)


# ---------- grading ----------

def load_finals():
    """{(sport, game_id): (state, home_score, away_score, date)} across all sports."""
    out = {}
    for sp in ORDER:
        f = store.ROOT / "data" / sp / "games.csv"
        if not f.exists():
            continue
        g = pd.read_csv(f, dtype={"id": str}, usecols=["id", "state", "home_score", "away_score", "date"])
        for r in g.itertuples():
            out[(sp, r.id)] = (r.state, r.home_score, r.away_score, r.date)
    return out


def _leg_result(leg, finals):
    """'win' | 'loss' | 'push' | 'void' | None (not finished)."""
    st = finals.get((leg["sport"], str(leg["game_id"])))
    if st is None:
        return None
    state, hs, as_, _ = st
    if state == "canceled":
        return "void"
    if state != "post" or hs != hs or as_ != as_:
        return None
    if leg["market"] == "prop":
        return props.result(leg)
    margin, tot = hs - as_, hs + as_
    mk, side, line = leg["market"], leg["side"], leg.get("line")
    if mk == "spread":
        res = (margin if side == "home" else -margin) + line
    elif mk == "total":
        res = (tot - line) * (1 if side == "over" else -1)
    else:
        res = margin if side == "home" else -margin
    return "win" if res > 0 else "loss" if res < 0 else "push"


def grade(bet, finals):
    """(result, profit) or (None, None) while open."""
    legs = bet["legs"] if bet.get("kind") == "parlay" else [bet]
    res = [_leg_result(l, finals) for l in legs]
    if "loss" in res:
        return "loss", -bet["stake"]
    if None in res:
        return None, None
    dec = 1.0
    for l, r in zip(legs, res):
        if r == "win":
            dec *= _dec(l["odds"])
    if dec == 1.0:
        return ("push" if "push" in res else "void"), 0.0
    return "win", bet["stake"] * (dec - 1)


def _final_of(leg, finals):
    """{'score': [away, home]} and, for props, {'actual': the player's number} - shown in History."""
    st = finals.get((leg["sport"], str(leg["game_id"])))
    out = {}
    if st and st[0] == "post" and st[1] == st[1] and st[2] == st[2]:
        out["score"] = [int(st[2]), int(st[1])]
    if leg.get("market") == "prop":
        try:
            v = props.actual(leg)
            if v is not None:
                out["actual"] = v
        except Exception:
            pass
    return out


def _add_finals(b, finals):
    if b.get("kind") == "parlay":
        b["legs"] = [{**l, **_final_of(l, finals)} for l in b.get("legs", [])]
    else:
        b.update(_final_of(b, finals))


def _settle_time(bet, finals):
    legs = bet["legs"] if bet.get("kind") == "parlay" else [bet]
    ts = [_ts(l["date"]) for l in legs]
    return max(ts) + pd.Timedelta(hours=3)


# ---------- ledger ----------

DEFAULT_SETTINGS = {"sports": ["ncaam", "nba", "nhl", "nfl"], "books": ["draftkings", "fanduel"],
                    "unit": {"type": "pct", "value": UNIT_PCT * 100}}


def unit_for(base, settings):
    u = (settings or DEFAULT_SETTINGS).get("unit") or DEFAULT_SETTINGS["unit"]
    v = float(u.get("value") or 0)
    return max(0.1, v if u.get("type") == "fixed" else v / 100 * base)


def ledger(actions, finals, now):
    deposits, bets, overrides, skips = [], {}, [], {}
    settings = dict(DEFAULT_SETTINGS)
    unit_hist = []  # (time, unit setting): a bet is counted in the unit size in effect when it was placed
    for a in sorted(actions, key=lambda a: a.get("t", "")):
        typ = a.get("type")
        if typ == "deposit":
            deposits.append(a)
        elif typ == "undo_deposit":  # a deposit/withdrawal recorded by mistake (e.g. moving money between books)
            deposits = [d for d in deposits if d.get("id") != a.get("dep")]
        elif typ == "bet":
            bets[a["id"]] = dict(a)
        elif typ == "cancel" and a.get("bet") in bets:
            b = bets[a["bet"]]
            first = min(_ts(l["date"]) for l in (b["legs"] if b.get("kind") == "parlay" else [b]))
            if a.get("dup") or _ts(a["t"]) < first:  # can't cancel after the game started, except a bet saved twice by mistake
                bets.pop(a["bet"])
        elif typ == "edit" and a.get("bet") in bets:  # you fixed a bet you saved wrong (side, line, odds, stake, book)
            bets[a["bet"]].update({k: a[k] for k in ("side", "line", "odds", "stake", "book", "label") if k in a})
        elif typ == "override_pause":
            overrides.append(_ts(a["t"]))
        elif typ == "skip" and a.get("key"):
            skips[a["key"]] = a
        elif typ == "unskip":
            skips.pop(a.get("key"), None)
        elif typ == "settings":  # sports, books and unit size you picked in the app
            settings.update({k: a[k] for k in ("sports", "books", "unit") if a.get(k)})
            if a.get("unit"):
                unit_hist.append((_ts(a["t"]), a["unit"]))

    events, open_bets, settled = [], [], []
    for d in deposits:
        events.append((_ts(d["t"]), float(d["amount"]), "deposit", d))
    for b in bets.values():
        res, prof = grade(b, finals)
        if res is None:
            open_bets.append(b)
        else:
            b = {**b, "result": res, "profit": _r2(prof)}
            _add_finals(b, finals)
            settled.append(b)
            events.append((max(_settle_time(b, finals), _ts(b["t"])), prof, "bet", b))
    events.sort(key=lambda e: e[0])

    def unit_at(t):
        """The unit on the day a bet was placed: 5% of that morning's bankroll plus that day's deposits."""
        d0 = pd.Timestamp(t).tz_convert(store.ET).normalize().tz_convert("UTC")
        d1 = d0 + pd.Timedelta(days=1)
        base = sum(dl for te, dl, k, _ in events if te < d0 or (k == "deposit" and te < d1))
        u = DEFAULT_SETTINGS["unit"]
        for ts, us in unit_hist:
            if ts <= t:
                u = us
        return unit_for(base, {"unit": u})

    for _, _, k, obj in events:
        if k == "bet":
            u = unit_at(_ts(obj["t"]))
            obj["unit"], obj["units"] = _r2(u), _r2(obj["profit"] / u)
    for b in open_bets:
        b["unit"] = _r2(unit_at(_ts(b["t"])))

    bal, peak, history = 0.0, 0.0, []
    pause = None  # (start, end)
    pauses = []
    for t, delta, kind, obj in events:
        bal += delta
        if kind == "deposit":
            peak = max(peak, bal)
        if pause and t >= pause[1]:
            peak = bal  # fresh start after a pause
            pause = None
        peak = max(peak, bal)
        if pause is None and peak > 0 and bal <= PAUSE_AT * peak and kind == "bet":
            pause = (t, t + pd.Timedelta(days=PAUSE_DAYS))
            pauses.append(pause)
        history.append({"t": t.isoformat(), "bal": _r2(bal), "kind": kind, "delta": _r2(delta)})
    paused = None
    if pause and now < pause[1] and not any(o >= pause[0] for o in overrides):
        paused = {"since": pause[0].isoformat(), "until": pause[1].isoformat()}

    day_start = pd.Timestamp(store.now_et().replace(hour=0, minute=0, second=0, microsecond=0)).tz_convert("UTC")
    # unit base: balance at the start of today, plus anything deposited today
    bal_day = sum(delta for t, delta, k, _ in events if t < day_start or k == "deposit")
    deposited = sum(float(d["amount"]) for d in deposits)
    open_risk = sum(b["stake"] for b in open_bets)

    # last week (Mon-Sun, ET) for the Monday recap
    now_et = store.now_et()
    mon = (now_et - dt.timedelta(days=now_et.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    w0, w1 = pd.Timestamp(mon - dt.timedelta(days=7)).tz_convert("UTC"), pd.Timestamp(mon).tz_convert("UTC")
    wk = [obj for t, _, k, obj in events if k == "bet" and w0 <= t < w1]
    recap = {"from": w0.isoformat(), "to": w1.isoformat(), "n": len(wk),
             "w": sum(x["result"] == "win" for x in wk), "l": sum(x["result"] == "loss" for x in wk),
             "p": sum(x["result"] in ("push", "void") for x in wk), "profit": _r2(sum(x["profit"] for x in wk)),
             "risked": _r2(sum(x["stake"] for x in wk if x["result"] in ("win", "loss"))),
             "start_balance": _r2(sum(d for t, d, _, _ in events if t < w0))}

    def stats(kind):
        if kind == "own":
            s = [b for b in settled if b.get("own")]
        else:
            s = [b for b in settled if not b.get("own") and (b.get("kind") == "parlay") == (kind == "parlay")]
        risked = sum(b["stake"] for b in s if b["result"] in ("win", "loss"))
        prof = sum(b["profit"] for b in s)
        return {"n": len(s), "w": sum(b["result"] == "win" for b in s), "l": sum(b["result"] == "loss" for b in s),
                "p": sum(b["result"] in ("push", "void") for b in s), "profit": _r2(prof),
                "units": _r2(sum(b.get("units", 0) for b in s)), "roi": (prof / risked) if risked else None}

    return {
        "balance": _r2(bal), "deposited": _r2(deposited), "profit": _r2(bal - deposited),
        "units": _r2(sum(b.get("units", 0) for b in settled)),
        "open_risk": _r2(open_risk), "available": _r2(bal - open_risk), "peak": _r2(peak),
        "day_start_balance": _r2(bal_day if deposits else 0), "paused": paused,
        "open": sorted(open_bets, key=lambda b: b.get("date") or b["legs"][0]["date"]),
        "settled": sorted(settled, key=lambda b: b["t"], reverse=True)[:5000],  # every graded bet (chart, calendar, history need them all)
        "history": history, "stats": {"single": stats("single"), "parlay": stats("parlay"), "own": stats("own")},
        "has_deposit": bool(deposits), "recap": recap, "settings": settings,
        # bets you chose to pass on; dropped two days after the game so the list stays short
        "skips": sorted(k for k, a in skips.items()
                        if not a.get("date") or _ts(a["date"]) > now - pd.Timedelta(days=2)),
    }


# ---------- suggestions ----------

def _label(g, mk, b):
    team = g["home"] if b["side"] == "home" else g["away"]
    if mk == "spread":
        return f"{team} {b['line']:+g}"
    if mk == "total":
        return f"{'Over' if b['side'] == 'over' else 'Under'} {b['line']:g}"
    return f"{team} to win"


def skip_key(c):
    """Same bet regardless of book, line or price, so a skipped bet stays skipped when the odds move."""
    if c.get("kind") == "parlay":
        return c["id"]
    if c["market"] == "prop":
        return f"{c['sport']}:{c['game_id']}:prop:{c['player']}:{c['stat']}:{c['side']}"
    return f"{c['sport']}:{c['game_id']}:{c['market']}:{c['side']}"


def _round_stake(x):
    return max(0.1, math.floor(x * 10 + 1e-9) / 10)  # dimes; never round a stake up


def candidates(slates, now, min_ev_fn=None):
    """Every flagged DraftKings/FanDuel edge on a game that hasn't started: best market per game."""
    out = []
    for sp, slate in slates.items():
        for g in slate or []:
            m = g.get("market")
            if not m or _ts(g["date"]) <= now:
                continue
            age_h = (now - _ts(m["snap_time"])).total_seconds() / 3600
            for x in g.get("props") or []:
                if x["ev"] < (min_ev_fn(sp, "prop") if min_ev_fn else props.MIN_EV):
                    continue
                pa = (now - _ts(g["props_time"])).total_seconds() / 3600
                out.append({
                    "id": f"{sp}:{g['id']}:prop:{x['player']}:{x['stat']}:{x['side']}:{x['line']}:{x['book']}",
                    "sport": sp, "game_id": str(g["id"]), "date": g["date"], "home": g["home"], "away": g["away"],
                    "market": "prop", "player": x["player"], "stat": x["stat"], "side": x["side"], "line": x["line"],
                    "odds": x["odds"], "book": x["book"], "book_title": x["book_title"], "ev": x["ev"], "p": x["p"],
                    "push": 0.0, "label": f"{x['player']} {x['side']} {x['line']:g} {x['stat']}",
                    "snap_time": g["props_time"], "price_age_h": round(pa, 2), "stale": pa > STALE_H,
                    "fair": {"source": f"consensus of {x['n_books']} books", "n_books": x["n_books"], "prop_p": x["p"]},
                })
            for mk, b in m["best"].items():
                if b["ev"] < (min_ev_fn(sp, mk) if min_ev_fn else MIN_EV):
                    continue
                out.append({
                    "id": f"{sp}:{g['id']}:{mk}:{b['side']}:{b.get('line')}:{b['book']}",
                    "sport": sp, "game_id": str(g["id"]), "date": g["date"], "home": g["home"], "away": g["away"],
                    "market": mk, "side": b["side"], "line": b.get("line"), "odds": b["odds"],
                    "book": b["book"], "book_title": b["book_title"], "ev": b["ev"], "p": b["p"],
                    "push": b.get("push", 0.0), "label": _label(g, mk, b), "snap_time": m["snap_time"],
                    "price_age_h": round(age_h, 2), "stale": age_h > STALE_H,
                    "fair": m["fair"],
                })
    return _add_play_to(out, min_ev_fn)


def play_to(p_win, p_push, min_ev):
    """Worst American odds (same line) that still clear the edge the card requires, capped at the favorite limit."""
    if p_win <= 0:
        return None
    pay = (min_ev + 1 - p_win - p_push) / p_win  # profit per $1 needed
    if pay >= 1:
        o = math.ceil(100 * pay - 1e-9)
    else:
        o = -math.floor(100 / pay + 1e-9)
    if o < 0 and o < FAV_CAP:
        o = FAV_CAP
    return int(o)


def _add_play_to(out, min_ev_fn):
    for c in out:
        mk = c["market"]
        thr = min_ev_fn(c["sport"], mk) if min_ev_fn else (props.MIN_EV if mk == "prop" else MIN_EV)
        if mk != "prop" and c["fair"].get("source") != "Pinnacle":
            thr = max(thr, CONSENSUS_MIN_EV)
        c["play_to"] = play_to(c["p"], c.get("push") or 0.0, thr)
    return out


def _size(c, unit, bal):
    mult = min(2.0, max(0.5, round(2 * c["ev"] / 0.03) / 2))  # 3% edge = 1 unit, 6%+ = 2 units
    risk = mult * unit * (-c["odds"] / 100 if c["odds"] < 0 else 1)
    return mult, min(risk, MAX_BET_PCT * bal)


def card_day(date_iso, now):
    """'today', 'tomorrow' or None, by Eastern date (games before 6 AM count as the night before)."""
    t = _ts(date_iso).tz_convert(store.ET) - pd.Timedelta(hours=CARD_CUTOFF_HOUR)
    n = pd.Timestamp(now).tz_convert(store.ET) - pd.Timedelta(hours=CARD_CUTOFF_HOUR)
    diff = (t.date() - n.date()).days
    return "today" if diff <= 0 else "tomorrow" if diff == 1 else None


def max_age(c, now):
    far = (_ts(c["date"]) - now).total_seconds() / 3600 > FAR_H
    return STALE_H_FAR if far else STALE_H


def _skip_reason(c, now):
    if c["price_age_h"] > max_age(c, now):
        return f"price is {c['price_age_h']:.1f} hours old"
    src = c["fair"].get("source")
    if c["market"] == "prop":
        src = "Pinnacle"  # props have their own consensus rules (4+ books, 4% edge), already applied
    if src != "Pinnacle":
        if (c["fair"].get("n_books") or 0) < CONSENSUS_MIN_BOOKS:
            return "too few books priced this game to trust a fair line"
        if c["ev"] < CONSENSUS_MIN_EV:
            return "Pinnacle had no line, and without it the app needs a 3%+ edge"
    if c["odds"] < FAV_CAP:
        return f"favorite at {int(c['odds'])}, past the -200 limit"
    if card_day(c["date"], now) is None:
        return "starts after tomorrow"
    return None


def _wait(c, now):
    """Edge on a game that starts more than CARD_WINDOW_H away: not on the card yet."""
    return (_ts(c["date"]) - now).total_seconds() / 3600 > CARD_WINDOW_H


def suggest(cands, led, now):
    bal = led["balance"] if led["has_deposit"] else PREVIEW_BANKROLL
    day_bal = led["day_start_balance"] if led["has_deposit"] else PREVIEW_BANKROLL
    unit = _r2(unit_for(day_bal, led.get("settings")))
    bet_games = set()
    for b in led["open"]:
        if b.get("kind") != "parlay":
            bet_games.add((b["sport"], str(b["game_id"])))

    # 1. the card: every qualifying edge, best one per game
    card, skipped, card_games = [], [], set()
    waiting, wait_keys = [], set()
    prop_count, prop_players = {}, set()
    you_skip, passed = set(led.get("skips") or []), {}
    for c in sorted(cands, key=lambda c: -c["ev"]):
        key = (c["sport"], c["game_id"])
        c["skip_key"] = skip_key(c)
        if c["skip_key"] in you_skip:  # you passed on it: keep it off the card and out of the stake math
            passed.setdefault(c["skip_key"], c)
            continue
        why = _skip_reason(c, now)
        if why is None and c["ev"] < BOOK_MIN_EV.get(c.get("book"), 0):
            why = f"{c.get('book_title') or c.get('book')} bets need a {BOOK_MIN_EV[c['book']]:.0%} edge"
        if why is None and c.get("book") in BOOK_BLOCK:
            why = BOOK_BLOCK[c["book"]]
        if why is None and (c["sport"], c["market"], c.get("side")) in CARD_BLOCK:
            why = CARD_BLOCK[(c["sport"], c["market"], c.get("side"))]
        if c["market"] == "prop":  # props: up to 2 per game, one per player, alongside any game-line bet
            if why is None and (key, c["player"]) in prop_players:
                why = "a better prop on this player is already on the card"
            if why is None and prop_count.get(key, 0) >= 2:
                why = "already two props from this game on the card"
            if why:
                skipped.append({**c, "reason": why})
                continue
            if _wait(c, now):
                if c["skip_key"] not in wait_keys:
                    wait_keys.add(c["skip_key"]); waiting.append(c)
                continue
            prop_players.add((key, c["player"]))
            prop_count[key] = prop_count.get(key, 0) + 1
            mult, risk = _size(c, unit, bal)
            card.append({**c, "kind": "single", "mult": mult, "full_stake": risk, "day": card_day(c["date"], now)})
            continue
        if why is None and key in bet_games:
            why = "you already have a bet on this game"
        if why is None and key in card_games:
            why = "a better bet on this game is already on the card"
        if why:
            skipped.append({**c, "reason": why})
            continue
        if _wait(c, now):
            if key not in wait_keys:  # best edge per game waits
                wait_keys.add(key); waiting.append(c)
            continue
        card_games.add(key)
        mult, risk = _size(c, unit, bal)
        card.append({**c, "kind": "single", "mult": mult, "full_stake": risk, "day": card_day(c["date"], now)})

    # 2. big slates: if the card costs more than your free cash, the best edges get full stakes and the
    #    weakest drop off (today's games first), instead of shrinking every bet
    room = MAX_OPEN_PCT * bal - led["open_risk"]
    total = sum(c["full_stake"] for c in card)
    left = max(0.0, room)
    for c in sorted(card, key=lambda c: (card_day(c["date"], now) != "today", -c["ev"])):
        want = c["full_stake"]
        stake = want if want <= left + 1e-9 else (_round_stake(left) if left >= 0.5 * want else 0.0)
        stake = _round_stake(stake) if stake else 0.0
        left -= stake
        c.update({"stake": stake, "units": _r2(stake / unit), "to_win": _r2(stake * (_dec(c["odds"]) - 1)),
                  "status": "ok" if stake >= _round_stake(want) - 1e-9 else ("scaled" if stake >= 0.1 else "over_limit")})
    fit = sum(c["stake"] for c in card)
    scale = 1.0 if total <= room else (fit / total if total else 1.0)
    used = sum(c["stake"] for c in card if c["status"] != "over_limit")
    room -= used

    # 3. parlays: built only from good edges that didn't make the card (no game overlap with it)
    pool = [c for c in skipped
            if c["market"] != "prop" and c["reason"] in (f"favorite at {int(c['odds'])}, past the -200 limit", "starts after tomorrow")
            and c["price_age_h"] <= PARLAY_FRESH_H and c["fair"].get("source") == "Pinnacle"
            and c["push"] < 0.01 and (c["sport"], c["game_id"]) not in card_games | bet_games
            and _ts(c["date"]) > now + pd.Timedelta(minutes=30)]
    combos = []
    for book in ("draftkings", "fanduel"):
        best = {}
        for c in sorted([c for c in pool if c["book"] == book], key=lambda c: -c["ev"]):
            best.setdefault((c["sport"], c["game_id"]), c)
        legs = list(best.values())[:10]
        for n in (2, 3):
            for combo in itertools.combinations(legs, n):
                p = math.prod(c["p"] for c in combo)
                dec = math.prod(_dec(c["odds"]) for c in combo)
                ev = p * dec - 1
                if ev >= PARLAY_MIN_EV:
                    combos.append({"legs": combo, "p": p, "dec": dec, "ev": ev, "book": book,
                                   "book_title": combo[0]["book_title"]})
    parlays, pgames = [], set()
    for pl in sorted(combos, key=lambda x: -x["ev"]):
        games = {(c["sport"], c["game_id"]) for c in pl["legs"]}
        if games & pgames:
            continue
        pid = "parlay:" + "|".join(c["id"] for c in pl["legs"])
        if pid in you_skip:
            continue
        kelly = pl["ev"] / (pl["dec"] - 1)
        stake = _round_stake(min(PARLAY_PCT[1], max(PARLAY_PCT[0], kelly / 4)) * bal)
        if stake > room:
            continue
        room -= stake
        pgames |= games
        parlays.append({
            "id": pid, "skip_key": pid, "kind": "parlay", "book": pl["book"],
            "book_title": pl["book_title"],
            "legs": [{k: c[k] for k in ("sport", "game_id", "date", "home", "away", "market", "side", "line",
                                         "odds", "label", "ev")} for c in pl["legs"]],
            "odds": _american(pl["dec"]), "p": pl["p"], "ev": pl["ev"], "stake": stake,
            "to_win": _r2(stake * (pl["dec"] - 1)), "status": "ok",
            "date": min(c["date"] for c in pl["legs"]), "price_age_h": max(c["price_age_h"] for c in pl["legs"]),
        })
    # 4. good bets whose only problem is an old price: worth a look at the book (best per game)
    check, check_src, seen = [], [], set(card_games) | bet_games
    for c in skipped:
        key = (c["sport"], c["game_id"])
        if not c["reason"].startswith("price is") or key in seen or _ts(c["date"]) <= now:
            continue
        cc = {**c, "price_age_h": c["price_age_h"], "stale": True}
        if _skip_reason({**cc, "price_age_h": 0.0}, now) is not None:  # would fail for another reason too
            continue
        seen.add(key)
        mult, risk = _size(c, unit, bal)
        stake = _round_stake(risk)
        check.append({**cc, "kind": "single", "mult": mult, "stake": stake, "units": _r2(stake / unit),
                      "to_win": _r2(stake * (_dec(c["odds"]) - 1)), "status": "check", "day": card_day(c["date"], now)})
        check_src.append(c)
    return {"unit": unit, "bankroll_used": _r2(bal), "cap": _r2(MAX_OPEN_PCT * bal), "scale": round(scale, 3),
            "singles": card, "parlays": parlays,
            "window_h": CARD_WINDOW_H,
            "waiting": [{**{k: c.get(k) for k in ("id", "skip_key", "sport", "game_id", "label", "odds", "book", "book_title", "ev",
                                                  "date", "home", "away", "market", "side", "line", "player", "stat")},
                         "stake": _round_stake(_size(c, unit, bal)[1])}
                        for c in sorted(waiting, key=lambda c: c["date"])][:40],
            "check": check,
            "passed": [{k: c[k] for k in ("skip_key", "sport", "label", "odds", "book_title", "date", "home", "away")}
                       for c in sorted(passed.values(), key=lambda c: c["date"]) if _ts(c["date"]) > now],
            "skipped": [{k: c[k] for k in ("id", "sport", "label", "odds", "book_title", "ev", "date", "home", "away",
                                          "reason")} for c in skipped
                        if c not in check_src and c["reason"] != "you already have a bet on this game"][:60]}


def build(slates, now_utc, min_ev_fn=None, filt=None, finals=None):
    actions = load_actions()
    finals = finals if finals is not None else load_finals()
    led = ledger(actions, finals, now_utc)
    st = led["settings"]
    if set(st["books"]) == set(DEFAULT_SETTINGS["books"]):
        cands = candidates(slates, now_utc, min_ev_fn)
    else:  # other books picked in settings: price every US book, keep yours
        from . import friends
        cands = [c for c in friends.candidates(slates, now_utc, min_ev_fn) if c["book"] in st["books"]]
    cands = [c for c in cands if c["sport"] in st["sports"]]
    if filt:
        cands = filt(cands)
    sug = suggest(cands, led, now_utc)
    if led["paused"]:
        sug = {**sug, "singles": [], "parlays": [], "check": [], "paused": True}
    out = {"updated": now_utc.isoformat(), "actions_n": len(actions),
           "rules": {"unit_pct": UNIT_PCT, "max_bet_pct": MAX_BET_PCT, "max_open_pct": MAX_OPEN_PCT,
                     "fav_cap": FAV_CAP, "card_cutoff_hour": CARD_CUTOFF_HOUR, "consensus_min_ev": CONSENSUS_MIN_EV, "parlay_min_ev": PARLAY_MIN_EV,
                     "min_ev": MIN_EV, "stale_h": STALE_H, "pause_at": PAUSE_AT, "pause_days": PAUSE_DAYS},
           **led, "suggestions": sug}
    pub = json.loads(json.dumps(out, default=str))
    if secure.key():  # only your phone (with the passcode) can read it
        pub = {**secure.encrypt(pub, secure.key()), "updated": out["updated"]}
    out_file().write_text(json.dumps(pub))
    return out
