#!/usr/bin/env node
/**
 * Build the dashboard and put it on the rack.
 *
 *     node scripts/deploy_rack.mjs                 # show the plan, transfer nothing
 *     node scripts/deploy_rack.mjs --deploy        # build, verify, then transfer
 *     node scripts/deploy_rack.mjs --skip-verify   # build without the test suite (see below)
 *
 * **Plan-only by default**, the same shape as `server_creds_share/scripts/deploy_rack.py`
 * and for the same reason: pushing to a production box is outward-facing, easy to do by
 * accident from the wrong directory, and this one overwrites a directory nginx serves.
 *
 * **It verifies before it builds.** `npm run verify` is token discipline, a typecheck, a
 * production build and the test suite; shipping a bundle whose tests were never run is
 * how a screen that cannot render reaches the box that answers partners. `--skip-verify`
 * exists for the case where the suite is already known green in this shell, and it says
 * so loudly in the plan.
 *
 * **It never touches the backends.** This writes one directory of static files. The API
 * services, their `.env`, their cron entries and the nginx config are all out of scope —
 * see the nginx section in README.md for the server block this expects to already exist.
 *
 * Connection details come from the same `.env` keys the Python deployer reads, so there
 * is one place to change the rack's address: RACK_HOST, RACK_PORT, RACK_USER,
 * RACK_DASHBOARD_DIR. On the rack today that last one is
 * `/home/sourya/redhat_api_automation/client/dist` -- the directory a plain
 * `python3 -m http.server 4173` serves, which is what nginx proxies
 * `/redhat-dashboard/` to. There is no separate web root and nothing to restart
 * afterwards: http.server reads from disk per request.
 *
 * **This needs key-based SSH.** `rsync -e ssh` cannot take a password
 * non-interactively and the rack is configured with RACK_PASSWORD, so until a key is
 * added the working path for this box is paramiko, the way
 * `server_creds_share/scripts/deploy_rack.py` does it. Verified 2026-09-18.
 */

import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const DIST = join(ROOT, "dist");

/** The base path nginx serves the dashboard under. Baked into every asset URL. */
const BASE_PATH = "/redhat-dashboard/";

function readEnv(file) {
  const path = join(ROOT, file);
  if (!existsSync(path)) return {};
  const out = {};
  for (const line of readFileSync(path, "utf8").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq === -1) continue;
    out[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
  }
  return out;
}

function walk(dir) {
  const found = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) found.push(...walk(full));
    else found.push(full);
  }
  return found;
}

function run(command, args) {
  execFileSync(command, args, { cwd: ROOT, stdio: "inherit" });
}

function main() {
  const argv = process.argv.slice(2);
  const deploy = argv.includes("--deploy");
  const skipVerify = argv.includes("--skip-verify");

  const env = { ...readEnv(".env"), ...process.env };
  const host = env.RACK_HOST ?? "";
  const port = env.RACK_PORT ?? "22";
  const user = env.RACK_USER ?? "";
  // Its own key, not RACK_DIR: that one is a Python package's deploy target, and
  // pointing a static-file sync at it would overwrite a running service.
  const remoteDir = env.RACK_DASHBOARD_DIR ?? "";

  const missing = Object.entries({ RACK_HOST: host, RACK_USER: user, RACK_DASHBOARD_DIR: remoteDir })
    .filter(([, value]) => !value)
    .map(([name]) => name);
  if (missing.length) {
    console.error(`cannot deploy: ${missing.join(", ")} not set in .env`);
    return 1;
  }

  console.log(`target        ${user}@${host}:${port}`);
  console.log(`remote dir    ${remoteDir}`);
  console.log(`base path     ${BASE_PATH}`);
  console.log(`verify        ${skipVerify ? "SKIPPED (--skip-verify)" : "npm run verify"}`);
  console.log(`backends      untouched — this ships static files and nothing else`);
  console.log();

  if (!deploy) {
    console.log("Plan only. Nothing was built and nothing was transferred.");
    console.log("Re-run with --deploy to go ahead.");
    return 0;
  }

  if (!skipVerify) {
    console.log("--- npm run verify ---");
    run("npm", ["run", "verify"]);
  }

  console.log("\n--- production build ---");
  // `.env.production` carries these too; set explicitly so a deploy does not depend on
  // a file that is easy to edit for a local experiment and easy to forget to put back.
  run("npx", ["vite", "build", "--mode", "production"]);

  const files = walk(DIST).map((path) => relative(DIST, path)).sort();
  const bytes = walk(DIST).reduce((sum, path) => sum + statSync(path).size, 0);
  console.log(`\nbuilt ${files.length} files (${(bytes / 1024).toFixed(0)} KiB)`);
  for (const file of files) console.log(`    ${file}`);

  console.log(`\n--- transfer to ${user}@${host}:${remoteDir} ---`);
  // `--delete` so a renamed hashed asset does not accumulate forever, and a trailing
  // slash on the source so the CONTENTS land in remoteDir rather than a dist/ inside it.
  run("rsync", [
    "-az",
    "--delete",
    "-e",
    `ssh -p ${port}`,
    `${DIST}/`,
    `${user}@${host}:${remoteDir}/`,
  ]);

  console.log("\nDone. nginx serves these directly; nothing needs restarting.");
  console.log("If assets 404, check the location block matches", BASE_PATH);
  return 0;
}

process.exit(main());
