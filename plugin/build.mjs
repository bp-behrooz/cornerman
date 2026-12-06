// Bundles src/index.tsx into dist/index.js the way @decky/rollup does:
// React, react-dom and @decky/ui come from globals Decky Loader provides inside
// Steam (SP_REACT / SP_REACTDOM / SP_JSX / DFL), everything else is bundled.
// Based on Couch PiP (BSD-3-Clause, CaraJean206 / Ross Squires).
import { build } from "esbuild";
import { readFileSync } from "fs";
import { execSync } from "child_process";

let sha = "dev";
try {
    sha = execSync("git rev-parse --short HEAD", { cwd: ".." }).toString().trim();
    // Ignore untracked files (screenshots, local notes): the build SHA should
    // describe the source that was built, not whatever is lying around.
    if (execSync("git status --porcelain --untracked-files=no",
                 { cwd: ".." }).toString().trim()) {
        sha += "-dirty";
    }
} catch { /* not a git checkout */ }

const { version } = JSON.parse(readFileSync("package.json", "utf8"));

const globals = {
    react: "SP_REACT",
    "react-dom": "SP_REACTDOM",
    "react/jsx-runtime": "SP_JSX",
    "@decky/ui": "DFL",
};

const deckyGlobals = {
    name: "decky-globals",
    setup(b) {
        const filter = new RegExp(`^(${Object.keys(globals).map((k) => k.replace(/[/@.-]/g, "\\$&")).join("|")})$`);
        b.onResolve({ filter }, (args) => ({ path: args.path, namespace: "decky-global" }));
        b.onLoad({ filter: /.*/, namespace: "decky-global" }, (args) => ({
            contents: `module.exports = window.${globals[args.path]};`,
            loader: "js",
        }));
    },
};

await build({
    entryPoints: ["src/index.tsx"],
    outfile: "dist/index.js",
    bundle: true,
    format: "esm",
    target: "chrome109",
    jsx: "automatic",
    minify: false,
    sourcemap: false,
    legalComments: "none",
    nodePaths: (process.env.NODE_PATH || "").split(":").filter(Boolean),
    plugins: [deckyGlobals],
    preserveSymlinks: true,
    define: {
        "process.env.NODE_ENV": '"production"',
        __VERSION__: JSON.stringify(version),
        __BUILD_SHA__: JSON.stringify(sha),
    },
    logLevel: "info",
});
