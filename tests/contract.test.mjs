// The contract between the parts of RawFrame, held against every place that has to agree with it:
// extension/contract.js, the manifest, the two extension pages, hooks.js (which keeps its own copy
// on purpose), the scripts that use it, and the app's side (service.contract() in app/service.py).
//
//   node tests/contract.test.mjs
//
// Nothing is started and nothing is sent anywhere: files are read, and Python is asked once what
// service.contract() answers.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const ext = join(here, "..", "extension");
const app = join(here, "..", "app");
const C = createRequire(import.meta.url)(join(ext, "contract.js"));
const read = (folder, name) => readFileSync(join(folder, name), "utf8");
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const sorted = (list) => [...list].sort();

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra !== "" ? "  — " + extra : ""}`);
};

const manifest = JSON.parse(read(ext, "manifest.json"));
const scripts = { background: read(ext, "background.js"), bridge: read(ext, "bridge.js"), content: read(ext, "content.js"), popup: read(ext, "popup.js") };
const hooks = read(ext, "hooks.js");
const popupHtml = read(ext, "popup.html");
const bridgeHtml = read(ext, "bridge.html");
const service = read(app, "service.py");
const windowApp = read(app, "RawFrame.pyw");
const engine = JSON.parse(execFileSync(process.env.PYTHON || "python",
  ["-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import service; print(json.dumps(service.contract()))", app], { encoding: "utf8" }));

/* ---- the contract itself ------------------------------------------------------------------ */
check("contract: nothing in it can be changed at run time",
  Object.isFrozen(C) && Object.isFrozen(C.SETTINGS) && Object.isFrozen(C.ENCODERS) && Object.isFrozen(C.MESSAGES) && Object.isFrozen(C.CQ));
check("contract: the app's address is put together from its host and port", C.APP === `http://${C.APP_HOST}:${C.APP_PORT}`, C.APP);
const ON = ["/tiktokstudio/upload", "/tiktokstudio/upload/", "/creator-center/upload"];
const OFF = ["/", "/upload", "/foryou", "/tiktokstudio", "/tiktokstudio/content", "/tiktokstudio/uploads", "/creator-center", "/@user/video/123"];
check("contract: the two upload-page tests say the same",
  ON.every((p) => C.UPLOAD_PATH.test(p) && C.UPLOAD_URL.test(C.UPLOAD_ORIGIN + p)) && !OFF.some((p) => C.UPLOAD_PATH.test(p) || C.UPLOAD_URL.test(C.UPLOAD_ORIGIN + p)) &&
  !C.UPLOAD_URL.test("https://example.com/tiktokstudio/upload") && !C.UPLOAD_URL.test("https://m.tiktok.com/tiktokstudio/upload"));
check("contract: a frozen test still works when it is used twice", C.JOB_ID.test("abc-1") && C.JOB_ID.test("abc-1") && !C.JOB_ID.test("a b"));
check("contract: the option defaults are choices the contract itself offers",
  C.ENCODERS.includes(C.SETTINGS.gpuEncoder) && C.FPS.includes(C.SETTINGS.gpuFps) && C.SETTINGS.gpuCq === C.CQ.default && C.CQ.min <= C.CQ.default && C.CQ.default <= C.CQ.max &&
  same(sorted(Object.keys(C.ENCODER_LABEL)), sorted(C.ENCODERS)));
check("contract: message names are distinct and all start with rf:",
  new Set(Object.values(C.MESSAGES)).size === Object.keys(C.MESSAGES).length && Object.values(C.MESSAGES).every((name) => /^rf:\w+$/.test(name)));

/* ---- the manifest and the two pages --------------------------------------------------------- */
const [pageWorld, ownWorld] = manifest.content_scripts;
check("manifest: both script entries match exactly the contract's upload pages",
  manifest.content_scripts.length === 2 && manifest.content_scripts.every((entry) => same(entry.matches, C.UPLOAD_MATCH)));
check("manifest: the app's address is the one host permission for this PC",
  same(manifest.host_permissions.filter((p) => /^http:/.test(p)), [`${C.APP}/*`]), JSON.stringify(manifest.host_permissions));
check("manifest: the content script gets contract.js first", ownWorld.js[0] === "contract.js" && !ownWorld.world, JSON.stringify(ownWorld.js));
check("manifest: the page's own world gets hooks.js alone (the contract is not shown to the page)",
  pageWorld.world === "MAIN" && same(pageWorld.js, ["hooks.js"]), JSON.stringify(pageWorld.js));
check("manifest: only the bridge page can be framed, and only by the upload site",
  manifest.web_accessible_resources.length === 1 && same(manifest.web_accessible_resources[0].resources, ["bridge.html"]) &&
  same(manifest.web_accessible_resources[0].matches, [`${C.UPLOAD_ORIGIN}/*`]));
const injected = /files: (\["contract\.js"[^\]]*\])/.exec(scripts.background);
check("background: a tab reached without a page load gets the same files, in the same order, as the manifest gives",
  Boolean(injected) && same(JSON.parse(injected[1]), ownWorld.js), injected ? injected[1] : "not found");
check("background: the worker loads contract.js before anything else", /"use strict";\s+(?:\/\/[^\n]*\s+)*importScripts\("contract\.js"\);/.test(scripts.background));
const loadsFirst = (html, script) => html.indexOf('<script src="contract.js"></script>') >= 0 && html.indexOf('<script src="contract.js"></script>') < html.indexOf(`<script src="${script}"></script>`);
check("popup.html and bridge.html load contract.js before their own script", loadsFirst(popupHtml, "popup.js") && loadsFirst(bridgeHtml, "bridge.js"));
const range = /<input id="optCq" type="range" min="(\d+)" max="(\d+)" step="1" value="(\d+)">/.exec(popupHtml);
check("popup.html: the quality slider starts with the contract's range",
  Boolean(range) && Number(range[1]) === C.CQ.min && Number(range[2]) === C.CQ.max && Number(range[3]) === C.CQ.default, range ? range.slice(1).join(" ") : "not found");

/* ---- no second copy in the scripts ------------------------------------------------------------ */
const hookTest = /const UPLOAD_PATH = \/(.+)\/;/.exec(hooks);
check("hooks.js: its own upload-page test is the contract's, character for character", Boolean(hookTest) && hookTest[1] === C.UPLOAD_PATH.source, hookTest ? hookTest[1] : "not found");
const all = Object.entries(scripts);
const having = (pattern) => all.filter(([, source]) => pattern.test(source)).map(([name]) => name);
check("scripts: the port is written in contract.js and nowhere else", having(new RegExp(String(C.APP_PORT))).length === 0 && !hooks.includes(String(C.APP_PORT)), having(new RegExp(String(C.APP_PORT))).join());
check("scripts: no message name is typed out", having(/["'`]rf:/).length === 0, having(/["'`]rf:/).join());
check("scripts: no encoder list, upload-page test or key pattern is typed out",
  having(/"hevc_nvenc", "libx264"|tiktokstudio\\\/upload|\[a-f0-9\]\{48\}|A-Za-z0-9-\]\{1,64\}/).length === 0,
  having(/"hevc_nvenc", "libx264"|tiktokstudio\\\/upload|\[a-f0-9\]\{48\}|A-Za-z0-9-\]\{1,64\}/).join());
const used = all.flatMap(([name, source]) => [...source.matchAll(/\bMSG\.(\w+)/g)].map((m) => [name, m[1]]));
const unknown = used.filter(([, key]) => !(key in C.MESSAGES));
check("scripts: every message a script names is in the contract", used.length > 0 && unknown.length === 0, unknown.map((u) => u.join(".")).join());
const handled = new Set([...scripts.background.matchAll(/\[MSG\.(\w+)\]:/g), ...scripts.content.matchAll(/message\.type === MSG\.(\w+)/g)].map((m) => m[1]));
const unanswered = Object.keys(C.MESSAGES).filter((key) => !handled.has(key));
check("scripts: every message in the contract has someone who answers it", unanswered.length === 0, unanswered.join());
const fromContract = all.flatMap(([name, source]) => [...source.matchAll(/\bC\.([A-Z_]+)\b/g)].map((m) => [name, m[1]])).filter(([, key]) => !(key in C));
check("scripts: every fact a script takes from the contract is in it", fromContract.length === 0, fromContract.map((u) => u.join(".")).join());
const settingKeys = [...scripts.content.matchAll(/\[("enabled"[^\]]+)\]\.map/g), ...scripts.background.matchAll(/const SHARED = \[([^\]]+)\]/g)]
  .flatMap((m) => JSON.parse(`[${m[1]}]`));
check("scripts: every setting a script picks is one the contract knows", settingKeys.length >= 17 && settingKeys.every((key) => key in C.SETTINGS), settingKeys.filter((key) => !(key in C.SETTINGS)).join());
const block = (name) => new RegExp(`const ${name} = \\{([^}]+)\\}`).exec(scripts.content);
const keysOf = (name) => [...(block(name) ? block(name)[1] : "").matchAll(/^\s*(\w+):/gm)].map((m) => m[1]);
const CLIENT_ONLY = ["SERVICE_OFFLINE", "PERMISSION", "FILE_TOO_LARGE", "NETWORK_ERROR"]; // found out in the tab, never sent by the app
check("content.js: every error it has words for is one the app can send (or one only the tab can find)",
  keysOf("ENHANCER_ERRORS").length > 0 && keysOf("ENHANCER_ERRORS").every((code) => C.ERRORS.includes(code) || CLIENT_ONLY.includes(code)),
  keysOf("ENHANCER_ERRORS").filter((code) => !C.ERRORS.includes(code) && !CLIENT_ONLY.includes(code)).join());
check("content.js: every stage it has words for is a stage of the app", keysOf("STAGE_TEXT").length > 0 && keysOf("STAGE_TEXT").every((stage) => C.STAGES.includes(stage)));

/* ---- the app's side --------------------------------------------------------------------------- */
check("app: listens where the extension looks for it", engine.host === C.APP_HOST && engine.port === C.APP_PORT, `${engine.host}:${engine.port}`);
check("app: the same version as the extension", engine.version === manifest.version, `${engine.version} / ${manifest.version}`);
check("app: the only web origin it answers is the upload site", same(engine.origins, [C.UPLOAD_ORIGIN]), JSON.stringify(engine.origins));
check("app: the same encoders, frame rates and quality range", same(engine.encoders, C.ENCODERS) && same(engine.fps, C.FPS) && same(engine.cq, C.CQ),
  JSON.stringify([engine.encoders, engine.fps, engine.cq]));
check("app: the same stages and error codes", same(engine.stages, C.STAGES) && same(engine.errors, C.ERRORS));
check("app: before anything is chosen, both sides would render the same",
  engine.options.fps === String(C.SETTINGS.gpuFps) && engine.options.encoder === C.SETTINGS.gpuEncoder && engine.options.cq === C.SETTINGS.gpuCq &&
  Boolean(engine.options.coremedia) === C.SETTINGS.gpuCoreMedia, JSON.stringify(engine.options));
const appId = new RegExp(`^${engine.job_id}$`);
const ids = ["a", "0f8fad5b-d9cb-469f-a165-70867728950e", "A".repeat(64)];
check("app: takes every job id the extension may send", ids.every((id) => C.JOB_ID.test(id) && appId.test(id)) && !appId.test("A".repeat(65)) && !appId.test("a/b"), engine.job_id);
const engineCode = ["service.py", "media.py", "mp4patch.py", "errors.py"].map((name) => read(app, name)).join("\n");
const raised = [...engineCode.matchAll(/(?:EnhanceError\(|refuse\(\d+, |"error": |job\.code = |else )"([A-Z_]{4,})"/g)].map((m) => m[1]);
const undeclared = [...new Set(raised)].filter((code) => !engine.errors.includes(code));
check("app: every error code the engine answers with is declared", raised.length > 40 && undeclared.length === 0, undeclared.join());
check("service.py: the port is written once", service.split("\n").filter((line) => line.includes(String(C.APP_PORT))).length === 1);
check("RawFrame.pyw: the port is not written at all", !windowApp.includes(String(C.APP_PORT)));
const dictKeys = (name) => [...(new RegExp(`^${name} = \\{([^}]+)\\}`, "m").exec(windowApp) || ["", ""])[1].matchAll(/"(\w+)":/g)].map((m) => m[1]);
check("RawFrame.pyw: has a label for every encoder and every stage, and for nothing else",
  same(sorted(dictKeys("ENCODERS")), sorted(C.ENCODERS)) && same(sorted(dictKeys("STAGES")), sorted(C.STAGES)),
  JSON.stringify([dictKeys("ENCODERS"), dictKeys("STAGES")]));
const entry = /^TIKTOK = "([^"]+)"/m.exec(windowApp);
check("RawFrame.pyw: opens the same upload page as the popup", Boolean(entry) && entry[1] === C.UPLOAD_ENTRY);

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
