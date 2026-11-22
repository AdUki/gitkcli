"""Task: long work the main loop runs a slice at a time (`App.start_task`),
so the UI stays live and Esc can cancel it."""

from __future__ import annotations

import time
import typing

# How long one main-loop pass may spend on pending tasks before it goes back to
# the keyboard and the screen.
TASK_SLICE = 0.03

# The status-bar text of a pending search.
SEARCHING_MESSAGE = "Searching... (Esc to cancel)"


class Task:
    """Long work the main loop runs a slice at a time, so the UI stays live and
    Esc can cancel it. While a task is pending the status bar shows its
    `message`; start it with `App.start_task()`.

    `steps` is an iterator (typically a generator) that does a little work per
    `next()` and returns its result when exhausted (`return value` in a
    generator); `on_done(result)` then runs. With no `steps` the task is
    finished from outside by `finish()` - work a worker thread does, here
    tracked only so that it shows on the bar and Esc reaches `on_cancel`."""

    def __init__(
        self,
        steps: typing.Optional[typing.Iterator] = None,
        message: str = "Working...",
        on_done: typing.Optional[typing.Callable] = None,
        on_cancel: typing.Optional[typing.Callable] = None,
    ):
        self.steps = steps
        self.message = message
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.app = None  # set by App.start_task
        self.done = False
        self.shown = False  # outlived its first slice, so it was on the bar

    def run(self, deadline: float):
        """Advance until finished or `deadline` (time.monotonic()) passes."""
        if self.steps is None or self.done:
            return
        try:
            while time.monotonic() < deadline:
                next(self.steps)
        except StopIteration as stop:
            self.finish(stop.value)

    def finish(self, result=None):
        """The work is done: drop the task and run on_done(result)."""
        if self.done:
            return
        self._end()
        if self.on_done:
            self.on_done(result)

    def cancel(self):
        """The user abandoned the work (Esc): drop the task, run on_cancel()."""
        if self.done:
            return
        self.drop()
        if self.on_cancel:
            self.on_cancel()

    def drop(self):
        """End the task quietly, running neither on_done nor on_cancel: new
        work replaced it."""
        if self.done:
            return
        self._end()
        if self.steps is not None and hasattr(self.steps, "close"):
            self.steps.close()

    def _end(self):
        self.done = True
        if self.app is not None:
            self.app._task_ended(self)
