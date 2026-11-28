"""Phone alerts through ntfy (free app; subscribe to TOPIC). Sent at the end of each run:
new suggested bets, graded results of bets you placed, and a Monday recap."""
import datetime as dt
import json
import os
import urllib.request

import pandas as pd

from . import store

TOPIC = os.environ.get("NTFY_TOPIC", "brady-bets-09d04554ece3")
APP_URL = "https://bradyaubuchon.github.io/cbb-model/"
MAX_BET_ALERTS = 4  # per run; more than that get rolled into one summary


def state_file():
    return store.ROOT / "data" / "bankroll" / "alerts_state.json"


def _load():
    f = state_file()
    return json.loads(f.read_text()) if f.exists() else {"sent": {}, "graded": [], "recap_week": None}


def _save(s):
    state_file().parent.mkdir(parents=True, exist_ok=True)
    # forget suggestion ids older than 3 days
    cut = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=3)).isoformat()
    s["sent"] = {k: v for k, v in s["sent"].items() if v >= cut}
    s["graded"] = s["graded"][-500:]
    state_file().write_text(json.dumps(s, indent=1))


def send(title, body, tags="", click=APP_URL + "#bets", priority=3):
    if os.environ.get("CBB_FAKE"):
        print(f"  [alert] {title} | {body}", flush=True)
        return
    req = urllib.request.Request(f"https://ntfy.sh/{TOPIC}", data=body.encode("utf-8"), method="POST",
                                 headers={"Title": title.encode("utf-8").decode("latin-1", "ignore"),
                                          "Tags": tags, "Click": click, "Priority": str(priority)})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        print(f"  ! alert failed: {e}", flush=True)


def _money(x):
    return ("-$" if x < 0 else "$") + f"{abs(x):.2f}".replace(".00", "")


def _odds(o):
    return f"{'+' if o > 0 else ''}{int(round(o))}"


def run(b, now_utc):
    st = _load()
    sug = b.get("suggestions", {})
    new = [c for c in sug.get("singles", []) + sug.get("parlays", [])
           if c.get("status") != "over_limit" and c["id"] not in st["sent"]]
    for c in new[:MAX_BET_ALERTS]:
        if c["kind"] == "parlay":
            title = f"New parlay at {c['book_title']}: {_odds(c['odds'])}"
            body = " + ".join(l["label"] for l in c["legs"]) + f"\nBet {_money(c['stake'])} to win {_money(c['to_win'])}."
        else:
            title = (f"Added to {'tomorrow' if c.get('day') == 'tomorrow' else 'today'}'s card: "
                     f"{c['label']} {_odds(c['odds'])} at {c['book_title']}")
            body = (f"{c['away']} at {c['home']}. Bet {_money(c['stake'])} to win {_money(c['to_win'])}. "
                    f"Edge +{c['ev'] * 100:.1f}%. Prices move, so confirm the line first.")
        send(title, body, tags="moneybag", priority=4)
    if len(new) > MAX_BET_ALERTS:
        send(f"{len(new) - MAX_BET_ALERTS} more bets added to today's card", "Open the app to see them.", tags="moneybag")
    for c in new:
        st["sent"][c["id"]] = now_utc.isoformat()

    graded = [x for x in b.get("settled", []) if x["id"] not in st["graded"]]
    if st.get("graded_init"):
        for x in graded[:6]:
            sym = {"win": "Won", "loss": "Lost", "push": "Push", "void": "Void"}[x["result"]]
            send(f"{sym} {_money(x['profit']) if x['result'] in ('win', 'loss') else ''}: {x.get('label', 'Parlay')}".strip(),
                 f"Bankroll now {_money(b['balance'])}.", tags="white_check_mark" if x["result"] == "win" else "x",
                 click=APP_URL + "#bankroll")
    st["graded"] += [x["id"] for x in graded]
    st["graded_init"] = True

    # Monday recap (once per week, after 9 AM ET)
    now_et = store.now_et()
    week = now_et.strftime("%G-W%V")
    if now_et.weekday() == 0 and now_et.hour >= 9 and st.get("recap_week") != week and b.get("has_deposit"):
        r = b.get("recap") or {}
        send(f"Weekly recap: {_money(r.get('profit', 0))}",
             f"{r.get('w', 0)}-{r.get('l', 0)}{'-' + str(r['p']) if r.get('p') else ''} last week, "
             f"{_money(r.get('profit', 0))} on {_money(r.get('risked', 0))} risked. Bankroll {_money(b['balance'])} "
             f"(started the week at {_money(r.get('start_balance', 0))}).", tags="bar_chart", click=APP_URL + "#bankroll")
        st["recap_week"] = week
    _save(st)
