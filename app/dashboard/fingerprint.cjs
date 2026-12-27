// Content hash of everything the built panel depends on. A ready-made build/ is used only when it was made from exactly these files.
//   node fingerprint.cjs          print the hash          node fingerprint.cjs --stamp DIR   write it into a finished build
const { createHash } = require("crypto"), fs = require("fs"), path = require("path");
const roots = ["index.html", "package.json", "package-lock.json", "vite.config.ts", "chakra.config.ts", "tsconfig.json", "public", "src"];
const skip = new Set([".DS_Store", "src/locales/en.json"]);        // en.json is copied from public/ by the build itself
const files = [];
const walk = (p) => {
  if (!fs.existsSync(p) || skip.has(p) || skip.has(path.basename(p)) || /\.(md|log)$/.test(p) || path.basename(p).startsWith("._")) return;
  if (fs.statSync(p).isDirectory()) fs.readdirSync(p).forEach((f) => walk(`${p}/${f}`));
  else files.push(p);
};
const i = process.argv.indexOf("--stamp"), dir = i > 0 && path.resolve(process.argv[i + 1]);
process.chdir(__dirname);
roots.forEach(walk);
const h = createHash("sha256");
files.sort().forEach((f) => h.update(f + "\0").update(createHash("sha256").update(fs.readFileSync(f)).digest()));
const sum = h.digest("hex");
if (dir) fs.writeFileSync(path.join(dir, ".source"), sum + "\n");
console.log(sum);
