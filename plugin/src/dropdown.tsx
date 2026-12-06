/**
 * Remount-safe QAM Dropdown wrapper for Steam Game Mode + Decky Loader.
 *
 * All dropdowns in the Cornerman QAM MUST use `<QamDropdown>` rather than raw
 * `@decky/ui`'s `<Dropdown>`. Steam Game Mode has three interacting behaviors
 * that otherwise kick the user back to the main list or lose their selection:
 *
 * 1. Separate popup window steals QAM focus: opening a Steam dropdown opens a
 *    menu popup outside the Quick Access window. While it is open,
 *    `quickAccessWindow().document.hasFocus()` flips to `false` (and
 *    `__cornermanQam` becomes `false`), which looks indistinguishable from
 *    closing the QAM. A 300ms visibility poll that unconditionally calls
 *    `resetNavigation()` will dump the user back to `"main"` as soon as they
 *    pick an item.
 * 2. Decky remounts the QAM content on dropdown close: when a choice closes the
 *    popup (or cancels it), Decky can unmount and remount the plugin component.
 *    If focus/navigation memory is reset either during the popup or on mount,
 *    the user lands back on the main page instead of staying on their subpage.
 * 3. Async save race: when `onChange` persists a choice to the Python backend
 *    (theme, resolution, mic source), the remount can re-fetch `getConfig()`
 *    before the backend write settles, briefly rendering the old value.
 *
 * `<QamDropdown>` arms a module-level guard as soon as the control is
 * activated (pointer/keyboard or gamepad `vgp_onbuttondown`), shrinks it to a
 * short settle window on selection or when QAM focus returns, and caches
 * pending values by `persistKey` across remounts until the caller clears them.
 *
 * Do NOT pass `onMenuWillOpen` to `@decky/ui`'s `<Dropdown>`: Steam expects
 * that callback to invoke `showMenu()` itself, so passing a passive listener
 * there would stop the menu from opening.
 */
import { Dropdown, GamepadButton } from "@decky/ui";
import { useEffect, useRef, useState } from "react";

export const DROPDOWN_OPEN_MS = 30_000;
export const DROPDOWN_SETTLE_MS = 2_000;

let guardUntil = 0;
let sawFocusLoss = false;
const pendingValues = new Map<string, unknown>();
const pendingListeners = new Set<() => void>();
const emitPending = () => {
    for (const listener of pendingListeners) listener();
};

/** Arm the guard right as the user clicks/presses A on a QAM dropdown. */
export const markDropdownOpening = () => {
    sawFocusLoss = false;
    guardUntil = Math.max(guardUntil, Date.now() + DROPDOWN_OPEN_MS);
};

/** Keep the guard alive briefly after selection/close so remounts settle. */
export const markDropdownSettling = () => {
    sawFocusLoss = false;
    guardUntil = Date.now() + DROPDOWN_SETTLE_MS;
};

/** Track QAM focus loss while open and shrink the guard once focus returns. */
export const noteQamFocusForDropdown = (qamFocused: boolean) => {
    if (Date.now() >= guardUntil) {
        sawFocusLoss = false;
        return;
    }
    if (!qamFocused) {
        sawFocusLoss = true;
    } else if (sawFocusLoss) {
        markDropdownSettling();
    }
};

export const isDropdownGuardActive = (): boolean => Date.now() < guardUntil;

export const clearDropdownGuard = () => {
    guardUntil = 0;
    sawFocusLoss = false;
};

export const getPendingDropdown = <T,>(key: string): T | undefined =>
    pendingValues.get(key) as T | undefined;

export const hasPendingDropdown = (key: string): boolean =>
    pendingValues.has(key);

export const setPendingDropdown = (key: string, value: unknown) => {
    pendingValues.set(key, value);
    emitPending();
};

export const clearPendingDropdown = (key: string) => {
    if (pendingValues.delete(key)) emitPending();
};

export interface DropdownOption {
    label: string;
    data: any;
}

export interface QamDropdownProps {
    menuLabel?: string;
    rgOptions: DropdownOption[];
    selectedOption: any;
    onChange?: (option: DropdownOption) => void;
    /** Optional key for persisting the pending value across Decky remounts. */
    persistKey?: string;
    disabled?: boolean;
}

export const QamDropdown = ({
    menuLabel,
    rgOptions,
    selectedOption,
    onChange,
    persistKey,
    disabled,
}: QamDropdownProps) => {
    const wrapRef = useRef<HTMLDivElement | null>(null);
    const [, setPendingTick] = useState(0);

    useEffect(() => {
        if (!persistKey) return;
        const onPending = () => setPendingTick((n) => n + 1);
        pendingListeners.add(onPending);
        return () => { pendingListeners.delete(onPending); };
    }, [persistKey]);

    useEffect(() => {
        const el = wrapRef.current;
        if (!el || disabled) return;
        const onVgpButton = (event: any) => {
            const button = event?.detail?.button ?? event?.button;
            if (button === GamepadButton.OK) markDropdownOpening();
        };
        el.addEventListener("vgp_onbuttondown", onVgpButton, true);
        return () => el.removeEventListener("vgp_onbuttondown", onVgpButton, true);
    }, [disabled]);

    const effectiveSelected =
        persistKey && pendingValues.has(persistKey)
            ? pendingValues.get(persistKey)
            : selectedOption;

    const handleChange = (option: DropdownOption) => {
        markDropdownSettling();
        if (persistKey) setPendingDropdown(persistKey, option.data);
        onChange?.(option);
    };

    return (
        <div
            ref={wrapRef}
            style={{ width: "100%" }}
            onClickCapture={() => { if (!disabled) markDropdownOpening(); }}
            onMouseDownCapture={() => { if (!disabled) markDropdownOpening(); }}
            onKeyDownCapture={(e) => {
                if (!disabled && (e.key === "Enter" || e.key === " ")) markDropdownOpening();
            }}
        >
            <Dropdown
                menuLabel={menuLabel}
                rgOptions={rgOptions}
                selectedOption={effectiveSelected}
                disabled={disabled}
                onChange={handleChange}
            />
        </div>
    );
};
