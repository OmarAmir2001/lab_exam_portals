// After `vite build`: the kiosk must work with zero internet and stay small on lab PCs.
//   1. no reference to an external host in any built file (the CSP would block it anyway);
//   2. a size budget for the JavaScript and CSS (gzip), so a dependency cannot creep in unnoticed.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { gzipSync } from "node:zlib";

const out = resolve(import.meta.dirname, "..", "..", "master", "src", "master", "web", "kiosk");
const BUDGET_KB = { js: 110, css: 30 };
// Strings that look like URLs but are never fetched: SVG/XML namespaces and React's error docs.
const ALLOWED = [/^http:\/\/www\.w3\.org\//, /^https:\/\/react\.dev\/errors\//];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else yield path;
  }
}

let failed = false;
const sizes = { js: 0, css: 0 };
for (const file of files(out)) {
  if (!/\.(html|js|css|svg)$/.test(file)) continue;
  let text = readFileSync(file, "utf8");
  if (file.endsWith(".css")) text = text.replace(/\/\*[\s\S]*?\*\//g, ""); // licence banners
  for (const [url] of text.matchAll(/https?:\/\/[^\s"'`)<>]+/g)) {
    if (!ALLOWED.some((pattern) => pattern.test(url))) {
      console.error(`external reference in ${file.slice(out.length + 1)}: ${url}`);
      failed = true;
    }
  }
  const kind = file.endsWith(".js") ? "js" : file.endsWith(".css") ? "css" : null;
  if (kind) sizes[kind] += gzipSync(readFileSync(file)).length;
}
for (const kind of ["js", "css"]) {
  const kb = sizes[kind] / 1024;
  console.log(`kiosk ${kind}: ${kb.toFixed(1)} KB gzip (budget ${BUDGET_KB[kind]} KB)`);
  if (kb > BUDGET_KB[kind]) failed = true;
}
if (failed) process.exit(1);
