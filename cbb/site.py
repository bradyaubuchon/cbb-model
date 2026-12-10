"""Builds the phone page in docs/ (served by GitHub Pages).

docs/index.html   the app (changes only when the app's code changes)
docs/data.json    picks, results, backtest, ratings (changes every run)
docs/version.json {app, data} - the page polls this to offer "Tap to update"
"""
import hashlib
import json
import math
import shutil

from . import store

DOCS = store.ROOT / "docs"
WEB = store.ROOT / "cbb" / "web"
# App version, MAJOR.MINOR.PATCH (the build hash after it changes on its own with every edit):
#   MAJOR (2.0.0)  big overhaul: redesign, new way the model picks bets, anything that changes how the app is used
#   MINOR (1.1.0)  new feature or setting: a new book, sport, card, filter, alert type
#   PATCH (1.0.1)  fix or small tweak: wording, a bug, a display fix
# Bumping MINOR resets PATCH to 0; bumping MAJOR resets both.
# Update emails to users (the opted-in list in Supabase) go out for MAJOR versions only.
# Every bump also gets a line at the top of cbb/web/history.json (shown in Account > Version history);
# changes to how bets are picked or sized also get an entry in cbb/web/model_changes.json.
APP_RELEASE = "2.1.1"


def _clean(x):
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_clean(v) for v in x]
    return x


def app_version():
    h = hashlib.sha256()
    for f in sorted(x for x in WEB.rglob("*") if x.is_file()):
        h.update(f.read_bytes())
    return f"{APP_RELEASE}-{h.hexdigest()[:7]}"


def render(sport, slate, ratings, rec, bt, p, now, calibrated=True, odds_time=None, recent=None):
    """Write docs/data-<sport>.json. Returns its content hash (the data version)."""
    tab = ratings.table().head(400)
    data = {
        "sport": sport,
        "updated": now.strftime("%a %b %-d, %-I:%M %p ET"),
        "updated_iso": now.isoformat(),
        "params": p.to_dict(),
        "calibrated": calibrated,
        "odds_time": odds_time,
        "odds_min_ev": 0.02,
        "home_word": store.SPORT.home_word,
        "horizon_h": store.SPORT.horizon_h,
        "slate": [{k: v for k, v in g.items() if k not in ("market_books", "props_all")} for g in slate],
        "recent": recent or [],
        "record": rec,
        "backtest": bt,
        "hca": ratings.hca, "mu": ratings.mu, "rest_w": getattr(ratings, "rest_w", 0.0),
        "ratings": tab[[c for c in ("team", "off", "def", "net", "games", "adj_o", "adj_d", "adj_em", "tempo")
                        if c in tab.columns]].round(2).to_dict("records"),
    }
    DOCS.mkdir(exist_ok=True)
    payload = json.dumps(_clean(data), default=float, separators=(",", ":"))
    (DOCS / f"data-{sport}.json").write_text(payload)
    if sport == "ncaam":  # app v2.0 (single sport) reads data.json; keep it working until it updates
        (DOCS / "data.json").write_text(payload)
    return {"v": hashlib.sha256(payload.encode()).hexdigest()[:10], "updated": data["updated"],
            "iso": data["updated_iso"]}


def write_version(versions, next_iso=None):
    """Copy the app files and write version.json, which open apps poll for 'Tap to update'."""
    DOCS.mkdir(exist_ok=True)
    old = {}
    vf = DOCS / "version.json"
    if vf.exists():
        try:
            old = json.loads(vf.read_text()).get("sports", {})
        except Exception:
            old = {}
    sports = {**old, **{k: v for k, v in versions.items() if v}}  # a failed sport keeps its last data
    app = app_version()
    for f in WEB.iterdir():
        if f.is_dir():   # e.g. web/admin -> docs/admin (Sharpline HQ)
            shutil.copytree(f, DOCS / f.name, dirs_exist_ok=True)
        elif f.name == "index.html":
            (DOCS / "index.html").write_text(f.read_text().replace("__APP_VERSION__", app))
        else:
            shutil.copy(f, DOCS / f.name)
    latest = max(sports.values(), key=lambda v: v.get("iso", ""), default={}).get("updated", "")
    (DOCS / "version.json").write_text(json.dumps({
        "app": app,
        "data": hashlib.sha256(json.dumps(sports, sort_keys=True).encode()).hexdigest()[:10],
        "updated": latest,
        "sports": sports,
        "next": next_iso,
    }))
    (DOCS / ".nojekyll").write_text("")
