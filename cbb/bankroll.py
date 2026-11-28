"""Brady's bankroll challenge: ledger, grading, unit size, and today's suggested bets.

The phone app writes only data/bankroll/actions.json (deposits, placed bets, cancels,
pause overrides). Every update run reads it, grades finished bets against final scores,
and publishes docs/bankroll.json, which includes today's suggested singles and parlays.

Rules (agreed Nov 28, 2026):
  unit      = 5% of the bankroll at the start of today (ET)
  singles   = Best-prices edges at DraftKings/FanDuel, one per game, sized 0.5x-2x by edge
              (favorites bet to WIN the amount, underdogs RISK it), max 10% of bankroll per bet
  parlays   = 2-3 legs, every leg +EV, same book, different games, fresh prices,
              0.5-1% of bankroll, at most 2 a day
  exposure  = at most 25% of the bankroll at risk across open bets
  loss limit= if the bankroll falls to 50% of its high point, pause suggestions for 3 days
"""
import datetime as dt
import itertools
import json
import math

import pandas as pd

from . import model, store
from .sports import ORDER, SPORTS

UNIT_PCT = 0.05
MAX_BET_PCT = 0.10
MAX_OPEN_PCT = 0.25
PARLAY_PCT = (0.005, 0.01)
MAX_PARLAYS = 2
MIN_EV = 0.02
STALE_H = 2.0
PARLAY_FRESH_H = 3.0
PAUSE_AT = 0.5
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
        return json.loads(f.read_text()).get("actions", [])
    except Exception:
        return []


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


def _settle_time(bet, finals):
    legs = bet["legs"] if bet.get("kind") == "parlay" else [bet]
    ts = [_ts(l["date"]) for l in legs]
    return max(ts) + pd.Timedelta(hours=3)


# ---------- ledger ----------

def ledger(actions, finals, now):
    deposits, bets, overrides = [], {}, []
    for a in sorted(actions, key=lambda a: a.get("t", "")):
        typ = a.get("type")
        if typ == "deposit":
            deposits.append(a)
        elif typ == "bet":
            bets[a["id"]] = dict(a)
        elif typ == "cancel" and a.get("bet") in bets:
            b = bets[a["bet"]]
            first = min(_ts(l["date"]) for l in (b["legs"] if b.get("kind") == "parlay" else [b]))
            if _ts(a["t"]) < first:  # can't cancel after the game started
                bets.pop(a["bet"])
        elif typ == "override_pause":
            overrides.append(_ts(a["t"]))

    events, open_bets, settled = [], [], []
    for d in deposits:
        events.append((_ts(d["t"]), float(d["amount"]), "deposit", d))
    for b in bets.values():
        res, prof = grade(b, finals)
        if res is None:
            open_bets.append(b)
        else:
            b = {**b, "result": res, "profit": _r2(prof)}
            settled.append(b)
            events.append((max(_settle_time(b, finals), _ts(b["t"])), prof, "bet", b))
    events.sort(key=lambda e: e[0])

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
        s = [b for b in settled if (b.get("kind") == "parlay") == (kind == "parlay")]
        risked = sum(b["stake"] for b in s if b["result"] in ("win", "loss"))
        prof = sum(b["profit"] for b in s)
        return {"n": len(s), "w": sum(b["result"] == "win" for b in s), "l": sum(b["result"] == "loss" for b in s),
                "p": sum(b["result"] in ("push", "void") for b in s), "profit": _r2(prof),
                "roi": (prof / risked) if risked else None}

    return {
        "balance": _r2(bal), "deposited": _r2(deposited), "profit": _r2(bal - deposited),
        "open_risk": _r2(open_risk), "available": _r2(bal - open_risk), "peak": _r2(peak),
        "day_start_balance": _r2(bal_day if deposits else 0), "paused": paused,
        "open": sorted(open_bets, key=lambda b: b.get("date") or b["legs"][0]["date"]),
        "settled": sorted(settled, key=lambda b: b["t"], reverse=True)[:200],
        "history": history, "stats": {"single": stats("single"), "parlay": stats("parlay")},
        "has_deposit": bool(deposits), "recap": recap,
    }


# ---------- suggestions ----------

def _label(g, mk, b):
    team = g["home"] if b["side"] == "home" else g["away"]
    if mk == "spread":
        return f"{team} {b['line']:+g}"
    if mk == "total":
        return f"{'Over' if b['side'] == 'over' else 'Under'} {b['line']:g}"
    return f"{team} to win"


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
    return out


def suggest(cands, led, now):
    bal = led["balance"] if led["has_deposit"] else PREVIEW_BANKROLL
    day_bal = led["day_start_balance"] if led["has_deposit"] else PREVIEW_BANKROLL
    unit = _r2(max(0.1, UNIT_PCT * day_bal))
    open_games = set()
    for b in led["open"]:
        for l in (b["legs"] if b.get("kind") == "parlay" else [b]):
            if b.get("kind") != "parlay":
                open_games.add((l["sport"], str(l["game_id"])))
    headroom = MAX_OPEN_PCT * bal - led["open_risk"]
    reserve = MAX_PARLAYS * PARLAY_PCT[1] * bal  # keep room for the day's parlays
    headroom -= reserve

    singles, used_games = [], set()
    for c in sorted(cands, key=lambda c: -c["ev"]):
        key = (c["sport"], c["game_id"])
        if key in used_games or key in open_games:
            continue
        used_games.add(key)
        mult = min(2.0, max(0.5, round(2 * c["ev"] / 0.03) / 2))  # 3% edge = 1 unit, 6%+ = 2 units
        risk = mult * unit * (-c["odds"] / 100 if c["odds"] < 0 else 1)
        risk = min(risk, MAX_BET_PCT * bal)
        status = "ok"
        if risk > headroom:
            if headroom >= 0.5 * unit:
                risk, status = headroom, "reduced"
            else:
                status = "over_limit"
        risk = _round_stake(risk)
        to_win = risk * (_dec(c["odds"]) - 1)
        if status != "over_limit":
            headroom -= risk
        singles.append({**c, "kind": "single", "mult": mult, "units": _r2(risk / unit), "stake": risk,
                        "to_win": _r2(to_win), "status": status})

    # parlays: fresh, push-free legs at one book, different games
    headroom += reserve
    parlays = []
    legs = [c for c in cands if c["price_age_h"] <= PARLAY_FRESH_H and c["push"] < 0.01
            and _ts(c["date"]) > now + pd.Timedelta(minutes=30)]
    for book in ("draftkings", "fanduel"):
        pool = sorted([c for c in legs if c["book"] == book], key=lambda c: -c["ev"])
        best_per_game = {}
        for c in pool:
            best_per_game.setdefault((c["sport"], c["game_id"]), c)
        pool = list(best_per_game.values())[:8]
        for n in (2, 3):
            for combo in itertools.combinations(pool, n):
                p = math.prod(c["p"] for c in combo)
                dec = math.prod(_dec(c["odds"]) for c in combo)
                ev = p * dec - 1
                if ev <= 0:
                    continue
                parlays.append({"legs": combo, "p": p, "dec": dec, "ev": ev, "book": book,
                                "book_title": combo[0]["book_title"]})
    chosen, used = [], set()
    for pl in sorted(parlays, key=lambda x: -x["ev"]):
        games = {(c["sport"], c["game_id"]) for c in pl["legs"]}
        if games & used:
            continue
        kelly = pl["ev"] / (pl["dec"] - 1)
        stake = min(PARLAY_PCT[1], max(PARLAY_PCT[0], kelly / 4)) * bal
        status = "ok"
        if stake > headroom:
            status = "over_limit"
        stake = _round_stake(stake)
        if status == "ok":
            headroom -= stake
        chosen.append({
            "id": "parlay:" + "|".join(c["id"] for c in pl["legs"]), "kind": "parlay", "book": pl["book"],
            "book_title": pl["book_title"], "legs": [{k: c[k] for k in ("sport", "game_id", "date", "home", "away",
                                                                        "market", "side", "line", "odds", "label", "ev")}
                                                      for c in pl["legs"]],
            "odds": _american(pl["dec"]), "p": pl["p"], "ev": pl["ev"], "stake": stake,
            "to_win": _r2(stake * (pl["dec"] - 1)), "status": status,
            "date": min(c["date"] for c in pl["legs"]),
            "price_age_h": max(c["price_age_h"] for c in pl["legs"]),
        })
        used |= games
        if len(chosen) >= MAX_PARLAYS:
            break
    return {"unit": unit, "bankroll_used": _r2(bal), "cap": _r2(MAX_OPEN_PCT * bal),
            "headroom": _r2(max(0.0, headroom)), "singles": singles, "parlays": chosen}


def build(slates, now_utc, min_ev_fn=None, filt=None, finals=None):
    actions = load_actions()
    finals = finals if finals is not None else load_finals()
    led = ledger(actions, finals, now_utc)
    cands = candidates(slates, now_utc, min_ev_fn)
    if filt:
        cands = filt(cands)
    sug = suggest(cands, led, now_utc)
    if led["paused"]:
        sug = {**sug, "singles": [], "parlays": [], "paused": True}
    out = {"updated": now_utc.isoformat(), "actions_n": len(actions),
           "rules": {"unit_pct": UNIT_PCT, "max_bet_pct": MAX_BET_PCT, "max_open_pct": MAX_OPEN_PCT,
                     "min_ev": MIN_EV, "stale_h": STALE_H, "pause_at": PAUSE_AT, "pause_days": PAUSE_DAYS},
           **led, "suggestions": sug}
    out_file().write_text(json.dumps(out, default=str))
    return out
