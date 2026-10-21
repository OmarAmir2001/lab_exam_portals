// Build the Momtahan design system for every server-rendered app:
//   1. copy the self-hosted font files next to each compiled stylesheet;
//   2. build a local SVG sprite with only the icons listed in icons.txt;
//   3. compile Tailwind 4 per app (minified).
// Outputs are gitignored build artefacts: run `npm run build` after changing templates or tokens.
import { execFileSync, spawn } from "node:child_process";
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const ui = resolve(here, "..");
const root = resolve(ui, "..");
const require = createRequire(import.meta.url);
const watch = process.argv.includes("--watch");

const FONTS = [
  ["@fontsource-variable/geist", "geist-latin-wght-normal.woff2"],
  ["@fontsource-variable/inter", "inter-latin-wght-normal.woff2"],
  ["@fontsource-variable/inter", "inter-latin-ext-wght-normal.woff2"],
  ["@fontsource-variable/jetbrains-mono", "jetbrains-mono-latin-wght-normal.woff2"],
  ["@fontsource/ibm-plex-sans", "ibm-plex-sans-latin-400-normal.woff2"],
  ["@fontsource/ibm-plex-sans", "ibm-plex-sans-latin-500-normal.woff2"],
  ["@fontsource/ibm-plex-sans", "ibm-plex-sans-latin-600-normal.woff2"],
  ["@fontsource/ibm-plex-sans-arabic", "ibm-plex-sans-arabic-arabic-400-normal.woff2"],
  ["@fontsource/ibm-plex-sans-arabic", "ibm-plex-sans-arabic-arabic-500-normal.woff2"],
  ["@fontsource/ibm-plex-sans-arabic", "ibm-plex-sans-arabic-arabic-600-normal.woff2"],
];

const APPS = [
  { entry: "src/distributor.css", out: "apps/distributor/src/distributor/web/static/build" },
  { entry: "src/master-admin.css", out: "apps/master/src/master/web/static/build" },
];

function packageDir(name) {
  return dirname(require.resolve(`${name}/package.json`));
}

function copyFonts(target) {
  mkdirSync(target, { recursive: true });
  for (const [pkg, file] of FONTS) {
    copyFileSync(join(packageDir(pkg), "files", file), join(target, file));
  }
}

export function buildSprite() {
  const names = readFileSync(join(ui, "icons.txt"), "utf8")
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
  const base = join(packageDir("@material-symbols/svg-400"), "outlined");
  const symbols = names.map((name) => {
    const svg = readFileSync(join(base, `${name}.svg`), "utf8");
    const viewBox = svg.match(/viewBox="([^"]+)"/)[1];
    const inner = svg.replace(/^<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "");
    return `<symbol id="${name}" viewBox="${viewBox}">${inner}</symbol>`;
  });
  return `<svg xmlns="http://www.w3.org/2000/svg">${symbols.join("")}</svg>\n`;
}

function tailwind(entry, outFile, extra = []) {
  const cli = require.resolve("@tailwindcss/cli/package.json").replace("package.json", "dist/index.mjs");
  const args = [cli, "-i", join(ui, entry), "-o", outFile, ...extra];
  if (watch) return spawn(process.execPath, [...args, "--watch"], { stdio: "inherit" });
  execFileSync(process.execPath, [...args, "--minify"], { stdio: ["ignore", "ignore", "inherit"] });
}

const sprite = buildSprite();
copyFonts(join(ui, "src", "fonts")); // for the kiosk (Vite resolves url() next to fonts.css)
writeFileSync(join(ui, "src", "icons.svg"), sprite); // the kiosk imports the same sprite
for (const app of APPS) {
  const out = join(root, app.out);
  copyFonts(join(out, "fonts"));
  writeFileSync(join(out, "icons.svg"), sprite);
  tailwind(app.entry, join(out, "momtahan.css"));
  if (!watch) console.log(`built ${app.out}/momtahan.css`);
}
