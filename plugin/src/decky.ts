// Minimal Decky Loader bridge, same as Couch PiP. Talks to Decky's plugin API
// directly, so the plugin needs no @decky/api dependency at build time.
// Based on Couch PiP (BSD-3-Clause, CaraJean206 / Ross Squires).

const PLUGIN_NAME = "Cornerman";

declare global {
    interface Window {
        __DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit?: {
            connect: (version: number, pluginName: string) => any;
        };
    }
}

const api = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit!.connect(1, PLUGIN_NAME);

export const callable = <Args extends any[] = any[], Ret = any>(method: string) =>
    (...args: Args): Promise<Ret> => api.call(method, ...args);

export const routerHook = api.routerHook;
export const toaster = api.toaster;

export const definePlugin = <T,>(fn: () => T) => () => fn();
