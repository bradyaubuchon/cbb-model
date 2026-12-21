# Research log

Ideas the Researcher has tested, newest first. Don't retest one unless it says to and the data exists.

## 2026-12-21: Skip (or ask more of) edges that are new in the last hour
- **Idea:** edges already showing more than an hour out seem to hold up better than ones that first appear inside the hour. Test dropping new ones, or making them clear 3% or 4%. From the Analyst's Dec 21 note (70% vs 53% beat the close), which used these same games, so the all-games gap is not fresh evidence.
- **Data:** card rebuilt from every saved docs/picks.json (Dec 1-20): today's rules, Brady's books, first price shown inside the hour, one bet per game, Novig fee counted. 219 bets, 175 with a later price check. "Seen early" = the same game, market and side had an edge at any of his books (any line) more than 1 hour out.
- **Earlier games (Dec 1-13):** new: +0.9% CLV (SE 0.9), 55% beat the close (31 checkable of 48). Seen early: +1.5%, 60% (70 of 78). Gap 0.6 points (SE 1.0).
- **Later games (Dec 14-20):** new: +0.1% (SE 0.5), 57% (23 checkable of 34). Seen early: +1.5%, 65% (51 of 59). Gap 1.4 points (SE 0.8).
- **Rule replayed, later games** (a dropped bet can be replaced by another on that game): now 93 bets, +1.1%. New edges need 3%: 73 bets, +1.2%. Need 4%: 68 bets, +1.3%. Dropped entirely: 61 bets, +1.5%. All within noise (SE 0.5-0.7), and total value was no higher.
- **Wider check** (every book and side, not one per game): new -0.3% (SE 0.6), seen early +0.5%, gap 0.8 (SE 0.8). Same direction, still noise.
- **The Analyst's bigger gap** depends on the definition. Requiring the exact same line and book to have shown early gives 80% vs 50% on later games, but then a line that moved half a point counts as "new". Not used to judge the idea.
- **Trade-off:** dropping new edges cuts the card from about 11 bets a day to about 7.
- **Verdict:** rejected for now. New edges look a bit weaker but aren't shown to lose, and only 23 affected bets were checkable on later games (need 100+).
- **Retest when:** 100+ checkable new-edge card bets from games on Dec 21 or later (about 3 a day, so late January). Pitch only if new edges are clearly below 0% at the close. About a third of new edges have no later price check, nearly all found in the last 15 minutes, so those can't be judged this way.

## 2026-12-17: Raise the card's minimum edge to 4%
- **Idea:** only bet edges of 4%+ (now 1.5% spreads/totals, 2% moneylines). From the Analyst's note that card edges under 4% were 0.0% at the close vs +3.5% for 4%+. That note used these same games, so the all-games gap is not fresh evidence.
- **Data:** the card rebuilt from every saved docs/picks.json (Dec 1-16): today's rules, Brady's books, first price shown inside the hour, one bet per game, Novig fee counted. 148 bets, 119 with a later price check. CLV = value at Pinnacle's close, with standard error (SE).
- **Earlier games (Dec 1-10):** under 4%: -0.8% CLV (SE 0.7), 44% beat the close (41 checkable of 53). 4%+: +3.6% (28 checkable of 35), a 4.4-point gap (SE 1.2).
- **Later games (Dec 11-16):** under 4%: +1.1% CLV (SE 0.5), 66% beat the close (29 checkable of 35). The bets the rule would drop were good ones. 4%+: +3.4% (21 checkable of 25), a 2.4-point gap (SE 1.3).
- **Other cutoffs (2%, 2.5%, 3%, 3.5%, 5%):** none had enough bets. Bets under 2% were -0.7% on later games but +0.7% on earlier ones (8 and 13 checkable).
- **Trade-off:** would cut the card from about 9 bets a day to about 4-5.
- **Verdict:** rejected for now. Bigger edges do look better, but small ones aren't shown to be losers (all games: 0.0%, SE 0.5), and only 29 affected bets were checkable on later games (need 100+).
- **Retest when:** 100+ checkable card bets under 4% from games on Dec 17 or later (about 4 a day, so around Jan 10). Pitch only if they're clearly below 0% at the close.
- **Method note:** booklog.csv's hours_to_start is when an edge was FIRST seen, so filtering it to <= 1 misses edges found early and still live inside the hour (108 bets instead of 148). Rebuild the card from docs/picks.json history instead (the clone is shallow: `git fetch --shallow-since=2026-11-30 origin main`).
