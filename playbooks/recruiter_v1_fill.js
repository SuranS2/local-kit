"use strict";
/**
 * Deterministic recruiter.co.kr v1 SPA adapter + Form-Only DOM Pruner + Final-Submit Guard.
 *
 * Solves 3 local-model web automation bottlenecks:
 *   1) SPA UI quirks: autocomplete via pressSequentially(delay=35) + Playwright .click(),
 *      address modal inside [role="dialog"], React dropdowns, and PUT status verification.
 *   2) Hallucination / safety risk: hard final-submit denylist blocking any click/action
 *      targeting final submission (`최종제출`, `FinalSend`, etc.) + deterministic JSON result file.
 *   3) Context bloat: form-only DOM pruner emitting only visible interactive controls (<=2KB).
 */

const fs = require("fs");
const path = require("path");

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);
const FINAL_SUBMIT_DENY_RE = /최종\s*제출|최종\s*입사\s*지원|최종\s*지원|finalsend|submitfinal|final[-_\s]?submit/i;
const SAVE_TOAST_RE = /임시\s*저장|저장되었|저장\s*완료|saved/i;
const DEFAULT_PRUNE_MAX_BYTES = 2048;

function validateLoopbackUrl(rawUrl, fieldName = "cdpUrl") {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch (_) {
    throw new Error(`Invalid ${fieldName}: ${rawUrl}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`${fieldName} must use http or https, got ${parsed.protocol}`);
  }
  const host = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new Error(`${fieldName} must target loopback only, got ${host}`);
  }
  return rawUrl;
}

function assertNotFinalSubmit(labelOrSelector, context = "action") {
  const s = String(labelOrSelector || "");
  if (FINAL_SUBMIT_DENY_RE.test(s)) {
    throw new Error(`BLOCKED_FINAL_SUBMIT (${context}): refused target matching final-submit denylist: ${s.slice(0, 120)}`);
  }
}

function compactFieldSummary(rawFields, maxBytes = DEFAULT_PRUNE_MAX_BYTES) {
  const cap = Math.max(256, Number(maxBytes) || DEFAULT_PRUNE_MAX_BYTES);
  const cleaned = [];
  let truncated = false;

  for (const f of rawFields || []) {
    if (!f || f.visible === false) continue;
    const type = String(f.type || "").toLowerCase();
    const isSecret = type === "password" || /password|passwd|secret|token/i.test(`${f.name || ""} ${f.id || ""}`);
    const item = {
      tag: String(f.tag || "").toLowerCase(),
      type: type || undefined,
      name: f.name ? String(f.name).slice(0, 48) : undefined,
      placeholder: f.placeholder ? String(f.placeholder).slice(0, 64) : undefined,
      label: f.label ? String(f.label).slice(0, 64) : undefined,
      value: isSecret ? "[REDACTED]" : f.value !== undefined && f.value !== "" ? String(f.value).slice(0, 64) : undefined,
      disabled: f.disabled ? true : undefined,
    };
    Object.keys(item).forEach((k) => item[k] === undefined && delete item[k]);

    const candidate = { fields: [...cleaned, item], count: cleaned.length + 1, truncated: false };
    if (Buffer.byteLength(JSON.stringify(candidate), "utf8") > cap - 24) {
      truncated = true;
      break;
    }
    cleaned.push(item);
  }
  const out = { fields: cleaned, count: cleaned.length, truncated };
  return out;
}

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

async function assertLocatorNotFinalSubmit(locator, hint = "") {
  assertNotFinalSubmit(hint, "selector");
  await locator.waitFor({ state: "attached", timeout: 8000 });
  const meta = await locator.evaluate((el) => ({
    text: (el.innerText || el.textContent || "").trim().slice(0, 120),
    value: String(el.value || "").slice(0, 80),
    aria: String(el.getAttribute("aria-label") || "").slice(0, 80),
    id: String(el.id || "").slice(0, 60),
    name: String(el.getAttribute("name") || "").slice(0, 60),
  }));
  assertNotFinalSubmit(`${meta.text} ${meta.value} ${meta.aria} ${meta.id} ${meta.name}`, "dom-element");
}

function resolveTarget(root, step) {
  if (step.selector) return root.locator(step.selector).first();
  if (step.placeholder) return root.getByPlaceholder(step.placeholder).first();
  if (step.label) return root.getByLabel(step.label).first();
  if (step.role) {
    return step.name ? root.getByRole(step.role, { name: step.name }).first() : root.getByRole(step.role).first();
  }
  if (step.text) return root.getByText(step.text).first();
  throw new Error(`Step missing selector/placeholder/label/role/text: ${JSON.stringify(step)}`);
}

async function pruneFormFields(page, maxBytes = DEFAULT_PRUNE_MAX_BYTES) {
  const raw = await page.evaluate(() => {
    const els = Array.from(document.querySelectorAll("input, select, textarea, button"));
    return els.map((el) => {
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      const visible =
        rect.width > 0 &&
        rect.height > 0 &&
        style.visibility !== "hidden" &&
        style.display !== "none" &&
        style.opacity !== "0";
      let label = el.getAttribute("aria-label") || "";
      if (!label && el.id) {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl) label = (lbl.innerText || "").trim();
      }
      if (!label && el.tagName === "BUTTON") {
        label = (el.innerText || el.textContent || "").trim();
      }
      return {
        tag: el.tagName.toLowerCase(),
        type: el.getAttribute("type") || "",
        name: el.getAttribute("name") || el.id || "",
        placeholder: el.getAttribute("placeholder") || "",
        label,
        value: el.tagName === "BUTTON" ? "" : el.value || "",
        disabled: Boolean(el.disabled),
        visible,
      };
    });
  });
  return compactFieldSummary(raw, maxBytes);
}

async function fillAutocomplete(page, step) {
  const loc = resolveTarget(page, step);
  await assertLocatorNotFinalSubmit(loc, step.placeholder || step.selector || step.label);
  await loc.click({ timeout: 10000 });
  await loc.fill("", { timeout: 5000 }).catch(() => {});
  const delay = Number(step.delayMs || 35);
  await loc.pressSequentially(String(step.value || ""), { delay });
  await page.waitForTimeout(Number(step.waitMs || 500));

  const optionSelector = step.optionSelector || 'ul li, [role="option"]';
  const matchText = String(step.optionMatch || step.value || "");
  const optionLoc = matchText
    ? page.locator(optionSelector).filter({ hasText: matchText }).first()
    : page.locator(optionSelector).first();

  await optionLoc.waitFor({ state: "visible", timeout: 8000 });
  await assertLocatorNotFinalSubmit(optionLoc, `autocomplete:${matchText}`);
  await optionLoc.click({ timeout: 8000 });
  await page.waitForTimeout(250);
  const actual = await loc.inputValue().catch(() => "");
  return { field: step.key || step.placeholder || step.selector, expected: matchText, actual };
}

async function fillAddressModal(page, step) {
  if (step.triggerSelector || step.triggerText) {
    const trig = step.triggerSelector
      ? page.locator(step.triggerSelector).first()
      : page.getByText(step.triggerText).first();
    await assertLocatorNotFinalSubmit(trig, step.triggerSelector || step.triggerText);
    await trig.click({ timeout: 10000 });
  }
  const dialog = page.locator('[role="dialog"]').last();
  await dialog.waitFor({ state: "visible", timeout: 10000 });

  const searchInput = step.searchSelector
    ? dialog.locator(step.searchSelector).first()
    : dialog.locator('input[type="text"], input:not([type])').first();
  await searchInput.click({ timeout: 8000 });
  await searchInput.fill("", { timeout: 5000 }).catch(() => {});
  await searchInput.pressSequentially(String(step.query || ""), { delay: Number(step.delayMs || 35) });

  if (step.searchButtonText) {
    const sbtn = dialog.getByRole("button", { name: step.searchButtonText }).first();
    await assertLocatorNotFinalSubmit(sbtn, step.searchButtonText);
    await sbtn.click({ timeout: 8000 });
  } else {
    await searchInput.press("Enter");
  }
  await page.waitForTimeout(Number(step.waitMs || 700));

  const resultLoc = step.resultMatch
    ? dialog.getByText(step.resultMatch).first()
    : dialog.locator("ul li, table tbody tr, button").first();
  await resultLoc.waitFor({ state: "visible", timeout: 10000 });
  await assertLocatorNotFinalSubmit(resultLoc, step.resultMatch || "address-result");
  await resultLoc.click({ timeout: 8000 });
  await page.waitForTimeout(300);

  if (step.detailSelector && step.detailAddress) {
    const det = page.locator(step.detailSelector).first();
    await det.fill(String(step.detailAddress), { timeout: 8000 });
  }
  return { field: step.key || "address", query: step.query, resultMatch: step.resultMatch || null };
}

async function selectDropdown(page, step) {
  const loc = resolveTarget(page, step);
  await assertLocatorNotFinalSubmit(loc, step.selector || step.label || step.placeholder);
  const tagName = await loc.evaluate((el) => el.tagName.toLowerCase()).catch(() => "");
  if (tagName === "select") {
    await loc.selectOption(step.optionValue !== undefined ? step.optionValue : { label: String(step.optionText || step.value) });
    return { field: step.key || step.selector, selected: step.optionText || step.optionValue || step.value };
  }
  await loc.click({ timeout: 10000 });
  await page.waitForTimeout(250);
  const optText = String(step.optionText || step.value || "");
  const optLoc = page.locator(step.optionSelector || 'ul li, [role="option"], button').filter({ hasText: optText }).first();
  await optLoc.waitFor({ state: "visible", timeout: 8000 });
  await assertLocatorNotFinalSubmit(optLoc, `dropdown:${optText}`);
  await optLoc.click({ timeout: 8000 });
  await page.waitForTimeout(200);
  return { field: step.key || step.selector, selected: optText };
}

async function clickTempSave(page, step = {}) {
  const btn = step.selector
    ? page.locator(step.selector).first()
    : page.getByRole("button", { name: /임시\s*저장/ }).first();
  await assertLocatorNotFinalSubmit(btn, step.selector || "임시저장");

  let putStatus = null;
  let putUrl = null;
  const onResp = (resp) => {
    const m = resp.request().method();
    if (m === "PUT" || m === "POST" || m === "PATCH") {
      if (/resume|applicant|temp|save/i.test(resp.url()) || putStatus === null) {
        putStatus = resp.status();
        putUrl = resp.url();
      }
    }
  };
  page.on("response", onResp);
  try {
    await btn.click({ timeout: 10000 });
    await page.waitForTimeout(Number(step.waitMs || 1800));
  } finally {
    page.off("response", onResp);
  }

  const bodyText = await page.evaluate(() => (document.body ? document.body.innerText : "")).catch(() => "");
  const toastSaved = SAVE_TOAST_RE.test(bodyText);
  return {
    put_status: putStatus,
    put_url: putUrl,
    toast_saved: toastSaved,
    final_submit_clicked: false,
  };
}

async function connectCdpPage({ cdpUrl = "http://127.0.0.1:9222", urlContains = "recruiter.co.kr" }) {
  validateLoopbackUrl(cdpUrl, "cdpUrl");
  const { chromium } = findPlaywright();
  const browser = await chromium.connectOverCDP(cdpUrl, { timeout: 10000 });
  const pages = browser.contexts().flatMap((ctx) => ctx.pages());
  if (!pages.length) {
    throw new Error(`No open pages found in CDP session at ${cdpUrl}`);
  }
  let page;
  if (urlContains) {
    page = pages.find((p) => p.url().includes(urlContains));
    if (!page) {
      await browser.close().catch(() => {});
      throw new Error(`No open CDP tab matching urlContains=${urlContains}`);
    }
  } else {
    page = pages[0];
  }
  return { browser, page };
}

async function runFillSpec(page, spec) {
  const verifiedFields = [];
  const actions = [];
  const errors = [];
  let putStatus = null;
  let putUrl = null;
  let toastSaved = false;

  for (const step of spec.steps || []) {
    try {
      const kind = String(step.type || "").toLowerCase();
      if (kind === "text" || kind === "fill") {
        const loc = resolveTarget(page, step);
        await assertLocatorNotFinalSubmit(loc, step.selector || step.placeholder || step.label);
        await loc.fill(String(step.value ?? ""), { timeout: 10000 });
        const actual = await loc.inputValue().catch(() => "");
        verifiedFields.push({ field: step.key || step.placeholder || step.selector, actual });
        actions.push(`fill:${step.key || step.selector || step.placeholder}`);
      } else if (kind === "autocomplete") {
        const res = await fillAutocomplete(page, step);
        verifiedFields.push(res);
        actions.push(`autocomplete:${res.field}`);
      } else if (kind === "dropdown") {
        const res = await selectDropdown(page, step);
        verifiedFields.push(res);
        actions.push(`dropdown:${res.field}`);
      } else if (kind === "address_modal") {
        const res = await fillAddressModal(page, step);
        verifiedFields.push(res);
        actions.push(`address_modal:${res.field}`);
      } else if (kind === "click") {
        const loc = resolveTarget(page, step);
        await assertLocatorNotFinalSubmit(loc, step.selector || step.text || step.name);
        await loc.click({ timeout: 10000 });
        await page.waitForTimeout(Number(step.waitMs || 300));
        actions.push(`click:${step.key || step.selector || step.text || step.name}`);
      } else if (kind === "temp_save") {
        const saveRes = await clickTempSave(page, step);
        putStatus = saveRes.put_status;
        putUrl = saveRes.put_url;
        toastSaved = saveRes.toast_saved;
        actions.push(`temp_save:http_${putStatus ?? "none"}`);
      } else {
        throw new Error(`Unsupported step type: ${kind}`);
      }
    } catch (err) {
      errors.push({ step: step.key || step.type, error: String(err && err.message ? err.message : err) });
      if (step.required !== false) break;
    }
  }

  return {
    ok: errors.length === 0,
    mode: "fill",
    url: page.url(),
    put_status: putStatus,
    put_url: putUrl,
    toast_saved: toastSaved,
    final_submit_clicked: false,
    verified_fields: verifiedFields,
    actions,
    errors,
  };
}

function parseCliArgs(argv) {
  const args = { mode: "prune", cdpUrl: "http://127.0.0.1:9222", urlContains: "recruiter.co.kr", maxBytes: DEFAULT_PRUNE_MAX_BYTES };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--mode") args.mode = argv[++i];
    else if (a === "--cdp-url") args.cdpUrl = argv[++i];
    else if (a === "--url-contains") args.urlContains = argv[++i];
    else if (a === "--spec") args.spec = argv[++i];
    else if (a === "--out") args.out = argv[++i];
    else if (a === "--max-bytes") args.maxBytes = Number(argv[++i]);
  }
  return args;
}

function writeOutAndPrint(obj, outPath) {
  const text = JSON.stringify(obj, null, 2);
  if (outPath) {
    fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
    fs.writeFileSync(outPath, text + "\n", "utf8");
  }
  process.stdout.write(text + "\n");
}

function runSelfTest() {
  let blockedFinal = false;
  try {
    assertNotFinalSubmit("button:최종 제출", "self-test");
  } catch (e) {
    blockedFinal = String(e.message).startsWith("BLOCKED_FINAL_SUBMIT");
  }
  let blockedRemoteCdp = false;
  try {
    validateLoopbackUrl("http://10.0.0.5:9222", "cdpUrl");
  } catch (_) {
    blockedRemoteCdp = true;
  }
  const sampleFields = Array.from({ length: 60 }, (_, idx) => ({
    tag: "input",
    type: idx === 0 ? "password" : "text",
    name: `field_${idx}`,
    placeholder: `placeholder_${idx}`,
    value: idx === 0 ? "supersecret123" : `val_${idx}`,
    visible: true,
  }));
  const pruned = compactFieldSummary(sampleFields, 1024);
  const bytes = Buffer.byteLength(JSON.stringify(pruned), "utf8");
  const pwMasked = pruned.fields[0] && pruned.fields[0].value === "[REDACTED]";
  const ok = blockedFinal && blockedRemoteCdp && pwMasked && bytes <= 1024 && pruned.truncated;
  return {
    ok,
    mode: "self-test",
    final_submit_clicked: false,
    checks: {
      blocked_final_submit: blockedFinal,
      blocked_remote_cdp: blockedRemoteCdp,
      password_masked: pwMasked,
      pruned_bytes: bytes,
      pruned_truncated: pruned.truncated,
    },
  };
}

async function main() {
  const args = parseCliArgs(process.argv.slice(2));
  if (args.mode === "self-test") {
    const res = runSelfTest();
    writeOutAndPrint(res, args.out);
    process.exit(res.ok ? 0 : 1);
  }

  const { browser, page } = await connectCdpPage({ cdpUrl: args.cdpUrl, urlContains: args.urlContains });
  try {
    if (args.mode === "prune") {
      const pruned = await pruneFormFields(page, args.maxBytes);
      writeOutAndPrint({ ok: true, mode: "prune", url: page.url(), final_submit_clicked: false, ...pruned }, args.out);
      return;
    }
    if (args.mode === "fill") {
      if (!args.spec) throw new Error("--spec <path.json> is required for --mode fill");
      const spec = JSON.parse(fs.readFileSync(path.resolve(args.spec), "utf8"));
      const res = await runFillSpec(page, spec);
      writeOutAndPrint(res, args.out);
      process.exit(res.ok ? 0 : 1);
    }
    throw new Error(`Unsupported mode: ${args.mode}`);
  } finally {
    await browser.close().catch(() => {});
  }
}

module.exports = {
  FINAL_SUBMIT_DENY_RE,
  validateLoopbackUrl,
  assertNotFinalSubmit,
  compactFieldSummary,
  pruneFormFields,
  fillAutocomplete,
  fillAddressModal,
  selectDropdown,
  clickTempSave,
  runFillSpec,
  runSelfTest,
};

if (require.main === module) {
  main().catch((err) => {
    process.stdout.write(
      JSON.stringify({ ok: false, final_submit_clicked: false, error: String(err && err.message ? err.message : err) }) + "\n",
    );
    process.exit(1);
  });
}
