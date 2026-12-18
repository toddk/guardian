#!/bin/sh
# Run from the project root once, before enabling dependency automation.
set -eu
test -f pyproject.toml
# Resolve once with the original milestone 1 constraints, preserving those
# versions as the starting point in the lockfile.
uv lock
python3 - <<'PY'
from pathlib import Path
import subprocess

path = Path("pyproject.toml")
before = path.read_text()
marker = "# Transitive runtime versions used for local verification"
base, found, tail = before.partition(marker)
if found:
    # Refuse to remove any unrelated settings added after the constraints.
    import tomllib
    document = tomllib.loads(before)
    del document["tool"]["uv"]["constraint-dependencies"]
    if not document["tool"]["uv"]:
        del document["tool"]["uv"]
    if tomllib.loads(base) != document:
        raise SystemExit("Review the end of pyproject.toml")
    path.write_text(base.rstrip() + "\n")
    try:
        subprocess.run(["uv", "lock"], check=True)
    except BaseException:
        path.write_text(before)
        raise
PY
uv sync --locked
