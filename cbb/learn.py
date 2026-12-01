"""Getting better over time, without chasing noise.

1. Opportunity log: every DraftKings/FanDuel edge the app sees (bet or not) is saved with its
   features, plus a per-game log of the fair line at every price check (for closing value).
2. Grading: after games finish, every logged edge gets its result.
3. Monthly self-check: per sport and market, look at edges in the 0-1% band just above the
   current minimum. Raise the minimum only if that band loses money by more than 2 standard
   errors (and lower it back only if the band below wins by 2 SE). Calibration is reported.
4. ML gate: once 1,000+ edges are graded, train gradient boosting to predict which edges
   win. It only switches on if, on the most recent 30% of edges (never seen in training),
   betting its picks beats betting every edge.
Every automatic change is written to docs/changes.json for the 'What changed' page.
"""
import datetime as dt
import json
import math
import pickle

import numpy as np
import pandas as pd

from . import bankroll, model, store
from .sports import ORDER

OPP_COLS = ["key", "t", "sport", "game_id", "date", "market", "side", "line", "odds", "book", "ev", "p", "push",
            "hours_to_start", "fair_source", "fair_margin", "fair_total", "fair_home_p", "result", "ret"]
MIN_GRADED_FOR_ML = 1000
DEFAULT_MIN_EV = bankroll.MIN_EV
MARKET_MIN_EV = {"spread": 0.015, "total": 0.015, "ml": 0.02, "prop": 0.04}  # starting points; the self-check moves them


def _f(name):
    return store.ROOT / "data" / "learn" / name


def rules():
    f = _f("rules.json")
    r = json.loads(f.read_text()) if f.exists() else {}
    r.setdefault("min_ev", {})
    r.setdefault("ml", {"enabled": False})
    return r


def min_ev(r, sport, market):
    return r["min_ev"].get(f"{sport}:{market}", MARKET_MIN_EV.get(market, DEFAULT_MIN_EV))


def _changes_append(title, detail, data=None):
    f = _f("changes.json")
    c = json.loads(f.read_text()) if f.exists() else {"changes": []}
    c["changes"].append({"t": pd.Timestamp.now(tz="UTC").isoformat(), "title": title, "detail": detail, "data": data})
    f.write_text(json.dumps(c, indent=1, default=float))


def publish_changes():
    f = _f("changes.json")
    if f.exists():
        (store.ROOT / "docs" / "changes.json").write_text(f.read_text())


# ---------- 1. logging ----------

def log(slates, now_utc):
    _f("").mkdir(parents=True, exist_ok=True)
    rows, fair_rows = [], []
    for sp, slate in slates.items():
        for g in slate or []:
            m = g.get("market")
            if not m or bankroll._ts(g["date"]) <= now_utc:
                continue
            F = m["fair"]
            fair_rows.append({"t": m["snap_time"], "sport": sp, "game_id": str(g["id"]), "date": g["date"],
                              "fair_margin": F.get("margin"), "fair_total": F.get("total"), "fair_home_p": F.get("home_p")})
            hrs = (bankroll._ts(g["date"]) - bankroll._ts(m["snap_time"])).total_seconds() / 3600
            for x in g.get("props") or []:
                if x["ev"] < 0.02:
                    continue
                rows.append({"key": f"{sp}:{g['id']}:prop:{x['player']}:{x['stat']}:{x['side']}:{x['book']}",
                             "t": g["props_time"], "sport": sp, "game_id": str(g["id"]), "date": g["date"],
                             "market": "prop", "side": x["side"], "line": x["line"], "odds": x["odds"],
                             "book": x["book"], "ev": x["ev"], "p": x["p"], "push": 0.0, "hours_to_start": round(hrs, 2),
                             "fair_source": f"consensus of {x['n_books']} books", "fair_margin": None,
                             "fair_total": None, "fair_home_p": None, "result": None, "ret": None,
                             "player": x["player"], "stat": x["stat"]})
            for mk, b in m["best"].items():
                if b["ev"] < 0.005:
                    continue
                rows.append({"key": f"{sp}:{g['id']}:{mk}:{b['side']}:{b['book']}", "t": m["snap_time"], "sport": sp,
                             "game_id": str(g["id"]), "date": g["date"], "market": mk, "side": b["side"],
                             "line": b.get("line"), "odds": b["odds"], "book": b["book"], "ev": b["ev"], "p": b["p"],
                             "push": b.get("push", 0.0), "hours_to_start": round(hrs, 2),
                             "fair_source": F.get("source", ""), "fair_margin": F.get("margin"),
                             "fair_total": F.get("total"), "fair_home_p": F.get("home_p"), "result": None, "ret": None})
    _append(_f("opps.csv"), rows, ["key", "t", "line", "odds"])
    _append(_f("fair_log.csv"), fair_rows, ["sport", "game_id", "t"])
    return len(rows)


def _append(path, rows, dedupe):
    if not rows:
        return
    new = pd.DataFrame(rows)
    if path.exists():
        old = pd.read_csv(path, dtype={"game_id": str})
        new = pd.concat([old, new], ignore_index=True)
    new["game_id"] = new["game_id"].astype(str)
    new = new.drop_duplicates(subset=dedupe, keep="first")
    new.to_csv(path, index=False)


def load_opps():
    f = _f("opps.csv")
    return pd.read_csv(f, dtype={"game_id": str}) if f.exists() else pd.DataFrame(columns=OPP_COLS)


# ---------- 2. grading ----------

def grade(finals):
    o = load_opps()
    if o.empty:
        return 0
    o["result"] = o["result"].astype(object)  # all-empty columns load as numbers; results are text
    o["ret"] = pd.to_numeric(o["ret"], errors="coerce")
    todo = o["result"].isna()
    n = 0
    for i in o.index[todo]:
        r = o.loc[i]
        leg = {"sport": r["sport"], "game_id": r["game_id"], "market": r["market"],
               "side": r["side"], "line": None if pd.isna(r["line"]) else float(r["line"])}
        if r["market"] == "prop":
            leg.update({"player": r.get("player"), "stat": r.get("stat")})
        res = bankroll._leg_result(leg, finals)
        if res is None:
            continue
        dec = bankroll._dec(float(r["odds"]))
        o.at[i, "result"] = res
        o.at[i, "ret"] = (dec - 1) if res == "win" else -1.0 if res == "loss" else 0.0  # per $1 risked
        n += 1
    o.to_csv(_f("opps.csv"), index=False)
    return n


def first_flags(o, since=None):
    """One row per edge: the first time it was flagged at 2%+ (what a bettor would have acted on)."""
    o = o[o["result"].notna() & (o["ev"] >= 0.0)].copy()
    o["t"] = pd.to_datetime(o["t"], utc=True)
    if since is not None:
        o = o[o["t"] >= since]
    return o.sort_values("t").drop_duplicates("key", keep="first")


# ---------- 3. monthly self-check ----------

def _roi(x):
    x = x[x["result"].isin(["win", "loss"])]
    if len(x) < 2:
        return len(x), None, None
    return len(x), float(x["ret"].mean()), float(x["ret"].std() / math.sqrt(len(x)))


def selfcheck(now_utc, force=False):
    r = rules()
    month = store.now_et().strftime("%Y-%m")
    if r.get("last_check") == month and not force:
        return False
    o = first_flags(load_opps(), since=now_utc - pd.Timedelta(days=90))
    notes = []
    for sp in ORDER:
        for mk in ("spread", "total", "ml"):
            sub = o[(o["sport"] == sp) & (o["market"] == mk)]
            cur = min_ev(r, sp, mk)
            band = sub[(sub["ev"] >= cur) & (sub["ev"] < cur + 0.01)]
            n, roi, se = _roi(band)
            if n >= 100 and roi is not None and roi + 2 * se < 0 and cur < 0.06:
                r["min_ev"][f"{sp}:{mk}"] = round(cur + 0.01, 3)
                _changes_append(f"Raised the minimum edge for {sp.upper()} {mk}s to {cur + 0.01:.0%}",
                                f"Edges of {cur:.0%} to {cur + 0.01:.0%} returned {roi:+.1%} per bet over {n} bets in the "
                                f"last 90 days, more than 2 standard errors below break-even (±{se:.1%}). Smaller edges "
                                f"in this market look like noise, so the app now needs a bigger one.",
                                {"n": n, "roi": roi, "se": se})
                continue
            if cur > MARKET_MIN_EV.get(mk, DEFAULT_MIN_EV):
                below = sub[(sub["ev"] >= cur - 0.01) & (sub["ev"] < cur)]
                n2, roi2, se2 = _roi(below)
                if n2 >= 100 and roi2 is not None and roi2 - 2 * se2 > 0:
                    r["min_ev"][f"{sp}:{mk}"] = round(cur - 0.01, 3)
                    _changes_append(f"Lowered the minimum edge for {sp.upper()} {mk}s back to {cur - 0.01:.0%}",
                                    f"Edges of {cur - 0.01:.0%} to {cur:.0%} returned {roi2:+.1%} per bet over {n2} bets, "
                                    f"more than 2 standard errors above break-even.", {"n": n2, "roi": roi2, "se": se2})
            if len(sub):
                n_all, roi_all, se_all = _roi(sub[sub["ev"] >= cur])
                if roi_all is not None:
                    notes.append(f"{sp.upper()} {mk}: {n_all} edges, {roi_all:+.1%} ± {se_all:.1%}")
    # calibration: do our win chances match reality?
    cal = o[o["result"].isin(["win", "loss"])]
    if len(cal) >= 200:
        cal = cal.assign(bin=pd.cut(cal["p"], [0, .35, .45, .5, .55, .65, 1]))
        tab = cal.groupby("bin", observed=True).agg(n=("p", "size"), said=("p", "mean"),
                                                    won=("result", lambda s: (s == "win").mean()))
        lines = [f"said {r_.said:.0%}, won {r_.won:.0%} (n={r_.n})" for r_ in tab.itertuples() if r_.n >= 20]
        notes.append("Calibration: " + "; ".join(lines))
    _changes_append("Monthly self-check", " | ".join(notes) if notes else
                    "Not enough graded edges yet to change anything. Nothing was changed.", None)
    r["last_check"] = month
    _f("rules.json").write_text(json.dumps(r, indent=1))
    return True


# ---------- 4. ML gate ----------

FEATS = ["ev", "p", "dec", "hours_to_start", "sport_i", "market_i", "book_i", "line_abs"]


def _features(o):
    X = pd.DataFrame({
        "ev": o["ev"].astype(float), "p": o["p"].astype(float),
        "dec": o["odds"].astype(float).map(bankroll._dec), "hours_to_start": o["hours_to_start"].astype(float),
        "sport_i": o["sport"].map({s: i for i, s in enumerate(ORDER)}).fillna(-1),
        "market_i": o["market"].map({"spread": 0, "total": 1, "ml": 2}).fillna(-1),
        "book_i": o["book"].map({"draftkings": 0, "fanduel": 1}).fillna(-1),
        "line_abs": o["line"].astype(float).abs().fillna(0),
    })
    return X[FEATS]


def ml_gate(now_utc, force=False):
    """Train, test on the latest 30%, and switch the filter on only if it beats 'bet every edge'."""
    r = rules()
    month = store.now_et().strftime("%Y-%m")
    if r["ml"].get("checked") == month and not force:
        return
    o = first_flags(load_opps())
    o = o[o["result"].isin(["win", "loss"]) & (o["ev"] >= DEFAULT_MIN_EV)]
    r["ml"]["checked"] = month
    if len(o) < MIN_GRADED_FOR_ML:
        r["ml"].update({"enabled": False, "n": int(len(o))})
        _f("rules.json").write_text(json.dumps(r, indent=1))
        return
    from sklearn.ensemble import HistGradientBoostingClassifier
    o = o.sort_values("t")
    cut = int(len(o) * 0.7)
    tr, te = o.iloc[:cut], o.iloc[cut:]
    clf = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
                                         min_samples_leaf=40, random_state=0)
    clf.fit(_features(tr), (tr["result"] == "win").astype(int))
    pw = clf.predict_proba(_features(te))[:, 1]
    be = 1 / te["odds"].astype(float).map(bankroll._dec)
    keep = pw > be + 0.01  # the model thinks it still wins more than break-even
    base = te["ret"].astype(float)
    filt = te.loc[keep, "ret"].astype(float)
    diff_se = base.std() / math.sqrt(max(1, len(filt)))
    gain = (filt.mean() - base.mean()) if len(filt) else -1
    passed = len(filt) >= 100 and gain > diff_se
    was = r["ml"].get("enabled", False)
    r["ml"].update({"enabled": bool(passed), "n": int(len(o)), "test_n": int(len(te)), "kept": int(len(filt)),
                    "roi_all": float(base.mean()), "roi_filtered": float(filt.mean()) if len(filt) else None})
    if passed:
        clf.fit(_features(o), (o["result"] == "win").astype(int))  # refit on everything once it has proven itself
        _f("ml_model.pkl").write_bytes(pickle.dumps(clf))
    if passed != was or passed:
        _changes_append(("Turned on" if passed else "Kept off") + " the machine-learning edge filter",
                        f"Tested on the latest {len(te)} edges it never trained on: betting every edge returned "
                        f"{base.mean():+.1%} per bet; betting only the {len(filt)} it liked returned "
                        f"{(filt.mean() if len(filt) else float('nan')):+.1%}. "
                        + ("That's a real improvement, so it now screens suggestions." if passed else
                           "Not a clear enough improvement, so suggestions stay unfiltered."),
                        r["ml"])
    _f("rules.json").write_text(json.dumps(r, indent=1))


def ml_filter(cands):
    """Drop candidates the trained model doesn't like (only when the gate has switched it on)."""
    r = rules()
    if not r["ml"].get("enabled") or not _f("ml_model.pkl").exists() or not cands:
        return cands
    clf = pickle.loads(_f("ml_model.pkl").read_bytes())
    df = pd.DataFrame([{**c, "hours_to_start": (bankroll._ts(c["date"]) - bankroll._ts(c["snap_time"])).total_seconds() / 3600}
                       for c in cands])
    pw = clf.predict_proba(_features(df))[:, 1]
    be = 1 / df["odds"].astype(float).map(bankroll._dec)
    return [c for c, ok in zip(cands, pw > be + 0.01) if ok]
