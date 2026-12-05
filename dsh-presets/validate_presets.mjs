#!/usr/bin/env node
/**
 * Проверка пресетов DSH-агентов blog pipeline.
 *
 * Проверяет то, что можно проверить без запуска DSH (DoD agents.md §8):
 *   - cordis.patch.yml парсится как YAML (с кастомным тегом `!!js`);
 *   - состав совпадает с ожидаемым: 3 лида + студия + 14 субагентов;
 *   - id/order уникальны, `preset-<id>` соответствует config.id;
 *   - наборы инструментов соответствуют классам agents.md §4 (K1 / K2 / K2-minus-jobs /
 *     K2-minus-web);
 *   - субагенты без ask_user / делегирования / present / goal / schedule;
 *   - allowedAgentPresets ссылается только на определённые пресеты, дефолтный
 *     agentPreset входит в allowedAgentPresets;
 *   - персона и описание не пустые.
 *
 * Использование:
 *   node dsh-presets/validate_presets.mjs [--patch <path>] [--profile-dir <dir>]
 *
 * js-yaml берётся из профиля DSH (там он уже есть). Если не найден — скрипт
 * попросит передать --profile-dir или поставить js-yaml в node_modules.
 */

import { createRequire } from "node:module";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);

function arg(name, fallback) {
  const index = args.indexOf(name);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
}

const patchPath = resolve(arg("--patch", join(HERE, "cordis.patch.yml")));
const profileDir = arg(
  "--profile-dir",
  process.env.DSH_PROFILE_DIR ?? join(homedir(), ".dsh", "profiles", "desktop"),
);

function loadYaml() {
  const bases = [profileDir, HERE, process.cwd()];
  for (const base of bases) {
    try {
      const req = createRequire(join(base, "noop.js"));
      return req("js-yaml");
    } catch {
      /* пробуем следующий каталог */
    }
  }
  console.error(
    `не найден js-yaml; укажи --profile-dir <профиль DSH> (пробовал ${bases.join(", ")})`,
  );
  process.exit(2);
}

const yaml = loadYaml();

// `!!js process.platform === 'win32'` — выражение Cordis, не данные.
const jsType = new yaml.Type("tag:yaml.org,2002:js", {
  kind: "scalar",
  construct: (data) => `!!js ${data}`,
});
const schema = yaml.DEFAULT_SCHEMA.extend([jsType]);

const failures = [];
const notes = [];

function fail(message) {
  failures.push(message);
}

function check(condition, message) {
  if (!condition) fail(message);
}

// --- эталонные наборы инструментов (agents.md §4) --------------------------

const K1 = [
  "persona", "agent-instructions", "time-context", "tool-bash", "tool-pwsh", "tool-fs",
  "tool-fs-search", "tool-jobs", "tool-todo", "tool-ask-user", "tool-web", "command-goal",
  "tool-goal", "tool-schedule", "delegation", "tool-present", "compaction",
];
const K2 = [
  "persona", "agent-instructions", "time-context", "tool-bash", "tool-pwsh", "tool-fs",
  "tool-fs-search", "tool-jobs", "tool-todo", "tool-web", "compaction",
];
const K2_MINUS_JOBS = K2.filter((id) => id !== "tool-jobs");
const K2_MINUS_WEB = K2.filter((id) => id !== "tool-web");

const LEADS = ["blog-edit-lead", "blog-music-lead", "blog-avatar-lead"];
const STUDIO = "blog-dev-studio";
const SUBAGENTS = [
  "blog-media", "blog-transcript", "blog-face", "blog-montage", "blog-capcut", "blog-audio",
  "blog-beat", "blog-tts", "blog-lipsync", "blog-scene", "blog-dev", "blog-qa",
  "blog-reviewer", "blog-analyst",
];

const EXPECTED_PLUGINS = new Map([
  ...LEADS.map((id) => [id, K1]),
  [STUDIO, K1],
  ["blog-media", K2],
  ["blog-transcript", K2],
  ["blog-face", K2],
  ["blog-montage", K2],
  ["blog-capcut", K2],
  ["blog-audio", K2],
  ["blog-beat", K2],
  ["blog-tts", K2],
  ["blog-lipsync", K2],
  ["blog-scene", K2_MINUS_WEB],
  ["blog-dev", K2],
  ["blog-qa", K2],
  ["blog-reviewer", K2_MINUS_JOBS],
  ["blog-analyst", K2_MINUS_JOBS],
]);

// --- разбор ---------------------------------------------------------------

let doc;
try {
  doc = yaml.load(readFileSync(patchPath, "utf8"), { schema });
} catch (error) {
  console.error(`FAIL: ${patchPath} не парсится как YAML: ${error.message}`);
  process.exit(1);
}

check(Array.isArray(doc), "верхний уровень патча — массив");
const inserts = (doc ?? []).flatMap((entry) => entry?.insert ?? []);
const presets = inserts.filter((entry) => entry?.name === "@deepseek-ai/dsh-agent-preset");
const others = inserts.filter((entry) => entry?.name !== "@deepseek-ai/dsh-agent-preset");

check(others.length === 0, `в insert только agent-preset (лишних: ${others.length})`);
check(
  presets.length === LEADS.length + 1 + SUBAGENTS.length,
  `всего пресетов ${presets.length}, ожидалось ${LEADS.length + 1 + SUBAGENTS.length}`,
);

const byId = new Map();
const orders = new Map();
for (const entry of presets) {
  const config = entry?.config ?? {};
  const id = config.id;
  check(typeof entry.id === "string" && entry.id === `preset-${id}`,
    `entry.id ${entry.id} != preset-${id}`);
  check(!byId.has(id), `дубликат id пресета: ${id}`);
  byId.set(id, config);
  check(Number.isInteger(config.order), `${id}: order должен быть целым`);
  check(!orders.has(config.order), `дубликат order ${config.order}: ${id}, ${orders.get(config.order)}`);
  orders.set(config.order, id);
  check(typeof config.name === "string" && config.name.trim().length > 0, `${id}: пустое name`);
  check(typeof config.description === "string" && config.description.trim().length > 0,
    `${id}: пустое description`);
  check(Array.isArray(config.plugins) && config.plugins.length > 0, `${id}: нет plugins`);
}

for (const id of [...LEADS, STUDIO, ...SUBAGENTS]) {
  check(byId.has(id), `не найден пресет ${id}`);
}
for (const id of byId.keys()) {
  check(EXPECTED_PLUGINS.has(id), `неожиданный пресет ${id}`);
}

// --- наборы инструментов ---------------------------------------------------

function pluginIds(config) {
  return (config.plugins ?? []).map((plugin) => plugin?.id);
}

for (const [id, expected] of EXPECTED_PLUGINS) {
  const config = byId.get(id);
  if (!config) continue;
  const actual = pluginIds(config);
  const missing = expected.filter((x) => !actual.includes(x));
  const extra = actual.filter((x) => !expected.includes(x));
  check(missing.length === 0, `${id}: нет плагинов ${missing.join(", ")}`);
  check(extra.length === 0, `${id}: лишние плагины ${extra.join(", ")}`);
  check(new Set(actual).size === actual.length, `${id}: дубликаты плагинов`);
  const persona = (config.plugins ?? []).find((plugin) => plugin?.id === "persona");
  const prefix = persona?.config?.prefix ?? "";
  check(prefix.length >= 200, `${id}: персона короче 200 символов`);
  const fsPlugin = (config.plugins ?? []).find((plugin) => plugin?.id === "tool-fs");
  if (id === "blog-reviewer") {
    check(fsPlugin?.config?.write === false && fsPlugin?.config?.edit === false,
      "blog-reviewer: tool-fs должен быть read-only");
  } else {
    check(fsPlugin?.config?.applyPatch === false, `${id}: tool-fs.applyPatch должен быть false`);
  }
}

// --- субагенты не делегируют и не говорят с пользователем ------------------

for (const id of SUBAGENTS) {
  const actual = pluginIds(byId.get(id) ?? {});
  for (const forbidden of ["tool-ask-user", "delegation", "tool-present", "command-goal",
    "tool-goal", "tool-schedule", "tool-office", "tool-agent-team"]) {
    check(!actual.includes(forbidden), `${id}: субагенту запрещён ${forbidden}`);
  }
}

// --- делегирование ---------------------------------------------------------

for (const id of [...LEADS, STUDIO]) {
  const config = byId.get(id);
  if (!config) continue;
  const delegation = (config.plugins ?? []).find((plugin) => plugin?.id === "delegation");
  const children = (delegation?.config ?? [])
    .find((plugin) => plugin?.id === "tool-subagent")?.config ?? {};
  const allowed = children.allowedAgentPresets ?? [];
  const fallback = children.agentPreset;
  check(allowed.length > 0, `${id}: пустой allowedAgentPresets`);
  for (const child of allowed) {
    check(byId.has(child), `${id}: allowedAgentPresets ссылается на неизвестный ${child}`);
    check(SUBAGENTS.includes(child), `${id}: ${child} — не субагент`);
  }
  check(allowed.includes(fallback), `${id}: agentPreset ${fallback} вне allowedAgentPresets`);
  check(children.modelSelection === true && children.modelDiscovery === true,
    `${id}: delegation без modelSelection/modelDiscovery`);
  check(!allowed.includes(STUDIO), `${id}: студия не должна быть субагентом`);
  notes.push(`${id} → ${allowed.length} суб. (${fallback})`);
}

// --- отчёт ----------------------------------------------------------------

const leadCount = LEADS.filter((id) => byId.has(id)).length;
const subCount = SUBAGENTS.filter((id) => byId.has(id)).length;
const studioCount = byId.has(STUDIO) ? 1 : 0;

if (failures.length > 0) {
  console.error(`FAIL: ${failures.length} проблема(и) в ${patchPath}`);
  for (const message of failures) console.error(`  - ${message}`);
  process.exit(1);
}

console.log(`OK: ${patchPath}`);
console.log(`  пресеты: ${byId.size} (лиды ${leadCount}, студия ${studioCount}, субагенты ${subCount})`);
console.log(`  orders: ${[...orders.keys()].sort((a, b) => a - b).join(", ")}`);
for (const note of notes) console.log(`  ${note}`);
