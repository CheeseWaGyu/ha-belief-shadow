// Bundle shim.mjs + the vendored @varco/client sources into dist/shim.mjs.
//
// @varco/client is NOT fetched from a registry: it is aliased to the vendored
// copy under ../../vendor/packages/client/src (see ../../vendor/VENDOR.md).
// The only registry dependencies are @noble/* (pinned in package.json to the
// versions the vendored client declares) and esbuild (build-time only).
import { build } from "esbuild";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const vendoredClient = join(here, "..", "..", "vendor", "packages", "client", "src", "index.ts");

await build({
  entryPoints: [join(here, "shim.mjs")],
  outfile: join(here, "dist", "shim.mjs"),
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node22",
  alias: { "@varco/client": vendoredClient },
  // The vendored sources live outside this package, so their @noble/*
  // imports cannot walk up to this package's node_modules on their own.
  nodePaths: [join(here, "node_modules")],
  logLevel: "info",
});
