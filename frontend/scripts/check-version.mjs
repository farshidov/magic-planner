import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(frontendRoot, path), "utf8");
const readJson = (path) => JSON.parse(read(path));

const versionSource = read("src/version.ts");
const serviceWorker = read("public/sw.js");
const manifest = readJson("public/version.json");
const packageJson = readJson("package.json");
const packageLock = readJson("package-lock.json");

const appVersion = versionSource.match(/export const APP_VERSION = "([^"]+)"/)?.[1];
const swCache = versionSource.match(/export const SW_CACHE = "([^"]+)"/)?.[1];
const workerCache = serviceWorker.match(/^const CACHE = "([^"]+)"/m)?.[1];
const versions = {
  "src/version.ts APP_VERSION": appVersion,
  "public/version.json version": manifest.version,
  "package.json version": packageJson.version,
  "package-lock.json version": packageLock.version,
  "package-lock.json root package version": packageLock.packages?.[""]?.version,
};

const errors = [];
for (const [source, version] of Object.entries(versions)) {
  if (typeof version !== "string" || !/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(version)) {
    errors.push(`${source} is missing or is not a valid app version.`);
  }
}

const distinctVersions = new Set(Object.values(versions));
if (distinctVersions.size !== 1) {
  errors.push(`App versions do not match: ${Object.entries(versions).map(([key, value]) => `${key}=${value}`).join(", ")}`);
}

if (!swCache || !workerCache) {
  errors.push("Could not read SW_CACHE and CACHE declarations.");
} else if (swCache !== workerCache) {
  errors.push(`Service-worker cache names do not match: src/version.ts=${swCache}, public/sw.js=${workerCache}`);
} else if (!/^workgraph-v\d+$/.test(swCache)) {
  errors.push(`Service-worker cache name must use the workgraph-v<number> format: ${swCache}`);
}

// A successful HTTP response alone is insufficient: an SPA fallback can serve HTML.
const index = read("index.html");
const rootIcon = readFileSync(resolve(frontendRoot, "public/apple-touch-icon.png"));
for (const size of [120, 152, 167, 180]) {
  const link = index.match(new RegExp(`<link rel="apple-touch-icon" sizes="${size}x${size}" href="(/[^"?]+\\.png)"`));
  if (!link || !serviceWorker.includes(`"${link[1]}"`)) {
    errors.push(`Missing iOS icon link or offline copy for ${size}px.`);
    continue;
  }
  const png = readFileSync(resolve(frontendRoot, "public" + link[1]));
  if (png.length < 33 || png.toString("hex", 0, 8) !== "89504e470d0a1a0a"
      || png.readUInt32BE(16) !== size || png.readUInt32BE(20) !== size || png[25] !== 2) {
    errors.push(`${link[1]} must be a ${size}px square RGB PNG.`);
  }
  if (size === 180 && !png.equals(rootIcon)) errors.push("The default Apple touch icon is stale.");
}

if (errors.length) {
  console.error("PWA release version check failed:");
  for (const error of errors) console.error(`- ${error}`);
  process.exitCode = 1;
} else {
  console.log(`PWA release versions are consistent (${appVersion}; cache ${swCache}).`);
}
