/**
 * Gamepad-friendly QAM TextField wrapper for Steam Game Mode + Decky Loader.
 *
 * All text inputs in the Cornerman QAM MUST use `<QamTextField>` rather than
 * raw `@decky/ui`'s `<TextField>`. On Steam Deck / Big Picture Mode, Steam's
 * on-screen virtual keyboard sends `Enter` to the focused `<input>` without
 * advancing to the next control or dismissing the keyboard, forcing users to
 * hit `B` to close the keyboard, move down, and press `A` on the next field.
 *
 * `<QamTextField>` intercepts `Enter` in capture phase: if another visible
 * interactive control follows inside `[data-cornerman-root]`, focus moves to it
 * (through both Steam's `GamepadNavTree` so the focus ring/scroll follow, and
 * DOM `.focus()` so typing continues immediately if it is another text field).
 * If the next control is non-text (or there is none), the current input is
 * blurred and Steam's virtual keyboard is dismissed.
 */
import {
    GamepadButton,
    getGamepadNavigationTrees,
    Router,
    TextField,
} from "@decky/ui";
import { KeyboardEvent, useRef } from "react";

const NON_TEXT_INPUT_TYPES = new Set([
    "checkbox",
    "radio",
    "button",
    "submit",
    "reset",
    "range",
    "hidden",
    "file",
    "image",
    "color",
]);

const INTERACTIVE_SELECTOR = [
    'input:not([type="hidden"]):not(:disabled)',
    "textarea:not(:disabled)",
    "select:not(:disabled)",
    "button:not(:disabled)",
    '[role="button"]:not([aria-disabled="true"])',
    '[role="switch"]:not([aria-disabled="true"])',
    '[role="slider"]:not([aria-disabled="true"])',
    '[role="checkbox"]:not([aria-disabled="true"])',
].join(", ");

export interface QamTextFieldProps {
    label?: string;
    value?: string;
    onChange?: (e: any) => void;
    onKeyDown?: (e: KeyboardEvent<HTMLElement>) => void;
    onEnter?: () => void;
    mustBeNumeric?: boolean;
    bIsPassword?: boolean;
    placeholder?: string;
    disabled?: boolean;
    description?: string;
    enterKeyHint?: "enter" | "done" | "go" | "next" | "previous" | "search" | "send";
    [key: string]: any;
}

const isTextEntry = (el: HTMLElement): boolean => {
    if (el.tagName === "TEXTAREA") return true;
    if (el.tagName !== "INPUT") return false;
    const type = ((el as HTMLInputElement).type || "text").toLowerCase();
    return !NON_TEXT_INPUT_TYPES.has(type);
};

const isVisible = (el: HTMLElement): boolean =>
    el.isConnected
    && el.getClientRects().length > 0
    && getComputedStyle(el).visibility !== "hidden";

const findNextInteractive = (wrap: HTMLElement): HTMLElement | null => {
    const root = (wrap.closest("[data-cornerman-root]") as HTMLElement | null)
        ?? wrap.ownerDocument?.body ?? null;
    if (!root) return null;
    const candidates = root.querySelectorAll<HTMLElement>(INTERACTIVE_SELECTOR);
    for (const el of candidates) {
        if (wrap.contains(el)) continue;
        if ((wrap.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) === 0) {
            continue;
        }
        if (isVisible(el)) return el;
    }
    return null;
};

const findNavNodeFor = (el: HTMLElement, excludeContaining: HTMLElement): any => {
    let trees: any[] | null = null;
    try {
        trees = typeof getGamepadNavigationTrees === "function"
            ? getGamepadNavigationTrees() : null;
    } catch {
        return null;
    }
    if (!Array.isArray(trees) || !trees.length) return null;

    const qamTrees = trees.filter((t) => /quickaccess|qam/i.test(String(t?.id ?? "")));
    const pool = qamTrees.length ? qamTrees : trees;

    let best: any = null;
    let bestDepth = -1;
    const walk = (node: any, depth: number) => {
        if (!node || depth > 40) return;
        const nodeEl = (node.m_element ?? node.Element) as HTMLElement | undefined;
        if (nodeEl && typeof nodeEl.contains === "function"
                && (nodeEl === el || nodeEl.contains(el))
                && !nodeEl.contains(excludeContaining)
                && (typeof node.BTakeFocus === "function"
                    || typeof node.TakeFocus === "function")
                && depth > bestDepth) {
            best = node;
            bestDepth = depth;
        }
        for (const key of ["m_rgChildren", "m_children", "children"]) {
            const kids = node[key];
            if (Array.isArray(kids)) {
                for (const kid of kids) walk(kid, depth + 1);
            }
        }
    };

    try {
        for (const tree of pool) walk(tree?.m_Root ?? tree?.Root, 0);
    } catch {
        return best;
    }
    return best;
};

const takeNavFocus = (node: any): boolean => {
    try {
        if (typeof node?.BTakeFocus === "function") {
            node.BTakeFocus(0, GamepadButton.INVALID);
            return true;
        }
        if (typeof node?.TakeFocus === "function") {
            node.TakeFocus();
            return true;
        }
    } catch { /* older Steam build */ }
    return false;
};

const dismissVirtualKeyboard = (input: HTMLElement) => {
    try {
        const gpw: any = (Router as any)?.WindowStore?.GamepadUIMainWindowInstance;
        gpw?.VirtualKeyboardManager?.SetVirtualKeyboardHidden?.();
        gpw?.VirtualKeyboardManager?.HideVirtualKeyboard?.();
        const win: any = input.ownerDocument?.defaultView ?? globalThis;
        win?.SteamClient?.UI?.DismissVirtualKeyboard?.();
    } catch { /* unavailable outside Steam Game Mode */ }
};

export const advanceFocusFromTextField = (
    wrap: HTMLElement,
    currentInput: HTMLElement,
): HTMLElement | null => {
    const next = findNextInteractive(wrap);
    if (!next) {
        currentInput.blur();
        dismissVirtualKeyboard(currentInput);
        return null;
    }
    const navNode = findNavNodeFor(next, currentInput);
    if (isTextEntry(next)) {
        if (navNode) takeNavFocus(navNode);
        next.focus();
        try {
            const len = ((next as HTMLInputElement).value ?? "").length;
            (next as HTMLInputElement).setSelectionRange?.(len, len);
        } catch { /* numeric or selection-unsupported input */ }
        next.scrollIntoView?.({ block: "nearest" });
        queueMicrotask(() => {
            if (next.isConnected && next.ownerDocument?.activeElement !== next) {
                next.focus();
            }
        });
    } else {
        currentInput.blur();
        dismissVirtualKeyboard(currentInput);
        if (navNode) takeNavFocus(navNode);
        next.focus();
        next.scrollIntoView?.({ block: "nearest" });
    }
    return next;
};

export const QamTextField = ({
    onKeyDown,
    onEnter,
    enterKeyHint,
    ...rest
}: QamTextFieldProps) => {
    const wrapRef = useRef<HTMLDivElement | null>(null);

    const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
        onKeyDown?.(e);
        if (e.defaultPrevented || e.repeat || (e.nativeEvent as any)?.isComposing
                || e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) {
            return;
        }
        if (e.key !== "Enter" && e.keyCode !== 13) return;
        const target = e.target as HTMLElement | null;
        if (!target || !isTextEntry(target)) return;
        e.preventDefault();
        e.stopPropagation();
        if (onEnter) {
            onEnter();
        } else if (wrapRef.current) {
            advanceFocusFromTextField(wrapRef.current, target);
        }
    };

    return (
        <div
            ref={wrapRef}
            data-qam-textfield=""
            style={{ width: "100%" }}
            onKeyDownCapture={handleKeyDown}
        >
            <TextField enterKeyHint={enterKeyHint ?? "next"} {...rest} />
        </div>
    );
};
