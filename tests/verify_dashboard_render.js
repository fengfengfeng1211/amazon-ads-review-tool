// 阶段二看板运行时验证：headless Edge + CDP，逐模块点击并检查图表渲染。
// 用法：node tests/verify_dashboard_render.js [看板html路径]
const { spawn } = require("child_process");
const http = require("http");
const path = require("path");

const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const URL = process.argv[2] || "file:///" + path.resolve(__dirname, "..", "output", "dashboard.html").replace(/\/g, "/");
const PORT = 9223;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function getJson(path) {
  return new Promise((res, rej) => {
    http.get({ host: "127.0.0.1", port: PORT, path }, (r) => {
      let d = "";
      r.on("data", (c) => (d += c));
      r.on("end", () => res(JSON.parse(d)));
    }).on("error", rej);
  });
}
function connect(wsUrl) {
  return new Promise((resolve) => {
    const ws = new WebSocket(wsUrl);
    let id = 0;
    const pending = new Map();
    const events = [];
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      else events.push(m);
    };
    ws.onopen = () => resolve({
      ws,
      events,
      send: (method, params = {}) => new Promise((res) => {
        const i = ++id;
        pending.set(i, res);
        ws.send(JSON.stringify({ id: i, method, params }));
      }),
    });
  });
}

(async () => {
  const proc = spawn(EDGE, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    `--remote-debugging-port=${PORT}`, "about:blank",
  ], { stdio: "ignore" });

  let ver = null;
  for (let i = 0; i < 60; i++) {
    try { ver = await getJson("/json/version"); if (ver.webSocketDebuggerUrl) break; } catch (e) {}
    await sleep(250);
  }
  if (!ver) { console.log("RESULT edge_not_ready"); proc.kill(); process.exit(2); }

  const browser = await connect(ver.webSocketDebuggerUrl);
  const created = await browser.send("Target.createTarget", { url: "about:blank" });
  const targetId = created.result && created.result.targetId;

  let pageInfo = null;
  for (let i = 0; i < 30; i++) {
    const list = await getJson("/json/list");
    pageInfo = list.find((t) => t.id === targetId && t.type === "page");
    if (pageInfo && pageInfo.webSocketDebuggerUrl) break;
    await sleep(200);
  }
  if (!pageInfo) { console.log("RESULT page_target_not_found"); proc.kill(); process.exit(2); }

  const page = await connect(pageInfo.webSocketDebuggerUrl);
  const consoleErrs = [];
  page.events.length = 0;
  const collect = (m) => {
    if (m.method === "Runtime.exceptionThrown") {
      consoleErrs.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    } else if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error") {
      consoleErrs.push("console.error: " + JSON.stringify(m.params.args.map((a) => a.value || a.description)));
    } else if (m.method === "Page.javascriptDialogOpening") {
      page.send("Page.handleJavaScriptDialog", { accept: true });
    }
  };
  const origOnMessage = page.ws.onmessage;
  page.ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (!m.id) collect(m);
    origOnMessage(ev);
  };

  const evalJs = async (expression) => {
    const r = await Promise.race([
      page.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }),
      new Promise((_, rej) => setTimeout(() => rej(new Error("eval timeout")), 15000)),
    ]);
    if (!r.result) throw new Error("cdp error: " + JSON.stringify(r));
    if (r.result.exceptionDetails) {
      throw new Error(r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text);
    }
    const v = r.result.result ? r.result.result.value : undefined;
    if (v === undefined) throw new Error("eval returned undefined");
    return v;
  };

  await page.send("Page.enable");
  await page.send("Runtime.enable");
  await page.send("Page.navigate", { url: URL });
  await sleep(4000);

  const results = {};
  try {
    results.m1 = await evalJs(`JSON.stringify({
      opts: document.querySelectorAll('#productSel option').length,
      cards: document.querySelectorAll('#m1Cards .stat').length,
      chart: (()=>{const c=document.getElementById('m1Chart'); return c && c.width>0;})()
    })`);
    results.m2_meta = await evalJs(`switchTab('m2'); JSON.stringify({
      rows: document.querySelectorAll('#m2Body tbody tr').length,
      hasCopy: !!document.querySelector('#m2Body button.copybtn'),
      hasZeroChip: !!document.getElementById('m2ZeroChip'),
      hasCpcCol: document.body.innerText.indexOf('累计CPC') >= 0,
      hasBidText: document.body.innerText.indexOf('竞价') >= 0,
      noHScroll: (()=>{const t=document.querySelector('#m2Body .tablewrap'); return t.scrollWidth <= t.clientWidth + 1;})()
    })`);
    results.m2 = await evalJs(`document.querySelector('#m2Body tbody tr').click();
      JSON.stringify({ sel: !!document.querySelector('#m2Body tr.sel'),
      chart: (()=>{const c=document.getElementById('m2Chart'); return c && c.width>0;})() })`);
    results.m2_copy = await evalJs(`(()=>{const b=document.querySelector('#m2Body button.copybtn');
      if(!b) return 'no-btn'; b.click(); const after=b.textContent; b.textContent='📋'; b.classList.remove('done');
      return JSON.stringify({clicked:true, feedback:after});})()`);
    results.m2_zero = await evalJs(`(()=>{const before=document.querySelectorAll('#m2Body tbody tr').length;
      document.getElementById('m2ZeroChip').click();
      const after=document.querySelectorAll('#m2Body tbody tr').length;
      document.getElementById('m2ZeroChip').click();
      return JSON.stringify({before, after, grew: after>=before});})()`);
    results.m2_compare = await evalJs(`(()=>{const chips=[...document.querySelectorAll('#m2MatchChips .chip')];
      const cmp=chips.find(c=>c.getAttribute('data-m')==='__CMP__'); if(cmp){cmp.click();}
      const c=document.getElementById('m2Chart'); return JSON.stringify({hasCmp:!!cmp, chart: c && c.width>0});})()`);
    results.m3 = await evalJs(`switchTab('m3'); JSON.stringify({
      cards: document.querySelectorAll('#m3Cards .stat').length,
      hasCpcChip: [...document.querySelectorAll('#m3MetricChips .chip')].some(c=>c.textContent==='CPC'),
      chart: (()=>{const c=document.getElementById('m3Chart'); return c && c.width>0;})() })`);
    results.m4 = await evalJs(`switchTab('m4'); (()=>{const tr=document.querySelector('#m4Body tbody tr');
      if(tr) tr.click(); const c=document.getElementById('m4Chart');
      return JSON.stringify({rows: document.querySelectorAll('#m4Body tbody tr').length,
        hasCpcChip: [...document.querySelectorAll('#m4MetricChips .chip')].some(x=>x.textContent==='CPC'),
        chart: c && c.width>0});})()`);
    results.tabs = await evalJs(`JSON.stringify([...document.querySelectorAll('.tabs button')].map(b=>b.getAttribute('data-tab')))`);
  } catch (e) {
    consoleErrs.push("eval error: " + e.message);
  }
  results.errors = consoleErrs;
  console.log("RESULT " + JSON.stringify(results, null, 2));
  if (process.env.SHOT) {
    const fs = require("fs");
    const shot = async (name) => {
      const r = await page.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(name, Buffer.from(r.result.data, "base64"));
    };
    await evalJs(`switchTab('m1'); 1`);
    await sleep(500);
    await shot(path.resolve(__dirname, "..", "output", "dash_m1.png"));
    await evalJs(`switchTab('m2'); document.querySelector('#m2Body tbody tr').click(); 1`);
    await sleep(500);
    await shot(path.resolve(__dirname, "..", "output", "dash_m2.png"));
    console.log("SHOT saved");
  }
  const ok = consoleErrs.length === 0;
  page.ws.close();
  browser.ws.close();
  proc.kill();
  process.exit(ok ? 0 : 1);
})().catch((e) => { console.error(e); process.exit(3); });
