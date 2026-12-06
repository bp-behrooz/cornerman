// Hover-preview session for the QAM. The overlay component reads this store
// and tells the native renderer to draw that pty in a panel beside the QAM.
const KEY = "__cornermanPreviewSession";
const EVENT = "cornerman-preview-session";

export const previewSession = (): string | null =>
    ((globalThis as any)[KEY] as string | null) || null;

export const setPreviewSession = (name: string | null) => {
    (globalThis as any)[KEY] = name || null;
    window.dispatchEvent(new CustomEvent(EVENT, { detail: name || null }));
};
