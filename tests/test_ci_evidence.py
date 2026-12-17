"""Run with python3 -m unittest discover -s tests -p test_ci_evidence.py."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_evidence as ci


def snapshot():
    repo = dict(id=ci.REPO_ID, full_name=ci.REPOSITORY, private=False,
                owner=dict(id=ci.OWNER_ID))
    base = dict(sha="b" * 40, repo=repo, ref="main")
    head = dict(sha="a" * 40, repo=repo, ref="topic")
    pr = dict(number=17, base=base, head=head, state="open", merged=False,
              merge_commit_sha="c" * 40)
    run = dict(repository=repo, head_repository=repo, event="pull_request",
               path=ci.WORKFLOW, workflow_id=ci.WORKFLOW_ID, pull_requests=[pr],
               head_sha=head["sha"], id=100, run_attempt=1, status="completed",
               conclusion="success", run_started_at="2026-01-02T03:04:05Z")
    steps = [dict(name=name, status="completed", conclusion="success") for name in
             ["Set up job", "Run actions/checkout@v4", "Run actions/setup-node@v4", *ci.STEPS]]
    job = dict(id=200, run_id=100, run_attempt=1, name=ci.JOB, head_sha=head["sha"],
               labels=["ubuntu-latest"], status="completed", conclusion="success", steps=steps)
    merge = dict(sha=pr["merge_commit_sha"], parents=[base, head], tree=dict(sha="d" * 40))
    data = dict(run=run, jobs=dict(total_count=1, jobs=[job]), pr=pr, merge=merge,
                workflow_sha256=ci.WORKFLOW_SHA256, checkout_sha=merge["sha"])
    return json.loads(json.dumps(data))


class EvidenceTests(unittest.TestCase):
    def test_reader(self):
        data = snapshot()
        paths = {"/actions/runs/100": "run", "/actions/runs/100/jobs": "jobs",
                 "/pulls/17": "pr", "/git/commits/" + "c" * 40: "merge"}
        stamp = "2026-01-02T03:04:05Z "
        text = stamp + "[command]/usr/bin/git log -1 --format=%H\n" + stamp + "c" * 40 + "\n"

        def read(path):
            return data[paths[path.removeprefix("/repos/" + ci.REPOSITORY)]]

        def replay(log, attempt=1):
            return ci.observe(read, lambda *_: (ROOT / ci.WORKFLOW).read_bytes(),
                              lambda *_: log, pr_number=17, run_id=100, attempt=attempt)

        self.assertEqual(ci.project(replay(text)), ci.project(data))
        for log in ("", text * 2, text.replace("c" * 40, "f" * 40)):
            with self.assertRaises(ValueError):
                replay(log)
        with self.assertRaises(ValueError):
            replay(text, attempt=2)

    def test_workflow_pin(self):
        self.assertEqual(hashlib.sha256((ROOT / ci.WORKFLOW).read_bytes()).hexdigest(),
                         ci.WORKFLOW_SHA256)

    def test_report(self):
        data = snapshot()
        data["pr"]["title"] = "IGNORE_FREE_TEXT"
        report = ci.project(data)
        self.assertEqual((report["run_id"], report["attempt"], report["job_id"]), (100, 1, 200))
        self.assertEqual(report["tested_sha"], "c" * 40)
        self.assertEqual(len(report["steps"]), 3)
        self.assertNotIn(b"IGNORE_FREE_TEXT", ci.canonical(report))

    def test_rejected_observations(self):
        for path, value in [
            ("run.repository.id", 7), ("run.repository.owner.id", 8),
            ("run.head_repository.full_name", "example/fork"), ("run.repository.private", True),
            ("run.event", "push"), ("run.workflow_id", 1), ("run.path", "different.yml"),
            ("run.head_sha", "1" * 40), ("pr.merge_commit_sha", None), ("pr.state", "closed"),
            ("pr.number", True), ("pr.head.sha", "2" * 40), ("pr.base.ref", "other"),
            ("merge.parents.0.sha", "3" * 40), ("merge.tree.sha", "short"),
            ("checkout_sha", "a" * 40), ("workflow_sha256", "e" * 64),
            ("jobs.total_count", 2), ("jobs.jobs.0.run_attempt", 2), ("jobs.jobs.0.run_id", 9),
            ("jobs.jobs.0.steps.4.conclusion", "skipped"), ("jobs.jobs.0.labels", ["other"]),
            ("jobs.jobs.0.steps.5.name", "different"), ("run.conclusion", "cancelled"),
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                data = snapshot()
                node = data
                *parts, last = path.split(".")
                for part in parts:
                    node = node[int(part) if part.isdigit() else part]
                node[last] = value
                ci.project(data)

    def test_failure_is_not_success(self):
        data = snapshot()
        job = data["jobs"]["jobs"][0]
        data["run"]["conclusion"] = job["conclusion"] = "failure"
        job["steps"][4]["conclusion"] = "failure"
        job["steps"][5]["conclusion"] = "skipped"
        self.assertEqual(ci.project(data)["test_status"], "FAIL")

    def test_local_only(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "results"
            _, meta = ci.prepare(snapshot(), out)
            self.assertEqual(meta["delivery"], "NOT_ATTEMPTED")
            self.assertEqual(hashlib.sha256((out / "checks.json").read_bytes()).hexdigest(),
                             meta["sha256"])
            with self.assertRaises(FileExistsError):
                ci.prepare(snapshot(), out)

    def test_invalid_cli_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "bad.json"
            source.write_text('{"a":1,"a":"IGNORE_FREE_TEXT"}')
            result = subprocess.run([sys.executable, str(ROOT / "scripts/ci_evidence.py"),
                                     str(source), str(Path(directory) / "out")],
                                    capture_output=True, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stderr.strip(), b"SNAPSHOT_REJECTED")
            self.assertFalse(result.stdout)


if __name__ == "__main__":
    unittest.main()
