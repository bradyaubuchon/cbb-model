// Sharpline: push an alert to subscribers when a new bet hits their card.
// Your own alerts follow your actual card; friends' follow the shared picks minus games their phone says they've bet.
// Each phone is told about a bet once.
import { createClient } from "npm:@supabase/supabase-js@2";
import webpush from "npm:web-push@3.6.7";

const PICKS = "https://bradyaubuchon.github.io/cbb-model/picks.json";
const APP = "https://bradyaubuchon.github.io/cbb-model/";
const SP = { ncaam: "CBB", nba: "NBA", nhl: "NHL", nfl: "NFL" } as Record<string, string>;
const BOOK = { draftkings: "DraftKings", fanduel: "FanDuel", betmgm: "BetMGM", williamhill_us: "Caesars", betrivers: "BetRivers",
  espnbet: "theScore Bet", novig: "Novig", fanatics: "Fanatics" } as Record<string, string>;
const am = (o: number) => (o > 0 ? "+" : "") + Math.round(o);
// Novig quotes a % chance; prices are stored net of its 3% x p x (1-p) fee, so turn them back into Novig's %
const px = (o: number, bk: string) => {
  if (bk !== "novig") return am(o);
  const q = o < 0 ? -o / (100 - o) : 100 / (o + 100), p = (1.03 - Math.sqrt(1.0609 - 0.12 * q)) / 0.06;
  return (Math.round(p * 1000) / 10).toFixed(1).replace(/\.0$/, "") + "%";
};
const etHour = () => +new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", hour12: false }).format(new Date()) % 24;

const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
  "Access-Control-Allow-Headers": "content-type, authorization, apikey, x-client-info" };

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  const res = await handle(req).catch((e) => Response.json({ ok: false, why: String(e?.message || e) }, { status: 500 }));
  for (const [k, v] of Object.entries(CORS)) res.headers.set(k, v);
  return res;
});

async function handle(req: Request): Promise<Response> {
  const url = new URL(req.url);
  const dry = url.searchParams.get("dry") === "1";
  let key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") || "";
  try { const sk = JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS") || "{}"); key = sk.default || Object.values(sk)[0] as string || key; } catch (_) { /* legacy key only */ }
  const db = createClient(Deno.env.get("SUPABASE_URL")!, key, { auth: { persistSession: false } });
  const cr = await db.from("app_config").select("key,value");
  if (cr.error || !cr.data || !cr.data.length) {
    console.error("config read failed", cr.error, "envs:", Object.keys(Deno.env.toObject()).filter(k => k.startsWith("SUPABASE")));
    return Response.json({ ok: false, why: "config" }, { status: 500 });
  }
  const cfg = Object.fromEntries(cr.data.map((r: any) => [r.key, r.value]));
  webpush.setVapidDetails("mailto:brady@theaubuchonfamily.com", cfg.vapid_public, cfg.vapid_private);
  const body = req.method === "POST" ? await req.json().catch(() => ({})) : {};

  // "Send a test alert" from the app: {test: true, endpoint}
  if (body.test && body.endpoint) {
    const { data } = await db.from("push_subs").select("*").eq("endpoint", body.endpoint).order("created_at", { ascending: false }).limit(1);
    const s = data && data[0];
    if (!s || !s.enabled) return Response.json({ ok: false, why: "not subscribed" }, { status: 404 });
    try {
      await webpush.sendNotification({ endpoint: s.endpoint, keys: { p256dh: s.p256dh, auth: s.auth } },
        JSON.stringify({ title: "Alerts are on", body: "You'll get a heads-up when a new bet hits your card.", url: APP + "#bets" }));
      return Response.json({ ok: true });
    } catch (e: any) { return Response.json({ ok: false, why: String(e?.statusCode || e?.message || e) }, { status: 500 }); }
  }

  const cands = Array.isArray(body.cands) ? body.cands : ((await (await fetch(PICKS + "?t=" + Date.now())).json()).cands || []);
  const ownerCard = body.owner && Array.isArray(body.owner.card) ? body.owner.card : null;
  const now = Date.now();
  // card timing: a bet is only on the card within an hour of the game (same rule as the app)
  const live = (c: any) => c.why == null && (c.day === "today" || c.day === "tomorrow") && new Date(c.date).getTime() > now
    && new Date(c.date).getTime() - now <= 3600000
    && !(c.book === "novig" && c.ev < 0.05)   // Novig needs a 5% edge (same as the app)
    && !(c.sport === "ncaam" && c.market === "total" && c.side === "under");   // college unders off the card (same as the app)
  const good = cands.filter(live);
  if (etHour() < 8 && !dry) return Response.json({ ok: true, held: "quiet hours (midnight-8am ET)" });

  const rows = (await db.from("push_subs").select("*").order("created_at", { ascending: true })).data || [];
  const latest = new Map<string, any>();
  for (const r of rows) latest.set(r.endpoint, r);
  // games each phone has bet (sent by the app when a bet is saved), last 3 days
  const placed = new Map<string, Set<string>>();
  for (const r of (await db.from("push_placed").select("endpoint,sport,game_id").gt("created_at", new Date(now - 3 * 86400000).toISOString())).data || []) {
    if (!placed.has(r.endpoint)) placed.set(r.endpoint, new Set());
    placed.get(r.endpoint)!.add(r.sport + ":" + r.game_id);
  }
  const sentRows = (await db.from("push_sent").select("pick_key").gt("sent_at", new Date(now - 4 * 86400000).toISOString())).data || [];
  const sent = new Set(sentRows.map((r: any) => r.pick_key));
  const tag = (ep: string) => ep.slice(-24);   // per-phone memory of what it was already told
  let pushed = 0, dead = 0, considered = 0;
  const marks: string[] = [];
  for (const s of latest.values()) {
    if (!s.enabled || !s.p256dh) continue;
    const src = s.owner && ownerCard ? ownerCard.filter(live) : good;
    const mineGames = placed.get(s.endpoint) || new Set();
    const best = new Map<string, any>();
    for (const c of src) {
      if (!(s.owner && ownerCard)) {
        if ((s.sports || []).length && !s.sports.includes(c.sport)) continue;
        if ((s.books || []).length && !s.books.includes(c.book)) continue;
        if (c.market !== "prop" && mineGames.has(c.sport + ":" + c.game_id)) continue;  // already have a bet on this game
      }
      if (sent.has(tag(s.endpoint) + "|" + c.skip_key)) continue;
      // like the card: one bet per game (props apart), the best edge
      const k = c.market === "prop" ? c.skip_key : c.sport + ":" + c.game_id, b = best.get(k);
      if (!b || c.ev > b.ev) best.set(k, c);
    }
    const mine = [...best.values()].sort((a, b) => b.ev - a.ev);
    considered += mine.length;
    if (!mine.length) continue;
    const line = (c: any) => `${SP[c.sport] || c.sport} · ${String(c.label || "").replace(/ -(?=\d)/, " −")} ${px(c.odds, c.book)} at ${BOOK[c.book] || c.book}${c.day === "tomorrow" ? " (tomorrow)" : ""}`;
    const title = mine.length === 1 ? "New bet on your card" : `${mine.length} new bets on your card`;
    const text = mine.slice(0, 3).map(line).join("\n") + (mine.length > 3 ? `\n+${mine.length - 3} more` : "");
    if (dry) { pushed++; continue; }
    try {
      await webpush.sendNotification({ endpoint: s.endpoint, keys: { p256dh: s.p256dh, auth: s.auth } },
        JSON.stringify({ title, body: text, url: APP + (body.run_t ? "?alert=" + encodeURIComponent(body.run_t) : "") + "#bets", tag: "newbets" }), { TTL: 3600, urgency: "high" });
      pushed++;
      for (const c of mine) marks.push(tag(s.endpoint) + "|" + c.skip_key);
    } catch (e: any) {
      if (e && (e.statusCode === 404 || e.statusCode === 410)) {  // that phone turned alerts off or removed the app
        await db.from("push_subs").insert({ endpoint: s.endpoint, enabled: false, email: s.email });
        dead++;
      }
    }
  }
  if (!dry && marks.length) await db.from("push_sent").upsert([...new Set(marks)].map(k => ({ pick_key: k })));
  if (!dry) {
    await db.from("push_sent").delete().lt("sent_at", new Date(now - 4 * 86400000).toISOString());
    await db.from("push_placed").delete().lt("created_at", new Date(now - 4 * 86400000).toISOString());
  }
  return Response.json({ ok: true, new: considered, pushed, dead, dry, owner_card: ownerCard ? ownerCard.length : null });
}
