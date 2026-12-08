// Sharpline: pass-through for ESPN's public scoreboard and game summaries, for live scores in the app
// (used only if the phone can't reach ESPN directly). Only scoreboard/summary paths are allowed.
const OK = /^(basketball\/(mens-college-basketball|nba)|football\/nfl|hockey\/nhl)\/(scoreboard|summary)\?[A-Za-z0-9=&_.-]*$/;
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS", "Access-Control-Allow-Headers": "content-type, apikey, authorization" };
Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  const path = new URL(req.url).searchParams.get("path") || "";
  if (!OK.test(path)) return new Response(JSON.stringify({ error: "path not allowed" }), { status: 400, headers: { ...CORS, "content-type": "application/json" } });
  const r = await fetch("https://site.api.espn.com/apis/site/v2/sports/" + path);
  return new Response(await r.text(), { status: r.status, headers: { ...CORS, "content-type": "application/json", "cache-control": "public, max-age=15" } });
});
