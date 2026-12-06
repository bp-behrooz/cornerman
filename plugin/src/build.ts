declare const __BUILD_SHA__: string;

export const BUILD = typeof __BUILD_SHA__ !== "undefined" ? __BUILD_SHA__ : "dev";
