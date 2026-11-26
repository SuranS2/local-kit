const fs = require("fs");
const path = require("path");
const readline = require("readline");

function findPlaywright() {
  try {
    return require("playwright");
  } catch (_) {}
  const localAppData = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE || "", "AppData", "Local");
  const npxDir = path.join(localAppData, "npm-cache", "_npx");
  if (fs.existsSync(npxDir)) {
    for (const entry of fs.readdirSync(npxDir)) {
      const candidate = path.join(npxDir, entry, "node_modules", "playwright");
      if (fs.existsSync(candidate)) {
        try {
          return require(candidate);
        } catch (_) {}
      }
    }
  }
  throw new Error("Playwright module not found in node_modules or npx cache.");
}

function findChromiumExecutable() {
  const localAppData = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE || "", "AppData", "Local");
  const msPlaywright = path.join(localAppData, "ms-playwright");
  if (fs.existsSync(msPlaywright)) {
    const dirs = fs
      .readdirSync(msPlaywright)
      .filter((d) => d.startsWith("chromium-"))
      .sort()
      .reverse();
    for (const d of dirs) {
      const exe = path.join(msPlaywright, d, "chrome-win64", "chrome.exe");
      if (fs.existsSync(exe)) return exe;
    }
  }
  return null;
}

function resolveLocator(page, selector) {
  if (!selector) throw new Error("Missing selector");
  if (selector.startsWith("role:")) {
    const rest = selector.slice(5);
    const idx = rest.indexOf(":");
    if (idx > 0) {
      const role = rest.slice(0, idx).trim();
      const name = rest.slice(idx + 1).trim();
      return page.getByRole(role, { name }).first();
    }
    return page.getByRole(rest.trim()).first();
  }
  if (selector.startsWith("text:")) {
    return page.getByText(selector.slice(5)).first();
  }
  if (selector.startsWith("label:")) {
    return page.getByLabel(selector.slice(6)).first();
  }
  if (selector.startsWith("placeholder:")) {
    return page.getByPlaceholder(selector.slice(12)).first();
  }
  return page.locator(selector).first();
}

function computeLineDiff(prevText, nextText) {
  if (!prevText) {
    return { is_diff: false, text: nextText };
  }
  if (prevText === nextText) {
    return { is_diff: true, text: "(no accessibility changes since last snapshot)" };
  }
  const prevLines = prevText.split(/\r?\n/);
  const nextLines = nextText.split(/\r?\n/);
  const prevSet = new Set(prevLines);
  const nextSet = new Set(nextLines);
  const out = [];
  for (const line of prevLines) {
    if (!nextSet.has(line) && line.trim()) out.push(`- ${line}`);
  }
  for (const line of nextLines) {
    if (!prevSet.has(line) && line.trim()) out.push(`+ ${line}`);
  }
  if (out.length === 0) {
    return { is_diff: false, text: nextText };
  }
  // If diff is nearly as large as full snapshot, send full snapshot for clarity
  if (out.length > nextLines.length * 0.85) {
    return { is_diff: false, text: nextText };
  }
  return { is_diff: true, text: out.slice(0, 200).join("\n") };
}

class BrowserDaemon {
  constructor() {
    this.pw = findPlaywright();
    this.engines = new Map(); // engineKey -> { browser, context, isCdp }
    this.tabs = new Map(); // tabId -> { page, engineKey, lastAria }
    this.tabSeq = 0;
  }

  async getOrStartEngine(browserType = "msedge", headless = true, cdpUrl = "http://127.0.0.1:9222", persistent = true) {
    const key = browserType === "edge_cdp" ? `cdp:${cdpUrl}` : `${browserType}:${headless ? "hl" : "ui"}:${persistent ? "p" : "e"}`;
    const existing = this.engines.get(key);
    if (existing) {
      if (existing.isCdp ? existing.browser.isConnected() : existing.context.pages().length >= 0) {
        return { key, ...existing };
      }
      this.engines.delete(key);
    }

    const { chromium } = this.pw;
    if (browserType === "edge_cdp") {
      const browser = await chromium.connectOverCDP(cdpUrl, { timeout: 10000 });
      const context = browser.contexts()[0] || (await browser.newContext({ viewport: { width: 1280, height: 800 } }));
      const entry = { browser, context, isCdp: true };
      this.engines.set(key, entry);
      return { key, ...entry };
    }

    const launchOpts = {
      headless: Boolean(headless),
      viewport: { width: 1280, height: 800 },
      userAgent:
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    };

    if (browserType === "msedge") {
      launchOpts.channel = "msedge";
    } else {
      const exePath = findChromiumExecutable();
      if (exePath) launchOpts.executablePath = exePath;
    }

    if (persistent) {
      const profileDir = path.join(__dirname, browserType === "msedge" ? ".edge-profile" : ".chromium-profile");
      fs.mkdirSync(profileDir, { recursive: true });
      const context = await chromium.launchPersistentContext(profileDir, launchOpts);
      const entry = { browser: null, context, isCdp: false };
      this.engines.set(key, entry);
      return { key, ...entry };
    } else {
      const browser = await chromium.launch(launchOpts);
      const context = await browser.newContext({ viewport: launchOpts.viewport, userAgent: launchOpts.userAgent });
      const entry = { browser, context, isCdp: false };
      this.engines.set(key, entry);
      return { key, ...entry };
    }
  }

  async openTab(req) {
    const browserType = req.browser || "msedge";
    const headless = req.headless !== undefined ? Boolean(req.headless) : true;
    const cdpUrl = req.cdp_url || "http://127.0.0.1:9222";
    const persistent = req.persistent !== undefined ? Boolean(req.persistent) : true;

    const eng = await this.getOrStartEngine(browserType, headless, cdpUrl, persistent);
    let page;
    if (browserType === "edge_cdp" && !req.new_tab && eng.context.pages().length > 0) {
      page = eng.context.pages()[0];
    } else {
      page = await eng.context.newPage();
    }
    const tabId = `tab_${++this.tabSeq}`;
    this.tabs.set(tabId, { page, engineKey: eng.key, browserType, lastAria: "" });
    if (req.url) {
      await page.goto(req.url, { waitUntil: "domcontentloaded", timeout: 25000 });
    }
    return tabId;
  }

  async ensureTab(req) {
    if (req.tab_id && this.tabs.has(req.tab_id)) {
      const rec = this.tabs.get(req.tab_id);
      if (!rec.page.isClosed()) {
        if (req.url && req.navigate_if_same !== false) {
          const cur = rec.page.url();
          if (cur !== req.url) {
            await rec.page.goto(req.url, { waitUntil: "domcontentloaded", timeout: 25000 });
          }
        }
        return req.tab_id;
      }
      this.tabs.delete(req.tab_id);
    }
    return await this.openTab(req);
  }

  async runActions(page, actions) {
    const logs = [];
    for (const act of actions || []) {
      const type = act.type;
      if (type === "goto" && act.url) {
        await page.goto(act.url, { waitUntil: "domcontentloaded", timeout: 25000 });
        logs.push(`goto ${act.url}`);
      } else if (type === "wait") {
        await page.waitForTimeout(Number(act.ms || 1000));
        logs.push(`waited ${act.ms || 1000}ms`);
      } else if (type === "click" && act.selector) {
        await resolveLocator(page, act.selector).click({ timeout: 10000 });
        await page.waitForTimeout(350);
        logs.push(`clicked ${act.selector}`);
      } else if (type === "fill" && act.selector) {
        await resolveLocator(page, act.selector).fill(String(act.value ?? ""), { timeout: 10000 });
        logs.push(`filled ${act.selector}`);
      } else if (type === "type" && act.selector) {
        await resolveLocator(page, act.selector).type(String(act.value ?? ""), { timeout: 10000 });
        logs.push(`typed ${act.selector}`);
      } else if (type === "press" && act.key) {
        if (act.selector) {
          await resolveLocator(page, act.selector).press(String(act.key), { timeout: 10000 });
        } else {
          await page.keyboard.press(String(act.key));
        }
        await page.waitForTimeout(350);
        logs.push(`pressed ${act.key}`);
      } else if (type === "select" && act.selector) {
        await resolveLocator(page, act.selector).selectOption(act.value, { timeout: 10000 });
        logs.push(`selected ${act.selector}`);
      } else if (type === "check" && act.selector) {
        await resolveLocator(page, act.selector).setChecked(act.checked !== false, { timeout: 10000 });
        logs.push(`checked ${act.selector}`);
      } else if (type === "hover" && act.selector) {
        await resolveLocator(page, act.selector).hover({ timeout: 10000 });
        logs.push(`hovered ${act.selector}`);
      } else if (type === "scroll") {
        await page.evaluate((y) => window.scrollBy(0, y), Number(act.y || 600));
        await page.waitForTimeout(250);
        logs.push(`scrolled ${act.y || 600}px`);
      }
    }
    return logs;
  }

  async captureState(tabId, req) {
    const rec = this.tabs.get(tabId);
    const page = rec.page;
    const maxChars = Number(req.max_text_chars || 8000);
    const disableDiff = Boolean(req.disable_diff);

    let fullAria = "";
    try {
      fullAria = await page.locator("body").ariaSnapshot({ timeout: 5000 });
    } catch (_) {
      fullAria = "";
    }
    const diffRes = disableDiff ? { is_diff: false, text: fullAria } : computeLineDiff(rec.lastAria, fullAria);
    rec.lastAria = fullAria;

    const meta = await page.evaluate((limit) => {
      const text = (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").trim();
      return {
        title: document.title,
        final_url: location.href,
        body_text: text.slice(0, limit),
      };
    }, maxChars);

    let screenshotPath = null;
    if (req.screenshot_path) {
      await page.screenshot({ path: req.screenshot_path, fullPage: Boolean(req.full_page) });
      screenshotPath = req.screenshot_path;
    }

    return {
      tab_id: tabId,
      browser: rec.browserType,
      title: meta.title,
      final_url: meta.final_url,
      aria_is_diff: diffRes.is_diff,
      aria_snapshot: diffRes.text.slice(0, maxChars),
      body_text: meta.body_text,
      screenshot_path: screenshotPath,
    };
  }

  async handle(req) {
    const op = req.op || "run";
    if (op === "list_tabs") {
      const items = [];
      for (const [id, rec] of this.tabs.entries()) {
        if (!rec.page.isClosed()) {
          items.push({ tab_id: id, browser: rec.browserType, url: rec.page.url() });
        }
      }
      return { ok: true, tabs: items };
    }
    if (op === "close_tab") {
      const rec = this.tabs.get(req.tab_id);
      if (rec) {
        if (!rec.page.isClosed()) await rec.page.close();
        this.tabs.delete(req.tab_id);
      }
      return { ok: true, closed: req.tab_id };
    }
    if (op === "shutdown") {
      for (const eng of this.engines.values()) {
        try {
          if (eng.isCdp) await eng.browser.close();
          else await eng.context.close();
        } catch (_) {}
      }
      this.engines.clear();
      this.tabs.clear();
      return { ok: true, shutdown: true };
    }

    const tabId = await this.ensureTab(req);
    const rec = this.tabs.get(tabId);
    const actionLogs = await this.runActions(rec.page, req.actions);
    const state = await this.captureState(tabId, req);
    return { ok: true, action_logs: actionLogs, ...state };
  }
}

async function runDaemon() {
  const daemon = new BrowserDaemon();
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of rl) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    let msg;
    try {
      msg = JSON.parse(trimmed);
    } catch (e) {
      process.stdout.write(JSON.stringify({ id: null, ok: false, error: `Invalid JSON: ${e.message}` }) + "\n");
      continue;
    }
    const reqId = msg.id ?? null;
    try {
      const res = await daemon.handle(msg);
      process.stdout.write(JSON.stringify({ id: reqId, ...res }) + "\n");
      if (msg.op === "shutdown") break;
    } catch (err) {
      process.stdout.write(
        JSON.stringify({ id: reqId, ok: false, error: String(err && err.stack ? err.stack : err) }) + "\n",
      );
    }
  }
}

async function runOneShot() {
  const inputRaw = fs.readFileSync(0, "utf-8");
  const req = JSON.parse(inputRaw || "{}");
  const daemon = new BrowserDaemon();
  try {
    const res = await daemon.handle({ ...req, persistent: req.persistent ?? false });
    process.stdout.write(JSON.stringify(res));
  } finally {
    await daemon.handle({ op: "shutdown" });
  }
}

if (process.argv.includes("--daemon")) {
  runDaemon().catch((err) => {
    process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
    process.exit(1);
  });
} else {
  runOneShot().catch((err) => {
    process.stdout.write(JSON.stringify({ ok: false, error: String(err && err.stack ? err.stack : err) }));
    process.exit(1);
  });
}
