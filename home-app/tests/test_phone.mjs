// The phone page in Chrome, against the real backend. Start one first:
//   node tests/test_phone.mjs <chrome> <address of sara_api.py> <picture folder> [app]
// "app" pretends to be the Android app, which listens and speaks for the page.
import {spawn} from "child_process"; import fs from "fs";
const [,, chrome, base, out, mode] = process.argv, sleep = ms => new Promise(r => setTimeout(r, ms));
const profile = fs.mkdtempSync(out + "/chrome-"), port = mode ? 9336 : 9337;
const c = spawn(chrome, ["--headless=new", "--remote-debugging-port=" + port, "--user-data-dir=" + profile, "--no-first-run",
  "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required", "about:blank"], {stdio: "ignore"});
try {
  let tabs;
  for (let i = 0; i < 60; i++) { try { tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json(); break; } catch { await sleep(200); } }
  const ws = new WebSocket(tabs.find(t => t.type === "page").webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
  let id = 0; const waiting = {}, errors = [];
  ws.onmessage = m => { m = JSON.parse(m.data); if (m.id) waiting[m.id](m); else if (m.method === "Runtime.exceptionThrown") errors.push(m.params.exceptionDetails.exception?.description); };
  const send = (method, params = {}) => new Promise(r => { waiting[++id] = r; ws.send(JSON.stringify({id, method, params})); });
  const js = async e => { const r = await send("Runtime.evaluate", {expression: e, awaitPromise: true, returnByValue: true}); if (r.result.exceptionDetails) throw Error(e + " " + JSON.stringify(r.result.exceptionDetails)); return r.result.result.value; };
  const until = async e => { for (const s = Date.now(); Date.now() - s < 15000; await sleep(100)) if (await js(e)) return; throw Error("timeout: " + e + ", page: " + await js("[$('toast'),$('talkTitle'),$('talkHint'),$('answer')].map(e=>e.textContent).join(' | ')+' '+(window.asked||'')+' '+window.mics+' '+(sound?.context.state)")); };
  const is = async e => { if (!await js(e)) throw Error("not true: " + e); };
  const shot = async n => fs.writeFileSync(`${out}/${n}.png`, Buffer.from((await send("Page.captureScreenshot")).result.data, "base64"));
  const type = async t => { await js(`$('heard').hidden=true;$('command').value=${JSON.stringify(t)};$('send').click()`); await until("!$('heard').hidden && !$('send').disabled"); };
  const row = n => `[...document.querySelectorAll('#items .row')].find(r=>r.firstChild.firstChild.textContent===${JSON.stringify(n)})`;
  await send("Runtime.enable"); await send("Page.enable"); await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  if (mode) await send("Page.addScriptToEvaluateOnNewDocument", {source: "window.calls=[];window.SaraApp=Object.fromEntries(['talk','done','stop','ready','connect','battery','set','person'].map(n=>[n,(...a)=>{calls.push([n,...a].join(' '))}]))"});
  await send("Page.navigate", {url: base + "/phone#k=tok"}); await sleep(700); await until("$('state').textContent=='Connected'");
  const called = async w => { if (!(await js("calls.join('|')")).split("|").includes(w)) throw Error("app not told: " + w); };

  if (!mode) {
    await js("$('talkOpen').click()"); await until("!$('whoBox').hidden && $('who').options.length==3"); await is("$('appBox').hidden");
    // personal items: + and - on Raj's line change only Raj's
    await until(row("Raj's Dove Soap")); await js(`${row("Raj's Dove Soap")}.querySelector('[aria-label^=Add]').click()`);
    await until(`${row("Raj's Dove Soap")}?.querySelector('b').textContent==='3 pcs'`);
    await js(`${row("Dove Soap")}.querySelector('[aria-label^=Use]').click()`); await until(`!${row("Dove Soap")}`); await is(`${row("Raj's Dove Soap")}.querySelector('b').textContent==='3 pcs'`);
    // filters
    const names = id => js(`[...document.querySelectorAll('#${id} .row')].map(r=>r.firstChild.firstChild.textContent).join('|')`);
    const filter = async (id, which, text) => { await js(`{const b=document.querySelector('#${id}Filters [data-filter=${which}]');b.value=[...b.options].find(o=>o.text===${JSON.stringify(text)}).value;b.onchange()}`); await sleep(500); };
    const shows = async (id, expected) => { const got = await names(id); if (got !== expected) throw Error(`filter shows ${got}, not ${expected}`); };
    const all = await names("items");
    await js("show('inventory')"); await filter("items", "whose", "Raj Sharma"); await shows("items", "Raj's Dove Soap"); await shot("phone_filter");
    await filter("items", "whose", "Shared"); await shows("items", "Milk"); await filter("items", "show", "Running low"); await shows("items", "Milk");
    await filter("items", "type", "Dairy"); await filter("items", "show", "Run out"); await shows("items", ""); await is("$('items').textContent.includes('Nothing matches')");
    for (const [which, text] of [["whose", "Anyone's"], ["type", "All types"], ["show", "Everything"]]) await filter("items", which, text);
    await shows("items", all); await js("show('talk')");
    // a follow-up question, answered by typing, then Yes
    await type("bought soap"); await is("$('answer').textContent.startsWith('Whose Dove Soap') && $('decide').hidden"); await shot("phone_whose");
    await type("Raj's"); await is("!$('decide').hidden && $('answer').textContent.includes('for Raj')"); await js("$('yes').click()");
    await until(`${row("Raj's Dove Soap")}?.querySelector('b').textContent==='4 pcs'`);
    // whose phone: "my soap" is Raj's, typed and recorded
    await js("$('who').value=[...$('who').options].find(o=>o.text==='Raj Sharma').value;$('who').onchange()"); await is("localStorage.getItem('person')==String(person)&&person>0&&localStorage.getItem('personName')==='Raj Sharma'");
    await type("bought my soap"); await is("$('answer').textContent.includes('for Raj')"); await js("$('no').click()"); await until("$('answer').textContent.includes('ancelled')");
    await is("isSecureContext"); await js("$('talkButton').click()"); await until("$('talkButton').textContent=='Done'"); await sleep(2500); await js("$('talkButton').click()");
    await until("!$('decide').hidden"); await is("$('answer').textContent.includes('for Raj')"); await js("$('no').click()"); await sleep(500); await shot("phone_talk");
    // an either-or question has three buttons
    await type("juice for Raj"); await is("!$('decide').hidden && !$('dropBox').hidden && $('yes').textContent.includes('uice') && $('no').textContent.includes('uice')"); await shot("phone_either");
    await js("$('drop').click()"); await until("$('answer').textContent.includes('ancelled') && $('dropBox').hidden");
    // a spoken answer is read out, a typed one is not, and Talk stops it
    await js("window.played=0;window.stopped=0;{const p=AudioBufferSourceNode.prototype,a=p.start,b=p.stop;p.start=function(){if(this.buffer.duration<1)played++;return a.call(this)};p.stop=function(){stopped++;return b.call(this)}}");
    await type("bought my soap"); await sleep(600); await is("played===0"); await js("$('no').click()"); await sleep(500);
    await js("$('talkButton').click()"); await until("$('talkButton').textContent=='Done'"); await sleep(1500); await js("$('talkButton').click()");
    await until("played===1"); await js("$('no').click()"); await until("played===2"); await is("stopped===1");
    await js("$('aloud').checked=false;$('aloud').onchange()"); await is("localStorage.getItem('aloud')==='no'");
    // a whole conversation: SARA hears when someone stops speaking, and listens for each answer by itself
    await js(`{ $('aloud').checked=true; $('aloud').onchange(); const c=new AudioContext(), o=c.createOscillator(), g=c.createGain(), b=c.createBufferSource(); c.resume(); g.gain.value=0; o.connect(g); o.start();
      window.mics=0; window.voices=[]; navigator.mediaDevices.getUserMedia=async()=>{mics++; const d=c.createMediaStreamDestination(); g.connect(d);
        const words=voices.shift(); if(words) setTimeout(()=>{g.gain.value=.3; setTimeout(()=>{g.gain.value=0}, words)}, 600); return d.stream};
      window.answers=[]; window.asked=[]; const real=fetch; window.fetch=async(u,...a)=>{ if(!String(u).includes('/voice')||!answers.length) return real(u,...a); asked.push(String(u).split('?')[0].replace(/^.*?(?=\\/voice)/,'')); return new Response(JSON.stringify(answers.shift()),{status:200,headers:{'Content-Type':'application/json'}}) } }`);
    const said = (reply, more) => ({text: "x", english: "", reply, command_id: 5, pending: false, asks: false, changed: false, speech: null, chat: null, yes_means: null, no_means: null, ...more});
    const chat = {person: 4, name: "Raj", open: true, asked: 1, of: 8, noted: []};
    const script = async (voices, answers) => js(`voices=${JSON.stringify(voices)};answers=${JSON.stringify(answers)};asked=[];mics=0`);
    await script([900, 700, 700], [said("Whose soap is it?", {asks: true}), said("Add soap for Raj? Say yes or no.", {pending: true}), said("Added soap for Raj.")]);
    await js("$('talkButton').click()"); await until("$('talkTitle').textContent=='Listening for your answer'"); await is("$('answer').textContent=='Whose soap is it?' && !$('heard').hidden"); await shot("phone_listening");
    await until("$('talkTitle').textContent=='Listening for yes or no'"); await is("!$('decide').hidden");
    await until("$('answer').textContent=='Added soap for Raj.' && !turn"); await is("mics===3 && $('decide').hidden && asked.join()==='/voice,/voice,/voice'");
    // a longer answer is under the reply; small talk goes on, and silence ends it quietly
    await script([700, 700, 0], [said("Haan, bolo?", {asks: true}), said("Easy one. Shall I read it?", {asks: true, details: "1. Wash the dal\n2. Boil it"})]);
    await js("$('talkButton').click()"); await until("$('answer').textContent.startsWith('Easy one')"); await is("!$('details').hidden && $('details').textContent.includes('Boil it') && $('details').offsetHeight > 40"); await shot("phone_details");
    await until("!turn"); await is("$('talkTitle').textContent==='Talk to SARA' && mics===3");
    // nobody answers: it says so, the buttons stay, and Yes goes on to the next question
    await script([700, 0, 0], [said("Add Mina to the household? Say yes or no.", {pending: true}), {reply: "Added Mina. What do you do: work, study?", status: "done", speech: null, asks: true, chat}]);
    await js("$('talkButton').click()"); await until("$('talkTitle').textContent.startsWith(\"I didn't hear\")"); await is("!turn && !$('decide').hidden && mics===2"); await shot("phone_unheard");
    await js("$('yes').click()"); await until("$('talkTitle').textContent=='Listening for your answer' && $('answer').textContent.includes('What do you do')"); await is("asked[1]==='/voice/5/confirm'");
    // typing or leaving the page ends it
    await js("document.querySelector('[data-page=inventory]').click()"); await is("!turn"); await sleep(400); await js("$('talkOpen').click()"); await is("$('talkButton').textContent==='Start'");
    // Yes tapped while SARA is listening for it
    await script([700, 0], [said("Add milk? Say yes or no.", {pending: true}), {reply: "Added milk.", status: "done", speech: null, asks: false, chat: null}]);
    await js("$('talkButton').click()"); await until("$('talkTitle').textContent=='Listening for yes or no'"); await js("$('yes').click()"); await until("$('answer').textContent=='Added milk.'"); await sleep(300); await is("!turn && $('talkButton').textContent==='Talk again' && !$('talkButton').disabled");
    // whose, on the Add page
    await js("$('byHand').click()"); await until("!$('ownerBox').hidden && $('owner').options.length==3"); await until("$('emojis').children.length>5"); await js("$('emojis').children[0].click()"); await is("$('name').value==='Potatoes' && $('category').value==='Vegetables' && $('emojis').querySelectorAll('.chosen').length===1");
    await js("$('name').value='mil';$('name').oninput()"); await is("$('emojis').children[0].textContent==='🥛'"); await js("$('emojis').children[0].click()"); await is("$('name').value==='mil' && $('category').value==='Dairy'");
    await js("$('name').value='Comb';$('owner').value=[...$('owner').options].find(o=>o.text==='Raj Sharma').value"); await shot("phone_add"); await js("$('save').click()"); await until(row("Raj's Comb")); await is(`${row("Raj's Comb")}.firstChild.firstChild.dataset.emoji==='🥛'`); await shot("phone_pictures");
    // after a reset someone new has this person's number: they are not taken for the one who was chosen
    await js("localStorage.setItem('personName','Someone Else');location.reload()"); await sleep(1200); await until("$('state').textContent=='Connected'"); await js("$('talkOpen').click()"); await until("person===0 && $('who').value==='' && !localStorage.getItem('personName')");
    // someone who is no longer in the household
    await js("localStorage.setItem('person','999');location.reload()"); await sleep(1200); await until("$('state').textContent=='Connected'"); await js("$('talkOpen').click()"); await until("person===0 && $('who').value===''");
    // running low
    await js("document.querySelector('[data-page=shopping]').click()"); await until("!$('low').hidden && $('lowItems').textContent.includes('Milk: about')"); await shot("phone_low");
    const milk = "[...document.querySelectorAll('#lowItems .row')].find(r=>r.textContent.startsWith('Milk')).querySelector('button')";
    await js(milk + ".click()"); await until(`$('buy').textContent.includes('Milk') && ${milk}.disabled`);
  } else {
    await called("person "); await called("ready"); await js("$('talkOpen').click()"); await until("$('who').options.length==3");
    await js("$('who').selectedIndex=2;$('who').onchange()"); await is("calls.includes('person '+$('who').value) && $('who').value>0");
    const ev = e => js(`saraApp(${JSON.stringify(e)})`);
    await ev({settings: {listen: true, charging: false, speak: true, unrestricted: false}, wake: "listening"}); await is("!$('appBattery').hidden"); await shot("app_settings");
    await js("$('talkButton').click()"); await called("talk"); await ev({state: "listening"}); await js("$('talkButton').click()"); await called("done"); await ev({state: "thinking"}); await is("$('talkButton').disabled");
    const whose = {state: "answer", text: "bought soap", english: "", reply: "Whose Dove Soap is it?", command_id: 1, pending: false, asks: true};
    await ev({...whose, hearing: true}); await is("$('talkTitle').textContent=='Listening for your answer' && $('decide').hidden && turn"); await shot("app_whose");
    await ev(whose); await is("$('talkHint').textContent=='Tap Talk again and answer.' && !turn");
    await ev({...whose, pending: true, asks: false, hearing: true}); await is("$('talkTitle').textContent=='Listening for yes or no' && !$('decide').hidden");
    await js("calls.length=0;document.querySelector('[data-page=inventory]').click()"); await called("stop"); await ev({state: "idle"}); await is("!$('inventory').hidden && turn===null");
  }
  await is("document.documentElement.scrollWidth<=innerWidth");
  if (errors.length) throw Error(errors.join("\n"));
  console.log(`Phone page${mode ? " in the app" : ""}: all checks passed`); ws.close();
} catch (e) { console.log("FAILED", e.message); process.exitCode = 1; } finally { c.kill(); await sleep(500); fs.rmSync(profile, {recursive: true, force: true, maxRetries: 5}); }
