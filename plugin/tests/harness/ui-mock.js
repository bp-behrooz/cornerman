// Stand-in for @decky/ui in the L4 harness: records every call the overlay
// makes so the test can assert on it (PLAN §6.4).
import { createElement as h, useEffect } from "react";

const calls = () => window.__calls;

const fakeBrowser = {
    SetVisible: (v) => calls().push(["SetVisible", v]),
    SetBounds: (x, y, w, h) => calls().push(["SetBounds", x, y, w, h]),
    LoadURL: (u) => calls().push(["LoadURL", u]),
};

export const Router = {
    CloseSideMenus: () => calls().push(["CloseSideMenus"]),
    WindowStore: {
        GamepadUIMainWindowInstance: {
            BrowserWindow: { innerWidth: 1280, innerHeight: 800, devicePixelRatio: 1.5 },
            CreateBrowserView: (name) => {
                calls().push(["CreateBrowserView", name]);
                return {
                    GetBrowser: () => fakeBrowser,
                    Destroy: () => calls().push(["Destroy"]),
                };
            },
        },
    },
};

// The real hook is a React hook; the mock just records the composition mode.
export const findModuleExport = () => (composition) => calls().push(["composition", composition]);
export const findModuleChild = () => undefined;
export const findClassByName = () => undefined;

// --- QAM panel components (src/settings.tsx) -------------------------------
export const PanelSection = ({ title, children }) =>
    h("div", { "data-panel": title }, h("div", null, title), children);
export const PanelSectionRow = ({ children }) => h("div", null, children);
export const getGamepadNavigationTrees = () => window.__navTrees || [];

export const GamepadButton = {
    INVALID: 0, OK: 1, CANCEL: 2, SECONDARY: 3, OPTIONS: 4,
    BUMPER_LEFT: 5, BUMPER_RIGHT: 6, TRIGGER_LEFT: 7, TRIGGER_RIGHT: 8,
    DIR_UP: 9, DIR_DOWN: 10, DIR_LEFT: 11, DIR_RIGHT: 12,
    SELECT: 13, START: 14,
    LSTICK_CLICK: 15, RSTICK_CLICK: 16,
    LSTICK_TOUCH: 17, RSTICK_TOUCH: 18,
    LPAD_TOUCH: 19, LPAD_CLICK: 20, RPAD_TOUCH: 21, RPAD_CLICK: 22,
    REAR_LEFT_UPPER: 23, REAR_LEFT_LOWER: 24,
    REAR_RIGHT_UPPER: 25, REAR_RIGHT_LOWER: 26,
};
export const Focusable = ({ children, onSecondaryButton, onOptionsButton,
                            onOKButton, onCancelButton, onButtonDown,
                            onButtonUp, onBlur, onFocus, onGamepadFocus,
                            onGamepadBlur, actionDescriptionMap }) => {
    const handlers = { onSecondaryButton, onOptionsButton, onOKButton,
                       onCancelButton, onButtonDown, onButtonUp, onBlur,
                       onFocus, onGamepadFocus, onGamepadBlur,
                       actionDescriptionMap };
    if (onCancelButton) window.__focusable = handlers;
    const name = children?.props?.["data-agent"];
    if (name) {
        window.__focusables = { ...(window.__focusables || {}), [name]: handlers };
    } else if (onBlur || onGamepadBlur) {
        window.__listFocusable = handlers;
    }
    useEffect(() => () => {
        if (name && window.__focusables) {
            delete window.__focusables[name];
        }
    }, [name]);
    return h("div", { "data-focusable": true }, children);
};
export const toaster = { toast: (x) => calls().push(["toast", x]) };

export const ButtonItem = ({ onClick, disabled, children }) =>
    h("button", { onClick, disabled }, children);
export const Button = ({ onClick, disabled, children, style }) =>
    h("button", { onClick, disabled, style }, children);
export const TextField = ({ label, value, onChange, onKeyDown, enterKeyHint, disabled, bIsPassword }) =>
    h("input", {
        "aria-label": label,
        value,
        onChange,
        onKeyDown,
        enterKeyHint,
        disabled,
        type: bIsPassword ? "password" : undefined,
    });
export const ToggleField = ({ label, checked, disabled, onChange }) =>
    h("label", null, label,
      h("input", {
        type: "checkbox", "aria-label": label, checked: !!checked, disabled,
        onChange: (e) => onChange?.(e.target.checked),
      }));
export const SliderField = ({ label, value, min, max, step, valueSuffix, onChange }) =>
    h("label", null, `${label}: ${value}${valueSuffix ?? ""}`,
      h("input", {
        type: "range", "aria-label": label, value, min, max, step,
        onChange: (e) => onChange?.(Number(e.target.value)),
      }));
export const Dropdown = ({ menuLabel, rgOptions, selectedOption, onChange }) =>
    h("select", {
      "aria-label": menuLabel, value: selectedOption,
      onChange: (e) => onChange?.({ data: e.target.value }),
    }, rgOptions.map((o) => h("option", { key: o.data, value: o.data }, o.label)));
