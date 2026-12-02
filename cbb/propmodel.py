"""NBA player-prop projections, run in the background ("shadow mode").

For each prop the books offer, project the player's stat from his own box scores:
  minutes  = recent minutes (EWMA, half-life 4 games), plus a share of the minutes of rotation
             teammates ruled out today who played last game (redistribution weight fit on past games)
  per-minute rate = EWMA over played games (half-life 15)
  mean = minutes x rate;  spread = negative binomial, var = mean + k*mean^2 (k fit per stat)
That gives P(over). Each props pull logs the projection next to the books' consensus fair price.
After the game it's graded from the box score. The model only earns a say in bets if, on games it
never saw, mixing it with the market predicts results better than the market alone (2 standard
errors). Until then it changes nothing on the card.
"""
import json
import math

import numpy as np
import pandas as pd

from . import espn, injuries, odds, props, store

HM, HR = 4, 15          # half-lives (games) for minutes and per-minute rates, picked on past seasons
REDIST = 0.7            # share of a missing teammate's minutes redistributed (fit: 0.6-0.85 by stat)
MIN_GAMES = 8
COL = {"points": "pts", "rebounds": "reb", "assists": "ast", "threes": "fg3m"}
NEED_N = 500            # graded props before the model can earn a say
LOG_COLS = ["t", "game_id", "date", "player", "stat", "line", "mu", "p_model", "p_cons", "n_books",
            "dk_o", "dk_u", "fd_o", "fd_u", "minutes", "new_out_min", "result", "actual"]


def log_file():
    return store.ROOT / "data" / "learn" / "props_shadow.csv"


def eval_file():
    return store.ROOT / "docs" / "propmodel.json"


def _norm(s):
    return props._norm(s)


def _history():
    pl = injuries.load_players()
    if pl.empty:
        return pl
    g = store.load_games()
    g = g[g["state"] == "post"][["id", "date"]].rename(columns={"id": "game_id"})
    pl = pl.merge(g, on="game_id")
    pl["t"] = pd.to_datetime(pl["date"], utc=True)
    pl = pl.sort_values("t")
    pl["reb"] = pl["oreb"] + pl["dreb"]
    pl["played"] = (pl["dnp"] == 0) & (pl["min"] > 0)
    return pl


def player_state(pl):
    """Latest minutes/rate estimates per player, plus team's last game and who played in it."""
    P = pl[pl["played"]]
    out = {}
    for pid, grp in P.groupby("player_id"):
        if len(grp) < MIN_GAMES:
            continue
        m = grp["min"].ewm(halflife=HM).mean().iloc[-1]
        w = 0.5 ** ((len(grp) - 1 - np.arange(len(grp))) / HR)
        rec = {"name": grp["name"].iloc[-1], "pid": str(pid), "team": grp["team_id"].iloc[-1], "m": float(m), "n": len(grp),
               "t": grp["t"].iloc[-1]}
        for stat, c in COL.items():
            if c not in grp:
                continue
            ok = grp[c].notna().values
            if ok.sum() < MIN_GAMES:
                continue
            rec[stat] = float((w[ok] * grp[c].values[ok]).sum() / (w[ok] * grp["min"].values[ok]).sum())
        out[_norm(rec["name"])] = rec
    last = {}
    for tid, grp in pl.groupby("team_id"):
        gid = grp["game_id"].iloc[-1]
        last[tid] = set(grp[(grp["game_id"] == gid) & grp["played"]]["player_id"].map(str))
    return out, last


def dispersion(pl):
    """k in var = mu + k mu^2, fit per stat on the last ~season (method of moments)."""
    ks = {}
    P = pl[pl["played"]].copy()
    P["n"] = P.groupby("player_id").cumcount()
    P["m_ew"] = P.groupby("player_id")["min"].transform(lambda s: s.shift(1).ewm(halflife=HM).mean())
    P = P[P["t"] > P["t"].max() - pd.Timedelta(days=300)]
    for stat, c in COL.items():
        if c not in P or P[c].notna().sum() < 2000:
            ks[stat] = {"points": 0.09, "rebounds": 0.05, "assists": 0.04, "threes": 0.15}[stat]
            continue
        Q = P[P[c].notna()].copy()
        num = Q.groupby("player_id")[c].transform(lambda s: s.shift(1).ewm(halflife=HR).mean())
        den = Q.groupby("player_id")["min"].transform(lambda s: s.shift(1).ewm(halflife=HR).mean())
        mu = (Q["m_ew"] * num / den)
        ok = (Q["n"] >= MIN_GAMES) & (Q["m_ew"] >= 10) & mu.notna() & (mu > 0)
        mu, y = mu[ok], Q[c][ok]
        res = (y - mu) ** 2 - mu
        ks[stat] = float(max(0.0, (res * mu ** 2).sum() / (mu ** 4).sum()))
    return ks


def p_over(mu, k, line):
    """P(X > line) for a negative binomial with mean mu and var mu + k mu^2 (Poisson if k ~ 0)."""
    n = int(math.floor(line))
    if mu <= 0:
        return 0.0
    if k < 1e-6:
        pmf, cdf = math.exp(-mu), 0.0
        for x in range(n + 1):
            cdf += pmf
            pmf *= mu / (x + 1)
        return max(0.0, 1 - cdf)
    r = 1 / k
    q = r / (r + mu)
    pmf = q ** r
    cdf = 0.0
    for x in range(n + 1):
        cdf += pmf
        pmf *= (x + r) / (x + 1) * (1 - q)
    return max(0.0, 1 - cdf)


class Projector:
    """Built once per run. probs(g, event) -> {(player, stat, line): P(over)} and queues a log row
    per prop. `w` is the model's weight in prop prices (0 until it passes its test)."""

    def __init__(self, now):
        self.now, self.rows, self.ok = now, [], False
        pl = _history()
        if pl.empty:
            return
        self.st, self.last = player_state(pl)
        self.ks = dispersion(pl)
        ev = json.loads(eval_file().read_text()) if eval_file().exists() else {}
        self.w = float(ev.get("w", 0.0)) if ev.get("passes") else 0.0
        lf = log_file()
        old = pd.read_csv(lf, dtype={"game_id": str}) if lf.exists() else pd.DataFrame(columns=LOG_COLS)
        self.logged = set(zip(old["game_id"].astype(str), old["t"].astype(str)))
        self.ok = True

    def probs(self, g, e, t_pull):
        if not self.ok:
            return {}
        st, last, now = self.st, self.last, self.now
        gid = str(g["id"])
        out_today = {_norm(r["player"]) for r in g.get("injuries") or [] if r["status"] in ("Out", "Doubtful")}
        team_new_min = {}  # minutes of rotation players ruled out today who played their team's last game
        for nm in out_today:
            s = st.get(nm)
            if s and s["m"] >= 18 and s["pid"] in last.get(s["team"], set()):
                team_new_min[s["team"]] = team_new_min.get(s["team"], 0.0) + s["m"]
        team_min = {}
        for nm, s in st.items():
            if nm not in out_today and s["t"] > pd.Timestamp(now) - pd.Timedelta(days=21):
                team_min[s["team"]] = team_min.get(s["team"], 0.0) + s["m"]
        quotes = {}
        for b in e.get("bookmakers", []):
            for m in b.get("markets", []):
                stat = props.MARKETS["nba"].get(m["key"])
                if not stat:
                    continue
                for o in m.get("outcomes", []):
                    if o.get("point") is None or abs(float(o.get("price") or 0)) < 100:
                        continue
                    q = quotes.setdefault((o["description"], stat, float(o["point"])), {}).setdefault(b["key"], [None, None])
                    q[0 if o["name"] == "Over" else 1] = float(o["price"])
        out, log_it = {}, (gid, str(t_pull)) not in self.logged
        for (player, stat, line), bk in quotes.items():
            if float(line).is_integer():
                continue
            s = st.get(_norm(player))
            if not s or stat not in s or _norm(player) in out_today:
                continue
            nm_out = team_new_min.get(s["team"], 0.0)
            share = s["m"] / max(1.0, team_min.get(s["team"], 240.0))
            minutes = min(42.0, s["m"] + REDIST * nm_out * share)
            mu = minutes * s[stat]
            pm = p_over(mu, self.ks.get(stat, 0.1), line)
            out[(player, stat, line)] = pm
            fair = [odds._devig(o, u) for o, u in bk.values() if o is not None and u is not None]
            if log_it and len(fair) >= props.MIN_BOOKS:
                dk, fd = bk.get("draftkings", [None, None]), bk.get("fanduel", [None, None])
                self.rows.append({"t": t_pull, "game_id": gid, "date": g["date"], "player": player, "stat": stat,
                                  "line": line, "mu": round(mu, 2), "p_model": round(pm, 4),
                                  "p_cons": round(float(np.median(fair)), 4), "n_books": len(fair),
                                  "dk_o": dk[0], "dk_u": dk[1], "fd_o": fd[0], "fd_u": fd[1],
                                  "minutes": round(minutes, 1), "new_out_min": round(nm_out, 1),
                                  "result": None, "actual": None})
        if log_it:
            self.logged.add((gid, str(t_pull)))
        return out

    def save(self):
        if self.rows:
            lf = log_file()
            lf.parent.mkdir(parents=True, exist_ok=True)
            old = pd.read_csv(lf, dtype={"game_id": str}) if lf.exists() else pd.DataFrame(columns=LOG_COLS)
            pd.concat([old, pd.DataFrame(self.rows, columns=LOG_COLS)]).to_csv(lf, index=False)
        print(f"Props model: logged {len(self.rows)} projections"
              + (f", {self.w:.0%} of prop prices" if self.w else " (testing only, not used for bets)"), flush=True)


def grade_and_eval(now):
    """Grade logged projections from box scores, then compare model vs market on graded props."""
    lf = log_file()
    if not lf.exists():
        return None
    store.set_sport("nba")
    L = pd.read_csv(lf, dtype={"game_id": str})
    L["result"] = L["result"].astype(object)  # empty column reads as float; grades are text
    L["actual"] = L["actual"].astype(float)
    pl = _history()
    if pl.empty:
        return None
    box = {(r.game_id, _norm(r.name)): r for r in pl.itertuples()}
    for i in L.index[L["result"].isna()]:
        r = box.get((L.at[i, "game_id"], _norm(L.at[i, "player"])))
        if r is None:
            if pd.Timestamp(L.at[i, "date"]) < pd.Timestamp(now) - pd.Timedelta(days=4):
                L.at[i, "result"] = "void"
            continue
        if not r.played:
            L.at[i, "result"] = "void"
            continue
        v = getattr(r, COL[L.at[i, "stat"]])
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        L.at[i, "actual"] = v
        L.at[i, "result"] = "over" if v > L.at[i, "line"] else "under"
    L.to_csv(lf, index=False)

    # evaluate on the last logged price before each game (closest to what's bettable)
    G = L[L["result"].isin(["over", "under"])].copy()
    G = G.sort_values("t").groupby(["game_id", "player", "stat", "line"]).tail(1)
    res = {"updated": now.isoformat(), "n": int(len(G)), "need": NEED_N, "enabled": False}
    if len(G) >= 30:
        y = (G["result"] == "over").astype(float).values
        pm = G["p_model"].clip(0.02, 0.98).values
        pc = G["p_cons"].clip(0.02, 0.98).values
        ll = lambda p, yy=None: -((y if yy is None else yy) * np.log(p) + (1 - (y if yy is None else yy)) * np.log(1 - p))
        res["logloss_market"] = round(float(ll(pc).mean()), 4)
        res["logloss_model"] = round(float(ll(pm).mean()), 4)
        # best mix fit on the first 70%, judged on the last 30% it never saw
        cut = int(len(G) * 0.7)
        ws = np.linspace(0, 1, 21)
        w = float(ws[np.argmin([ll((1 - w) * pc[:cut] + w * pm[:cut], y[:cut]).mean() for w in ws])])
        d = ll(pc[cut:], y[cut:]) - ll((1 - w) * pc[cut:] + w * pm[cut:], y[cut:])
        se = float(d.std(ddof=1) / math.sqrt(len(d))) if len(d) > 1 else 1.0
        res.update({"w": w, "holdout_gain": round(float(d.mean()), 5), "holdout_se": round(se, 5),
                    "passes": bool(len(G) >= NEED_N and w > 0 and d.mean() > 2 * se)})
        # what betting the model's own edges at DK/FD would have done (4%+ edge, last price)
        prof = []
        for r in G.itertuples():
            for side, p in (("over", r.p_model), ("under", 1 - r.p_model)):
                prices = [x for x in ((r.dk_o, r.fd_o) if side == "over" else (r.dk_u, r.fd_u)) if x == x and x is not None]
                if not prices:
                    continue
                pr = max(prices)
                dec = 1 + (pr / 100 if pr > 0 else 100 / -pr)
                if p * dec - 1 >= props.MIN_EV:
                    prof.append((dec - 1) if r.result == side else -1.0)
                    break
        res["model_bets"] = len(prof)
        res["model_roi"] = round(float(np.mean(prof)), 4) if prof else None
    prev = json.loads(eval_file().read_text()) if eval_file().exists() else {}
    if res.get("passes") and not prev.get("passes"):
        from . import alerts
        alerts.send("Props model switched on", f"It beat the books on {res['n']} NBA props it hadn't seen, so it now "
                    f"counts for {res['w']:.0%} of the fair price on NBA props.", click=alerts.APP_URL + "#more")
    eval_file().write_text(json.dumps(res))
    print(f"Props model: {res['n']} graded" + (f", market log loss {res['logloss_market']} vs model {res['logloss_model']}"
                                                if "logloss_model" in res else ""), flush=True)
    return res


def backfill_threes(budget=120):
    """Add 3-pointers made to this season's stored box scores (older rows predate the field)."""
    import time
    import os
    store.set_sport("nba")
    pl = injuries.load_players()
    if pl.empty or os.environ.get("CBB_FAKE"):
        return 0
    g = store.load_games()
    cur = g["season"].max()
    ids = set(g[(g["season"] == cur) & (g["state"] == "post")]["id"])
    have = pl.groupby("game_id")["fg3m"].apply(lambda s: s.notna().any()) if "fg3m" in pl else pd.Series(dtype=bool)
    todo = [gid for gid in ids if gid in set(pl["game_id"]) and not have.get(gid, False)][:budget]
    if not todo:
        return 0
    rows = []
    for gid in todo:
        try:
            rows += injuries.parse_players(espn._get_json(f"{espn.API}/{store.SPORT.espn}/summary?event={gid}"), gid)
        except Exception as e:
            print(f"  ! threes {gid}: {e}", flush=True)
        time.sleep(0.2)
    if rows:
        new = pd.DataFrame(rows, columns=injuries.PLAYER_COLS)
        pl = pd.concat([pl[~pl["game_id"].isin(new["game_id"])], new])
        pl.to_csv(injuries.players_file(), index=False)
    print(f"Props model: added threes to {len(todo)} past games", flush=True)
    return len(todo)
