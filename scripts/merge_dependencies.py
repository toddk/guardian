"""Trusted workflow_run policy. No execution or checkout of PR content."""
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

BOT = "dependabot[bot]"
PAIRS = {"pyproject.toml": "uv.lock", "frontend/package.json": "frontend/package-lock.json"}
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def read_manifest(path: str, content: str) -> tuple[dict, dict]:
    deps = {}
    if path == "pyproject.toml":
        doc = tomllib.loads(content)
        for group, items in (("app", doc["project"].pop("dependencies")),
                             ("dev", doc["dependency-groups"].pop("dev"))):
            for item in items:
                name, version = item.split("==")
                if (group, name) in deps:
                    raise ValueError("duplicate dependency")
                deps[group, name] = version
    else:
        doc = json.loads(content)
        for group in ("dependencies", "devDependencies"):
            for name, version in doc.pop(group).items():
                deps[group, name] = version
    return doc, deps


def eligible(path: str, before: str, after: str) -> bool:
    if path not in PAIRS:
        return False
    try:
        base, old = read_manifest(path, before)
        proposed, new = read_manifest(path, after)
        if base != proposed or old.keys() != new.keys() or old == new:
            return False
        for dep, value in old.items():
            if new[dep] == value:
                continue
            a, b = VERSION.fullmatch(value), VERSION.fullmatch(new[dep])
            if not a or not b:
                return False
            start, end = tuple(map(int, a.groups())), tuple(map(int, b.groups()))
            if start[0] != end[0] or start >= end:
                return False
        return True
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True, timeout=45)


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    run = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["workflow_run"]
    if run["path"] != ".github/workflows/ci.yml" or len(run["pull_requests"]) != 1:
        return
    number = int(run["pull_requests"][0]["number"])
    prefix = f"repos/{repo}"
    url = f"{prefix}/pulls/{number}"
    pr = json.loads(gh("api", url))
    sha = run["head_sha"]
    if not (pr["state"] == "open" and not pr["draft"] and pr["user"]["login"] == BOT
            and pr["base"]["ref"] == "main" and pr["head"]["repo"]["full_name"] == repo
            and pr["head"]["sha"] == sha and pr["head"]["ref"].startswith("dependabot/")
            and pr["commits"] == 1 and pr["changed_files"] == 2
            and pr["base"]["sha"] == run["pull_requests"][0]["base"]["sha"]):
        return
    commit = json.loads(gh("api", f"{prefix}/commits/{sha}"))
    if (not commit["commit"]["verification"]["verified"]
            or (commit["author"] or {}).get("login") != BOT):
        return
    files = json.loads(gh("api", f"{url}/files"))
    paths = {f["filename"] for f in files if f["status"] == "modified"}

    def manifest(path: str, ref: str) -> str:
        return gh("api", "-H", "Accept: application/vnd.github.raw+json",
                  f"{prefix}/contents/{path}?ref={ref}")

    for path, lock in PAIRS.items():
        if paths != {path, lock}:
            continue
        if eligible(path, manifest(path, pr["base"]["sha"]), manifest(path, sha)):
            # GitHub enforces required checks and the expected head atomically.
            result = json.loads(gh("api", "-X", "PUT", f"{url}/merge", "-f", f"sha={sha}",
                                   "-f", "merge_method=squash"))
            if not result["merged"]:
                raise RuntimeError("GitHub refused merge")
            # GITHUB_TOKEN pushes do not cause a new push workflow.
            gh("workflow", "run", "ci.yml", "--ref", "main")


if __name__ == "__main__":
    main()
