"""Application entry point: argv parsing, curses bootstrap, and component
wiring.

`main()` takes gitkcli's own flags out of argv (help passthrough, --no-color);
everything else is `git log` arguments, for the log view (gitk.log_args). Then
`launch_curses()` creates the App, builds and wires every component, seeds them
from saved config, and runs tuikit's event loop (App.main_loop) until exit.
"""

import atexit
import curses
import subprocess
import sys
import typing

from tuikit import clipboard
from tuikit.dialogs import ConfirmDialog, ErrorDialog

from gitk.app import App
from gitk import askpass
from gitk.config import load_config
from gitk.dialogs import (
    AskpassDialogPopup,
    CommandDialogPopup,
    CommitDialogPopup,
    InitRepoDialogPopup,
    PreferencesDialogPopup,
    ShortcutsDialogPopup,
)
from gitk.jobs import Job
from gitk.ids import ID_CONFIRM_DIALOG, ID_ERROR_DIALOG
from gitk.keymap import Keymap
from gitk.log import Log
from gitk.screen import Screen
from gitk.split_layout import SPLIT_SIDE, SPLIT_STACKED
from gitk.views import ContextMenu, GitDiffView, GitLogView, GitRefsView


def launch_curses(stdscr, log_args: typing.List[str]):

    app = App()
    # Before anything runs git: its questions must reach the popup.
    if askpass.supported():
        app.askpass = askpass.AskpassServer()
        atexit.register(app.askpass.close)  # also on a crash

    app.screen = Screen(app, stdscr)
    app.log = Log(app)
    app.git_log = GitLogView(app, log_args)
    app.git_diff = GitDiffView(app)
    app.git_refs = GitRefsView(app)
    app.split.attach(app.git_log, app.git_diff)
    app.context_menu = ContextMenu(app)
    app.preferences = PreferencesDialogPopup(app)
    app.shortcuts = ShortcutsDialogPopup(app)
    app.command_dialog = CommandDialogPopup(app)
    app.confirm_dialog = ConfirmDialog(app, ID_CONFIRM_DIALOG)
    app.error_dialog = ErrorDialog(app, ID_ERROR_DIALOG)
    app.commit_dialog = CommitDialogPopup(app)
    app.askpass_dialog = AskpassDialogPopup(app)

    _cfg = load_config()
    app.git_log.show_commit_id = _cfg["git_log"]["show_commit_id"]
    app.git_log.show_commit_date = _cfg["git_log"]["show_commit_date"]
    app.git_log.show_commit_author = _cfg["git_log"]["show_commit_author"]
    app.git_log.set_pref_flags(_cfg["git_log"]["flags"])
    dot = _cfg["git_log"]["graph_dot"]
    # one narrow character, or the default: the lanes are laid out in columns
    if isinstance(dot, str) and len(dot) == 1 and dot.isprintable():
        app.git_log.graph_dot = dot
    app.git_diff.ignore_whitespace = _cfg["git_diff"]["ignore_whitespace"]
    app.log.view.autoscroll = _cfg["log"]["autoscroll"]
    app.split.default_view_mode = _cfg["view"]["default_mode"]
    if _cfg["clipboard"]["target"] in clipboard.TARGETS:
        app.clipboard_target = _cfg["clipboard"]["target"]
    app.keymap = Keymap(_cfg["keys"])

    app.log.info("Application started")

    def start_loading():
        app.git_refs.job.start_job()
        # Initial load via reload_commits so it shows the same Working bar as
        # a refresh (and probes the uncommitted pseudo-rows).
        app.git_log.reload_commits()

    no_repo = not_a_repository(app)
    if not no_repo:
        start_loading()

    if app.split.default_view_mode in (SPLIT_SIDE, SPLIT_STACKED):
        app.split.set_split_mode(app.split.default_view_mode)
    else:
        app.git_log.show()

    if no_repo:
        # Offer `git init` rather than failing every git command.
        InitRepoDialogPopup(app).ask(start_loading)

    app.main_loop()

    app.exit_program()

    app.log.info("Application ended")


def not_a_repository(app) -> bool:
    """Whether the app was started outside any git work tree. Only git's own
    "not a git repository" counts: another failure (git missing, an unsafe
    directory) is reported by the jobs as usual."""
    result = Job.run_job(app, ["git", "rev-parse", "--git-dir"])
    return result.returncode != 0 and "not a git repository" in result.stderr


def split_app_args(args: typing.List[str]):
    """gitkcli's own flags and the `git log` arguments in `args`. Ours are
    only looked for before a `--`: after it, everything is a path."""
    end = args.index("--") if "--" in args else len(args)
    ours = [a for a in args[:end] if a in ("-h", "--help", "--no-color")]
    log_args = [a for a in args[:end] if a not in ours] + args[end:]
    return ours, log_args


def main():
    ours, log_args = split_app_args(sys.argv[1:])

    # Help is git log's: gitkcli takes its arguments.
    if "-h" in ours:
        subprocess.run(["git", "log", "-h"])
        sys.exit(0)
    if "--help" in ours:
        subprocess.run(["git", "log", "--help"])
        sys.exit(0)
    if "--no-color" in ours:
        # Force the monochrome tier regardless of TERM (same effect as the
        # NO_COLOR env var). Not a git arg, so it never reaches `git log`.
        Screen.force_mono = True

    curses.wrapper(lambda stdscr: launch_curses(stdscr, log_args))


if __name__ == "__main__":
    main()
