"""Parent rewriting for a filtered --graph log.

git rewrites a commit's parents onto the shown commits only when a path limit
hides the ones between them (and only with --parents). A commit filter
(--author, --grep, -S/-G, --merges ...) hides commits without that: each shown
commit names its real parents, which are mostly not shown, so every commit
would start a lane of its own for a parent that never comes. gitk draws it so
too; this joins them instead, the way git does for a path limit: a shown
commit's parents become its nearest shown ancestors, through the hidden ones.

The ancestry comes from a second `git log`: the same walk without the filters
(LogArgs.walk). Both stream in the walk's order, the filtered log being a
subsequence of it, so the two are merged as they arrive: a walked commit is
shown when the filtered log has it, hidden once the filtered log has gone
past it. A shown commit is passed on (`add(id, parents)`) as soon as every
path down from it has reached a shown commit or ended, so rows appear while
both logs still stream; the last ones wait for the end of the walk (or of the
filtered log, past which nothing can be shown).
"""

from __future__ import annotations

import collections
import typing


class ParentRewriter:
    def __init__(self, add, on_complete=None):
        self._add = add  # add(id, parents): a shown commit, its parents rewritten
        self._on_complete = on_complete
        self._unmatched: typing.Dict[
            str, typing.List[str]
        ] = {}  # shown, not walked yet
        self._walk: typing.Deque = collections.deque()  # walked, shown-or-not undecided
        self._filtered_done = False
        self._walk_done = False
        self._shown: typing.Set[str] = set()  # shown commits the walk reached
        self._hidden: typing.Dict[str, typing.List[str]] = {}  # their parents
        # per shown commit still being resolved: the shown ancestors found so
        # far, the unwalked commits it waits on, the hidden commits crossed
        self._found: typing.Dict[str, typing.Dict[str, None]] = {}
        self._frontier: typing.Dict[str, typing.Set[str]] = {}
        self._visited: typing.Dict[str, typing.Set[str]] = {}
        self._waiters: typing.Dict[str, typing.Set[str]] = collections.defaultdict(set)
        self.complete = False

    # -- the two streams ----------------------------------------------------------

    def shown(self, id: str, parents: typing.List[str]):
        """A commit of the filtered log, with its real parents."""
        if self.complete:
            return
        self._unmatched[id] = parents
        self._advance()

    def walked(self, id: str, parents: typing.List[str]):
        """A commit of the unfiltered walk."""
        if self.complete:
            return
        self._walk.append((id, parents))
        self._advance()

    def filtered_done(self):
        self._filtered_done = True
        self._advance()

    def walk_done(self):
        self._walk_done = True
        self._advance()

    # -- merging ------------------------------------------------------------------

    def _advance(self):
        while self._walk and not self.complete:
            id, parents = self._walk[0]
            if id in self._unmatched:
                del self._unmatched[id]
                shown = True
            elif self._unmatched or self._filtered_done:
                shown = False  # the filtered log is past it
            else:
                break  # not known yet: wait for the filtered log
            self._walk.popleft()
            self._decide(id, parents, shown)
        self._finish_if_done()

    def _decide(self, id: str, parents: typing.List[str], shown: bool):
        if shown:
            self._shown.add(id)
            self._found[id] = {}
            self._frontier[id] = set()
            self._visited[id] = set()
            for p in parents:
                self._expand(id, p)
        else:
            self._hidden[id] = parents
        for s in self._waiters.pop(id, ()):
            self._frontier[s].discard(id)
            self._expand(s, id)
            self._emit_if_resolved(s)
        if shown:
            self._emit_if_resolved(id)

    def _expand(self, s: str, start: str):
        """Follow `start` down from shown commit `s` through hidden commits."""
        stack = [start]
        found, visited = self._found[s], self._visited[s]
        while stack:
            x = stack.pop()
            if x in self._shown:
                found[x] = None
            elif x in self._hidden:
                if x not in visited:
                    visited.add(x)
                    stack.extend(reversed(self._hidden[x]))
            else:
                self._frontier[s].add(x)
                self._waiters[x].add(s)

    def _emit_if_resolved(self, s: str):
        if s in self._frontier and not self._frontier[s]:
            self._emit(s)

    def _emit(self, s: str):
        for x in self._frontier.pop(s):
            waiting = self._waiters.get(x)
            if waiting is not None:
                waiting.discard(s)
                if not waiting:
                    del self._waiters[x]
        del self._visited[s]
        self._add(s, list(self._found.pop(s)))

    def _finish_if_done(self):
        """Once the filtered log is over and every shown commit was walked,
        nothing more can be shown: the commits still waiting have no shown
        ancestor down the paths left open."""
        if self.complete or not self._filtered_done:
            return
        if self._unmatched and not self._walk_done:
            return
        for id, parents in self._unmatched.items():
            self._add(id, parents)  # never walked: as git gave them
        self._unmatched.clear()
        for s in list(self._frontier):
            self._emit(s)
        self.complete = True
        self._hidden.clear()
        self._waiters.clear()
        if self._on_complete:
            self._on_complete()
