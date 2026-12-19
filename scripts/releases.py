"""Check the protected main build, then optionally enable and request signing."""
import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable


def github(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True, timeout=60).strip()


def releases(repo: str, *, enable: bool = False, gh: Callable[..., str] = github) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Expected OWNER/REPOSITORY")
    prefix = f"repos/{repo}"

    def read(path: str) -> dict:
        return json.loads(gh("api", f"{prefix}/{path}"))

    info = json.loads(gh("api", prefix))
    if info["default_branch"] != "main":
        raise RuntimeError("Guardian publishes only from the main branch.")
    branch = read("branches/main")
    sha = branch["commit"]["sha"]
    if not branch["protected"]:
        raise RuntimeError("Protect main first. See scripts/configure-github.sh and docs/updates.md.")
    rules = json.loads(gh("api", f"{prefix}/rules/branches/main"))
    required = any(
        r["type"] == "required_status_checks"
        and r["parameters"]["strict_required_status_checks_policy"]
        and any(check["context"] == "observer" and check.get("integration_id") == 15368
                for check in r["parameters"]["required_status_checks"])
        for r in rules
    )
    if not required or not any(r["type"] == "pull_request" for r in rules):
        raise RuntimeError("Check the main ruleset for PRs and a strict GitHub Actions observer check.")
    runs = read(f"actions/workflows/ci.yml/runs?branch=main&head_sha={sha}&per_page=100")
    run = next((item for item in runs["workflow_runs"]
                if item["event"] in ("push", "workflow_dispatch")
                and item["head_sha"] == sha and item["head_branch"] == "main"
                and item["head_repository"]["full_name"].lower() == repo.lower()), None)
    if not run:
        raise RuntimeError("No main build for this commit. Run ci.yml on main and check again.")
    print(f"Protected main {sha[:12]} · {run['html_url']}")
    jobs = read(f"actions/runs/{run['id']}/jobs?filter=latest")
    results = {job["name"]: job["conclusion"] for job in jobs["jobs"]}
    if run["status"] != "completed" or results.get("observer") != "success":
        raise RuntimeError("The current main build must finish with a successful observer job.")
    if "publish" not in results:
        raise RuntimeError("Missing publish job. Check the workflow on main.")
    enabled = gh("api", f"{prefix}/actions/variables?per_page=100", "--paginate", "--jq",
                 '.variables[] | select(.name == "GUARDIAN_RELEASES") | .value') == "true"
    print(f"Observer passed · publish {results['publish']} · releases {'on' if enabled else 'off'}")
    if not enable:
        print("Read-only check complete. Review docs/signed-releases.md before enabling.")
        return
    if not info["permissions"]["admin"]:
        raise RuntimeError("Sign in with repository administrator access to enable releases.")
    if enabled and results["publish"] == "success":
        print("This commit has already been published.")
        return
    if read("branches/main")["commit"]["sha"] != sha:
        raise RuntimeError("Main changed during checks. Retry after CI finishes.")
    if not enabled:
        gh("variable", "set", "GUARDIAN_RELEASES", "--repo", repo, "--body", "true")
        print("Signed releases enabled. Dependabot merge policy unchanged.")
    gh("workflow", "run", "ci.yml", "--repo", repo, "--ref", "main")
    print(f"Build requested. Check https://github.com/{repo}/actions/workflows/ci.yml")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", metavar="OWNER/REPO")
    parser.add_argument("--enable", action="store_true",
                        help="Enable signing and dispatch main CI. Sigstore metadata is public.")
    args = parser.parse_args()
    try:
        releases(args.repo, enable=args.enable)
    except FileNotFoundError:
        print("Install GitHub CLI and run gh auth login.", file=sys.stderr)
        return 1
    except (subprocess.SubprocessError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
