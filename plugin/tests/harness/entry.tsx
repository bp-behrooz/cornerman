import { createRoot } from "react-dom/client";
import { CornermanOverlay } from "../../src/pip";
import { CornermanSettings } from "../../src/settings";

const root = createRoot(document.getElementById("root"));
root.render(<CornermanOverlay />);
window.__root = root;

let settings = createRoot(document.getElementById("settings"));
settings.render(<CornermanSettings />);
window.__settingsRoot = settings;
// Simulate Decky remounting the QAM content (e.g. when a dropdown closes).
window.__remountSettings = () => {
    settings.unmount();
    settings = createRoot(document.getElementById("settings"));
    settings.render(<CornermanSettings />);
    window.__settingsRoot = settings;
};
