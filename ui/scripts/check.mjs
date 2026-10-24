// Guard rails for the design system: no physical directions (RTL), no off-token colours.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

const root = resolve(import.meta.dirname, "..", "..");
const SOURCES = [
  "apps/distributor/src/distributor/web/templates",
  "apps/master/src/master/web/templates",
  "ui/src",
  "apps/kiosk/src",
];
const RULES = [
  [/(?<![\w-])(ml|mr|pl|pr|left|right|rounded-[lr]|border-[lr])-(\d|\[|px|auto|full|lg|md|sm|xs|xl)/, "physical direction: use ms/me/ps/pe/start/end"],
  [/(?<![\w-])text-(left|right)(?![\w-])/, "physical alignment: use text-start/text-end"],
  [/(bg|text|border)-\[#/, "arbitrary colour: add a token to ui/src/theme.css"],
  [/\son[a-z]+="/, "inline event handler: blocked by the CSP"],
  [/\sstyle="/, "inline style: blocked by the CSP"],
  [/\sstyle=\{/, "inline style: use a class (progress-N, tokens)"],
  [/(?<![\w-])(max-w|min-w|w|h|size)-(xs|sm|md|lg|xl)(?![\w-])/, "width clashes with the spacing tokens: use max-w-panel/max-w-form or a size"],
  [/dangerouslySetInnerHTML/, "raw HTML: question text is untrusted"],
  [/https?:\/\/(fonts\.|cdn|unpkg|cdnjs)/, "external asset: the labs are offline"],
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else if (/\.(html|css|js|tsx?)$/.test(name) && !/\/fonts\/|\.d\.ts$/.test(path)) yield path;
  }
}

let problems = 0;
for (const source of SOURCES) {
  for (const file of files(join(root, source))) {
    readFileSync(file, "utf8").split("\n").forEach((line, i) => {
      for (const [pattern, why] of RULES) {
        if (pattern.test(line)) {
          problems += 1;
          console.error(`${file.replace(root + "/", "")}:${i + 1}: ${why}\n    ${line.trim()}`);
        }
      }
    });
  }
}
if (problems) process.exit(1);
console.log("ui check: ok");
