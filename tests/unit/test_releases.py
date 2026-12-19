import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import yaml

from scripts.releases import releases

REPO = "owner/guardian"
SHA = "a" * 40


def github(*, protected=True, strict=True, event="push", observer="success",
           publish="skipped", enabled=False, admin=True, head=SHA):
    rules = [{"type": "pull_request"}, {
        "type": "required_status_checks",
        "parameters": {"strict_required_status_checks_policy": strict,
                       "required_status_checks": [{"context": "observer", "integration_id": 15368}]},
    }]
    run = {"id": 5, "status": "completed", "html_url": "test", "event": event,
           "head_branch": "main", "head_sha": SHA, "head_repository": {"full_name": REPO}}
    jobs = [{"name": "observer", "conclusion": observer},
            {"name": "publish", "conclusion": publish}]
    lookup = {
        "": {"default_branch": "main", "permissions": {"admin": admin}},
        "/rules/branches/main": rules,
        f"/actions/workflows/ci.yml/runs?branch=main&head_sha={SHA}&per_page=100": {"workflow_runs": [run]},
        "/actions/runs/5/jobs?filter=latest": {"jobs": jobs},
    }
    heads = iter([SHA, head])

    def request(action, path, *args):
        if action != "api":
            return ""
        resource = path.removeprefix("repos/" + REPO)
        if resource == "/branches/main":
            return json.dumps({"commit": {"sha": next(heads)}, "protected": protected})
        if resource == "/actions/variables?per_page=100":
            return "true" if enabled else ""
        return json.dumps(lookup[resource])

    return Mock(side_effect=request)


def test_status_is_read_only_and_published_commit_is_idempotent():
    for runner, enable in [(github(), False), (github(enabled=True, publish="success"), True)]:
        releases(REPO, enable=enable, gh=runner)
        assert all(c.args[0] == "api" for c in runner.call_args_list)


@pytest.mark.parametrize("failure", [
    {"event": "pull_request"}, {"observer": "failure"}, {"observer": "skipped"},
    {"strict": False}, {"protected": False}, {"admin": False}, {"head": "b"*40},
])
def test_activation_fails_closed(failure):
    runner = github(**failure)
    with pytest.raises(RuntimeError):
        releases(REPO, enable=True, gh=runner)
    assert all(c.args[0] == "api" for c in runner.call_args_list)


def test_activation_dispatches_main_without_enabling_merges():
    runner = github()
    releases(REPO, enable=True, gh=runner)
    assert [c for c in runner.call_args_list if c.args[0] != "api"] == [
        call("variable", "set", "GUARDIAN_RELEASES", "--repo", REPO, "--body", "true"),
        call("workflow", "run", "ci.yml", "--repo", REPO, "--ref", "main"),
    ]


def test_signed_candidate_verified_before_stable_promotion():
    workflow = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    script = workflow["jobs"]["publish"]["steps"][-1]["run"]
    assert script.index("cosign sign") < script.index("cosign verify") < script.index(":stable")
    assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in script
    assert ".github/workflows/ci.yml@refs/heads/main" in script
    assert script.count('-a "run=$GITHUB_RUN_NUMBER" -a "revision=$GITHUB_SHA"') == 2
