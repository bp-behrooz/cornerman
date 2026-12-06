"""Terminal color theme palette loaded from theme.json."""

import json
import os
import re

THEME_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "theme.json",
)


class ThemePalette:
    """Loads theme.json and formats OSC / palette color replies."""

    @staticmethod
    def load_theme(path=THEME_FILE):
        """[(fg, bg, cursor, ansi), ...] for dark then light, from theme.json."""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)

        def rgb(value):
            text = str(value).strip()
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
                raise ValueError(f"theme color must be #rrggbb: {value!r}")
            return tuple(int(text[i:i + 2], 16) for i in (1, 3, 5))

        def scheme(name):
            spec = data[name]
            ansi = tuple(rgb(color) for color in spec["ansi"])
            if len(ansi) != 16:
                raise ValueError(
                    f"theme {name}: expected 16 ANSI colors, got {len(ansi)}")
            return (rgb(spec["fg"]), rgb(spec["bg"]), rgb(spec["cursor"]), ansi)

        return scheme("dark"), scheme("light")

    @staticmethod
    def terminal_scheme(theme):
        """(fg, bg, cursor, ansi, dark) for a session's reported terminal scheme."""
        if str(theme or "").strip().lower() == "light":
            return (TERM_FG_LIGHT, TERM_BG_LIGHT, TERM_CURSOR_LIGHT,
                    TERM_ANSI_LIGHT, False)
        return TERM_FG, TERM_BG, TERM_CURSOR, TERM_ANSI, True

    @staticmethod
    def term_rgb(rgb):
        """xterm's OSC color syntax: rgb:RRRR/GGGG/BBBB (16-bit channels)."""
        r, g, b = rgb
        return f"rgb:{r:02x}{r:02x}/{g:02x}{g:02x}/{b:02x}{b:02x}"

    @staticmethod
    def term_palette(index, ansi=None):
        """ANSICOLOR index -> rgb tuple, matching native/src/term.rs `indexed`."""
        if ansi is None:
            ansi = TERM_ANSI
        if index < 16:
            return ansi[index]
        if index < 232:
            n = index - 16
            steps = (0, 95, 135, 175, 215, 255)
            return (steps[n // 36], steps[(n // 6) % 6], steps[n % 6])
        v = 8 + (index - 232) * 10
        return (v, v, v)


DARK_SCHEME, LIGHT_SCHEME = ThemePalette.load_theme()
TERM_FG, TERM_BG, TERM_CURSOR, TERM_ANSI = DARK_SCHEME
# The light scheme is only reported to the app and painted by the preview; the
# QAM chrome stays dark.
TERM_FG_LIGHT, TERM_BG_LIGHT, TERM_CURSOR_LIGHT, TERM_ANSI_LIGHT = LIGHT_SCHEME
