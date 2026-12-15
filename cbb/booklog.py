"""Every book's edges, logged so closing line value and results can be compared book by book.

learn.py logs only DraftKings/FanDuel (the owner's original books). This logs each priced edge of 1.5%+
at every US book the app offers: first time seen (price, edge, hours to start) and the last price seen.
report() grades them and measures expected value at the closing fair price (docs/closing.json),
split by book, sport, market and timing. Closing value only counts when prices were checked again after
the edge was found (checked = 1); with no later check the "close" is the price that created the edge, so
clv stays blank (checked = 0). Written to docs/booklog.json for the Model check page."""
import json

import pandas as pd

from . import bankroll, closing, store

COLS = ["key", "sport", "game_id", "date", "market", "side", "line", "book", "first_t", "first_odds", "first_ev",
        "hours_to_start", "fair_source", "why", "last_t", "last_odds", "last_ev", "result", "profit", "clv", "checked"]
MIN_EV = 0.015


def _file():
    return store.ROOT / "data" / "learn" / "booklog.csv"


def _key(c):
    return f"{c['sport']}|{c['game_id']}|{c['market']}|{c['side']}|{c.get('line')}|{c['book']}|{c.get('player') or ''}|{c.get('stat') or ''}"


def log(cands, now):
    f = _file()
    df = pd.read_csv(f, dtype={"game_id": str, "key": str}) if f.exists() else pd.DataFrame(columns=COLS)
    df["why"] = df["why"].astype(object)
    idx = {k: i for i, k in enumerate(df["key"])}
    new = []
    t = pd.Timestamp(now).isoformat()
    for c in cands:
        if c["ev"] < MIN_EV or c["market"] == "prop":
            continue
        k = _key(c)
        if k in idx:
            i = idx[k]
            df.at[i, "last_t"], df.at[i, "last_odds"], df.at[i, "last_ev"] = t, c["odds"], round(c["ev"], 4)
            if c.get("why") is None and isinstance(df.at[i, "why"], str):  # first time it would have made a card:
                hrs = (pd.Timestamp(c["date"]) - pd.Timestamp(now)).total_seconds() / 3600  # measure from this price
                df.loc[i, ["first_t", "first_odds", "first_ev", "hours_to_start", "why"]] = [t, c["odds"], round(c["ev"], 4), round(hrs, 2), None]
            continue
        hrs = (pd.Timestamp(c["date"]) - pd.Timestamp(now)).total_seconds() / 3600
        new.append({"key": k, "sport": c["sport"], "game_id": str(c["game_id"]), "date": c["date"], "market": c["market"],
                    "side": c["side"], "line": c.get("line"), "book": c["book"], "first_t": t, "first_odds": c["odds"],
                    "first_ev": round(c["ev"], 4), "hours_to_start": round(hrs, 2), "fair_source": (c.get("fair") or {}).get("source"),
                    "why": c.get("why"), "last_t": t, "last_odds": c["odds"], "last_ev": round(c["ev"], 4),
                    "result": None, "profit": None, "clv": None, "checked": None})
    if new:
        df = pd.concat([df, pd.DataFrame(new, columns=COLS)], ignore_index=True)
    f.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(f, index=False)
    return len(new)


def _clv(r, C):
    """Expected value of the bet (at its first price) against the closing fair price."""
    g = (C.get(r["sport"]) or {}).get(str(r["game_id"]))
    if not g:
        return None

    def at(gr, x):
        if not gr:
            return None
        i = (x - gr[0]) / 0.5
        if abs(i - round(i)) > 1e-6 or i < 0 or round(i) >= len(gr[1]):
            return None
        return gr[1][int(round(i))]
    odds = float(r["first_odds"])
    dec = 1 + (odds / 100 if odds > 0 else 100 / -odds)
    push, L = 0.0, r["line"]
    if r["market"] == "ml":
        if "h" not in g:
            return None
        pw = g["h"] if r["side"] == "home" else 1 - g["h"]
    else:
        L = float(L)
        grid = g.get("m") if r["market"] == "spread" else g.get("t")
        first_side = r["side"] in ("home", "over")
        x = -L if r["market"] == "spread" and r["side"] == "home" else L
        if first_side:
            pw = at(grid, x)
            if pw is not None and float(L).is_integer():
                a = at(grid, x - 0.5)
                push = (a - pw) if a is not None else 0.0
        else:
            a = at(grid, L - 0.5)
            pw = None if a is None else 1 - a
            if a is not None and float(L).is_integer():
                c = at(grid, L)
                push = (a - c) if c is not None else 0.0
    if pw is None:
        return None
    return pw * (dec - 1) - (1 - pw - max(0.0, push))


def report(now, finals=None):
    f = _file()
    if not f.exists():
        return None
    df = pd.read_csv(f, dtype={"game_id": str, "key": str})
    df["result"] = df["result"].astype(object)
    finals = finals if finals is not None else bankroll.load_finals()
    cf = store.ROOT / "docs" / "closing.json"
    C = json.loads(cf.read_text())["games"] if cf.exists() else {}
    for i in df.index[df["result"].isna()]:
        r = df.loc[i]
        res, prof = bankroll.grade({"sport": r["sport"], "game_id": r["game_id"], "market": r["market"], "side": r["side"],
                                    "line": None if r["market"] == "ml" else float(r["line"]), "odds": float(r["first_odds"]),
                                    "stake": 1.0, "date": r["date"]}, finals)
        if res is not None:
            df.at[i, "result"], df.at[i, "profit"] = res, prof
    if "checked" not in df:
        df["checked"] = None
    df["checked"] = df["checked"].astype(object)
    last = closing.last_checks()
    for i in df.index[df["checked"].isna()]:
        if pd.Timestamp(df.at[i, "date"]) <= pd.Timestamp(now):
            t = last.get((df.at[i, "sport"], str(df.at[i, "game_id"])))
            if t is None:
                continue
            df.at[i, "checked"] = int(t > pd.Timestamp(df.at[i, "first_t"]))
            if not df.at[i, "checked"]:
                df.at[i, "clv"] = None
    for i in df.index[df["clv"].isna() & (df["checked"] == 1)]:
        if pd.Timestamp(df.at[i, "date"]) <= pd.Timestamp(now):
            v = _clv(df.loc[i], C)
            if v is not None:
                df.at[i, "clv"] = round(v, 4)
    df.to_csv(f, index=False)

    card = df[df["why"].isna()]  # would have been card-eligible (fresh price, trusted fair line, odds -200 or better)
    def agg(g):
        gr = g[g["result"].isin(["win", "loss", "push"])]
        cl = g["clv"].dropna()
        return {"n": int(len(g)), "graded": int(len(gr)), "roi": round(float(gr["profit"].mean()), 4) if len(gr) else None,
                "clv_n": int(len(cl)), "clv": round(float(cl.mean()), 4) if len(cl) else None,
                "beat": round(float((cl > 0).mean()), 3) if len(cl) else None,
                "edge": round(float(g["first_ev"].mean()), 4) if len(g) else None}
    hb = pd.cut(card["hours_to_start"], [-1, 1, 3, 8, 1000], labels=["<1h", "1-3h", "3-8h", "8h+"])
    out = {"updated": pd.Timestamp(now).isoformat(), "all": agg(card),
           "by_book": {k: agg(g) for k, g in card.groupby("book")},
           "by_sport": {k: agg(g) for k, g in card.groupby("sport")},
           "by_market": {k: agg(g) for k, g in card.groupby("market")},
           "by_timing": {str(k): agg(g) for k, g in card.groupby(hb, observed=True)}}
    (store.ROOT / "docs" / "booklog.json").write_text(json.dumps(out))
    a = out["all"]
    print(f"Book log: {len(df)} edges logged; card-eligible {a['n']}, CLV {a['clv']} on {a['clv_n']}, ROI {a['roi']} on {a['graded']}", flush=True)
    return out
