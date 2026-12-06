// Bundles the real overlay component for the harness: React comes from the
// installed dev dependency (not SP_REACT) and @decky/ui is mocked.
import { build } from "esbuild";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));

await build({
    entryPoints: [path.join(here, "entry.tsx")],
    outfile: path.join(here, "out/bundle.js"),
    bundle: true,
    format: "iife",
    target: "chrome109",
    jsx: "automatic",
    alias: { "@decky/ui": path.join(here, "ui-mock.js") },
    define: { "process.env.NODE_ENV": '"production"', __BUILD_SHA__: '"test"' },
    logLevel: "error",
});
