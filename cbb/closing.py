"""Closing fair prices for recent games, so the app can show closing line value (CLV) for any bet.

For each game in the fair-price log, take the last fair line before tip-off and store, on a half-point
grid around it, P(home margin > x) and P(total > x), plus the home win chance. The app turns that into
the expected value of a bet at the closing fair price: positive = you beat the close.
"c" is when that last check happened: a bet found after it was never re-priced, so its "close" is just
the price that created the edge and can't count as beating the close (Dec 15, 2026).
Written to docs/closing.json (loaded only on the Bankroll tab)."""
import json

import pandas as pd

from . import model, store

DAYS = 21
SPAN = 8    # grid: fair line +/- 8 points in half-point steps


def _grid(fn, center):
    x0 = round(center * 2) / 2 - SPAN
    return [x0, [round(fn(x0 + i * 0.5), 3) for i in range(4 * SPAN + 1)]]


def last_checks():
    """{(sport, game_id): time of the last price check before the game started}, for every logged game."""
    f = store.ROOT / "data" / "learn" / "fair_log.csv"
    if not f.exists():
        return {}
    L = pd.read_csv(f, dtype={"game_id": str}, usecols=["t", "sport", "game_id", "date"])
    L["t"] = pd.to_datetime(L["t"], utc=True, format="mixed")
    L = L[L["t"] < pd.to_datetime(L["date"], utc=True, format="mixed")]
    return L.groupby(["sport", "game_id"])["t"].max().to_dict()


def build(now):
    f = store.ROOT / "data" / "learn" / "fair_log.csv"
    if not f.exists():
        return 0
    L = pd.read_csv(f, dtype={"game_id": str})
    L["t"] = pd.to_datetime(L["t"], utc=True, format="mixed")
    L["start"] = pd.to_datetime(L["date"], utc=True, format="mixed")
    now = pd.Timestamp(now)
    L = L[(L["t"] < L["start"]) & (L["start"] <= now) & (L["start"] > now - pd.Timedelta(days=DAYS))]
    close = L.sort_values("t").groupby(["sport", "game_id"]).tail(1)
    out = {}
    for sp, grp in close.groupby("sport"):
        store.set_sport(sp)
        try:
            p = model.Params.from_dict(json.loads(store.PARAMS.read_text()))
        except Exception:
            continue
        m = {}
        for r in grp.itertuples():
            if sp == "nhl" and (abs(r.fair_margin) > 4 or not 4 <= r.fair_total <= 9):
                continue  # an old bad hockey solve (fixed Nov 28); skip rather than show nonsense
            row = {}
            if r.fair_margin == r.fair_margin:
                row["m"] = _grid(lambda x: model.margin_probs(r.fair_margin, p.margin_sd, x, p.key_w)[0], r.fair_margin)
            if r.fair_total == r.fair_total:
                row["t"] = _grid(lambda x: model.total_probs(r.fair_total, p.total_sd, x)[0], r.fair_total)
            if r.fair_home_p == r.fair_home_p:
                row["h"] = round(float(r.fair_home_p), 4)
            if row:
                row["c"] = r.t.strftime("%Y-%m-%dT%H:%M:%SZ")
                m[str(r.game_id)] = row
        out[sp] = m
    (store.ROOT / "docs" / "closing.json").write_text(json.dumps({"updated": now.isoformat(), "games": out}, separators=(",", ":")))
    return sum(len(v) for v in out.values())
