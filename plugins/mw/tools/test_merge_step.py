"""Checks for tools/merge_step.py: no gh, no network, and git only to find a repository's top level.

Usage:
    python tools/test_merge_step.py [PROJECT]

PROJECT is the repository the checks run against: the folder given, else
CLAUDE_PROJECT_DIR, else the current folder. tools/run_checks.py passes it.
When PROJECT holds .github/workflows/tests.yml, the two checks that the workflow
writes the summary step and the comment the tool reads run against it; otherwise
they print a skipped line.

The pure functions run on literal data. The whole command runs against a fake that answers each
gh and git call from a scenario and records it, so a check can require that a red run, a size-only
run or a moved head never reaches `gh pr merge`. Prints `[test_merge_step] N checks, M failures`
and exits 1 when M is not zero.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("merge_step", PLUGIN / "tools" / "merge_step.py")
PROJECT = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
WORKFLOW = PROJECT / ".github" / "workflows" / "tests.yml"
skipped_checks = []
# The scenarios run main, which finds its repository from the current folder. They run inside a temporary
# repository, so the result does not depend on the folder the test starts in.
SCENARIO_REPO = tempfile.mkdtemp(prefix="mw-merge-test-")
subprocess.run(["git", "init", "-q"], cwd=SCENARIO_REPO, check=True, capture_output=True)
os.chdir(SCENARIO_REPO)
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

checks = 0
failures = []


def check(name, got, want):
    global checks
    checks += 1
    if got != want:
        failures.append(f"{name}: got {got!r}, want {want!r}")


def stop_code(fn, *args):
    try:
        fn(*args)
    except ms.Stop as stop:
        return stop.args[0]
    return None


BRIEF = ("<!-- mw-step-brief: 0b -->\n## Step 0b brief, 2026-10-13\n- Merged: pull request 42; review: none.\n"
         "- Rulings: none.\n- Ambiguities: none.\n- Deferred: none.\n- For the owner: none.\n")
check("brief: the step it names", ms.check_brief(BRIEF, 42), "0b")
for name, text in (("another pull request", BRIEF.replace("42", "43")), ("no marker", BRIEF.split("\n", 1)[1]),
                   ("a heading for another step", BRIEF.replace("## Step 0b", "## Step 1")),
                   ("an item missing", BRIEF.replace("- Deferred: none.\n", "")), ("empty", "")):
    check(f"brief: {name}", stop_code(ms.check_brief, text, 42), 2)


def ambiguous(text):
    """BRIEF with its Ambiguities item replaced by text, which starts at `- Ambiguities:`."""
    return BRIEF.replace("- Ambiguities: none.\n", text + "\n")


def item_of(size, fill="a"):
    """An Ambiguities line of exactly size UTF-8 bytes, filled with fill."""
    head = "- Ambiguities: "
    return head + fill * ((size - len(head.encode("utf-8"))) // len(fill.encode("utf-8")))


def brief_stop(text):
    """(exit code, line) of check_brief's refusal, or None when it passes."""
    try:
        ms.check_brief(text, 42)
    except ms.Stop as stop:
        return stop.args
    return None


# The Ambiguities cap: 600 UTF-8 bytes from `- Ambiguities:` to the next item, the item's own lines included.
check("ambiguities: the test lines hold 600 and 601 bytes",
      (len(item_of(600).encode("utf-8")), len((item_of(600) + "b").encode("utf-8"))), (600, 601))
check("ambiguities: 600 bytes pass", brief_stop(ambiguous(item_of(600))), None)
check("ambiguities: 601 bytes stop with exit 2 and say the form",
      brief_stop(ambiguous(item_of(600) + "b")),
      (2, "the brief's Ambiguities item holds 601 bytes, over the cap of 600: one sentence per ambiguity, or \"none\"; "
          "no count and no version constant"))
WIDE = item_of(599, "\u00e9")  # two bytes a character: 599 bytes in 307 characters
check("ambiguities: bytes, not characters: 601 bytes in 309 characters stop, 600 pass",
      (len((WIDE + "aa").encode("utf-8")), len(WIDE + "aa"), stop_code(ms.check_brief, ambiguous(WIDE + "aa"), 42),
       brief_stop(ambiguous(WIDE + "a"))), (601, 309, 2, None))
check("ambiguities: a continuation line counts toward the item",
      stop_code(ms.check_brief, ambiguous(item_of(400) + "\n  " + "c" * 200), 42), 2)
check("ambiguities: a bullet that names no item of the form counts toward the item",
      stop_code(ms.check_brief, ambiguous(item_of(400) + "\n- the second one: " + "c" * 200), 42), 2)
check("ambiguities: a long next item does not count", brief_stop(ambiguous(item_of(600) + "\n- Records: " + "r" * 900)), None)
check("ambiguities: a long Deferred item does not count",
      brief_stop(BRIEF.replace("- Deferred: none.", "- Deferred: " + "d" * 900)), None)
check("ambiguities: the last item runs to the end",
      stop_code(ms.check_brief, BRIEF.replace("- Ambiguities: none.\n", "") + item_of(600) + "b\n", 42), 2)

check("stone: a step on the stone", ms.stone_of("step/12-save/0b-x", "stone/12-save"), "stone/12-save")
check("stone: a stacked step", ms.stone_of("step/12-save/2-y", "step/12-save/1-x"), "stone/12-save")
check("stone: the stone's own pull request", stop_code(ms.stone_of, "stone/12-save", "main"), 2)
check("stone: a step into main", stop_code(ms.stone_of, "step/12-save/1-x", "main"), 2)
check("stone: a base of another stone", stop_code(ms.stone_of, "step/12-save/1-x", "stone/11-stat"), 2)


def runs(*items):
    """Runs from (id, status, conclusion) or (id, status, conclusion, summary); the fake fills each head SHA."""
    return [{"databaseId": i[0], "status": i[1], "conclusion": i[2], "createdAt": "2026-10-13T10:00:00Z",
             **({"summary": i[3]} if len(i) > 3 else {})} for i in items]


check("verdict: none", ms.ci_verdict([])[0], "none")
check("verdict: red beside pending", ms.ci_verdict(runs((1, "in_progress", ""), (2, "completed", "failure"))), ("red", [2]))
check("verdict: cancelled is red", ms.ci_verdict(runs((1, "completed", "cancelled")))[0], "red")
check("verdict: pending", ms.ci_verdict(runs((1, "completed", "success"), (2, "queued", ""))), ("pending", [2]))
check("verdict: green names the newest summarised run",
      ms.ci_verdict(runs((1, "completed", "success", True), (2, "completed", "skipped", False))), ("green", [1]))
check("verdict: a red run before a summarised green no longer counts",
      ms.ci_verdict(runs((1, "completed", "failure"), (2, "completed", "success", True))), ("green", [2]))
check("verdict: a red run with a newer run still going waits",
      ms.ci_verdict(runs((1, "completed", "failure"), (2, "in_progress", ""))), ("pending", [2]))
check("verdict: a red run after the summarised green blocks",
      ms.ci_verdict(runs((1, "completed", "success", True), (2, "completed", "failure"), (3, "completed", "success", False))),
      ("red", [2]))
check("verdict: a cancelled run a newer run followed no longer counts",
      ms.ci_verdict(runs((1, "completed", "success", True), (2, "completed", "cancelled"), (3, "completed", "success", False))),
      ("green", [1]))
check("verdict: a run still going after the summarised green does not block",
      ms.ci_verdict(runs((1, "completed", "success", True), (2, "in_progress", ""))), ("green", [1]))
check("verdict: unknown summary", ms.ci_verdict(runs((1, "completed", "success", None))), ("unknown", [1]))
check("verdict: no summary", ms.ci_verdict(runs((1, "completed", "success", False))), ("unbuilt", [1]))
created = ms.datetime.fromisoformat("2026-10-13T10:00:00+00:00").timestamp()
check("queued: ten minutes is the line", [ms.queued_too_long(runs((1, "queued", "")), created + t) for t in (590, 610)], [[], [1]])
check("queued: in progress is not queued", ms.queued_too_long(runs((1, "in_progress", "")), created + 610), [])
SUMMARY = [{"conclusion": "success", "steps": [{"name": ms.SUMMARY_STEP, "conclusion": "success"}]}]
SIZE_ONLY = [{"conclusion": "success", "steps": [{"name": ms.SUMMARY_STEP, "conclusion": "skipped"}]},
             {"conclusion": "skipped", "steps": []}]
EMPTY = [{"conclusion": "success", "steps": []}]
check("summary: written", ms.wrote_summary(SUMMARY), True)
check("summary: skipped on a body edit, beside a skipped job", ms.wrote_summary(SIZE_ONLY), False)
check("summary: an empty step list is unknown", [ms.wrote_summary(EMPTY), ms.wrote_summary([])], [None, None])
if WORKFLOW.is_file():
    check("summary: the workflow still names the step", f"name: {ms.SUMMARY_STEP}" in WORKFLOW.read_text(encoding="utf-8"),
          True)
    check("comment: the workflow still writes the marker and the line",
          [s in WORKFLOW.read_text(encoding="utf-8")
           for s in (f"const marker = '{ms.TESTS_MARK}'", "Commit ${context.payload.pull_request.head.sha.slice(0, 8)}, [run ")],
          [True, True])
else:
    skipped_checks.append(f"the workflow checks: {PROJECT} holds no .github/workflows/tests.yml")


def tests_comment(sha, run_id):
    return {"body": f"{ms.TESTS_MARK}\n## Lint and test suite\n\nCommit {sha[:8]}, [run {run_id}](https://x/runs/{run_id})."}


check("comment: names the head's run", ms.commented_run([tests_comment("a" * 40, 5)], "a" * 40), 5)
check("comment: another commit, or a quote of the marker",
      [ms.commented_run([tests_comment("c" * 40, 5)], "a" * 40),
       ms.commented_run([{"body": "> " + tests_comment("a" * 40, 5)["body"]}], "a" * 40)], [None, None])

ERROR = "error"  # a run list or step list gh fails to read
LOCKED = "error: cannot lock ref 'refs/remotes/origin/stone/12-save': is at 1111 but expected 2222"


class Fake:
    """Answers gh and git from a scenario, records every call, and moves a clock instead of sleeping.

    tree is the merge-tree outcome: "same" as the head's tree, "differs", or "conflict"; bases is how many
    merge bases `git merge-base --all` names for the head and the stone branch, or ERROR when the call fails; locked
    maps the start of a git command to how many of its runs fail on a ref lock before it succeeds; check_runs lists
    the head's check-run replies in turn, the last repeating, each a list of check runs or ERROR; runners is the
    reply to the self-hosted runner list, a list of runners or ERROR, and a repository with none by default."""

    def __init__(self, run_lists, base="stone/12-save", jobs=SUMMARY, deletes="false", below=True, moved=False,
                 tree="same", comments=(), bases=1, locked=None, check_runs=((),), runners=()):
        self.runners = runners
        self.calls, self.clock, self.merged, self.sleeps = [], created + 60, False, []
        self.run_lists, self.base, self.deletes, self.below, self.moved = run_lists, base, deletes, below, moved
        self.jobs = jobs if isinstance(jobs, tuple) else (jobs,)
        self.tree, self.comments, self.bases, self.locked = tree, list(comments), bases, dict(locked or {})
        self.check_runs, self.state = list(check_runs), "OPEN"

    def __call__(self, cmd, cwd=None):
        self.calls.append(cmd)
        line = " ".join(cmd)
        for start, left in self.locked.items():
            if line.startswith(start) and left:
                self.locked[start] = left - 1
                return subprocess.CompletedProcess(cmd, 1, "", LOCKED)
        reply = self.answer(" ".join(cmd))
        code, reply = reply if isinstance(reply, tuple) else (0, reply)
        return subprocess.CompletedProcess(cmd, code, reply if isinstance(reply, str) else json.dumps(reply), "")

    def head(self):  # a pushed merge of the stone makes a new head
        return "b" * 40 if any(c[:2] == ["git", "commit-tree"] for c in self.calls) else "a" * 40

    def answer(self, line):
        if line.startswith("gh api") and "/check-runs" in line:
            listed = self.check_runs.pop(0) if len(self.check_runs) > 1 else self.check_runs[0]
            return (1, "HTTP 502") if listed == ERROR else {"total_count": len(listed), "check_runs": list(listed)}
        if line.startswith("gh api") and "/actions/runners" in line:
            return (1, "HTTP 403") if self.runners == ERROR else {"total_count": len(self.runners), "runners": list(self.runners)}
        if line.startswith("gh api"):
            return self.deletes
        if line.startswith("gh pr view") and "isDraft" in line:
            return {"state": self.state, "isDraft": False, "baseRefName": self.base, "headRefName": "step/12-save/2-y",
                    "headRefOid": "a" * 40}
        if line.startswith("gh pr view") and "comments" in line:
            return {"comments": self.comments}
        if line.startswith("gh pr view"):
            return {"headRefOid": "f" * 40 if self.moved else self.head(), "baseRefName": "stone/12-save",
                    "state": "MERGED" if self.merged else "OPEN"}
        if line.startswith("gh pr list"):
            return [{"number": 306}] if "--base main" in line else [{"number": 7}] if "merged" in line and self.below else []
        if line.startswith("gh run list"):
            listed = self.run_lists.pop(0) if len(self.run_lists) > 1 else self.run_lists[0]
            commit = line.split("--commit ")[1].split()[0]
            return (1, "HTTP 502") if listed == ERROR else [{"headSha": commit, **r} for r in listed]
        if line.startswith("gh run view"):
            jobs = self.jobs[0] if len(self.jobs) == 1 else self.jobs[sum(c[:3] == ["gh", "run", "view"] for c in self.calls) - 1]
            return (1, "HTTP 502") if jobs == ERROR else {"jobs": jobs}
        if line.startswith("git merge-tree"):
            return {"same": "t" * 40, "differs": "d" * 40, "conflict": (1, "e" * 40 + "\nsrc/a.cpp\nsrc/b.cpp\n")}[self.tree]
        if line.startswith("git merge-base"):
            if self.bases == ERROR:
                return 1, ""
            return "".join(f"{n}" * 40 + "\n" for n in range(1, self.bases + 1))
        if line.startswith("git rev-parse"):
            return "t" * 40
        if line.startswith("git commit-tree"):
            return "b" * 40
        self.merged = self.merged or line.startswith("gh pr merge")
        return ""


def scenario(fake, brief=BRIEF):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "brief.md"
        path.write_text(brief, encoding="utf-8")
        ms.run, ms.now = fake, lambda: fake.clock

        def sleep(seconds):
            fake.sleeps.append(seconds)
            fake.clock += seconds
            if getattr(fake, "on_sleep", None):
                fake.on_sleep()
        ms.sleep = sleep
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = ms.main(["42", "--brief", str(path)])
    return code, [c for c in fake.calls if c[:3] == ["gh", "pr", "merge"]], out.getvalue()


def pushes(fake):
    return [c for c in fake.calls if c[:2] in (["git", "push"], ["git", "commit-tree"])]


GREEN = runs((1, "completed", "success"))
fake = Fake([[], runs((1, "in_progress", "")), GREEN])
code, merges, _ = scenario(fake)
check("green: exit after waiting", code, 0)
check("green: one merge commit at the head CI passed", merges, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]])
posts = [i for i, c in enumerate(fake.calls) if c[:3] == ["gh", "pr", "comment"]]
check("green: the brief goes to the stone's pull request, after the merge",
      [fake.calls[i][3] for i in posts if i > fake.calls.index(merges[0])], ["306"])
check("never squash, rebase, delete or force", [c for c in fake.calls if set(c) & {
      "--squash", "--rebase", "--delete-branch", "-d", "--force", "-f"}], [])
code, merges, said = scenario(Fake([runs((1, "completed", "success"), (2, "completed", "failure"))]))
check("red: exit, no merge, the run named", (code, merges, "run 2" in said), (1, [], True))
check("size only: no merge", scenario(Fake([GREEN], jobs=SIZE_ONLY))[:2], (2, []))
check("queued: no merge", scenario(Fake([runs((1, "queued", ""))]))[:2], (2, []))
fake = Fake([runs((1, "queued", "")), runs((1, "in_progress", "")), GREEN])
check("queued: a queued run is waited for, then merged", (scenario(fake)[:2], len(fake.sleeps)),
      ((0, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]]), 2))
fake = Fake([[]])
code, merges, said = scenario(fake)
check("no run: no merge after the ten-minute wait, the check runs read, the wait named",
      (code, merges, ms.QUEUED_SECONDS < sum(fake.sleeps) <= ms.QUEUED_SECONDS + ms.POLL_SECONDS,
       any("/check-runs" in " ".join(c) for c in fake.calls), "after 10 minutes" in said), (2, [], True, True, True))


def check_run(status, conclusion=None):
    return {"id": 9, "name": "run-checks", "status": status, "conclusion": conclusion, "started_at": "2026-10-13T10:00:00Z"}


ms.run = Fake([[]], check_runs=[[check_run("queued")]])
check("check runs: an empty run list beside a queued check run is pending", ms.ci_state(42, "a" * 40)[:2], ("pending", [9]))
ms.run = Fake([[]], check_runs=[[check_run("in_progress")]])
check("check runs: an empty run list beside a running check run is pending", ms.ci_state(42, "a" * 40)[:2], ("pending", [9]))
ms.run = Fake([[]], check_runs=[[check_run("completed", "success")]])
check("check runs: only completed check runs leave none", ms.ci_state(42, "a" * 40)[:2], ("none", []))
ms.run = Fake([[]], check_runs=[ERROR])
check("check runs: a gh error is unknown, never none", ms.ci_state(42, "a" * 40)[:2], ("unknown", []))
ms.run = Fake([runs((1, "queued", ""))], check_runs=[ERROR])
check("check runs: a listed run is not checked again", (ms.ci_state(42, "a" * 40)[:2],
      any("/check-runs" in " ".join(c) for c in ms.run.calls)), (("pending", [1]), False))
fake = Fake([[], [], GREEN], check_runs=[[check_run("queued")], [check_run("in_progress")]])
check("check runs: a queued check run is waited for, then the run merges", (scenario(fake)[:2], len(fake.sleeps)),
      ((0, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]]), 2))
fake = Fake([[]], check_runs=[[check_run("queued")]])
code, merges, said = scenario(fake)
check("check runs: one queued past ten minutes stops for the runner, not as no run",
      (code, merges, "check run 9 queued over ten minutes" in said, "no run" in said), (2, [], True, False))


def runner(name, status="online", busy=True):
    return {"id": 1, "name": name, "os": "Linux", "status": status, "busy": busy}


BUSY = [runner("pc"), runner("laptop")]
MERGE = [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]]
for name, listed, want in (("both online and busy", BUSY, ["pc", "laptop"]),
                           ("one busy, one offline", [runner("pc"), runner("laptop", "offline", False)], ["pc"]),
                           ("one online and idle", [runner("pc"), runner("laptop", busy=False)], []),
                           ("none online", [runner("pc", "offline", False)], []), ("none listed", [], []),
                           ("a gh error", ERROR, [])):
    ms.run = Fake([[]], runners=listed)
    check(f"runners: {name}", ms.runners_busy(), want)
# A run queued 30 polls, eleven minutes with the scenario's first minute, then running, then green.
fake = Fake([runs((1, "queued", ""))] * 30 + [runs((1, "in_progress", "")), GREEN], runners=BUSY)
code, merges, said = scenario(fake)
check("busy runners: a run queued past ten minutes is waited for, then merged, and the wait is said once",
      (code, merges, sum(fake.sleeps) > ms.QUEUED_SECONDS, said.count("behind busy runners (pc, laptop)")),
      (0, MERGE, True, 1))
for name, listed in (("an idle runner", [runner("pc"), runner("laptop", busy=False)]),
                     ("no runner online", [runner("pc", "offline", False)]), ("a gh error", ERROR)):
    fake = Fake([runs((1, "queued", ""))], runners=listed)
    code, merges, said = scenario(fake)
    check(f"busy runners: {name} stops at ten minutes", (code, merges, "queued over ten minutes; check the runner" in said,
          sum(fake.sleeps) <= ms.QUEUED_SECONDS), (2, [], True, True))
fake = Fake([runs((1, "queued", ""))], runners=BUSY)
code, merges, said = scenario(fake)
check("busy runners: a run queued past the hour stops for the runner",
      (code, merges, "queued over 60 minutes behind busy runners (pc, laptop)" in said,
       ms.BUSY_QUEUE_SECONDS - 60 - ms.POLL_SECONDS < sum(fake.sleeps) <= ms.BUSY_QUEUE_SECONDS),
      (2, [], True, True))
# Fifty minutes queued behind busy runners, then a run of fifty: past the overall limit from the tool's start,
# within it from the last poll that found the run queued.
fake = Fake([runs((1, "queued", ""))] * 150 + [runs((1, "in_progress", ""))] * 150 + [GREEN], runners=BUSY)
code, merges, _ = scenario(fake)
check("busy runners: the overall limit counts from the last queued poll",
      (code, merges, sum(fake.sleeps) > ms.WAIT_SECONDS), (0, MERGE, True))
check("moved head: no merge", scenario(Fake([GREEN], moved=True))[:2], (2, []))
check("deletes on merge: no merge", scenario(Fake([GREEN], deletes="true"))[:2], (2, []))
fake = Fake([GREEN])
check("bad brief: stops before any call", (scenario(fake, BRIEF.replace("42", "41"))[0], fake.calls), (2, []))
fake = Fake([GREEN])
code, merges, said = scenario(fake, ambiguous(item_of(600) + "b"))
check("ambiguities over the cap: exit 2 before any call, the form named",
      (code, fake.calls, "one sentence per ambiguity" in said), (2, [], True))
code, merges, _ = scenario(Fake([GREEN]), ambiguous(item_of(600)))
check("ambiguities at the cap: the step merges", (code, len(merges)), (0, 1))

fake = Fake([GREEN], base="step/12-save/1-x", below=False)
check("stacked, below open: no retarget", (scenario(fake)[0], [c for c in fake.calls if c[:3] == ["gh", "pr", "edit"]]), (2, []))
fake = Fake([GREEN], base="step/12-save/1-x", tree="differs")
code, merges, _ = scenario(fake)
check("stacked: exit", code, 0)
check("stacked: retarget, merge the stone in, push the step branch, merge the new head", [
    c for c in fake.calls if c[:3] in (["gh", "pr", "edit"], ["git", "push", "origin"]) or c[:2] == ["git", "commit-tree"]
    or c[:3] == ["gh", "pr", "merge"]], [
    ["gh", "pr", "edit", "42", "--base", "stone/12-save"],
    ["git", "commit-tree", "d" * 40, "-p", "a" * 40, "-p", "origin/stone/12-save", "-m",
     "Merge branch 'stone/12-save' into step/12-save/2-y"],
    ["git", "push", "origin", "b" * 40 + ":refs/heads/step/12-save/2-y"],
    ["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "b" * 40]])
check("stacked: waits on the new head", ["gh", "run", "list", "--commit", "b" * 40] in [c[:5] for c in fake.calls], True)

# The fast path: the stone brings nothing the head lacks, and the comment names a green run on the head.
fake = Fake([runs((1, "completed", "success"), (2, "in_progress", ""))], base="step/12-save/1-x",
            jobs=ERROR, comments=[tests_comment("a" * 40, 1)])
code, merges, said = scenario(fake)
check("fast path: merged at once at the head, nothing pushed, no wait, no step list read",
      (code, merges, pushes(fake), fake.sleeps, [c for c in fake.calls if c[:3] == ["gh", "run", "view"]]),
      (0, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]], [], [], []))
fake = Fake([GREEN], tree="differs")
code, merges, _ = scenario(fake)
check("fast path refused, a differing tree: a step that is not stacked gets the merge pushed and waits on it",
      (code, len(pushes(fake)), merges[0][-1]), (0, 2, "b" * 40))
fake = Fake([runs((1, "in_progress", "")), GREEN])
code, merges, _ = scenario(fake)
check("fast path refused, no green run on the head: waits, pushes nothing",
      (code, merges[0][-1], pushes(fake), len(fake.sleeps)), (0, "a" * 40, [], 1))
# Two merge bases: the step merged the stone branch in while its step below was open.
fake = Fake([GREEN], base="step/12-save/1-x", bases=2, comments=[tests_comment("a" * 40, 1)])
code, merges, said = scenario(fake)
check("two bases, an unchanged tree: the merge is pushed, CI on the new head waited for, the new head merged",
      (code, pushes(fake), ["gh", "run", "list", "--commit", "b" * 40] in [c[:5] for c in fake.calls], merges,
       "2 merge bases" in said),
      (0, [["git", "commit-tree", "t" * 40, "-p", "a" * 40, "-p", "origin/stone/12-save", "-m",
            "Merge branch 'stone/12-save' into step/12-save/2-y"],
           ["git", "push", "origin", "b" * 40 + ":refs/heads/step/12-save/2-y"]],
       True, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "b" * 40]], True))
fake = Fake([GREEN], base="step/12-save/1-x", comments=[tests_comment("a" * 40, 1)])
code, merges, said = scenario(fake)
check("one base, an unchanged tree: the bases are read, nothing is pushed, the head CI passed merges",
      (code, [c[:3] for c in fake.calls if c[:2] == ["git", "merge-base"]], pushes(fake), merges),
      (0, [["git", "merge-base", "--all"]], [], [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]]))
fake = Fake([GREEN], base="step/12-save/1-x", bases=ERROR, comments=[tests_comment("a" * 40, 1)])
code, merges, said = scenario(fake)
check("a failed merge-base call, an unchanged tree: exit 2, nothing pushed, nothing merged, the call named",
      (code, pushes(fake), merges, "could not find the merge bases" in said), (2, [], [], True))
fake = Fake([GREEN], tree="conflict")
code, merges, said = scenario(fake)
check("conflict: stops before any push or wait, the files named",
      (code, merges, pushes(fake), [c for c in fake.calls if c[:3] == ["gh", "run", "list"]], "src/a.cpp, src/b.cpp" in said),
      (2, [], [], [], True))
fake = Fake([[*runs((2, "completed", "success")), {"headSha": "c" * 40, **runs((3, "completed", "failure"))[0]}]])
check("a red run on a superseded head does not block", scenario(fake)[:2],
      (0, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "a" * 40]]))
fake = Fake([ERROR, ERROR, GREEN])
check("a gh error polls with backoff as unknown", (scenario(fake)[0], fake.sleeps), (0, [40, 80]))
fake = Fake([GREEN], jobs=(EMPTY, EMPTY, SUMMARY))
check("an empty step list polls as unknown, not as no run built", (scenario(fake)[0], fake.sleeps), (0, [40, 80]))
code, merges, said = scenario(Fake([ERROR]))
check("a gh error to the overall limit: no merge, never no run built", (code, merges, "not done" in said), (2, [], True))

# git_retrying reruns a command whose stderr names a ref lock, with the pauses, and returns any other failure at once.
def retrying(replies):
    """(exit code, commands run, pauses, printed) of git_retrying over scripted (exit code, stderr) replies."""
    calls, pauses, saved = [], [], (ms.run, ms.sleep)

    def run(cmd, cwd=None):
        calls.append(cmd)
        code, stderr = replies[min(len(calls), len(replies)) - 1]  # the last reply repeats
        return subprocess.CompletedProcess(cmd, code, "", stderr)
    ms.run, ms.sleep = run, pauses.append
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = ms.git_retrying(["git", "fetch", "origin", "x"]).returncode
    finally:
        ms.run, ms.sleep = saved
    return code, len(calls), pauses, out.getvalue()


for message in (LOCKED, "fatal: Unable to create '/r/.git/refs/remotes/origin/x.lock': File exists.",
                "error: unable to update local ref 'refs/remotes/origin/x'"):
    check(f"ref lock: names {message[:40]}", bool(ms.REF_LOCK.search(message)), True)
code, tries, pauses, said = retrying([(1, LOCKED), (0, "")])
check("ref lock: a lock that clears on the second try succeeds after one pause, with a line",
      (code, tries, pauses, "met a ref lock; try 2 of 3" in said), (0, 2, [2], True))
check("ref lock: a lock that never clears stops after three tries", retrying([(1, LOCKED)] * 4)[:3], (1, 3, [2, 5]))
check("ref lock: another error returns after one try", retrying([(1, "fatal: repository not found"), (0, "")])[:3],
      (1, 1, []))
fake = Fake([GREEN], tree="differs", locked={"git fetch": 9})
code, merges, said = scenario(fake)
check("ref lock: a fetch that stays locked stops the tool after three fetches, with git's message, nothing pushed",
      (code, sum(c[:2] == ["git", "fetch"] for c in fake.calls), fake.sleeps, merges, pushes(fake),
       "could not fetch" in said and "cannot lock ref" in said), (2, 3, [2, 5], [], [], True))
fake = Fake([GREEN], tree="differs", locked={"git push": 1})
code, merges, said = scenario(fake)
check("ref lock: a push that clears on the second try pushes again and the step merges",
      (code, sum(c[:2] == ["git", "push"] for c in fake.calls), merges),
      (0, 2, [["gh", "pr", "merge", "42", "--merge", "--match-head-commit", "b" * 40]]))

# The stone's lock (the engine's issue 935): one run per stone at a time, a dead holder taken over, two stones apart.
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
       "-c", "init.defaultBranch=main"]
ms.LOCKS = ms.lock_folder(SCENARIO_REPO)
STONE = "stone/12-save"
HOLDER = ("import importlib.util, os, sys\nfrom pathlib import Path\n"
          "spec = importlib.util.spec_from_file_location('m', sys.argv[1])\nm = importlib.util.module_from_spec(spec)\n"
          "spec.loader.exec_module(m)\nm.LOCKS = Path(sys.argv[2])\n"
          "lock = m.stone_lock(sys.argv[3], int(sys.argv[4]))\nlock.__enter__()\nprint('pid', os.getpid(), flush=True)\n"
          "if sys.argv[5] == 'die':\n    os._exit(0)\nsys.stdin.readline()\nlock.__exit__(None, None, None)\n")


def holder(stone, pr, how):
    """A run in another process that takes the stone's lock and prints its process id; "die" ends it holding the
    lock, "wait" holds the lock until a line arrives on its stdin, then frees it."""
    child = subprocess.Popen([sys.executable, "-c", HOLDER, str(PLUGIN / "tools" / "merge_step.py"), str(ms.LOCKS),
                              stone, str(pr), how], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    line = child.stdout.readline()
    while line and not line.startswith("pid "):  # a line the lock itself printed
        line = child.stdout.readline()
    return child, int(line.split()[1])


def acquire(stone, pr, on_sleep=None):
    """(waited, the pauses, printed) of taking and freeing the stone's lock in this process. Without on_sleep a wait
    past three pauses stops, so a lock that never frees fails the check instead of hanging the test."""
    pauses, saved = [], ms.sleep

    def pause(seconds):
        pauses.append(seconds)
        if on_sleep:
            on_sleep()
        elif len(pauses) > 3:
            raise ms.Stop(2, "still waiting")
    ms.sleep = pause
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), ms.stone_lock(stone, pr) as waited:
            pass
    except ms.Stop:
        waited = "stuck"
    finally:
        ms.sleep = saved
    return waited, pauses, out.getvalue()


child, pid = holder(STONE, 41, "wait")
try:
    waited, pauses, said = acquire(STONE, 42, lambda: (child.stdin.write("\n"), child.stdin.flush(), child.wait()))
finally:
    if child.poll() is None:
        child.kill()
check("lock: a second run waits for the first in another process, naming it, then takes the lock",
      (waited, pauses, f"#42 waits for the {STONE} lock, held by #41 (pid {pid}) since " in said, "takes it over" in said),
      (True, [ms.LOCK_POLL_SECONDS], True, False))
child, pid = holder(STONE, 40, "die")
child.wait()
waited, pauses, said = acquire(STONE, 42)
check("lock: a run that died holding the lock is taken over at once, with a line naming it",
      (waited, pauses, f"the run that held the {STONE} lock, #40 (pid {pid}) since " in said and "#42 takes it over" in said),
      (False, [], True))
check("lock: a clean release leaves no holder to take over", acquire(STONE, 43), (False, [], ""))
child, pid = holder(STONE, 41, "wait")
try:
    check("lock: a run on another stone does not wait for this stone's holder", acquire("stone/13-other", 44), (False, [], ""))
finally:
    child.stdin.write("\n")
    child.stdin.flush()
    child.wait()

# The whole command: the lock is taken before the fetch, a waiting run reads the pull request again, and a stop frees it.
held = ms.stone_lock(STONE, 41)
with contextlib.redirect_stdout(io.StringIO()):
    held.__enter__()
fake = Fake([GREEN], tree="differs")
seen_at_wait = []
fake.on_sleep = lambda: seen_at_wait.append(list(fake.calls)) or (held.__exit__(None, None, None) if len(seen_at_wait) == 1 else None)
code, merges, said = scenario(fake)
first = seen_at_wait[0]
check("lock: the command waits for the stone's holder before any fetch, then reads the pull request again and merges",
      (code, [c[:2] for c in first if c[:2] == ["git", "fetch"]], f"#42 waits for the {STONE} lock, held by #41" in said,
       sum("isDraft" in " ".join(c) for c in fake.calls), len(merges)), (0, [], True, 2, 1))
held = ms.stone_lock(STONE, 41)
with contextlib.redirect_stdout(io.StringIO()):
    held.__enter__()
fake = Fake([GREEN], tree="differs")
fake.on_sleep = lambda: (setattr(fake, "state", "MERGED"), held.__exit__(None, None, None))
code, merges, said = scenario(fake)
check("lock: a step the run before merged is refused after the wait, with nothing fetched",
      (code, merges, [c for c in fake.calls if c[:2] == ["git", "fetch"]], "#42 is merged" in said), (2, [], [], True))
code, merges, said = scenario(Fake([runs((1, "completed", "failure"))]))
check("lock: a red run's stop frees the lock", (code, acquire(STONE, 45)), (1, (False, [], "")))
with tempfile.TemporaryDirectory() as folder:
    main_checkout, worktree = Path(folder).resolve() / "main", Path(folder).resolve() / "wt"
    main_checkout.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "root"], ["worktree", "add", "-q", str(worktree)]):
        subprocess.run(GIT + args, cwd=main_checkout, check=True, capture_output=True)
    check("lock: every worktree of a repository keys on one folder, under the common git folder",
          (ms.lock_folder(worktree), ms.lock_folder(main_checkout)),
          ((main_checkout / ".git" / ms.LOCK_FOLDER).resolve(),) * 2)

# The root is the git top level of the caller's folder, not the tool's checkout. Outside a repository main stops
# before any gh or git call reaches the fake.
with tempfile.TemporaryDirectory() as folder:
    repo = Path(folder).resolve() / "repo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    check("root: a subfolder resolves to its git top level", ms.repo_root(repo / "sub").resolve(), repo)
    outside = Path(folder).resolve() / "outside"
    outside.mkdir()
    previous, saved_ceiling = os.getcwd(), os.environ.get("GIT_CEILING_DIRECTORIES")
    try:
        os.chdir(repo / "sub")
        code = scenario(Fake([GREEN]))[0]
        check("root: main works in the caller's repository", (code, ms.ROOT.resolve()), (0, repo))
        os.environ["GIT_CEILING_DIRECTORIES"] = str(Path(folder).resolve())
        os.chdir(outside)
        fake = Fake([GREEN])
        code, merges, said = scenario(fake)
        check("root: outside any repository main stops before any call",
              (code, fake.calls, "is in no git repository" in said), (2, [], True))
    finally:
        os.chdir(previous)
        if saved_ceiling is None:
            os.environ.pop("GIT_CEILING_DIRECTORIES", None)
        else:
            os.environ["GIT_CEILING_DIRECTORIES"] = saved_ceiling

for line in failures:
    print(f"FAIL {line}")
for line in skipped_checks:
    print(f"[test_merge_step] skipped {line}")
print(f"[test_merge_step] {checks} checks, {len(failures)} failures")
os.chdir(PLUGIN)
shutil.rmtree(SCENARIO_REPO, ignore_errors=True)
sys.exit(1 if failures else 0)
