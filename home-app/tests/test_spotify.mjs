// Connecting Spotify, in Chrome and over HTTPS as on a phone. Spotify itself is pretended:
//   node tests/test_spotify.mjs <chrome> <picture folder>
import {spawn} from "child_process"; import fs from "fs"; import http from "http"; import os from "os";
process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";  // SARA's certificate is home-made
const [,, chrome, out] = process.argv, sleep = ms => new Promise(r => setTimeout(r, ms));
const data = fs.mkdtempSync(os.tmpdir() + "/sara-"), base = "https://127.0.0.1:18943", asked = [];
const login = http.createServer((q, a) => { let b = ""; q.on("data", d => b += d); q.on("end", () => {
  asked.push(new URLSearchParams(b)); a.setHeader("Content-Type", "application/json"); a.end('{"access_token":"a","refresh_token":"r","expires_in":3600}'); }); }).listen(18944, "127.0.0.1");
const api = spawn("python3", ["server/sara_api.py"], {stdio: "ignore", env: {...process.env, SARA_HOST: "127.0.0.1", SARA_PORT: "18942", SARA_HTTPS_PORT: "18943",
  SARA_PHONE_URL: base + "/phone", SARA_TOKEN: "tok", SARA_DB: data + "/x.db", SARA_BACKEND_URL: "", SARA_SPOTIFY_LOGIN_URL: "http://127.0.0.1:18944/login"}});
const c = spawn(chrome, ["--headless=new", "--remote-debugging-port=9338", "--user-data-dir=" + data + "/chrome", "--no-first-run", "--ignore-certificate-errors", "about:blank"], {stdio: "ignore"});
const screen = async (path, body) => (await fetch(base + path, {headers: {"X-Sara-Token": "tok"}, ...(body && {method: "POST", body: "{}"})})).json();
try {
  let tabs; for (let i = 0; i < 60; i++) { try { tabs = await (await fetch("http://127.0.0.1:9338/json")).json(); await screen("/health"); break; } catch { await sleep(200); } }
  const ws = new WebSocket(tabs.find(t => t.type === "page").webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
  let id = 0; const waiting = {}, errors = [];
  ws.onmessage = m => { m = JSON.parse(m.data); if (m.id) waiting[m.id](m); else if (m.method === "Runtime.exceptionThrown" || m.method === "Log.entryAdded" && m.params.entry.source === "security") errors.push(JSON.stringify(m.params).slice(0, 300)); };
  const send = (method, params = {}) => new Promise(r => { waiting[++id] = r; ws.send(JSON.stringify({id, method, params})); });
  const js = async e => { const r = await send("Runtime.evaluate", {expression: e, awaitPromise: true, returnByValue: true}); if (r.result.exceptionDetails) throw Error(e + ": " + r.result.exceptionDetails.exception?.description); return r.result.result.value; };
  const until = async e => { for (const s = Date.now(); Date.now() - s < 8000; await sleep(80)) try { if (await js(e)) return; } catch {} throw Error("timeout: " + e + ", page: " + await js("document.body.innerText.slice(0,600)")); };
  const go = async url => { await send("Page.navigate", {url: "about:blank"}); await send("Page.navigate", {url}); };
  const shot = async n => { await sleep(400); fs.writeFileSync(`${out}/${n}.png`, Buffer.from((await send("Page.captureScreenshot", {captureBeyondViewport: true})).result.data, "base64")); };
  const problem = t => until(`!$('problem').hidden && $('problem').textContent.includes(${JSON.stringify(t)})`);
  for (const d of ["Runtime", "Page", "Log"]) await send(d + ".enable");
  await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 1500, deviceScaleFactor: 1, mobile: true});

  await go(base + "/spotify"); await problem("Scan the code");
  await go(base + "/spotify#wrong"); await problem("no longer works");
  const {url} = await screen("/music/connect", 1);
  await go(url); await until("!$('steps').hidden"); await until("location.hash===''");
  if ((await screen("/music/connect")).step !== "opened") throw Error("the screen does not know the phone is here");
  if (await js("$('address').textContent") !== base + "/spotify/back" || !await js("$('signing').hidden")) throw Error("wrong first step");
  if (await js("document.documentElement.scrollWidth") > 390) throw Error("too wide");
  await js("$('name').value='abc';$('go').click()"); await problem("32 letters");
  await js("$('name').value='0123456789abcdef0123456789abcdef';$('go').click()"); await until("!$('signing').hidden && $('problem').hidden"); await shot("spotify_page");
  // saying no at Spotify, and coming back with the steps still there
  const state = async () => new URL(await js("$('signin').href")).searchParams.get("state");
  await go(base + "/spotify/back?error=access_denied&state=" + await state()); await problem("not allowed"); await until("!$('steps').hidden && $('name').value===''");
  // the other way: copying the address
  await js("$('other').click();$('name').value='0123456789abcdef0123456789abcdef';$('go').click()"); await until("!$('signing').hidden");
  if (await js("$('address').textContent") !== "http://127.0.0.1:8898/callback" || await js("$('signin').target") !== "_blank" || await js("$('paste').hidden")) throw Error("wrong other way");
  await shot("spotify_copy");
  await js("$('ended').value='hello';$('finish').click()"); await problem("whole address");
  await js(`$('ended').value='http://127.0.0.1:8898/callback?code=c1&state=${await state()}';$('finish').click()`); await until("!$('end').hidden && $('steps').hidden"); await shot("spotify_done");
  if (!(await screen("/music/connect")).connected) throw Error("not connected");
  // and straight back, with the Client ID remembered
  await screen("/music/disconnect", 1); await go((await screen("/music/connect", 1)).url); await until("!$('steps').hidden && $('name').value.length===32");
  await js("if($('address').textContent.startsWith('http:'))$('other').click();$('go').click()"); await until("!$('signing').hidden");
  await go(base + "/spotify/back?code=c2&state=" + await state()); await until("!$('end').hidden"); await until("location.pathname+location.search+location.hash==='/spotify'");
  if (asked.map(a => a.get("code")).join() !== "c1,c2" || errors.length) throw Error(errors.join() || "wrong sign-ins");
  console.log("Connecting Spotify: all checks passed");
} catch (e) { console.log("FAILED", e.message); process.exitCode = 1; } finally { c.kill(); api.kill(); login.close(); login.closeAllConnections(); await sleep(400); fs.rmSync(data, {recursive: true, force: true, maxRetries: 5, retryDelay: 200}); process.exit(); }
