#!/usr/bin/env node
/**
 * Token discipline.
 *
 * Every colour, radius, shadow and spacing value is a token from
 * design/eko-factory.css. A literal hex or rgb() in a component file is a bug — it
 * will be wrong in one of the two themes, and nobody will notice until somebody
 * opens the board on the second monitor at night.
 *
 * This walks src/ and fails on any literal colour. design/ is the one place they
 * are allowed, because that is where the tokens are defined.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { extname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SCAN_DIRS = ["src"];
// .svg is here because an icon or a hatching pattern shipped as an asset carries its
// hex straight past a checker that only reads stylesheets and components.
const EXTENSIONS = new Set([".css", ".ts", ".tsx", ".svg"]);
const SKIP_FILES = new Set([
  "schema.provision.d.ts",
  "schema.reply3.d.ts",
]);

// #abc / #aabbcc / #aabbccdd, and rgb()/rgba()/hsl()/hsla().
const HEX = /#[0-9a-fA-F]{3,8}\b/g;
// oklch/lab/lch/color() are the modern spellings of the same mistake. `color-mix()` is
// deliberately NOT caught: it is the sanctioned way to derive a translucent or blended
// value from a token, and `\s*\(` will not match across the `-mix` that follows.
const FUNCTIONAL = /\b(?:rgba?|hsla?|oklch|oklab|lab|lch|color)\s*\(/g;

// Named CSS colours pass every pattern above and are wrong in one theme by
// construction: `background: white` is a light-theme assumption written into a
// component. `transparent` and `currentColor` are absent on purpose — both are
// relative to something already chosen, so neither pins a value.
//
// Only lines that set something colour-shaped are considered, and the lookarounds are
// `[\w-]` rather than `\b` because `-` is not a word character: `\bwhite\b` would fire
// on `--inverse-white`, which is a token name, not a literal.
const COLOUR_PROPERTY = /\b(?:color|background|border|outline|fill|stroke|shadow)/;
const NAMED =
  /(?<![\w-])(?:white|black|gray|grey|silver|red|green|orange|blue|yellow|purple|pink|brown|cyan|magenta|teal|navy|olive|maroon|lime|aqua|fuchsia)(?![\w-])/g;

function walk(dir, found = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      walk(full, found);
    } else if (EXTENSIONS.has(extname(entry)) && !SKIP_FILES.has(entry)) {
      found.push(full);
    }
  }
  return found;
}

const offences = [];

for (const scanDir of SCAN_DIRS) {
  for (const file of walk(join(ROOT, scanDir))) {
    const lines = readFileSync(file, "utf8").split("\n");
    lines.forEach((line, index) => {
      const patterns = COLOUR_PROPERTY.test(line) ? [HEX, FUNCTIONAL, NAMED] : [HEX, FUNCTIONAL];
      for (const pattern of patterns) {
        pattern.lastIndex = 0;
        let match;
        while ((match = pattern.exec(line)) !== null) {
          offences.push({
            file: relative(ROOT, file),
            line: index + 1,
            text: match[0],
            source: line.trim(),
          });
        }
      }
    });
  }
}

if (offences.length > 0) {
  console.error(`Literal colour values found outside design/ (${offences.length}):\n`);
  for (const offence of offences) {
    console.error(`  ${offence.file}:${offence.line}  ${offence.text}`);
    console.error(`    ${offence.source}`);
  }
  console.error("\nUse a token from design/eko-factory.css instead.");
  process.exit(1);
}

console.log("Token discipline: no literal colour values outside design/.");
