import { definePlugin, routerHook } from "./decky";
import { CornermanOverlay } from "./pip";
import { CornermanSettings } from "./settings";

export default definePlugin(() => {
    routerHook.addGlobalComponent("Cornerman", CornermanOverlay);

    return {
        name: "Cornerman",
        content: <CornermanSettings />,
        onDismount() {
            routerHook.removeGlobalComponent("Cornerman");
        },
    };
});
