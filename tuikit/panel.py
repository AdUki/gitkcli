"""The panel deck: overlapping windows composited in z-order.

On most platforms this is curses.panel. On Windows it is a small stand-in
with the same calls, because windows-curses' update_panels() crashes the
interpreter (an access violation) as soon as any panel is shown - in every
release from 2.3.3 to 2.4.2.

The stand-in recomposes the whole deck each frame: every shown window is
touched and copied, bottom to top, over the base screen (which the caller
touches and copies first, see Screen.draw_visible_views). doupdate() only
sends the cells that actually changed, so that costs no terminal output.
"""

from __future__ import annotations

import sys
import typing

# Whether the stand-in is in use: the base screen must then be re-copied in
# full each frame, so what a hidden or moved window uncovered shows again.
EMULATED = sys.platform == "win32"

if not EMULATED:
    from curses.panel import new_panel, update_panels  # noqa: F401
else:
    # Shown panels, bottom first.
    _deck: typing.List["_Panel"] = []

    class _Panel:
        """The part of curses.panel's panel object tuikit uses. A new panel
        is shown on top, as with curses.panel."""

        def __init__(self, win):
            self._win = win
            _deck.append(self)

        def window(self):
            return self._win

        def hidden(self) -> bool:
            return self not in _deck

        def hide(self):
            if self in _deck:
                _deck.remove(self)

        def show(self):
            """Put on top of the deck (shown or not), as curses.panel does."""
            self.hide()
            _deck.append(self)

        def top(self):
            self.show()

        def bottom(self):
            self.hide()
            _deck.insert(0, self)

        def move(self, y: int, x: int):
            self._win.mvwin(y, x)

    def new_panel(win) -> _Panel:
        return _Panel(win)

    def update_panels():
        for panel in _deck:
            panel._win.touchwin()
            panel._win.noutrefresh()
