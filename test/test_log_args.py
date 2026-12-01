"""Every `git log` option, through gitkcli's argument handling, against git.

gitkcli takes any `git log` argument and runs git several ways from it (the
full load, the incremental F5 refresh, searches, the --graph walk - see
gitk/log_args.py). This checks all of them for EVERY option the installed
git's `git-log` manual documents, in each of its forms (bare, `--opt=v`,
`--opt v`), alone and combined with revision / path arguments:

  1. the load shows exactly the commits plain `git log <args>` shows, and
     every line it prints parses as a row;
  2. a search walks every loaded commit (it may walk more: only loaded
     commits count as matches);
  3. an incremental refresh after new commits / moved refs loads exactly what
     a full reload would add;
  4. in --graph mode with commit filters, the rewritten parents are each
     commit's nearest shown ancestors (gitk.rewrite).

Why a test outside the golden-screen suite (see test_units.py): the oracle
is git itself, over ~1000 argument sets - no screen could show that each one
means the same commits as git does. It asserts behaviour (sets of commits),
not argv shapes, so refactoring gitk/log_args.py does not break it.

A new option in a future git's manual that takes a value fails
test_every_documented_option_has_a_sample until SAMPLES gives it one.

Run: pytest test/test_log_args.py   (or python3 test/test_log_args.py)
"""

import gzip
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from gitk.log_args import LogArgs  # noqa: E402
from gitk.rewrite import ParentRewriter  # noqa: E402

PRISTINE_REPO = os.path.join(HERE, "repo")
SHA = re.compile(r"[0-9a-f]{40}")
ROW = re.compile(r"[0-9a-f]{40}#[0-9a-f ]*#\d+#[^#]*#")

# A sample value for each documented option that needs one (or takes an
# optional one worth trying). The man page names the option; this says what
# to give it in the fixture repo.
SAMPLES = {
    "-L": "1,3:README.md",
    "-n": "5",
    "--max-count": "5",
    "--skip": "3",
    "--since": "2024-12-01",
    "--after": "2024-12-01",
    "--since-as-filter": "2024-12-01",
    "--until": "2024-12-20",
    "--before": "2024-12-20",
    "--author": "Bob",
    "--committer": "Dev",
    "--grep-reflog": "commit",
    "--grep": "Clarify",
    "--min-parents": "2",
    "--max-parents": "1",
    "--branches": "feature/*",
    "--tags": "v*",
    "--remotes": "origin",
    "--glob": "refs/heads/feature/*",
    "--exclude": "feature/*",
    "--exclude-hidden": "fetch",
    "--ancestry-path": "a77abfa",
    "--no-walk": "unsorted",
    "--pretty": "oneline",
    "--format": "%h %s",
    "--encoding": "UTF-8",
    "--expand-tabs": "4",
    "--notes": "commits",
    "--show-notes": "commits",
    "--date": "relative",
    "--show-linear-break": "==",
    "--diff-merges": "first-parent",
    "-U": "5",
    "--unified": "5",
    "--output": None,  # a scratch file, see _sample
    "--output-indicator-new": "+",
    "--output-indicator-old": "-",
    "--output-indicator-context": " ",
    "--anchored": "return",
    "--diff-algorithm": "patience",
    "--stat": "80",
    "-X": "lines",
    "--dirstat": "lines",
    "--dirstat-by-file": "10",
    "--submodule": "log",
    "--color": "always",
    "--color-moved": "zebra",
    "--color-moved-ws": "ignore-all-space",
    "--word-diff": "plain",
    "--word-diff-regex": ".",
    "--color-words": ".",
    "--ws-error-highlight": "all",
    "--abbrev": "10",
    "-B": "50%",
    "--break-rewrites": "50%",
    "-M": "50%",
    "--find-renames": "50%",
    "-C": "50%",
    "--find-copies": "50%",
    "-l": "100",
    "--diff-filter": "AM",
    "-S": "return",
    "-G": "return",
    "--find-object": "a77abfaea5eb0f6086db03df476147af080f74d7",
    "-O": "/dev/null",
    "--skip-to": "README.md",
    "--rotate-to": "README.md",
    "--relative": "src",
    "-I": "return",
    "--ignore-matching-lines": "return",
    "--inter-hunk-context": "3",
    "--ignore-submodules": "all",
    "--src-prefix": "x/",
    "--dst-prefix": "y/",
    "--line-prefix": "> ",
    "--decorate": "short",
    "--decorate-refs": "refs/heads/*",
    "--decorate-refs-exclude": "refs/tags/*",
}
# Options git only takes alongside another one.
NEEDS = {"--grep-reflog": ["-g"], "--cumulative": ["--dirstat"]}
# Options that need a state the fixture is not in (an ongoing merge).
UNSUPPORTED_HERE = {"--merge"}
# gitkcli's own flags with the same name (main.split_app_args): they never
# reach git.
APP_FLAGS = {"-h", "--help", "--no-color"}

# Argument kinds an option is combined with.
CONTEXTS = [
    [],
    ["--all", "--", "README.md", "src"],
    ["master..ahead/experimental"],
]


def _man_page():
    path = subprocess.run(
        ["man", "-w", "git-log"], capture_output=True, text=True
    ).stdout.strip()
    if not path:
        return ""
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", errors="replace") as f:
        return f.read()


def documented_options():
    """(name, value) for every option form the git-log manual lists, value
    being "required", "optional" or None. From the roff source: each option
    entry is a `.PP` line followed by its term line(s)."""
    out = {}
    terms = re.findall(r"^\.PP\n((?:\\-.*\n)+)", _man_page(), re.M)
    for block in terms:
        for line in block.splitlines():
            line = re.sub(r"\\f[BIRP]|\\&|\\\(lq|\\\(rq", "", line)
            line = line.replace("\\-", "-")
            for alt in re.split(r",\s+", line):
                alt = alt.strip()
                m = re.match(r"(--?)(\[no-\])?([A-Za-z0-9][\w-]*)?(.*)", alt)
                if not m or not alt.startswith("-"):
                    continue
                dash, no, name, rest = m.groups()
                if name is None:  # -<number>
                    out["-<number>"] = None
                    continue
                if " " in rest.strip() and not rest.startswith(" <"):
                    rest = ""  # prose ("--full-history without parent rewriting")
                if dash == "-" and len(name) > 1:  # -L<start>..., -n <number>
                    name, rest = name[0], name[1:] + rest
                if rest.startswith("[") or (dash == "-" and rest.startswith("[")):
                    value = "optional"
                elif rest.strip().startswith(("=", "<", "{")) or (dash == "-" and rest):
                    value = "required"
                else:
                    value = None
                for full in [dash + name] + ([dash + "no-" + name] if no else []):
                    if full not in out or value == "required":
                        out[full] = value
    return out


OPTIONS = documented_options()


def _sample(name, tmp):
    if name == "--output":
        return os.path.join(tmp, "output.txt")
    return SAMPLES.get(name)


def option_forms(name, value, tmp):
    """The argv forms an option is tried in."""
    if name == "-<number>":
        return [["-5"]]
    extra = NEEDS.get(name, [])
    sample = _sample(name, tmp)
    forms = []
    if value in (None, "optional"):
        forms.append([name])
    if value is not None and sample is not None:
        stuck = name + sample if len(name) == 2 else f"{name}={sample}"
        forms += [[stuck], [name, sample]]
    return [extra + f for f in forms]


# -- git ---------------------------------------------------------------------


def git(repo, args, **kw):
    return subprocess.run(
        ["git"] + args,
        cwd=repo,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=_ENV,
        timeout=60,
        **kw,
    )


_ENV = {
    **os.environ,
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test Runner",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "Test Runner",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_AUTHOR_DATE": "2025-03-01T12:00:00",
    "GIT_COMMITTER_DATE": "2025-03-01T12:00:00",
}


def runner(repo):
    def run(args):
        return git(repo, args[1:])

    return run


def parse(repo, argv):
    def is_revision(arg):
        r = git(repo, ["rev-parse", "--revs-only", arg])
        return r.returncode == 0 and bool(r.stdout.strip())

    return LogArgs.parse(argv, is_revision).pinned(runner(repo))


def raw_set(repo, argv, tmp, graph=False):
    """The commits plain `git log <argv>` shows (or None: git refuses). In
    graph mode git rewrites the parents (as `git log --graph` does), which
    can change which merges a path limit shows: compare with --parents."""
    out = os.path.join(tmp, "output.txt")
    if os.path.exists(out):
        os.remove(out)
    # a marker before each id finds them in any output: --graph art, -z, ...
    extra = ["--format=%x01%H"] + (["--parents"] if graph else [])
    r = git(repo, ["log"] + _before_paths(argv, extra))
    if r.returncode != 0:
        return None
    text = r.stdout
    if os.path.exists(out):
        with open(out) as f:
            text += f.read()
    return set(re.findall(r"\x01([0-9a-f]{40})", text))


def _before_paths(argv, extra):
    if "--" in argv:
        i = argv.index("--")
        return argv[:i] + extra + argv[i:]
    return argv + extra


def load(repo, la, revisions=None, graph=False):
    r = git(repo, ["log"] + la.load(revisions, graph=graph))
    lines = r.stdout.splitlines()
    return r, lines


# -- the fixture: the repo before and after some new history ------------------

# Varied new history: commits by different authors to different paths, a
# commit on another branch, a merge, a remote branch and a tag moving.
CHANGES = [
    "echo a >> README.md && GIT_AUTHOR_NAME='Bob Brown' git commit -qam 'Bob: Clarify readme'",
    "echo b >> LICENSE && GIT_AUTHOR_NAME='Carol Chen' git commit -qam 'Polish license'",
    "git checkout -q feature/dark-mode && echo 'return 1' > src/dark_new.py"
    " && git add src/dark_new.py && GIT_AUTHOR_NAME='Eve Evans'"
    " git commit -qm 'Dark: return value' && git checkout -q master",
    "git merge -q --no-ff -m 'Merge dark' feature/dark-mode",
    "git update-ref refs/remotes/origin/master HEAD~1",
    "git tag -f v1.0.0 HEAD~2",
]


@pytest.fixture(scope="module")
def repos():
    if not os.path.exists(PRISTINE_REPO):
        subprocess.run(["bash", os.path.join(HERE, "create_test_repo.sh")], check=True)
    tmp = tempfile.mkdtemp(prefix="gkc_args_")
    before = os.path.join(tmp, "before")
    after = os.path.join(tmp, "after")
    shutil.copytree(PRISTINE_REPO, before, symlinks=True)
    shutil.copytree(PRISTINE_REPO, after, symlinks=True)
    for change in CHANGES:
        subprocess.run(change, shell=True, cwd=after, env=_ENV, check=True)
    yield before, after, tmp
    shutil.rmtree(tmp, ignore_errors=True)


# -- the checks ----------------------------------------------------------------


def check(argv, repos):
    """Every invariant for one argument list; returns the problems."""
    before, after, tmp = repos
    expected = {g: raw_set(before, argv, tmp, g) for g in (False, True)}
    if None in expected.values():
        return []  # git itself refuses these arguments here
    la = parse(before, argv)
    problems = []
    loaded = {}
    for graph in (False, True):
        r, lines = load(before, la, graph=graph)
        if r.returncode != 0:
            problems.append(f"load(graph={graph}) fails: {r.stderr.strip()[:200]}")
            continue
        bad = [line for line in lines if not ROW.match(line)]
        if bad:
            problems.append(f"load(graph={graph}) unparsed line: {bad[0][:80]!r}")
        loaded[graph] = {line[:40] for line in lines if ROW.match(line)}
        if loaded[graph] != expected[graph]:
            problems.append(
                f"load(graph={graph}) shows {len(loaded[graph])} commits, "
                f"git log {len(expected[graph])}"
            )
    if problems:
        return problems

    tips = la.resolve(runner(before))
    walk_reflogs = la.has("-g", "--walk-reflogs")
    revisions = (
        list(tips.positive) + ["^" + n for n in tips.negative]
        if tips is not None and not walk_reflogs
        else la.revisions
    )
    for graph in (False, True):
        # matches every commit: what the search walks
        r = git(before, ["log"] + la.search(revisions, ["--grep="], None, graph))
        missing = loaded[graph] - set(r.stdout.split())
        if r.returncode != 0 or missing:
            problems.append(
                f"search(graph={graph}) misses {len(missing)} loaded commits "
                f"{r.stderr.strip()[:120]}"
            )

    if tips is not None and la.incremental:
        problems += _check_refresh(la, tips, loaded, repos)
    if la.rewrites_parents:
        problems += _check_rewrite(la, repos)
    return problems


def _check_refresh(la, tips, loaded, repos):
    before, after, tmp = repos
    new_tips = la.resolve(runner(after))
    if new_tips is None or not set(tips.negative) <= set(new_tips.negative):
        return []  # the view reloads in full
    new = [t for t in new_tips.positive if t not in tips.positive]
    revisions = (
        new + ["^" + t for t in tips.positive] + ["^" + t for t in new_tips.negative]
    )
    problems = []
    for graph in (False, True):
        _, full = load(after, la, graph=graph)
        full = {line[:40] for line in full}
        _, added = load(after, la, revisions, graph=graph) if new else (None, [])
        added = {line[:40] for line in added}
        if not added <= full:
            problems.append(f"refresh(graph={graph}) adds {len(added - full)} unshown")
        if not full <= loaded[graph] | added:
            problems.append(
                f"refresh(graph={graph}) misses {len(full - loaded[graph] - added)}"
            )
    return problems


def _check_rewrite(la, repos):
    before, _, _ = repos
    walk = [
        line.split() for line in git(before, ["log"] + la.walk()).stdout.splitlines()
    ]
    _, lines = load(before, la, graph=True)
    shown = [(line[:40], line.split("#")[1].split()) for line in lines]
    position = {w[0]: i for i, w in enumerate(walk)}
    order = [position.get(id, -1) for id, _ in shown]
    if order != sorted(order) or -1 in order:
        return ["the filtered log is not a subsequence of the walk"]
    expected = _nearest_shown(walk, {id for id, _ in shown})
    rng = random.Random(0)
    got, complete = {}, []
    rw = ParentRewriter(
        lambda id, p: got.__setitem__(id, set(p)), lambda: complete.append(1)
    )
    wi = fi = 0
    while wi < len(walk) or fi < len(shown):
        if fi < len(shown) and (wi >= len(walk) or rng.random() < 0.5):
            rw.shown(*shown[fi])
            fi += 1
            if fi == len(shown):
                rw.filtered_done()
        else:
            rw.walked(walk[wi][0], walk[wi][1:])
            wi += 1
            if wi == len(walk):
                rw.walk_done()
    if not shown:
        rw.filtered_done()
    if not walk:
        rw.walk_done()
    if not complete or got != expected:
        wrong = [id for id in expected if got.get(id) != expected[id]]
        return [f"rewritten parents wrong for {len(wrong)} of {len(expected)}"]
    return []


def _nearest_shown(walk, shown):
    parents = {w[0]: w[1:] for w in walk}
    out = {}
    for s in shown:
        found, seen, stack = set(), set(), list(parents.get(s, []))
        while stack:
            x = stack.pop()
            if x in shown:
                found.add(x)
            elif x in parents and x not in seen:
                seen.add(x)
                stack.extend(parents[x])
        out[s] = found
    return out


# -- tests -------------------------------------------------------------------


def test_the_manual_is_read():
    assert len(OPTIONS) > 150, "git-log manual not found or not parsed"


def test_every_documented_option_has_a_sample():
    missing = [
        name
        for name, value in OPTIONS.items()
        if value == "required" and name not in SAMPLES and name not in APP_FLAGS
    ]
    assert not missing, f"options needing a value with no sample: {missing}"


def _cases():
    for name in sorted(OPTIONS):
        if name in APP_FLAGS or name in UNSUPPORTED_HERE:
            continue
        for form in option_forms(name, OPTIONS[name], "{tmp}"):
            yield pytest.param(form, id=" ".join(form))


@pytest.mark.parametrize("form", list(_cases()))
def test_option(form, repos):
    tmp = repos[2]
    form = [a.replace("{tmp}", tmp) for a in form]
    problems = []
    for context in CONTEXTS:
        argv = form + context
        problems += [f"{argv}: {p}" for p in check(argv, repos)]
    assert not problems, "\n".join(problems)


# Kinds of argument that change which commits a view shows, combined pairwise.
COMBOS = [
    ["--author=Bob"],
    ["--grep=Clarify", "-i"],
    ["--invert-grep", "--grep=Clarify"],
    ["-G", "return"],
    ["--no-merges"],
    ["--since=2024-11-01"],
    ["--first-parent"],
    ["--full-history"],
    ["--simplify-merges"],
    ["--reverse"],
    ["-n", "20"],
    ["--all"],
    ["--branches", "--not", "master"],
    ["HEAD~40..HEAD"],
    ["--", "README.md"],
    ["--follow", "--", "README.md"],
    ["--", "src", "docs"],
]


def _combos():
    for i, a in enumerate(COMBOS):
        for b in COMBOS[i + 1 :]:
            if "--" in a and "--" in b:
                continue
            argv = (b + a) if "--" in a else (a + b)
            yield pytest.param(argv, id=" ".join(argv))


@pytest.mark.parametrize("argv", list(_combos()))
def test_combination(argv, repos):
    problems = check(argv, repos)
    assert not problems, "\n".join(problems)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-x"] + sys.argv[1:]))
