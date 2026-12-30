"""Sportsbook comparison via The Odds API (free tier: 500 credits/month).

Idea: Pinnacle is the sharpest book, so its prices (with the vig removed) are the best
available estimate of each outcome's true chance. When a US book you can bet at pays more
than that fair price, the difference is the edge. No ratings model is involved.

Spreads and totals at different numbers are compared by converting Pinnacle's price into an
implied mean margin / total, then pricing the other book's number from that mean.
"""
import datetime as dt
import json
import os
import re
import urllib.request

import pandas as pd

from . import model, store

API = "https://api.the-odds-api.com/v4/sports"
# Ask for books by name: up to 10 books cost the same as one region, so each check costs one
# credit per market. Pinnacle sets the fair price; the rest give a backup consensus where
# Pinnacle has no line.
# Dec 23, 2026: Fanatics replaced BetOnline (only a fair-price backup) so Fanatics game lines are priced too.
WATCH_BOOKS = ["pinnacle", "draftkings", "fanduel", "betmgm", "williamhill_us", "betrivers",
               "bovada", "fanatics", "novig", "espnbet"]
MARKETS = {"ncaam": "spreads,totals", "nba": "h2h,spreads,totals", "nhl": "h2h,spreads,totals",
           "nfl": "h2h,spreads,totals"}
# When to check, Eastern time: the windows when DraftKings/FanDuel lag the sharp market.
# (weekdays: Mon=0 .. Sun=6; None = every day). A sport is skipped if it has no games soon.
SCHEDULE = {
    "ncaam": [(None, "10:30"), (None, "17:30")],   # morning lines before noon tips; evening slate
    "nba": [(None, "11:00"), (None, "18:00")],     # morning lines; after afternoon injury reports
    "nhl": [(None, "17:45")],                      # after starting goalies are confirmed
    "nfl": [({6}, "11:45"), ({6}, "15:15"), ({3}, "19:00"), ({0}, "19:00"), ({5}, "15:30")],  # after inactives
}
MIN_EV = 0.02          # flag a price edge at +2% EV
SHARP = "pinnacle"
# books Brady bets at. Every other book (Pinnacle above all) is used only to set the fair price.
BETTABLE = {"draftkings", "fanduel"}
# US books a friend can choose from (priced the same way; costs no extra credits)
FRIEND_BOOKS = {"draftkings", "fanduel", "betmgm", "williamhill_us", "betrivers", "espnbet", "novig", "fanatics"}


def state_file():
    return store.ROOT / "data" / "odds_state.json"


def load_state():
    f = state_file()
    return json.loads(f.read_text()) if f.exists() else {"last": {}}


def save_state(s):
    state_file().write_text(json.dumps(s, indent=1))


def _cost(sport):
    return len(MARKETS.get(sport, "h2h,spreads,totals").split(","))


FORCE = {}  # sport -> reason: check right away (e.g. injury news), budget permitting
FAST_PER_DAY = 550   # credits/day left needed for 10-minute checks near game time
FAST_H = 2.5         # "near game time": a game starts within this many hours


def _days_left(now):
    nxt = (now.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    return max(1.0, (nxt - now).total_seconds() / 86400)


def near_games(slate, now):
    t0 = pd.Timestamp(now)
    return [g for g in slate or [] if t0 - pd.Timedelta(minutes=10) < pd.Timestamp(g["date"]) <= t0 + pd.Timedelta(hours=FAST_H)]


# On-the-mark checks (Dec 15, 2026): most games start on the hour or half hour, so they reach the card
# exactly at :00 or :30. The regular cycle landed up to ~15 minutes after that, so an update is timed to
# each mark and checks prices for every sport with a game starting within the next hour.
# Closing check (Dec 30, 2026): the same timed update now pulls ~2 minutes BEFORE the mark, so games starting
# at the mark get a last price right before tip-off (closing line value for bets placed in the final minutes).
# Marks are every 15 minutes; :15/:45 marks are only for games starting exactly then (e.g. NFL 4:15, 8:15).
MARK_LEAD = 150     # seconds before the mark that the timed update starts pulling (it takes ~45s to finish)
MARK_LATE = 300     # an update starting this soon after a mark it missed still does the check
MARK = None         # the mark this update is doing, set by run.py


def _mark_after(now):
    """The next :00, :15, :30 or :45 after now."""
    n = pd.Timestamp(now)
    return (n.tz_convert("UTC").floor("15min") + pd.Timedelta(minutes=15)).tz_convert(n.tz)  # UTC: safe on clock-change nights


def mark_games(slate, mark, now=None):
    """Games starting at a mark (their closing check) plus, at :00/:30, games within the hour after it
    (they're on, or just reaching, the card)."""
    m = pd.Timestamp(mark)
    # a closing check is only worth it before tip-off (a late update after the mark skips it)
    at = lambda g: abs((pd.Timestamp(g["date"]) - m).total_seconds()) <= 90 and (now is None or pd.Timestamp(now) < pd.Timestamp(g["date"]))
    if m.minute % 30:
        return [g for g in slate or [] if at(g)]
    return [g for g in slate or [] if at(g) or m < pd.Timestamp(g["date"]) <= m + pd.Timedelta(hours=1)]


def mark_budget(now):
    rem = load_state().get("remaining")
    return rem is not None and rem / _days_left(now) >= 400


def mark_for(now, max_hold):
    """(mark, seconds to wait first) if an update starting now should do an on-the-mark check, else (None, 0)."""
    now = pd.Timestamp(now)
    nxt = _mark_after(now)
    ahead = (nxt - now).total_seconds()
    if ahead <= max_hold:
        return nxt, max(0.0, ahead - MARK_LEAD)
    prev = nxt - pd.Timedelta(minutes=15)
    if (now - prev).total_seconds() <= MARK_LATE:
        return prev, 0.0
    return None, 0.0


def wait_for_mark(now, slates, wait, startup=45, spare=45):
    """Shorten the pause before the next update if it would otherwise miss the next mark.
    startup = seconds from the end of the pause until the next update is running."""
    nxt = _mark_after(now)
    if not mark_budget(now) or not any(mark_games(sl, nxt) for sl in slates):
        return wait, None
    ahead = (nxt - pd.Timestamp(now)).total_seconds()
    if ahead > wait + startup + MARK_LEAD + spare:
        return wait, None  # the next regular update comes first and will plan for the mark itself
    return int(max(5, min(wait, ahead - startup - MARK_LEAD - spare))), nxt


def fast_ok(now):
    rem = load_state().get("remaining")
    return rem is not None and rem / _days_left(now) >= FAST_PER_DAY


def due_slot(sport, now, last):
    """The most recent scheduled check time that hasn't been done yet (within 3 hours), or None."""
    for days_back in (0, 1):
        d = (now - dt.timedelta(days=days_back)).date()
        for wd, hhmm in sorted(SCHEDULE.get(sport, []), key=lambda x: x[1], reverse=True):
            if wd is not None and d.weekday() not in wd:
                continue
            h, m = map(int, hhmm.split(":"))
            slot = dt.datetime.combine(d, dt.time(h, m), tzinfo=now.tzinfo)
            if slot <= now and now - slot <= dt.timedelta(hours=3) and (last is None or last < slot):
                return slot
    return None


def should_fetch(sport, slate, now):
    """Check at the scheduled times only, and only if the sport has games in the next ~10 hours."""
    if not os.environ.get("ODDS_API_KEY"):
        return False, "no ODDS_API_KEY secret"
    st = load_state()
    rem = st.get("remaining")
    last = st["last"].get(sport)
    last_dt = dt.datetime.fromisoformat(last) if last else None
    if rem is not None and rem < _cost(sport):
        return False, f"only {rem} credits left this month (they reset on the 1st)"
    soon = [g for g in slate or [] if pd.Timestamp(g["date"]) <= pd.Timestamp(now) + pd.Timedelta(hours=10)]
    if FORCE.get(sport) and soon and (last_dt is None or now - last_dt >= dt.timedelta(minutes=4)):
        return True, f"{FORCE[sport]} ({rem} credits left)"
    # With a paid plan's budget, check every 30 minutes through the day instead of fixed times,
    # and every ~10 minutes when a game starts within 2.5 hours (lines move most then).
    days_left = _days_left(now)
    if rem is not None and rem / days_left >= 400:
        awake = now.hour >= 9 or now.hour < 1
        fast = rem / days_left >= FAST_PER_DAY and bool(near_games(slate, now))
        gap = 9 if fast else 29
        if MARK is not None and mark_games(slate, MARK, now) and (last_dt is None or last_dt < MARK - pd.Timedelta(seconds=60)):
            return True, f"{MARK.strftime('%-I:%M')} on-the-mark check ({rem} credits left)"
        fresh_enough = last_dt is not None and now - last_dt < dt.timedelta(minutes=gap)
        if (awake or fast) and soon and not fresh_enough:
            return True, f"{'10-minute pre-game' if fast else '30-minute'} check ({rem} credits left)"
        return False, ("no games soon" if not soon else "checked recently" if fresh_enough else "overnight") + f" ({rem} credits left)"
    slot = due_slot(sport, now, last_dt)
    if slot is None and os.environ.get("CBB_FAKE_FORCE_ODDS"):
        slot = now  # offline tests only
    if slot is None:
        return False, f"not a scheduled check time ({rem} credits left)"
    if not soon:
        st["last"][sport] = now.isoformat()  # mark the slot used; nothing to price
        save_state(st)
        return False, "scheduled check skipped: no games in the next 10 hours"
    return True, f"scheduled {slot.strftime('%-I:%M %p')} check"


def refresh_credits():
    """The /sports list is free and reports the key's remaining credits, so a new key or plan shows up right away."""
    if not os.environ.get("ODDS_API_KEY") or os.environ.get("CBB_FAKE"):
        return
    try:
        req = urllib.request.Request(f"{API}?apiKey={os.environ['ODDS_API_KEY']}", headers={"User-Agent": "personal-betting-model"})
        with urllib.request.urlopen(req, timeout=20) as r:
            rem = r.headers.get("x-requests-remaining")
        if rem is not None:
            st = load_state()
            st["remaining"] = int(float(rem))
            save_state(st)
            print(f"Odds API: {st['remaining']} credits left")
    except Exception as e:
        print(f"Odds API: credit check failed ({e})")


# Novig charges a trading fee: 3% x price x (1 - price) per contract, taken out of the order (pregame too).
# Measured from Novig order screens, Dec 2026: $2.80 at 50.0% -> $0.04 fee, $5.51 payout; 51.5% -> $5.35; 49.5% -> $5.57.
# So a quoted price p really costs p * (1 + 0.03 * (1 - p)). We convert Novig's quotes to that net price as they
# arrive, so every edge, stake, "good down to" and CLV number is after the fee. The app shows Novig's own % again.
NOVIG_FEE = 0.03


def _am_to_p(o):
    o = float(o)
    return -o / (100 - o) if o < 0 else 100 / (o + 100)


def _p_to_am(p):
    return round(-100 * p / (1 - p), 2) if p >= 0.5 else round(100 * (1 - p) / p, 2)


def novig_net(data):
    """In-place: Novig prices -> net of the trading fee. Keeps Novig's quote as price_quoted."""
    for e in (data if isinstance(data, list) else [data]):
        for b in (e or {}).get("bookmakers", []) or []:
            if b.get("key") != "novig":
                continue
            for m in b.get("markets", []) or []:
                for o in m.get("outcomes", []) or []:
                    pr = o.get("price")
                    if pr is None or "price_quoted" in o or not (100 <= abs(float(pr)) <= 5000):
                        continue
                    p = _am_to_p(pr)
                    o["price_quoted"] = pr
                    o["price"] = _p_to_am(min(0.995, p * (1 + NOVIG_FEE * (1 - p))))
    return data


def fetch(sport_key):
    if os.environ.get("CBB_FAKE"):
        from tests.fake_espn import fake_odds
        return fake_odds(store.SPORT), 20000
    url = (f"{API}/{sport_key}/odds?apiKey={os.environ['ODDS_API_KEY']}&bookmakers={','.join(WATCH_BOOKS)}"
           f"&markets={MARKETS.get(store.SPORT.key, 'h2h,spreads,totals')}&oddsFormat=american&dateFormat=iso")
    req = urllib.request.Request(url, headers={"User-Agent": "personal-betting-model"})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = novig_net(json.load(r))
        rem = r.headers.get("x-requests-remaining")
    return data, (int(float(rem)) if rem is not None else None)


# ---------- matching ESPN games to Odds API events ----------

def _tokens(name):
    s = re.sub(r"[^a-z0-9 ]", " ", str(name or "").lower().replace("&", " and ").replace("'", ""))
    s = f" {s} ".replace(" st ", " state ").replace(" saint ", " st ").replace(" univ ", " ")
    return [t for t in s.split() if t]


def _same(a, b):
    """Token match allowing abbreviations: 'app' ~ 'appalachian', 'intl' ~ 'international'."""
    return a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)))


def _sim(a, b):
    """Name similarity in [0, 1]; 0 unless the nicknames (last word) agree, so 'Los Angeles Rams'
    never matches 'Los Angeles Chargers'."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb or not _same(ta[-1], tb[-1]):
        return 0.0
    hits = sum(1 for x in ta if any(_same(x, y) for y in tb))
    return hits / max(len(ta), len(tb))


def match(slate, events):
    """{espn_id: odds_event}. Start times within 4h, both team names must agree closely
    (so 'Los Angeles Rams' never pairs with 'Los Angeles Chargers'), and each event is used once."""
    cands = []
    for g in slate:
        t = pd.Timestamp(g["date"])
        for e in events:
            if abs((pd.Timestamp(e["commence_time"]) - t).total_seconds()) > 4 * 3600:
                continue
            sc = min(_sim(g.get("home_full") or g["home"], e["home_team"]),
                     _sim(g.get("away_full") or g["away"], e["away_team"]))
            if sc >= 0.5:
                cands.append((sc, g["id"], e["id"], e))
    out, used = {}, set()
    for sc, gid, eid, e in sorted(cands, key=lambda c: -c[0]):
        if gid not in out and eid not in used:
            out[gid] = e
            used.add(eid)
    return out


# ---------- fair prices ----------

def _devig(a, b):
    """Fair chance of side a. 'Power' method: books load most of the vig onto the underdog, so
    removing it proportionally would overrate longshots."""
    ia, ib = model.implied(a), model.implied(b)
    lo, hi = 1.0, 3.0
    for _ in range(50):
        k = (lo + hi) / 2
        if ia ** k + ib ** k > 1:
            lo = k
        else:
            hi = k
    k = (lo + hi) / 2
    return ia ** k / (ia ** k + ib ** k)


def _solve(prob_fn, target, lo=-80.0, hi=200.0):
    """Mean m such that prob_fn(m) == target (prob_fn increasing in m)."""
    for _ in range(60):
        mid = (lo + hi) / 2
        if prob_fn(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _real_quote(outcomes):
    """A usable two-way market: both sides priced, nothing like -9900 (an exchange with no orders), and a sane margin.
    Exchanges such as Novig post placeholder prices when no one is offering a side."""
    pr = [o.get("price") for o in outcomes]
    if len(pr) != 2 or any(x is None or abs(x) < 100 or abs(x) > 2000 for x in pr):
        return False
    imp = sum(100 / (x + 100) if x > 0 else -x / (-x + 100) for x in pr)
    return 0.97 <= imp <= 1.12


def _two_way(book, mkey, name_a):
    """(outcome named name_a, the other outcome) for a two-way market, or None."""
    for m in book.get("markets", []):
        if m["key"] == mkey and len(m.get("outcomes", [])) == 2:
            o = m["outcomes"]
            a = next((x for x in o if x["name"] == name_a), None)
            b = next((x for x in o if x["name"] != name_a), None)
            if a and b and _real_quote([a, b]):
                return a, b
    return None


def _cover(mean, home_point, p):
    """P(home covers), P(push) at home_point given mean margin."""
    return model.margin_probs(mean, p.margin_sd, -home_point, p.key_w)


def fair(event, p):
    """Fair mean margin (home - away), fair mean total, fair home win chance, and the source."""
    home = event["home_team"]
    books = {b["key"]: b for b in event.get("bookmakers", [])}
    srcs = [books[SHARP]] if SHARP in books else list(books.values())
    mus, taus, qs = [], [], []
    for b in srcs:
        sp = _two_way(b, "spreads", home)
        if sp:
            q = _devig(sp[0]["price"], sp[1]["price"])
            pt = sp[0]["point"]
            lim = 6 if store.SPORT.key == "nhl" else 80  # hockey margins live in a few goals
            mus.append(_solve(lambda m: (lambda w, ps: w / max(1e-9, 1 - ps))(*_cover(m, pt, p)), q, -lim, lim))
        to = _two_way(b, "totals", "Over")
        if to:
            q = _devig(to[0]["price"], to[1]["price"])
            pt = to[0]["point"]
            hi_t = 15 if store.SPORT.key == "nhl" else 400
            taus.append(_solve(lambda m: (lambda w, ps: w / max(1e-9, 1 - ps))(*model.total_probs(m, p.total_sd, pt)), q, 0, hi_t))
        ml = _two_way(b, "h2h", home)
        if ml:
            qs.append(_devig(ml[0]["price"], ml[1]["price"]))
    med = lambda v: float(pd.Series(v).median()) if v else None
    return {"margin": med(mus), "total": med(taus), "home_p": med(qs), "n_books": len(srcs),
            "source": "Pinnacle" if SHARP in books else f"consensus of {len(books)} books"}


def edges(event, fv, p):
    """Every bettable price, valued against the fair line. Returns them best first."""
    home, away = event["home_team"], event["away_team"]
    out = []
    for b in event.get("bookmakers", []):
        if b["key"] not in FRIEND_BOOKS:
            continue
        for m in b.get("markets", []):
            if not _real_quote(m.get("outcomes", [])):
                continue  # one side missing or a placeholder price: nothing real to bet
            for o in m.get("outcomes", []):
                price, pt = o.get("price"), o.get("point")
                if price is None:
                    continue
                if m["key"] == "spreads" and fv["margin"] is not None and pt is not None:
                    side = "home" if o["name"] == home else "away"
                    hp = pt if side == "home" else -pt
                    w, push = _cover(fv["margin"], hp, p)
                    pw = w if side == "home" else 1 - w - push
                    mk, line = "spread", pt
                elif m["key"] == "totals" and fv["total"] is not None and pt is not None:
                    side = "over" if o["name"] == "Over" else "under"
                    w, push = model.total_probs(fv["total"], p.total_sd, pt)
                    pw = w if side == "over" else 1 - w - push
                    mk, line = "total", pt
                elif m["key"] == "h2h" and fv["home_p"] is not None and o["name"] in (home, away) and price <= 400:
                    side = "home" if o["name"] == home else "away"
                    pw, push = (fv["home_p"] if side == "home" else 1 - fv["home_p"]), 0.0
                    mk, line = "ml", None
                else:
                    continue
                out.append({"market": mk, "side": side, "line": line, "odds": float(price), "p": pw, "push": push,
                            "ev": model.ev(pw, push, float(price)), "book": b["key"], "book_title": b["title"]})
    return sorted(out, key=lambda x: -x["ev"])


def best_by_market(all_edges, books=BETTABLE):
    """Top price for each market (one bet per market per game)."""
    best = {}
    for e in all_edges:
        if e["book"] not in books or e["ev"] > 0.15:  # real mispricings are small; this is almost always a stale or mismatched line
            continue
        if e["market"] not in best:
            best[e["market"]] = e
    return best


def apply(slate, p, n_active, now):
    """Fetch (if the budget allows), value every price, attach results to the slate and log
    flagged price edges for grading. Snapshot is kept so runs between fetches still show it."""
    sport = store.SPORT.key
    snap_f = store.DATA / "odds_latest.json"
    go, why = should_fetch(sport, slate, now)
    print(f"Odds API: {'fetching' if go else 'skip'} ({why})", flush=True)
    if go:
        try:
            events, rem = fetch(store.SPORT.odds_key)
            st = load_state()
            st["last"][sport] = now.isoformat()
            if rem is not None:
                st["remaining"] = rem
            save_state(st)
            snap_f.write_text(json.dumps({"time": now.isoformat(), "events": events}))
            print(f"  {len(events)} events, {rem} credits left", flush=True)
        except Exception as e:
            print(f"  ! odds fetch failed: {e}", flush=True)
    if not snap_f.exists():
        return None
    snap = json.loads(snap_f.read_text())
    m = match(slate, snap["events"])
    for g in slate:
        e = m.get(g["id"])
        if not e:
            continue
        fv = fair(e, p)
        ed = edges(e, fv, p)
        g["market"] = {"fair": fv, "best": best_by_market(ed), "snap_time": snap["time"],
                       "books": len(e.get("bookmakers", []))}
        # every friend book's best price per market (published to friends only, not on your pages)
        g["market_books"] = {bk: best_by_market(ed, {bk}) for bk in FRIEND_BOOKS}
    print(f"  matched {len(m)}/{len(slate)} games to sportsbook odds", flush=True)
    return snap["time"]
