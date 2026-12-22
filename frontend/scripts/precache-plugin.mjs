import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

/**
 * Writes the build's file list into dist/sw.js so the service worker can precache
 * the app shell. Because the list (and a build id derived from it) changes whenever
 * any hashed file changes, browsers see a new sw.js after every real release.
 *
 * Also stamps the app version so the page can ask a worker which release it serves.
 *
 * Precache JS, CSS and brand artwork. Cache fonts on demand so a stalled font
 * download cannot prevent activation of the new service worker.
 */
export function precacheManifest() {
  let files = [];
  let assetFiles = [];
  let outDir = "dist";
  let version = "dev";
  return {
    name: "workgraph-precache-manifest",
    apply: "build",
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir);
      // Every version source is checked equal by scripts/check-version.mjs before a build.
      version = JSON.parse(readFileSync(resolve(config.root, "package.json"), "utf8")).version;
    },
    generateBundle(_options, bundle) {
      files = Object.values(bundle)
        .map((entry) => entry.fileName)
        .filter((name) => /\.(js|css)$/.test(name)
          // The brand artwork in the header and sign-in screen, so it shows offline too.
          || /^assets\/magic-planner-[^/]+\.svg$/.test(name))
        .map((name) => `/${name}`)
        .sort();
      assetFiles = Object.values(bundle)
        .map((entry) => `/${entry.fileName}`)
        .filter((name) => name.startsWith("/assets/"))
        .sort();
    },
    closeBundle() {
      const swPath = resolve(outDir, "sw.js");
      const source = readFileSync(swPath, "utf8");
      const build = createHash("sha256").update(files.join("\n")).digest("hex").slice(0, 12);
      // SHA-256 of every hashed build file. The worker never stores or serves a copy that
      // does not match: a download cut off on a stalled route once stayed in the cache and
      // broke every later start ("Unexpected end of script"), even on a good connection.
      const hashes = Object.fromEntries(assetFiles.map((url) => [
        url, createHash("sha256").update(readFileSync(resolve(outDir, url.slice(1)))).digest("hex"),
      ]));
      const next = source
        .replace(/const PRECACHE = \[\];.*$/m, `const PRECACHE = ${JSON.stringify(files)};`)
        .replace(/const ASSET_SHA256 = \{\};.*$/m, `const ASSET_SHA256 = ${JSON.stringify(hashes)};`)
        .replace(/const BUILD = "dev";.*$/m, `const BUILD = "${build}";`)
        .replace(/const VERSION = "dev";.*$/m, `const VERSION = "${version}";`);
      if (!next.includes(`const BUILD = "${build}"`) || !next.includes(`const VERSION = "${version}"`) || next.includes("const PRECACHE = [];")
        || next.includes("const ASSET_SHA256 = {};") || files.some((url) => !hashes[url])) {
        throw new Error("precache-plugin: PRECACHE/ASSET_SHA256/BUILD/VERSION placeholders not found in sw.js");
      }
      writeFileSync(swPath, next);

      // The boot watchdog in index.html checks the files the page starts with, so it can
      // repair a cut-off copy in the browser's own cache (no service worker on iPhone Chrome).
      const htmlPath = resolve(outDir, "index.html");
      const html = readFileSync(htmlPath, "utf8");
      const startup = [...new Set(html.match(/\/assets\/[^"'\s>]+\.(?:js|css)/g) || [])];
      const bootHashes = Object.fromEntries(startup.map((url) => [url, hashes[url]]));
      const nextHtml = html.replace("const bootSha256 = {};", `const bootSha256 = ${JSON.stringify(bootHashes)};`);
      if (!startup.length || startup.some((url) => !hashes[url]) || nextHtml === html) {
        throw new Error("precache-plugin: could not write the boot file hashes into index.html");
      }
      writeFileSync(htmlPath, nextHtml);
    },
  };
}
