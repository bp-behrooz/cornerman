/** Device identity from a PulseAudio/PipeWire source or sink name. */
export const audioDevice = (name: string) =>
    (name || "").replace(/^alsa_(?:input|output)\./, "").replace(/\.monitor$/, "");

const audioCard = (name: string) =>
    audioDevice(name).replace(/\.[^.]*__(?:source|sink)$/, "");

/**
 * Built-in mic + built-in speakers on the same card means the mic records the
 * game (PLAN §2.5). Headsets and USB devices do not count, even when they expose
 * both directions.
 */
export const echoRisk = (source: string, sink: string) => {
    const mic = audioCard(source);
    return !!mic && mic.startsWith("pci-") && mic === audioCard(sink);
};
