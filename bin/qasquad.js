#!/usr/bin/env node
"use strict";

// QA Squad installer. Thin wrapper around the `claude plugin` CLI.
// Zero dependencies; never builds shell command strings.

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const MARKETPLACE_SOURCE = "salexcarvalho/qasquad";
const MARKETPLACE_NAME = "salexcarvalho-claude-plugins";
const PLUGIN_NAME = "qa-squad";
const PLUGIN_ID = `${PLUGIN_NAME}@${MARKETPLACE_NAME}`;
const SCOPES = ["user", "project", "local"];

const pkg = require(path.join(__dirname, "..", "package.json"));

const HELP = `qasquad ${pkg.version}

Install the QA Squad plugin for Claude Code.

Usage:
  qasquad install [--scope user|project|local]
  qasquad uninstall [--scope user|project|local]
  qasquad install-extension [--dest DIR]
  qasquad --help
  qasquad --version

Commands:
  install     Add the ${MARKETPLACE_NAME} marketplace and install ${PLUGIN_NAME}
  uninstall   Uninstall ${PLUGIN_NAME} (the marketplace stays registered)
  install-extension
              Copy the session recorder extension to DIR (default: ~/.qa-squad/recorder-extension)
              and print the path to use with "Load unpacked" in chrome://extensions

Options:
  --scope     Installation scope (default: user)
  --dest      Target folder of install-extension
  -h, --help  Show this help
  -v, --version  Show the version

Requires the Claude Code CLI (\`claude\`) on your PATH.
`;

function manualInstructions(scope) {
  const lines = [
    "Run these commands inside a Claude Code session instead:",
    "",
    `  /plugin marketplace add ${MARKETPLACE_SOURCE}`,
    `  /plugin install ${PLUGIN_ID}`,
  ];
  if (scope && scope !== "user") {
    lines.push("", `Then choose the "${scope}" scope when prompted.`);
  }
  return lines.join("\n");
}

function claudeAvailable() {
  const res = spawnSync("claude", ["--version"], { stdio: "ignore" });
  return !res.error && res.status === 0;
}

function runClaude(args) {
  console.log(`$ claude ${args.join(" ")}`);
  const res = spawnSync("claude", args, { stdio: "inherit" });
  if (res.error) {
    console.error(`Failed to run claude: ${res.error.message}`);
    return 1;
  }
  return res.status === null ? 1 : res.status;
}

function parseScope(args) {
  let scope = "user";
  const rest = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === "--scope") {
      scope = args[++i];
    } else if (a.startsWith("--scope=")) {
      scope = a.slice("--scope=".length);
    } else {
      rest.push(a);
    }
  }
  if (!SCOPES.includes(scope)) {
    return { error: `Invalid --scope "${scope}". Use one of: ${SCOPES.join(", ")}.` };
  }
  if (rest.length > 0) {
    return { error: `Unknown argument: ${rest[0]}` };
  }
  return { scope };
}

function requireClaude(scope) {
  if (claudeAvailable()) return true;
  console.error("The Claude Code CLI (`claude`) was not found on your PATH.");
  console.error("Install it from https://code.claude.com and try again.\n");
  console.error(manualInstructions(scope));
  return false;
}

function install(args) {
  const parsed = parseScope(args);
  if (parsed.error) return fail(parsed.error);
  if (!requireClaude(parsed.scope)) return 1;

  let code = runClaude(["plugin", "marketplace", "add", MARKETPLACE_SOURCE, "--scope", parsed.scope]);
  if (code !== 0) {
    console.error("\nCould not add the marketplace.\n");
    console.error(manualInstructions(parsed.scope));
    return code;
  }
  code = runClaude(["plugin", "install", PLUGIN_ID, "--scope", parsed.scope]);
  if (code !== 0) {
    console.error("\nCould not install the plugin.\n");
    console.error(manualInstructions(parsed.scope));
    return code;
  }
  console.log(`\nQA Squad installed (scope: ${parsed.scope}). Start Claude Code and run /qa-squad:qa-status.`);
  return 0;
}

function uninstall(args) {
  const parsed = parseScope(args);
  if (parsed.error) return fail(parsed.error);
  if (!requireClaude(parsed.scope)) return 1;
  return runClaude(["plugin", "uninstall", PLUGIN_ID, "--scope", parsed.scope]);
}

const EXTENSION_DIR = path.join(__dirname, "..", "extension");
const DEFAULT_EXTENSION_DEST = path.join(os.homedir(), ".qa-squad", "recorder-extension");

function parseDest(args) {
  let dest = DEFAULT_EXTENSION_DEST;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--dest") {
      dest = args[++i];
    } else if (args[i].startsWith("--dest=")) {
      dest = args[i].slice("--dest=".length);
    } else {
      return { error: `Unknown argument: ${args[i]}` };
    }
  }
  return dest ? { dest: path.resolve(dest) } : { error: "--dest needs a folder" };
}

function installExtension(args) {
  const parsed = parseDest(args);
  if (parsed.error) return fail(parsed.error);
  if (!fs.existsSync(path.join(EXTENSION_DIR, "manifest.json"))) {
    console.error("The recorder extension is not part of this installation.");
    return 1;
  }
  fs.rmSync(parsed.dest, { recursive: true, force: true });
  fs.cpSync(EXTENSION_DIR, parsed.dest, {
    recursive: true,
    filter: (src) => path.basename(src) !== "tests",
  });
  console.log(`QA Squad recorder extension copied to:\n  ${parsed.dest}\n`);
  console.log("To load it: open chrome://extensions, enable Developer mode, choose Load unpacked");
  console.log("and select the folder above. Nothing is uploaded: sessions stay on your machine.");
  console.log("Then hand an exported qa-session-ID.zip to the plugin with /qa-squad:qa-from-recording.");
  return 0;
}

function fail(message) {
  console.error(`${message}\n`);
  console.error(HELP);
  return 2;
}

function main(argv) {
  const [cmd, ...rest] = argv;
  switch (cmd) {
    case undefined:
    case "-h":
    case "--help":
    case "help":
      console.log(HELP);
      return 0;
    case "-v":
    case "--version":
    case "version":
      console.log(pkg.version);
      return 0;
    case "install":
      return install(rest);
    case "uninstall":
      return uninstall(rest);
    case "install-extension":
      return installExtension(rest);
    default:
      return fail(`Unknown command: ${cmd}`);
  }
}

process.exitCode = main(process.argv.slice(2));
