"""The `git log` arguments the log view was opened with, sorted by what they do.

gitkcli takes any `git log` argument on its command line (and in the
preferences' "git log flags"), but it runs git several different ways:

* the full load - every argument, plus our own output format;
* the incremental refresh (F5, after a commit / checkout ...) - only the new
  commits: the view's filters and paths, with its revisions narrowed to the
  tips that moved;
* a search - which commits the view walks (revisions, paths, the options that
  shape the walk) but none of its filters: those would combine with the
  search's own (`--grep` OR-s with `--grep`, `--invert-grep` inverts it, `-F`
  turns an `--author` regex literal, `--skip` skips matches ...). The search
  may find commits outside the view; only the loaded ones count as matches.

So the arguments are parsed once into options, revisions and paths, and each
of those runs builds its own command from them. An option this module does
not know is kept and passed to the full load and the refresh as it is: the
view supports whatever `git log` does.
"""

from __future__ import annotations

import re
import typing

# The view's line format (parsed by GitLogJob.process_line). It goes AFTER the
# user's options so it wins over their --oneline / --pretty / --format; -s
# silences any diff output they asked for (-p, --stat, -L ...) without changing
# which commits -G / -S / --diff-filter keep; and a signed history must not
# interleave gpg's report when log.showSignature is set in the git config.
LOG_FORMAT = ["--format=%H#%P#%ct#%aI#%an#%s", "-s", "--no-show-signature"]
# A search only needs the ids; the walk of a filtered graph the parents too.
SEARCH_FORMAT = ["--format=%H", "-s", "--no-show-signature"]
WALK_FORMAT = ["--format=%H %P", "-s", "--no-show-signature", "--parents"]

# Options whose value may also be the next argument (`--author Bob`), so that
# argument is neither a revision nor a path. Found by trying each one with
# git 2.43; options that only take a stuck value (`--pretty=x`, `-U3`) are not
# listed. Short ones also take a stuck value (`-n5`, `-Sfoo`).
_SEPARATE_VALUE = {
    "-n", "--max-count", "--skip", "--since", "--after", "--until", "--before",
    "--max-age", "--min-age", "--since-as-filter", "--author", "--committer",
    "--grep", "--grep-reflog", "--encoding", "--date", "-S", "-G", "-O", "-I",
    "-L", "--find-object", "--diff-filter", "--decorate-refs",
    "--decorate-refs-exclude", "--diff-merges", "--ignore-matching-lines",
    "--line-prefix", "--output", "--word-diff-regex", "--src-prefix",
    "--dst-prefix", "--rotate-to", "--skip-to", "--inter-hunk-context",
    "--anchored", "--ws-error-highlight", "--unified", "--color-moved-ws",
    "--diff-algorithm", "--output-indicator-new", "--output-indicator-old",
    "--output-indicator-context", "-l",
}  # fmt: skip
_SHORT_WITH_VALUE = {"-n", "-S", "-G", "-O", "-I", "-L", "-l"}

# Options that name commits (pseudo-revisions): they belong with the revisions,
# in order (`--exclude=x --all`, `--not a b`), and `git rev-parse` resolves the
# ones it knows to tips.
_REV_FLAGS = {
    "--all", "--not", "--reflog", "--alternate-refs", "--single-worktree",
    "--bisect", "--stdin", "--indexed-objects",
}  # fmt: skip
_REV_OPTIONAL = {"--branches", "--tags", "--remotes"}  # =<pattern> optional
_REV_VALUE = {"--glob", "--exclude", "--exclude-hidden"}  # need a value

# Options that would break the line parser (git draws --graph, -z ends the
# records with NUL, --log-size adds a line per commit, --show-signature adds
# gpg's, --line-prefix prefixes every line, --show-linear-break adds blank
# ones, --output writes the log into a file instead): never passed on. The
# view draws --graph itself.
_DROPPED = {
    "--graph", "-z", "--log-size", "--show-signature", "--line-prefix",
    "--show-linear-break", "--output",
}  # fmt: skip
# Options that make git rewrite each commit's parents onto the shown ones,
# which also decides which merges a --full-history path limit shows. Graph
# mode adds --parents itself; --children cannot go with it (and shows nothing
# in our format), so it is read as --parents.
_REWRITE_PARENTS = {"--parents", "--children"}

# Options whose result an incremental refresh (only the commits not reachable
# from the old tips) cannot reproduce: a count or skip over the whole history,
# a reversed order, a set that depends on both sides of a range or on the refs'
# decorations, a walk from fixed commits or along a reflog, one followed path
# or line range. The view reloads in full instead.
_FULL_RELOAD = {
    "-n", "--max-count", "--skip", "--reverse", "--cherry", "--cherry-pick",
    "--cherry-mark", "--left-only", "--right-only", "--boundary", "-L",
    "--follow", "--simplify-merges", "--simplify-by-decoration",
    "--ancestry-path", "-g", "--walk-reflogs", "--no-walk", "--do-walk",
}  # fmt: skip
_FULL_RELOAD_REVS = {"--reflog", "--alternate-refs", "--stdin", "--bisect"}
# Revision arguments that name commits themselves (git's "revision input"):
# without any, git log shows HEAD (--not and --exclude only modify the rest).
_REV_INPUTS = {
    "--all", "--branches", "--tags", "--remotes", "--glob", "--reflog",
    "--alternate-refs", "--bisect", "--stdin", "--indexed-objects",
}  # fmt: skip

# Options a search keeps: they decide which commits the view walks, not which
# of them it shows, so without them the search could miss a shown commit
# (--full-history, --ancestry-path, a diff of merges (-m ...) change which
# merges a path limit keeps) or walk far more than the view (--first-parent).
# Plus the lower date bound, pinned to a timestamp (see LogArgs.pinned): it
# stops the walk, so a "last week" view does not search the whole history.
_SEARCH_KEEPS = {
    "--first-parent", "--exclude-first-parent-only", "--full-history",
    "--sparse", "--dense", "--show-pulls", "--simplify-merges",
    "--simplify-by-decoration", "--ancestry-path", "--remove-empty", "-g",
    "--walk-reflogs", "--no-walk", "--do-walk", "--boundary", "--max-age",
    "-m", "-c", "--cc", "--dd", "--diff-merges", "--remerge-diff",
    "--no-diff-merges", "--combined-all-paths",
}  # fmt: skip

# Options that drop commits from the log without rewriting the parents of the
# ones shown (only a path limit does that), and those that cut the walk to a
# count: a --graph view with any of the first rewrites the parents itself
# (gitk.rewrite) from a walk without them (LogArgs.walk).
_COMMIT_FILTERS = {
    "--author", "--committer", "--grep", "--grep-reflog", "--invert-grep",
    "--all-match", "--merges", "--no-merges", "--min-parents", "--max-parents",
    "--no-min-parents", "--no-max-parents", "-S", "-G", "--find-object",
    "--diff-filter", "--since-as-filter", "--cherry", "--cherry-pick",
    "--left-only", "--right-only",
}  # fmt: skip
_COUNTS = {"-n", "--max-count", "--skip"}

_DATE_OPTIONS = {"--since", "--after", "--until", "--before"}
_COUNT = re.compile(r"-\d+$")  # -5: the last five commits
_SHA = re.compile(r"\^?[0-9a-f]{40}([0-9a-f]{24})?$")


class Option(typing.NamedTuple):
    name: str  # "--author", "-n" ("-5" is "-n" too)
    tokens: typing.Tuple[str, ...]  # as given: ("--author", "Bob") or ("-n5",)
    value: typing.Optional[str]


class Tips(typing.NamedTuple):
    """The view's revisions resolved to commits: the tips git walks from and
    the commits it excludes (^id)."""

    positive: typing.Tuple[str, ...]
    negative: typing.Tuple[str, ...]


def _option(args: typing.List[str], i: int) -> typing.Tuple[Option, int]:
    """The option at args[i] (with its separate value, if it takes one) and
    the index after it."""
    arg = args[i]
    if _COUNT.match(arg):
        return Option("-n", (arg,), arg[1:]), i + 1
    if arg.startswith("--"):
        name, eq, value = arg.partition("=")
        if eq:
            return Option(name, (arg,), value), i + 1
    else:
        name = arg[:2]
        if name in _SHORT_WITH_VALUE and len(arg) > 2:
            return Option(name, (arg,), arg[2:]), i + 1
        if name != arg:  # -abc: combined short flags, kept as they are
            return Option(arg, (arg,), None), i + 1
    if name in _SEPARATE_VALUE and i + 1 < len(args):
        return Option(name, (arg, args[i + 1]), args[i + 1]), i + 2
    return Option(name, (arg,), None), i + 1


def _is_rev_option(arg: str) -> bool:
    name = arg.partition("=")[0]
    return name in _REV_FLAGS or name in _REV_OPTIONAL or name in _REV_VALUE


class LogArgs:
    """`git log` arguments classified: `options` (in order), `revisions`
    (revision arguments and pseudo-revision options, in order) and `paths`
    (None without any). `explicit_paths`: the paths came after a `--`, so
    they need not exist (a positional path must, as in git). `graph`: --graph
    was given (the view draws it)."""

    def __init__(self):
        self.options: typing.List[Option] = []
        self.revisions: typing.List[str] = []
        self.paths: typing.Optional[typing.List[str]] = None
        self.explicit_paths = False
        self.graph = False
        self.rewrite_parents = False  # --parents / --children

    @classmethod
    def parse(cls, args: typing.Sequence[str], is_revision) -> "LogArgs":
        """Classify `args` the way `git log` would. `is_revision(arg)` says
        whether a positional argument names commits (`git rev-parse
        --revs-only`); the first one that does not starts the paths, as in
        git, which reads revisions first."""
        self = cls()
        args = list(args)
        i = 0
        positional_only = False
        while i < len(args):
            arg = args[i]
            if arg == "--":
                self._add_paths(args[i + 1 :], explicit=True)
                break
            if arg == "--end-of-options":
                positional_only = True
                i += 1
            elif arg.startswith("-") and arg != "-" and not positional_only:
                if _is_rev_option(arg):
                    name = arg.partition("=")[0]
                    if name in _REV_VALUE and "=" not in arg and i + 1 < len(args):
                        self.revisions.append(f"{arg}={args[i + 1]}")
                        i += 2
                        continue
                    self.revisions.append(arg)
                    i += 1
                    continue
                option, i = _option(args, i)
                if option.name == "--graph":
                    self.graph = True
                elif option.name in _REWRITE_PARENTS:
                    self.rewrite_parents = True
                elif option.name not in _DROPPED:
                    self.options.append(option)
            elif self.paths is None and is_revision(arg):
                self.revisions.append(arg)
                i += 1
            else:
                self._add_paths([arg])
                i += 1
        return self

    def _add_paths(self, paths, explicit=False):
        self.paths = (self.paths or []) + list(paths)
        self.explicit_paths = self.explicit_paths or explicit

    def merged(self, other: "LogArgs") -> "LogArgs":
        """These arguments followed by `other`'s (the preferences' flags
        after the command line's), each kind kept with its own kind: a path
        on the command line must not turn the flags' options into paths."""
        out = LogArgs()
        out.options = self.options + other.options
        out.revisions = list(self.revisions)
        if other.revisions and self.revisions.count("--not") % 2:
            out.revisions.append("--not")  # undo a dangling --not
        out.revisions += other.revisions
        if self.paths is not None or other.paths is not None:
            out.paths = (self.paths or []) + (other.paths or [])
        out.explicit_paths = self.explicit_paths or other.explicit_paths
        out.graph = self.graph or other.graph
        out.rewrite_parents = self.rewrite_parents or other.rewrite_parents
        return out

    # -- what the options say ---------------------------------------------------

    def has(self, *names: str) -> bool:
        return any(o.name in names for o in self.options)

    @property
    def first_parent(self) -> bool:
        return self.has("--first-parent")

    @property
    def date_order(self) -> bool:
        return self.has("--date-order")

    @property
    def reverse(self) -> bool:
        return self.has("--reverse")

    @property
    def filters_commits(self) -> bool:
        """Whether commits are dropped without their children's parents being
        rewritten onto the shown ones (see gitk.rewrite)."""
        return self.has(*_COMMIT_FILTERS)

    @property
    def rewrites_parents(self) -> bool:
        """Whether a --graph view must rewrite the parents itself (see
        gitk.rewrite): commits are filtered out - and not along a reflog,
        which lists commits rather than walking their ancestry."""
        return self.filters_commits and not self.has("-g", "--walk-reflogs")

    @property
    def incremental(self) -> bool:
        """Whether new commits can be added by loading only those not
        reachable from the old tips (otherwise the view reloads in full)."""
        return not self.has(*_FULL_RELOAD) and not any(
            r.partition("=")[0] in _FULL_RELOAD_REVS for r in self.revisions
        )

    # -- commands ---------------------------------------------------------------

    def _option_tokens(self, keep=None) -> typing.List[str]:
        return [
            t for o in self.options if keep is None or o.name in keep for t in o.tokens
        ]

    def _path_tokens(self, paths=None) -> typing.List[str]:
        paths = self.paths if paths is None else paths
        if not paths:
            return []
        return (["--"] if self.explicit_paths else []) + list(paths)

    def load(self, revisions=None, graph=False) -> typing.List[str]:
        """The `git log` arguments of the view (after `git log`): its own,
        on `revisions` instead of the view's when given (a refresh), in the
        view's line format. `graph`: the view lays out the graph, which needs
        each commit's parents as git rewrote them for a path-limited log."""
        revs = self.revisions if revisions is None else revisions
        return (
            self._option_tokens()
            + list(revs)
            + LOG_FORMAT
            + self._parents(graph)
            + self._path_tokens()
        )

    def _parents(self, graph: bool) -> typing.List[str]:
        """--parents: graph mode needs the rewritten parents."""
        return ["--parents"] if graph or self.rewrite_parents else []

    def walk(self) -> typing.List[str]:
        """The `git log` arguments of the view's walk without its commit
        filters or counts (after `git log`), printing each commit's id and
        parents: the ancestry gitk.rewrite rewrites the shown parents from.
        Its commits come in the view's order, the view's being a subsequence."""
        dropped = _COMMIT_FILTERS | _COUNTS
        options = [t for o in self.options if o.name not in dropped for t in o.tokens]
        return options + list(self.revisions) + WALK_FORMAT + self._path_tokens()

    def search(
        self, revisions, search_args, search_paths=None, graph=False
    ) -> typing.List[str]:
        """The `git log` arguments of a search over the view (after `git log`):
        the commits it walks from `revisions` with the options that shape that
        walk, `search_args`, and the search's own paths or else the view's.
        `graph`: the view was loaded in graph mode (with --parents)."""
        keep = set(_SEARCH_KEEPS)
        if search_paths is not None:
            paths = ["--"] + list(search_paths)
        else:
            paths = self._path_tokens()
            keep.add("--follow")  # it follows the view's one path
        return (
            self._option_tokens(keep)
            + list(revisions)
            + list(search_args)
            + SEARCH_FORMAT
            + self._parents(graph)
            + paths
        )

    # -- resolved through git ---------------------------------------------------

    def pinned(self, run_git) -> "LogArgs":
        """A copy with relative dates (`--since="2 weeks ago"`) turned into
        timestamps (`--max-age=...`) as `git rev-parse` reads them now, so a
        refresh or search later means the same commits as the load."""
        out = LogArgs()
        out.__dict__.update(self.__dict__)
        out.options = []
        for o in self.options:
            if o.name in _DATE_OPTIONS and o.value is not None:
                result = run_git(["git", "rev-parse", f"{o.name}={o.value}"])
                pinned = result.stdout.split() if result.returncode == 0 else []
                if len(pinned) == 1 and pinned[0].startswith("--m"):
                    name, _, value = pinned[0].partition("=")
                    o = Option(name, (pinned[0],), value)
            out.options.append(o)
        return out

    def resolve(self, run_git) -> typing.Optional[Tips]:
        """The view's revisions as commits (HEAD without any), or None when
        git cannot tell (a pseudo-revision `rev-parse` does not expand, such
        as --reflog; an unborn HEAD)."""
        revs = list(self.revisions)
        if not any(
            not r.startswith("-") or r.partition("=")[0] in _REV_INPUTS for r in revs
        ):
            # nothing names commits: git shows HEAD (as a positive revision)
            revs += ["--not"] * (revs.count("--not") % 2) + ["HEAD"]
        if any(r.partition("=")[0] in _FULL_RELOAD_REVS for r in revs):
            return None
        result = run_git(["git", "rev-parse"] + revs + ["--"])
        if result.returncode != 0:
            return None
        positive, negative = [], []
        for line in result.stdout.split():
            if line == "--":
                continue
            if not _SHA.match(line):
                return None
            if line.startswith("^"):
                negative.append(line[1:])
            else:
                positive.append(line)
        return Tips(tuple(dict.fromkeys(positive)), tuple(dict.fromkeys(negative)))
