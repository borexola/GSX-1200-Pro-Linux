# SPDX-License-Identifier: GPL-2.0-only
"""Colours and shapes, the same family as Screenshotter: purple whatever accent the desktop uses."""
from __future__ import annotations

from gi.repository import Gdk, Gtk

CSS = """
:root { --accent-bg-color: #7c5cff; --accent-fg-color: #ffffff; --accent-color: #6243e6; }
@media (prefers-color-scheme: dark) { :root { --accent-color: #a894ff; } }
/* grey text is too pale by default to read easily (3.2 : 1 in light; this gives 5 : 1) */
:root { --dim-opacity: 72%; }
@media (prefers-contrast: more) { :root { --dim-opacity: 90%; } }

.gsx-status { padding: 14px 18px; border-radius: 18px; background-color: alpha(currentColor, 0.055);
              border: 1px solid alpha(currentColor, 0.07); }
.gsx-badge { border-radius: 14px; min-width: 46px; min-height: 46px; color: #ffffff;
             background-image: linear-gradient(145deg, #8f74ff, #4a2fc0); }
.attention .gsx-badge { background-image: linear-gradient(145deg, #ff4d63, #b3142a); }
.gsx-title { font-weight: 700; font-size: 1.06em; }

/* the number on the amp */
.gsx-display { min-width: 78px; min-height: 58px; border-radius: 14px; background-color: #17122b; color: #ffffff;
               border: 1px solid alpha(#ffffff, 0.12); font-size: 24pt; font-weight: 800;
               font-feature-settings: "tnum"; }
.gsx-display.plain { background-color: alpha(currentColor, 0.055); color: inherit; border-color: transparent;
                     font-size: 17pt; padding: 0 8px; }
.gsx-percent { min-width: 44px; font-weight: 700; font-feature-settings: "tnum"; }
.gsx-muted scale highlight { background-color: alpha(currentColor, 0.36); }

toggle-group.gsx-choices { padding: 3px; border-radius: 13px; background-color: alpha(currentColor, 0.07); }
toggle-group.gsx-choices > toggle { border-radius: 10px; padding: 5px 14px; font-weight: 700; }
toggle-group.gsx-choices > toggle:checked { background-color: #7757fa; color: #ffffff; }
toggle-group.gsx-choices > toggle:focus-visible { outline: 2px solid var(--window-fg-color); outline-offset: 2px; }
.about .app-version { color: inherit; }

button.gsx-speaker { padding: 14px 6px; border-radius: 16px; background-color: alpha(currentColor, 0.055);
                     border: 1px solid alpha(currentColor, 0.07); box-shadow: none; font-weight: 700; }
button.gsx-speaker:hover { background-color: alpha(#7c5cff, 0.20); border-color: alpha(#7c5cff, 0.65); }
button.gsx-speaker.playing { background-color: #7757fa; color: #ffffff; }
"""


def load() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
