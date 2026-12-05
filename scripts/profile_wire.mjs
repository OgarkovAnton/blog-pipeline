#!/usr/bin/env node
/**
 * Подключение пакета пресетов blog pipeline к профилю DSH.
 *
 * Делает ровно две вещи и идемпотентен:
 *   1. package.json профиля: зависимость `@blog-pipeline/dsh-agent-presets: link:<repo>/dsh-presets`
 *      и bundle в `dsh.profile.bundles` (после `pnpm install` пресеты видны в GUI DSH);
 *   2. cordis.patch.yml профиля: маршруты моделей `subagent-model-selection-settings`
 *      (deepseek-v4-pro, deepseek-v4.1-flash, qwen3.8-max — эскалация, gpt-6-luna).
 *
 * cordis.patch.yml правится текстово: комментарии пользователя сохраняются.
 *
 * Использование:
 *   node scripts/profile_wire.mjs [--profile-dir <dir>] [--repo <root>] [--dry-run|--check]
 *                                 [--no-model-routes]
 *
 * --dry-run  напечатать план, ничего не менять
 * --check    ничего не менять; код возврата 1, если профиль не соответствует репозиторию
 * --allow-worktree-link
 *            разрешить link на пакет внутри .agents/worktrees/ (по умолчанию запрещено:
 *            worktree удаляется в финале задачи, и link протухает)
 *
 * `<repo>` — корень репозитория (по умолчанию от скрипта), `<profile-dir>` — каталог
 * профиля (по умолчанию `$DSH_HOME/profiles/desktop`, `DSH_HOME` = `~/.dsh`).
 */

import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);

function arg(name, fallback) {
  const index = args.indexOf(name);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
}

const dryRun = args.includes("--dry-run");
const checkOnly = args.includes("--check");
const modelRoutes = !args.includes("--no-model-routes");

const repo = resolve(arg("--repo", join(HERE, "..")));
const profileDir = resolve(
  arg("--profile-dir", join(process.env.DSH_HOME ?? join(homedir(), ".dsh"), "profiles", "desktop")),
);

const PACKAGE_NAME = "@blog-pipeline/dsh-agent-presets";
const packageDir = join(repo, "dsh-presets");

// Worktree задачи удаляется в финале (scripts/worktree_finish.sh): link на пакет внутри
// worktree протухнет, и DSH не загрузит пресеты после перезапуска. Ставить агентов
// нужно из основного checkout.
if (packageDir.includes("/.agents/worktrees/") && !args.includes("--allow-worktree-link")) {
  console.error(
    `error: пакет внутри worktree (${packageDir}).\n` +
      "Запусти scripts/install_presets.sh из основного checkout репозитория — " +
      "иначе link-зависимость протухнет после удаления worktree.\n" +
      "Осознанно ставить из worktree — флаг --allow-worktree-link.",
  );
  process.exit(2);
}
const profilePackagePath = join(profileDir, "package.json");
const patchPath = join(profileDir, "cordis.patch.yml");

const MODEL_ENTRY_ID = "subagent-model-selection-settings";
const MODEL_ENTRY_NAME = "@deepseek-ai/dsh-tool-subagent/model-selection-settings";
const MODEL_ROUTES = [
  { provider: "opencode-go", model: "qwen3.8-max" },
  { provider: "opencode-go", model: "deepseek-v4-pro" },
  { provider: "opencode-go", model: "deepseek-v4.1-flash" },
  { provider: "opencode-go", model: "gpt-6-luna" },
];

/** path → { after, summaries[] } */
const pending = new Map();
const unresolved = [];
const warnings = [];

function record(path, after, summary) {
  const item = pending.get(path) ?? { after, summaries: [] };
  item.after = after;
  item.summaries.push(summary);
  pending.set(path, item);
}

function warn(message) {
  warnings.push(message);
}

// --- 1. package.json -------------------------------------------------------

if (!existsSync(join(packageDir, "package.json"))) {
  console.error(`не найден пакет пресетов: ${packageDir}`);
  process.exit(2);
}
if (!existsSync(profilePackagePath)) {
  console.error(`не найден профиль DSH: ${profileDir} (укажи --profile-dir)`);
  process.exit(2);
}

const packageBefore = readFileSync(profilePackagePath, "utf8");
const profilePackage = JSON.parse(packageBefore);

profilePackage.dependencies ??= {};
const linkSpec = `link:${packageDir}`;
let packageDirty = false;

if (profilePackage.dependencies[PACKAGE_NAME] !== linkSpec) {
  record(
    profilePackagePath,
    "",
    `dependencies: ${PACKAGE_NAME} → ${linkSpec}`,
  );
  profilePackage.dependencies[PACKAGE_NAME] = linkSpec;
  packageDirty = true;
}

profilePackage.dsh ??= {};
profilePackage.dsh.profile ??= {};
profilePackage.dsh.profile.bundles ??= [];
if (!profilePackage.dsh.profile.bundles.includes(PACKAGE_NAME)) {
  record(profilePackagePath, "", `dsh.profile.bundles: + ${PACKAGE_NAME}`);
  profilePackage.dsh.profile.bundles.push(PACKAGE_NAME);
  packageDirty = true;
}

if (packageDirty) {
  record(profilePackagePath, JSON.stringify(profilePackage, null, 2) + "\n", "");
}

// --- 2. маршруты моделей ---------------------------------------------------

function indentOf(line) {
  return line.match(/^\s*/)[0].length;
}

/** Границы top-level записи `- id: <id>` в патче: { start, end } (end — exclusive). */
function findEntry(lines, id) {
  const start = lines.findIndex((line) => line.trimEnd() === `- id: ${id}`);
  if (start < 0) return null;
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (/^- (id|name|insert):/.test(lines[i])) {
      end = i;
      break;
    }
  }
  return { start, end };
}

function modelEntryBlock(indent = "") {
  return [
    `${indent}- id: ${MODEL_ENTRY_ID}`,
    `${indent}  name: '${MODEL_ENTRY_NAME}'`,
    `${indent}  config:`,
    `${indent}    enabled: true`,
    `${indent}    allowedModels:`,
    ...MODEL_ROUTES.flatMap((route) => [
      `${indent}      - provider: ${route.provider}`,
      `${indent}        model: ${route.model}`,
    ]),
  ];
}

/** Убрать лишние пустые строки в конце и оставить ровно один перевод строки. */
function normalizeTail(text) {
  return text.replace(/\n+$/, "") + "\n";
}

function ensureModelRoutes(text) {
  const lines = text.split("\n");
  const entry = findEntry(lines, MODEL_ENTRY_ID);
  const summaries = [];

  if (!entry) {
    // Пустой документ профиля — единственная значимая строка `[]` (возможно, с комментарием).
    // Вложенную `[]` (например, `allowedChats: []`) пустым документом не считаем: заменяем
    // такую строку только если других top-level записей нет.
    const firstMeaningful = lines.findIndex(
      (line) => line.trim() !== "" && !line.trim().startsWith("#"),
    );
    const candidate = firstMeaningful >= 0 ? lines[firstMeaningful] : "";
    const emptyDoc = /^\s*\[\s*\]\s*(#.*)?$/.test(candidate)
      && !lines.some((line) => /^- (id|name|insert):/.test(line));

    if (emptyDoc) {
      lines.splice(firstMeaningful, 1, ...modelEntryBlock());
    } else {
      while (lines.length > 0 && lines[lines.length - 1].trim() === "") lines.pop();
      lines.push("", ...modelEntryBlock());
    }
    lines.push("");
    summaries.push(`+ запись ${MODEL_ENTRY_ID} (${MODEL_ROUTES.length} маршрута)`);
    return { text: normalizeTail(lines.join("\n")), summaries, unresolved: false };
  }

  const block = lines.slice(entry.start, entry.end);
  const keyIndex = block.findIndex((line) => /^\s+allowedModels:/.test(line));
  const modelsInBlock = new Set(
    block
      .map((line) => line.match(/^\s+model:\s*(\S+)\s*$/))
      .filter(Boolean)
      .map((match) => match[1]),
  );
  const missing = MODEL_ROUTES.filter((route) => !modelsInBlock.has(route.model));

  if (missing.length === 0 && keyIndex >= 0) return { text, summaries, unresolved: false };

  if (keyIndex < 0) {
    // Ключа нет вовсе — добавляем в конец config-блока.
    const indent = "    ";
    block.push(
      `${indent}allowedModels:`,
      ...MODEL_ROUTES.flatMap((route) => [
        `${indent}  - provider: ${route.provider}`,
        `${indent}    model: ${route.model}`,
      ]),
    );
    summaries.push(`+ allowedModels (${MODEL_ROUTES.length} маршрута)`);
  } else {
    const keyIndent = indentOf(block[keyIndex]);
    const value = block[keyIndex].replace(/^\s+allowedModels:\s*/, "").trim();
    const inlineEmpty = value === "" || value === "null" || value === "~" || value === "[]";
    // Пустой — только если под ключом нет ни одного элемента списка (иначе `allowedModels:`
    // с блочным списком — не пустой, в него нужно дописывать маршруты).
    const hasItems = block
      .slice(keyIndex + 1)
      .some((line) => line.trim() !== "" && !line.trim().startsWith("#")
        && indentOf(line) > keyIndent);
    const empty = inlineEmpty && !hasItems;

    if (empty) {
      // `allowedModels:` / `allowedModels: null` / `allowedModels: []` — пишем список целиком.
      block.splice(
        keyIndex,
        1,
        `${" ".repeat(keyIndent)}allowedModels:`,
        ...MODEL_ROUTES.flatMap((route) => [
          `${" ".repeat(keyIndent + 2)}- provider: ${route.provider}`,
          `${" ".repeat(keyIndent + 4)}model: ${route.model}`,
        ]),
      );
      summaries.push(`allowedModels: заполнен (${MODEL_ROUTES.length} маршрута)`);
    } else {
      const providerIndices = block
        .map((line, index) => (/^\s+-\s+provider:\s*\S+\s*$/.test(line) ? index : -1))
        .filter((index) => index >= 0 && index > keyIndex);
      if (providerIndices.length === 0) {
        return {
          text,
          summaries,
          unresolved: true,
          reason: `${MODEL_ENTRY_ID}: не удалось разобрать allowedModels — добавь маршруты вручную`,
        };
      }
      const itemIndent = indentOf(block[providerIndices[0]]);
      const modelIndices = block
        .map((line, index) => (/^\s{2,}model:\s*\S+\s*$/.test(line) ? index : -1))
        .filter((index) => index >= 0 && index > keyIndex);
      const insertAt = (modelIndices.length > 0
        ? modelIndices[modelIndices.length - 1]
        : providerIndices[providerIndices.length - 1]) + 1;
      block.splice(
        insertAt,
        0,
        ...missing.flatMap((route) => [
          `${" ".repeat(itemIndent)}- provider: ${route.provider}`,
          `${" ".repeat(itemIndent + 2)}model: ${route.model}`,
        ]),
      );
      summaries.push(`allowedModels: + ${missing.map((route) => route.model).join(", ")}`);
    }
  }

  const next = [...lines];
  next.splice(entry.start, block.length, ...block);
  return {
    text: normalizeTail(next.join("\n")),
    summaries,
    unresolved: false,
  };
}

if (modelRoutes) {
  if (existsSync(patchPath)) {
    const before = readFileSync(patchPath, "utf8");
    const result = ensureModelRoutes(before);
    if (result.unresolved) {
      unresolved.push(result.reason);
    }
    if (result.text !== before) {
      record(patchPath, result.text, result.summaries.join("; "));
    }
  } else {
    warn(`нет ${patchPath} — маршруты моделей не добавлены`);
  }
}

// --- отчёт ----------------------------------------------------------------

for (const reason of unresolved) console.error(`  error: ${reason}`);
if (unresolved.length > 0) {
  console.error("не удалось настроить маршруты моделей — профиль неполон");
  process.exit(1);
}

const changedFiles = [...pending.keys()];
const summaries = [...pending.values()]
  .flatMap((item) => item.summaries)
  .filter((summary) => summary.length > 0);
for (const summary of summaries) console.log(`  ${summary}`);
for (const message of warnings) console.error(`  warning: ${message}`);

if (pending.size === 0) {
  console.log(`профиль уже настроен: ${profileDir}`);
  process.exit(0);
}

if (checkOnly) {
  console.error(
    `профиль не настроен (${changedFiles.length} файл(а): ${changedFiles.map((file) =>
      file.split("/").pop()).join(", ")}) — запусти scripts/install_presets.sh`,
  );
  process.exit(1);
}
if (dryRun) {
  console.log("dry-run: изменения не применены");
  process.exit(0);
}

for (const [path, item] of pending) {
  if (item.after) writeFileSync(path, item.after, "utf8");
}
console.log(`профиль обновлён (${changedFiles.map((file) => file.split("/").pop()).join(", ")})`);
