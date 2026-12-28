import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from deploy import update
from scripts import merge_dependencies as policy


def package(version):
    return json.dumps({"name": "guardian", "dependencies": {"demo": version}, "devDependencies": {}})


@pytest.mark.parametrize("version,expected", [
    ("1.2.4", True), ("1.3.0", True), ("1.2.3", False), ("1.2.2", False),
    ("2.0.0", False), ("^1.3.0", False), ("1.3.0-beta", False), ("git+https://invalid", False),
])
def test_version_policy(version, expected):
    assert policy.eligible("frontend/package.json", package("1.2.3"), package(version)) is expected


def test_no_unrelated_edits():
    path = "pyproject.toml"
    original = Path(path).read_text()
    _, deps = policy.read_manifest(path, original)
    version = deps["app", "dnspython"]
    base, patch = version.rsplit(".", 1)
    bump = original.replace(f"dnspython=={version}", f"dnspython=={base}.{int(patch)+1}")
    assert policy.eligible(path, original, bump)
    assert not policy.eligible(path, original, bump + "\n[build-system]\nrequires=[]\n")
    assert not policy.eligible("Dockerfile", original, bump)
    assert not policy.eligible(path, original, bump.replace("dnspython", "unrelated"))
    malicious = json.loads(package("1.2.4"))
    malicious["scripts"] = {"postinstall": "something"}
    assert not policy.eligible("frontend/package.json", package("1.2.3"), json.dumps(malicious))


def test_automation_permissions():
    root = Path(".github/workflows")
    ci = yaml.safe_load((root / "ci.yml").read_text())
    assert ci["permissions"] == {"contents": "read"}
    publish = ci["jobs"]["publish"]
    assert publish["needs"] == "observer" and "github.ref_protected" in publish["if"]
    assert "pull_request" in publish["if"]
    merge = yaml.safe_load((root / "dependencies.yml").read_text())["jobs"]["merge"]
    assert merge["steps"][0]["with"]["ref"] == "main"
    assert "GUARDIAN_DEPENDABOT_MERGE" in merge["if"]


def test_trivy_gates_the_same_archive_that_is_published():
    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    steps = ci["jobs"]["observer"]["steps"]
    scan = next(s for s in steps if s.get("uses", "").startswith("aquasecurity/trivy-action@"))
    upload = next(s for s in steps if s.get("with", {}).get("name") == "arm64")
    assert steps.index(scan) < steps.index(upload)
    assert scan["with"]["input"] == upload["with"]["path"] == "/tmp/guardian.tar"
    assert scan["with"]["scanners"] == "vuln"
    assert set(scan["with"]["severity"].split(",")) == {"HIGH", "CRITICAL"}
    assert scan["with"]["exit-code"] == "1" and not scan.get("continue-on-error")
    assert not scan.get("if")


def test_candidate_pinned_and_verified(tmp_path, monkeypatch):
    deploy = update.Deployment(tmp_path, "owner/guardian", "fixture")
    digest = "sha256:" + "a" * 64
    image = "ghcr.io/owner/guardian@" + digest
    labels = {"guardian.run": "3", "org.opencontainers.image.revision": "b" * 40}
    info = [{"Architecture": "arm64", "Os": "linux", "Config": {"Labels": labels}}]
    runner = Mock(side_effect=[digest, "", "", json.dumps(info)])
    monkeypatch.setattr(update, "command", runner)
    assert deploy.candidate()["image"] == image
    verify = runner.call_args_list[1].args
    assert verify[:2] == ("cosign", "verify")
    assert "https://github.com/owner/guardian/.github/workflows/ci.yml@refs/heads/main" in verify
    assert verify[-1] == runner.call_args_list[2].args[-1] == image
    deploy.state["highest"] = 4
    runner.side_effect = [digest, "", "", json.dumps(info)]
    with pytest.raises(ValueError):
        deploy.candidate()
    deploy.state["failed"] = image
    runner.side_effect = [digest]
    assert deploy.candidate() is None


def test_bad_signature_never_runs_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(update, "check_first_install", Mock())
    runner = Mock(side_effect=["sha256:" + "1"*64, subprocess.CalledProcessError(1, "cosign")])
    monkeypatch.setattr(update, "command", runner)
    with pytest.raises(subprocess.CalledProcessError):
        update.Deployment(tmp_path, "owner/repo", "live").update()
    assert runner.call_count == 2
    assert not (tmp_path / "state.json").exists()


@pytest.mark.parametrize("failure", [OSError("private detail"), None])
def test_notification_failure_is_nonfatal_and_redacted(monkeypatch, capsys, failure):
    monkeypatch.setenv("GUARDIAN_NTFY_URL", "https://example.org/private_topic")
    monkeypatch.setenv("GUARDIAN_NTFY_TOKEN", "private_token")
    connection = Mock()
    connection.request.side_effect = failure
    connection.getresponse.return_value.status = 503
    monkeypatch.setattr(update.http.client, "HTTPSConnection", Mock(return_value=connection))
    update.notify("deployed")
    connection.close.assert_called_once()
    captured = capsys.readouterr()
    assert captured.out == "deployed\n"
    assert captured.err == "ntfy notification failed\n"


def test_no_secret_in_commands(monkeypatch):
    monkeypatch.setenv("GUARDIAN_NTFY_TOKEN", "dummy")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    runner = Mock(return_value="ok")
    monkeypatch.setattr(subprocess, "check_output", runner)
    assert update.command("docker", "compose", "config") == "ok"
    assert "GUARDIAN_NTFY_TOKEN" not in runner.call_args.kwargs["env"]
    assert "OPENAI_API_KEY" not in runner.call_args.kwargs["env"]
    assert runner.call_args.kwargs["stderr"] == subprocess.PIPE


def test_private_notification_check_is_explicit(monkeypatch, capsys):
    monkeypatch.setattr(update.sys, "argv", ["update.py", "--test-notification"])
    monkeypatch.setenv("GUARDIAN_NTFY_URL", "https://notify.example:8443/private_topic")
    monkeypatch.setenv("GUARDIAN_NTFY_TOKEN", "private_token")
    connection = Mock()
    connection.getresponse.return_value.status = 202
    factory = Mock(return_value=connection)
    monkeypatch.setattr(update.http.client, "HTTPSConnection", factory)
    update.cli()
    factory.assert_called_once_with("notify.example", 8443, timeout=8)
    connection.request.assert_called_once_with(
        "POST", "/private_topic", b"Guardian update notification test",
        {"Authorization": "Bearer private_token"})
    connection.getresponse.return_value.status = 302
    with pytest.raises(SystemExit):
        update.cli()
    assert factory.call_count == 2
    assert "private" not in str(capsys.readouterr())


@pytest.mark.parametrize("url", [
    "", "http://notify.example/topic", "https://user:key@notify.example/topic",
    "https://notify.example/path/topic", "https://notify.example/topic?secret",
    "https://notify.example/topic#secret", "https://notify.example/to\npic",
])
def test_invalid_or_disabled_topic_never_connects(url, monkeypatch):
    monkeypatch.setenv("GUARDIAN_NTFY_URL", url)
    connection = Mock()
    monkeypatch.setattr(update.http.client, "HTTPSConnection", connection)
    assert not update.notify("Guardian test")
    connection.assert_not_called()


@pytest.mark.parametrize("error", [
    RuntimeError("private"), subprocess.CalledProcessError(1, ["docker", "private"], stderr="private")
])
def test_unexpected_updater_error_never_echoes_details(error, monkeypatch, capsys):
    monkeypatch.delenv("GUARDIAN_NTFY_URL", raising=False)
    monkeypatch.setattr(update, "main", Mock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        update.cli()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "requires attention" in output.out and "private" not in str(output)


@pytest.mark.parametrize("case", ["clean", "stale", "unverified", "foreign", "workflow", "extra"])
def test_trusted_workflow_merge(monkeypatch, tmp_path, case):
    repo = "owner/repo"
    event = tmp_path / "event"
    run = {"path": ".github/workflows/ci.yml", "head_sha": "tested",
           "pull_requests": [{"number": 7, "base": {"sha": "base"}}]}
    event.write_text(json.dumps({"workflow_run": run}))
    monkeypatch.setenv("GITHUB_REPOSITORY", repo)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    pr = {"state": "open", "draft": False, "user": {"login": policy.BOT},
          "head": {"sha": "changed" if case == "stale" else "tested", "ref": "dependabot/npm/bump",
                   "repo": {"full_name": "other/repo" if case == "foreign" else repo}},
          "base": {"sha": "base", "ref": "main"}, "commits": 1,
          "changed_files": 3 if case == "extra" else 2}
    commit = {"commit": {"verification": {"verified": case != "unverified"}},
              "author": {"login": policy.BOT}}
    paths = ["frontend/package.json", "frontend/package-lock.json"]
    if case == "workflow":
        paths[1] = ".github/workflows/ci.yml"
    files = [{"filename": path, "status": "modified"} for path in paths]
    github = Mock(side_effect=[json.dumps(pr), json.dumps(commit), json.dumps(files),
                               package("1.0.0"), package("1.0.1"), '{"merged":true}', ""])
    monkeypatch.setattr(policy, "gh", github)
    policy.main()
    writes = [c.args for c in github.call_args_list if "PUT" in c.args]
    if case == "clean":
        assert len(writes) == 1 and "sha=tested" in writes[0]
        assert github.call_args.args == ("workflow", "run", "ci.yml", "--ref", "main")
    else:
        assert not writes


def test_missing_signature_and_unchanged_status(tmp_path, monkeypatch):
    (tmp_path / "status").mkdir()
    host = update.Deployment(tmp_path, "example/guardian", "live")
    digest = "sha256:" + "5"*64
    host.state.update(current={"image": host.registry+"@"+digest, "run": 92}, highest=92)
    runner = Mock(side_effect=[digest, "sha256:"+"6"*64,
                               subprocess.CalledProcessError(10, "cosign", stderr="no signatures found")])
    monkeypatch.setattr(update, "command", runner)
    host.update()
    with pytest.raises(subprocess.CalledProcessError):
        host.update()
    failure, prior = host.checks
    assert prior["available"] == 92 and prior["outcome"] == "unchanged"
    assert failure["stage"] == "signature" and failure["reason"] == "missing_signature"
    assert failure["available"] is None and host.state["highest"] == 92
