# Research log

Ideas the Researcher has tested, newest first. Don't retest one unless it says to and the data exists.

## 2026-12-31: Take spread favorites off the card (or ask more of them)
- **Idea:** near-game spread edges on the favorite (laying points) looked flat at the close while underdog spreads looked strong. Spotted on the earlier games only (Dec 1-19), alongside quick looks at sport, home/away, minutes to tip and price age (none of those stood out), so the later games are the fresh check.
- **Data:** card rebuilt from every saved docs/picks.json (Dec 1-30) with today's rules (1-hour window, 1.5%/2% minimums, Novig off, college unders off), Brady's books, first price shown inside the hour, one bet per game. 191 bets, 143 checkable. CLV from booklog.csv adjusted to the card price. Earlier games Dec 1-19, later Dec 20-30. Wider check: booklog.csv first-seen rows within 1 hour, why null, his books, 1.5%+ spread edges, checked.
- **Earlier games:** card spread favs +0.1% CLV (SE 1.3), 46% beat the close (13 checkable of 25). Spread dogs +3.1% (SE 0.7), 64% (53 of 61). Wider: favs -1.6% (SE 0.8), 24% beat (17, 10 games); dogs +1.7%, 54% (48).
- **Later games:** card favs 0.0% (SE 1.2), 67% (6 checkable of 9). Dogs +4.0% (SE 1.3), 69% (16 of 22). Wider: favs -2.0% (SE 1.2), 40% (10, 6 games); dogs +3.6%, 65% (17).
- **Trade-off:** spread favs are about 1 card bet a day (34 of 191). Only ~55% of them got a later price check, so CLV is thin. Units won are positive on later favs (+2.6u card), noise.
- **Verdict:** retest later. Same direction on both halves (favs about 0% or below, dogs +2-4%), but only 6 checkable card favs (10 wider, 6 games) on later games; need 100+. Partly overlaps the Dec 24 big-spreads idea (keep them separate when retesting).
- **Retest when:** 100+ checkable near-game spread-favorite edges at his books from games on Dec 20 or later (about 1 a day on the card, more in the wider set; with the Dec 30 closing check more should be checkable, so roughly March). Pitch dropping them (or a 3%+ minimum) only if favs are clearly below 0% at the close while dogs stay positive.

## 2026-12-28: Skip edges that many books show at once
- **Idea:** when 3+ books all beat Pinnacle on the same side at the same moment, Pinnacle may be the stale one and will move to them, so the edge isn't real. Lone-book edges (one soft price) should hold up better. Test skipping (or asking more of) edges shown at 3+ books.
- **Data:** card rebuilt from every saved docs/picks.json (Dec 1-27) with today's rules (1-hour window, 1.5%/2% minimums, Novig off, college unders off), Brady's books, first price shown inside the hour, one bet per game. 193 bets, 152 checkable. "Books agreeing" = books of any kind (Novig, BetRivers included) with a 1.5%+ edge on that game, market and side in the same snapshot. Earlier games Dec 1-16, later Dec 17-27.
- **Earlier games:** lone book +2.4% CLV (SE 0.7), 71% beat the close (41 checkable). 3+ books +1.9% (SE 1.1), 50% (22). Gap 0.6 points, within noise.
- **Later games:** lone book +1.7% (SE 0.6), 67% (46). 3+ books 0.0% (SE 2.1), 45% (11). Gap 1.7 points (SE 2.2).
- **Wider check** (every near-game card-eligible edge at his books, SE by game): 4+ books earlier +0.2%, 46% beat (74 checkable, 22 games); later -1.6% (SE 2.1), 33% (45 checkable, 8 games). Lone book +2.3% and +1.8%. Edges seen at 3+ books keep about 15% of their edge at the close on earlier games and lose it all on later ones; lone ones keep about 90%.
- **Trade-off:** skipping 3+ book edges drops about 1 in 5 card bets (1-2 a day), and those are the biggest edges shown (avg 5.6% vs 3.3%).
- **Verdict:** rejected for now. The direction holds on both halves and makes sense, but 3+ book card bets are still positive overall (+1.2%, 33 checkable) and only 11 were checkable on later games (need 100+). Wider sample is a handful of games, so SE is large.
- **Retest when:** 100+ checkable card bets with 3+ books agreeing from games on Dec 28 or later (about 1.2 a day, so around early April). Pitch skipping them (or a higher minimum) only if they're clearly below 0% at the close.

## 2026-12-24: Take spreads over 3.5 points off the card
- **Idea:** near-game edges on big spreads (more than 3.5 points either way) looked weak at the close while small spreads looked strong. Suggested by the earlier games only (Dec 1-14), so the later games were a fresh check.
- **Data:** card rebuilt from every saved docs/picks.json (Dec 1-22) with today's rules (1-hour window, 1.5%/2% minimums, Novig 5%, college unders off), Brady's books, first price shown inside the hour, one bet per game, Novig fee counted. 197 bets, 118 spreads. CLV from booklog.csv, with standard error (SE).
- **Earlier games (Dec 1-14):** small spreads +4.1% CLV (SE 0.8), 76% beat the close (34 checkable of 38). Big spreads -0.2% (SE 1.0), 33% (18 of 30). Gap 4.4 points.
- **Later games (Dec 15-22):** small spreads +3.1% (SE 1.2), 72% (25 of 26). Big spreads +1.1% (SE 0.9), 65% (17 of 24). Gap 2.0 points (SE 1.5): big spreads still beat the close.
- **Rule replayed, later games** (next-best edge can take the game): now 92 bets, +1.7%, 61% beat. With rule: 71 bets, +1.9%, 60%. No real gain.
- **Wider check** (every near-game edge at his books, not one per game): later games big +0.3% (20 checkable), small +1.2% (63). Same direction, noise. Nearly all big spreads are college; Novig barely matters here.
- **Side note:** big spreads get a later price check less often (about 60% vs 90% for small), so their CLV is less complete.
- **Trade-off:** drops about 1 in 5 card bets (roughly 2 a day).
- **Verdict:** rejected for now. Big spreads look a bit weaker but are positive on later games, and only 17 affected bets were checkable there (need 100+).
- **Retest when:** 100+ checkable card bets on spreads over 3.5 points from games on Dec 23 or later (about 2 a day, so around mid-February). Pitch only if they're clearly below 0% at the close.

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
