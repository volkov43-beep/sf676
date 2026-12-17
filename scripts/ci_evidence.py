"""Offline, read-only projection of trusted GitHub observations for SF676."""

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

REPOSITORY = "volkov43-beep/sf676"
REPO_ID = 1364256623
OWNER_ID = 313787868
WORKFLOW = ".github/workflows/pr-checks.yml"
WORKFLOW_ID = 414394913
WORKFLOW_SHA256 = "4721f1c5cf9808ff782f6c0e45a0e0ae090728905a166b490e80cd2150f953ed"
JOB = "Check delivery map and static build"
STEPS = (
    "Check syntax and run model tests",
    "Verify map data and fallback list",
    "Smoke-test the static build",
)


def require(condition):
    if not condition:
        raise ValueError("rejected snapshot")


def number(value):
    require(type(value) is int and 0 < value < 2**63)
    return value


def commit(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value))
    return value


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
            + "\n").encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_repo(repo):
    require(number(repo["id"]) == REPO_ID and repo["full_name"] == REPOSITORY
            and number(repo["owner"]["id"]) == OWNER_ID and repo["private"] is False)


def checks(job):
    steps = job["steps"]
    require(isinstance(steps, list) and len(steps) >= 6)
    names = [s["name"] for s in steps]
    require(names[:6] == ["Set up job", "Run actions/checkout@v4",
                          "Run actions/setup-node@v4", *STEPS])
    require(all(names.count(name) == 1 for name in STEPS))
    require(all(s["status"] == "completed" for s in steps))
    require(all(s["conclusion"] == "success" for s in steps[:3] + steps[6:]))
    outcomes = [s["conclusion"] for s in steps[3:6]]
    expected = "success"
    for outcome in outcomes:
        if expected == "failure":
            require(outcome == "skipped")
        else:
            require(outcome in ("success", "failure"))
            expected = outcome
    require(job["conclusion"] == expected)
    return dict(zip(STEPS, outcomes))


def project(snapshot):
    """Use only a trusted reader's snapshot. Nothing here authenticates a JSON file."""
    run, pr = snapshot["run"], snapshot["pr"]
    jobs, merge = snapshot["jobs"], snapshot["merge"]
    for repo in (run["repository"], run["head_repository"], pr["base"]["repo"],
                 pr["head"]["repo"]):
        validate_repo(repo)
    require(run["event"] == "pull_request" and run["path"] == WORKFLOW
            and number(run["workflow_id"]) == WORKFLOW_ID and run["status"] == "completed")
    require(snapshot["workflow_sha256"] == WORKFLOW_SHA256)
    require(pr["state"] == "open" and pr["merged"] is False and pr["base"]["ref"] == "main")
    linked, = run["pull_requests"]
    require(number(linked["number"]) == number(pr["number"]) and linked["base"]["ref"] == "main")
    for side in ("head", "base"):
        require(number(linked[side]["repo"]["id"]) == REPO_ID)
        require(commit(linked[side]["sha"]) == commit(pr[side]["sha"]))
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    tested = commit(snapshot["checkout_sha"])
    require(commit(run["head_sha"]) == head and base != head)
    require(tested == commit(pr["merge_commit_sha"]) == commit(merge["sha"]))
    require([p["sha"] for p in merge["parents"]] == [base, head])
    require(number(jobs["total_count"]) == 1)
    job, = jobs["jobs"]
    require(job["name"] == JOB and job["labels"] == ["ubuntu-latest"]
            and job["status"] == "completed" and job["conclusion"] == run["conclusion"]
            and job["head_sha"] == head and number(job["run_id"]) == number(run["id"])
            and number(job["run_attempt"]) == number(run["run_attempt"]))
    started = run["run_started_at"]
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", started))
    datetime.fromisoformat(started[:-1])
    results = checks(job)
    return {
        "schema": "sf676.pr-checks.v1", "repository": REPOSITORY,
        "repository_id": REPO_ID, "base_ref": "main", "pr": pr["number"],
        "base_sha": base, "head_sha": head, "tested_sha": tested,
        "tested_tree_sha": commit(merge["tree"]["sha"]), "workflow": WORKFLOW,
        "workflow_id": WORKFLOW_ID, "workflow_sha256": WORKFLOW_SHA256,
        "run_id": run["id"], "attempt": run["run_attempt"], "started_at": started,
        "job_id": number(job["id"]), "steps": results,
        "test_status": "PASS" if job["conclusion"] == "success" else "FAIL",
    }


def observe(read_json, read_workflow, read_job_log, *, pr_number, run_id, attempt):
    """Read a single current attempt through callbacks supplied by the trusted caller."""
    prefix = f"/repos/{REPOSITORY}"
    run_path = f"{prefix}/actions/runs/{number(run_id)}"
    run = read_json(run_path)
    require(number(run["id"]) == run_id and number(run["run_attempt"]) == number(attempt))
    pr = read_json(f"{prefix}/pulls/{number(pr_number)}")
    require(number(pr["number"]) == pr_number)
    jobs = read_json(f"{run_path}/jobs")
    job, = jobs["jobs"]
    require(number(job["run_id"]) == run_id and number(job["run_attempt"]) == attempt)
    sha = commit(pr["merge_commit_sha"])
    merge = read_json(f"{prefix}/git/commits/{sha}")
    workflow = read_workflow(REPOSITORY, sha, WORKFLOW)
    require(digest(workflow) == WORKFLOW_SHA256)
    # Fail closed on missing or ambiguous checkout evidence. Never copy log text.
    log = read_job_log(REPOSITORY, number(job["id"]))
    require(isinstance(log, str) and len(log) <= 4 * 1024 * 1024)
    checkout, = re.findall(
        r"^[0-9:.TZ-]+ \[command\]/usr/bin/git log -1 --format=%H\r?\n"
        r"[0-9:.TZ-]+ ([a-f0-9]{40})\r?$", log, re.MULTILINE)
    snapshot = dict(run=run, jobs=jobs, pr=pr, merge=merge,
                    workflow_sha256=digest(workflow), checkout_sha=checkout)
    project(snapshot)
    return snapshot


def prepare(snapshot, output):
    report = project(snapshot)
    body = canonical(report)
    manifest = {"schema": "sf676.local.v1", "delivery": "NOT_ATTEMPTED",
                "file": "checks.json", "bytes": len(body), "sha256": digest(body)}
    output.mkdir(mode=0o700, exist_ok=False)
    with (output / "checks.json").open("xb") as stream:
        stream.write(body)
    with (output / "local-manifest.json").open("xb") as stream:
        stream.write(canonical(manifest))
    return report, manifest


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def main():
    try:
        require(len(sys.argv) == 3)
        with Path(sys.argv[1]).open("rb") as stream:
            data = stream.read(1048577)
        require(len(data) <= 1048576)
        report, _ = prepare(json.loads(data, object_pairs_hook=unique), Path(sys.argv[2]))
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        print("SNAPSHOT_REJECTED", file=sys.stderr)
        return 2
    print("LOCAL_ONLY delivery=NOT_ATTEMPTED test=" + report["test_status"])
    return 0 if report["test_status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
