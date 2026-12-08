// Sharpline HQ: private numbers for the owner (sign-ups, alerts, traffic).
// Sign in with the same passcode as the app's bankroll: it's checked by decrypting the published,
// encrypted bankroll file, so the passcode itself is never stored anywhere.
import { createClient } from "npm:@supabase/supabase-js@2";

const BANK = "https://bradyaubuchon.github.io/cbb-model/bankroll.json";
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST, OPTIONS",
  "Access-Control-Allow-Headers": "content-type, authorization, apikey, x-client-info" };
const DAY = 86400000;
const enc = new TextEncoder();
const b64 = (s: string) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const hex = (b: ArrayBuffer) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  const res = await handle(req).catch((e) => Response.json({ ok: false, why: String(e?.message || e) }, { status: 500 }));
  for (const [k, v] of Object.entries(CORS)) res.headers.set(k, v);
  return res;
});

function db() {
  let key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") || "";
  try { const sk = JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS") || "{}"); key = sk.default || Object.values(sk)[0] as string || key; } catch (_) { /* legacy */ }
  return createClient(Deno.env.get("SUPABASE_URL")!, key, { auth: { persistSession: false } });
}

async function secret(c: any): Promise<string> {
  const r = await c.from("app_config").select("value").eq("key", "admin_secret").maybeSingle();
  if (r.data?.value) return r.data.value;
  const s = hex(crypto.getRandomValues(new Uint8Array(32)).buffer);
  await c.from("app_config").insert({ key: "admin_secret", value: s });
  return s;
}
async function sign(sec: string, msg: string) {
  const k = await crypto.subtle.importKey("raw", enc.encode(sec), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(msg)));
}
async function passOk(pass: string) {
  const f = await (await fetch(BANK + "?t=" + Date.now())).json();
  if (!f || f.v !== 2) return false;
  const base = await crypto.subtle.importKey("raw", enc.encode(pass), "PBKDF2", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt: b64(f.salt), iterations: +f.iter || 200000 },
    base, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  try { await crypto.subtle.decrypt({ name: "AES-GCM", iv: b64(f.iv) }, key, b64(f.ct)); return true; } catch (_) { return false; }
}

async function handle(req: Request): Promise<Response> {
  const body = await req.json().catch(() => ({}));
  const c = db();
  const sec = await secret(c);

  if (body.pass) {
    const since = new Date(Date.now() - 3600000).toISOString();
    const fails = (await c.from("admin_attempts").select("id", { count: "exact", head: true }).eq("ok", false).gt("t", since)).count || 0;
    if (fails >= 8) return Response.json({ ok: false, why: "Too many wrong tries. Wait an hour." }, { status: 429 });
    const ok = await passOk(String(body.pass));
    await c.from("admin_attempts").insert({ ok });
    if (!ok) return Response.json({ ok: false, why: "Wrong passcode." }, { status: 401 });
    const exp = Date.now() + 60 * DAY;
    return Response.json({ ok: true, token: exp + "." + await sign(sec, "hq|" + exp) });
  }

  const [exp, sig] = String(body.token || "").split(".");
  if (!exp || +exp < Date.now() || sig !== await sign(sec, "hq|" + exp)) return Response.json({ ok: false, why: "signed out" }, { status: 401 });

  const now = Date.now();
  const signups = (await c.from("signups").select("created_at,email,sports,books,bankroll,unit_type,unit_value,updates,test").order("created_at", { ascending: false }).limit(1000)).data || [];
  const subsRaw = (await c.from("push_subs").select("created_at,endpoint,email,enabled,owner,test").order("created_at", { ascending: true })).data || [];
  const latest = new Map<string, any>(); for (const s of subsRaw) latest.set(s.endpoint, s);
  const subs = [...latest.values()];
  const sent = (await c.from("push_sent").select("sent_at").gt("sent_at", new Date(now - 4 * DAY).toISOString())).data || [];
  const visits = (await c.from("visits").select("t,device,mode,view,standalone").gt("t", new Date(now - 60 * DAY).toISOString()).order("t", { ascending: true }).limit(20000)).data || [];
  return Response.json({
    ok: true, now: new Date(now).toISOString(),
    signups,
    alerts: { phones: subs.filter((s) => s.enabled).length, owner: subs.filter((s) => s.enabled && s.owner).length,
      friends: subs.filter((s) => s.enabled && !s.owner && !s.test).length, turned_off: subs.filter((s) => !s.enabled).length,
      sent_4d: sent.length },
    visits,
  });
}
