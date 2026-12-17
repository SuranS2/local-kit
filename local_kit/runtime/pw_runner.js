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

const FINAL_SUBMIT_DENY_RE = /최종\s*제출|최종\s*입사\s*지원|최종\s*지원|finalsend|submitfinal|final[-_\s]?submit/i;

function assertSafeClickSelector(selector) {
  if (FINAL_SUBMIT_DENY_RE.test(String(selector || ""))) {
    throw new Error(`BLOCKED_FINAL_SUBMIT: refused click on denylisted selector: ${selector}`);
  }
}

async function assertSafeClickLocator(locator, selector) {
  assertSafeClickSelector(selector);
  await locator.waitFor({ state: "attached", timeout: 8000 });
  const txt = await locator.evaluate((el) =>
    `${el.innerText || el.textContent || ""} ${el.value || ""} ${el.getAttribute("aria-label") || ""} ${el.id || ""}`.trim().slice(0, 160),
  );
  if (FINAL_SUBMIT_DENY_RE.test(txt)) {
    throw new Error(`BLOCKED_FINAL_SUBMIT: refused click on denylisted element: ${txt.slice(0, 80)}`);
  }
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
    const rec = {
      page,
      engineKey: eng.key,
      browserType,
      lastAria: "",
      last_http_status: null,
      turnStats: { actions_executed: 0, filled_count: 0, clicked_count: 0 },
    };
    this.tabs.set(tabId, rec);
    page.on("response", (resp) => {
      try {
        if (resp.frame() === page.mainFrame() && typeof resp.status() === "number") {
          rec.last_http_status = resp.status();
        }
      } catch (_) {}
    });
    if (req.url) {
      const resp = await page.goto(req.url, { waitUntil: "domcontentloaded", timeout: 25000 });
      if (resp) rec.last_http_status = resp.status();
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
            const resp = await rec.page.goto(req.url, { waitUntil: "domcontentloaded", timeout: 25000 });
            if (resp) rec.last_http_status = resp.status();
          }
        }
        return req.tab_id;
      }
      this.tabs.delete(req.tab_id);
    }
    return await this.openTab(req);
  }

  async runActions(page, actions, rec) {
    const logs = [];
    const stats = (rec && rec.turnStats) || { actions_executed: 0, filled_count: 0, clicked_count: 0 };
    for (const act of actions || []) {
      const type = act.type;
      if (type === "goto" && act.url) {
        const resp = await page.goto(act.url, { waitUntil: "domcontentloaded", timeout: 25000 });
        if (resp && rec) rec.last_http_status = resp.status();
        stats.actions_executed += 1;
        logs.push(`goto ${act.url}`);
      } else if (type === "wait") {
        await page.waitForTimeout(Number(act.ms || 1000));
        stats.actions_executed += 1;
        logs.push(`waited ${act.ms || 1000}ms`);
      } else if (type === "click" && act.selector) {
        const loc = resolveLocator(page, act.selector);
        await assertSafeClickLocator(loc, act.selector);
        await loc.click({ timeout: 10000 });
        await page.waitForTimeout(350);
        stats.actions_executed += 1;
        stats.clicked_count += 1;
        logs.push(`clicked ${act.selector}`);
      } else if (type === "fill" && act.selector) {
        await resolveLocator(page, act.selector).fill(String(act.value ?? ""), { timeout: 10000 });
        stats.actions_executed += 1;
        stats.filled_count += 1;
        logs.push(`filled ${act.selector}`);
      } else if (type === "press_sequentially" && act.selector) {
        const loc = resolveLocator(page, act.selector);
        await loc.click({ timeout: 10000 });
        await loc.pressSequentially(String(act.value ?? ""), { delay: Number(act.delay_ms || 35) });
        stats.actions_executed += 1;
        stats.filled_count += 1;
        logs.push(`typed_seq ${act.selector}`);
      } else if (type === "type" && act.selector) {
        await resolveLocator(page, act.selector).type(String(act.value ?? ""), { timeout: 10000 });
        stats.actions_executed += 1;
        stats.filled_count += 1;
        logs.push(`typed ${act.selector}`);
      } else if (type === "press" && act.key) {
        if (act.selector) {
          await resolveLocator(page, act.selector).press(String(act.key), { timeout: 10000 });
        } else {
          await page.keyboard.press(String(act.key));
        }
        await page.waitForTimeout(350);
        stats.actions_executed += 1;
        logs.push(`pressed ${act.key}`);
      } else if (type === "select" && act.selector) {
        await resolveLocator(page, act.selector).selectOption(act.value, { timeout: 10000 });
        stats.actions_executed += 1;
        logs.push(`selected ${act.selector}`);
      } else if (type === "check" && act.selector) {
        await resolveLocator(page, act.selector).setChecked(act.checked !== false, { timeout: 10000 });
        stats.actions_executed += 1;
        logs.push(`checked ${act.selector}`);
      } else if (type === "hover" && act.selector) {
        await resolveLocator(page, act.selector).hover({ timeout: 10000 });
        stats.actions_executed += 1;
        logs.push(`hovered ${act.selector}`);
      } else if (type === "scroll") {
        await page.evaluate((y) => window.scrollBy(0, y), Number(act.y || 600));
        await page.waitForTimeout(250);
        stats.actions_executed += 1;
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

    let formFields = undefined;
    if (req.prune_form) {
      const cap = Math.max(256, Number(req.max_form_bytes || 2048));
      const rawFields = await page.evaluate(() =>
        Array.from(document.querySelectorAll("input, select, textarea, button"))
          .map((el) => {
            const r = el.getBoundingClientRect();
            const st = window.getComputedStyle(el);
            const vis = r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none";
            const t = (el.getAttribute("type") || "").toLowerCase();
            const secret = t === "password" || /password|passwd|secret|token/i.test(`${el.name || ""} ${el.id || ""}`);
            return {
              tag: el.tagName.toLowerCase(),
              type: t || undefined,
              name: (el.getAttribute("name") || el.id || "").slice(0, 48) || undefined,
              placeholder: (el.getAttribute("placeholder") || "").slice(0, 64) || undefined,
              label: (el.getAttribute("aria-label") || (el.tagName === "BUTTON" ? el.innerText : "") || "").trim().slice(0, 64) || undefined,
              value: el.tagName === "BUTTON" ? undefined : secret ? "[REDACTED]" : (el.value || "").slice(0, 64) || undefined,
              visible: vis,
            };
          })
          .filter((x) => x.visible),
      );
      const kept = [];
      for (const f of rawFields) {
        delete f.visible;
        if (Buffer.byteLength(JSON.stringify([...kept, f]), "utf8") > cap) break;
        kept.push(f);
      }
      formFields = kept;
    }

    let toastText = "";
    try {
      toastText = await page.evaluate(() => {
        const els = Array.from(
          document.querySelectorAll('[role="alert"], [role="status"], .toast, .snackbar'),
        );
        const texts = [];
        for (const el of els) {
          const r = el.getBoundingClientRect();
          const st = window.getComputedStyle(el);
          if (
            r.width > 0 &&
            r.height > 0 &&
            st.visibility !== "hidden" &&
            st.display !== "none" &&
            Number(st.opacity || 1) > 0
          ) {
            const t = (el.innerText || el.textContent || "").trim();
            if (t) texts.push(t);
          }
        }
        return texts.join(" ").slice(0, 200);
      });
    } catch (_) {
      toastText = "";
    }
    const stats = rec.turnStats || { actions_executed: 0, filled_count: 0, clicked_count: 0 };
    const receipt = {
      url: meta.final_url,
      actions_executed: Number(stats.actions_executed || 0),
      filled_count: Number(stats.filled_count || 0),
      clicked_count: Number(stats.clicked_count || 0),
      last_http_status: rec.last_http_status === undefined ? null : rec.last_http_status,
      toast_text: String(toastText || "").slice(0, 200),
    };

    return {
      tab_id: tabId,
      browser: rec.browserType,
      title: meta.title,
      final_url: meta.final_url,
      aria_is_diff: diffRes.is_diff,
      aria_snapshot: diffRes.text.slice(0, maxChars),
      body_text: meta.body_text,
      form_fields: formFields,
      final_submit_clicked: false,
      screenshot_path: screenshotPath,
      receipt,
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
    rec.turnStats = { actions_executed: 0, filled_count: 0, clicked_count: 0 };
    const actionLogs = await this.runActions(rec.page, req.actions, rec);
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
