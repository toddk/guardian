# Automated updates and recovery

The developer stack in the repository root stays independent. The managed
stack uses its own project name and data under `/var/lib/guardian`. Choose
one stack per host. They use the same loopback port. **Already running
a live clone?** Follow [the one-time move](signed-releases.md) to publish
and transfer its database before starting any managed services.

## 1. Bootstrap the repository once

If your repository already has a reviewed lock and green CI, skip the
bootstrap commands. For a new repository, use a connected development
machine with Python 3.12+, uv, Node 22 and the GitHub CLI. From the
repository root, run

```sh
scripts/bootstrap-lock.sh
(cd frontend && npm ci && npm test && npm run build)
uv run --locked pytest -q
uv run --locked mypy src
uv run --locked ruff check src tests migrations deploy scripts
git diff -- pyproject.toml
```

The script resolves the original constraints and then removes those temporary
pins so Dependabot can update transitive dependencies. Review and commit
`uv.lock` and the corresponding `pyproject.toml` together with this milestone.
Without a tracked lock, CI can produce a `python-lock` artifact for inspection
but deliberately fails the required check. Run a PR through CI before
turning on enforcement. Confirm the job called `observer` passes.

After these files reach main, sign in to gh as a repository administrator.
Make sure the dependency graph and Actions are enabled. Review and run

```sh
scripts/configure-github.sh toddk/guardian
```

This enables vulnerability alerts, security updates and squash merging, then
adds a separate main ruleset. It requires a PR, resolved conversations and an
up-to-date passing GitHub Actions `observer` check. It blocks deletion and
force pushes. It leaves existing protections in place. It requires zero
additional approvals so a solo owner and the bot can merge. For multiple
maintainers, consider requiring approvals for privileged changes. An existing
approval requirement may prevent unattended merges. A GitHub plan that
supports rulesets for this repository is required. If setup stops partway,
inspect the applied settings before retrying.

Review branch rules and Actions permissions before enabling either switch.
The signing step uses public Sigstore infrastructure. Repository name, workflow
identity and release metadata can be visible in public transparency logs
even for a private repository. Keep publishing disabled if that is unsuitable.

```sh
python3 scripts/releases.py toddk/guardian
python3 scripts/releases.py toddk/guardian --enable
```

The first command is read-only. The second enables publication and requests
a main build after checking the branch rules and the most recent main
observer result. See [release activation](signed-releases.md#1-publish-from-github).
Confirm the successfully signed package appears in GHCR. Check its visibility,
repository access, and that the package grants this workflow write access.
Enable merging independently after reviewing a Dependabot PR.

```sh
gh variable set GUARDIAN_DEPENDABOT_MERGE --repo toddk/guardian --body true
```

Set either variable to `false` to stop new runs of that automation. Neither
switch cancels in-flight jobs. No personal write token is stored on the Pi.
Codex does not need standing administrator access.

## 2. What runs on GitHub

- Dependabot checks uv, npm, Docker and Actions weekly. Enable security
  notifications in GitHub for vulnerability alerts and failed workflows.
- Only a successful Guardian PR run for a single verified Dependabot commit
  from the same repository is eligible for automatic squash merging. The
  trusted workflow checks head and base, exact file names, package names and
  increasing three-part versions with unchanged major numbers. Only direct
  Python or frontend updates paired with their lockfile qualify. The bot may
  update transitive dependencies in that lock. Version numbers and tests
  cannot guarantee compatibility or exclude a malicious dependency.
- Review lock-only changes, major releases, prereleases, Docker, Actions,
  permission changes and migrations manually. The merge job reads PR data
  through GitHub, never runs PR code, and dispatches main CI after a bot merge.
  If dispatch fails, rerun `gh workflow run ci.yml --ref main`.
- CI runs the full backend and frontend suites, type checks and lint, builds
  ARM64 under emulation and runs the offline image smoke test. Trivy blocks
  fixable HIGH and CRITICAL findings. The daily audit checks the published
  stable image, including unfixed HIGH and CRITICAL findings. Review failed
  audits even when no upstream fix exists. Each release build pulls the
  base images and refreshes Debian packages in the runtime stage. Locked
  dependencies come from a separate build stage. The runtime has no uv,
  pip or ensurepip. Use a new main run to pick up OS fixes between commits.
- Only protected main can publish. A separate job uploads the tested image
  archive to `ghcr.io/toddk/guardian:sha-<commit>`, signs its digest and promotes
  it to `stable` after rechecking main. Tags can move. Each appliance deploys
  the verified digest. Treat workflow, installer and branch policy changes as
  privileged operations.

### When Trivy blocks a release

Open the **Guardian** run summary in GitHub Actions. Each finding lists
the severity, CVE, package, installed version, fixed version and path or
target. Download the **guardian-trivy** JSON artifact within seven days
for the full report. If the scanner produced no report, inspect the
**Scan the ARM64 release candidate** logs for download or scanner errors.

For a Debian finding, check whether the fix has reached the Bookworm
security repository for ARM64. For a Python finding, check the package
path before changing `pyproject.toml`. A bundled copy in another tool can
have its own version. The release stays blocked until a new candidate
passes. The daily audit continues to scan the existing `stable` image
until the replacement is published.

## 3. Install on a Pi

Start with [Pi setup steps 1–5](pi-setup.md) for the OS, Docker, checkout,
fixture rehearsal and live configuration. Stop the local demo. Continue
here on the Pi **after the first signed release is published**. The
managed installation uses the checkout for the host tools only.

### Install the verification tools

From the SSH session on the Pi, run

```sh
cd ~/guardian
sudo apt install skopeo jq
python3 --version
sudo docker compose version
sudo skopeo --version
```

The updater requires system Python 3.11+ and Cosign 3. If Cosign is
missing, review [Sigstore's installation instructions](https://docs.sigstore.dev/cosign/system_config/installation/)
and the [official releases](https://github.com/sigstore/cosign/releases).
The following downloads the current Linux ARM64 binary only if the latest
release is a stable 3.x. It checks the digest from GitHub's release metadata
before installation. This bootstrap relies on GitHub and HTTPS.

```sh
(
  set -eu
  work=$(mktemp -d)
  cd "$work"
  curl -fsSL https://api.github.com/repos/sigstore/cosign/releases/latest -o release.json
  jq -e '.tag_name | startswith("v3.")' release.json >/dev/null
  jq -e '.assets[] | select(.name == "cosign-linux-arm64")' release.json > asset.json
  hash=$(jq -er '.digest | select(startswith("sha256:")) | split(":")[1]' asset.json)
  curl -fsSL "$(jq -er .browser_download_url asset.json)" -o cosign
  printf '%s  cosign\n' "$hash" | sha256sum -c -
  sudo install -m 0755 cosign /usr/local/bin/cosign
  rm cosign asset.json release.json
  cd /
  rmdir "$work"
)
sudo cosign version
```

Stop on any error. Check that the version starts with v3 and that Cosign
is on the system PATH, including for root.

### Check access to the signed image

For a public package, skip login. For a private package use
`sudo docker login ghcr.io` and supply a username and a dedicated
[read-only package token](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)
at the prompts. The account needs package access and the classic token
needs `read:packages`. Keep the credential out of the checkout. Root's
Docker configuration may store it on disk.

```sh
sudo skopeo inspect --no-tags --format '{{.Digest}}' docker://ghcr.io/toddk/guardian:stable
```

Expect `sha256:` followed by a digest. For access denied, check package
visibility and root's credentials. For a missing tag, check the GitHub
`publish` job before proceeding. The updater verifies the signature on
that digest before running the image.

### Install and start once

**Only use this section for a new installation.** If Guardian is already
running from a live clone, return to [Install the service on the Pi](signed-releases.md#install-the-service-on-the-pi).
The one-time `guardian-adopt.service` moves the clone's history first.
If you already ran the updater and saw `127.0.0.1:8000` in use, follow
[the port conflict recovery steps](signed-releases.md#port-8000-already-allocated).

```sh
cd ~/guardian
sudo deploy/install.sh
sudoedit /etc/guardian/update.env
```

For the live setup from step 5, set the following two lines. For a dedicated
simulation host leave the original fixture setting. The updater records the
mode and repository and rejects later changes to them. Do not delete the
state file to switch modes.

```text
GUARDIAN_REPO=toddk/guardian
GUARDIAN_MODE=live
```

The installer copies the reviewed host files and installs the timer.
It leaves both stopped. Start the service manually first.

```sh
sudo systemctl start guardian-update.service
sudo journalctl -u guardian-update.service -n 60 --no-pager
curl -fsS http://127.0.0.1:8000/readyz
```

Look for a successful deployment in the journal and confirm the dashboard
shows the expected mode using [LAN HTTPS](lan-access.md) or
[the SSH tunnel](pi-setup.md#4-try-the-dashboard-with-simulated-data).
The updater is a one-shot task. `inactive (dead)` after a successful run
is normal. The API and worker continue in Docker. Only after the first
successful check, enable polling.

```sh
sudo systemctl enable --now guardian-update.timer
sudo systemctl list-timers guardian-update.timer
```

Every 15 minutes plus jitter the host looks up stable, verifies the exact main
workflow identity and GitHub issuer with Cosign, pulls by digest and checks
architecture, revision and increasing CI run number. The very first install
trusts the currently signed stable channel. The timer requests no inbound
connections. A host-level lock prevents concurrent updates.

The Pi repeats the offline image smoke test with no network, a fresh tmpfs,
no host data and no privileges. It checks migrations, fixture collection,
inventory, probe results, API and dashboard. The full test suite runs in CI.
On upgrade, the service verifies the previous local image, stops the old
stack, snapshots SQLite, checks integrity, migrates, starts the candidate
and requires new collector batches and readiness. An external probe failure
can yield degraded health while collection continues. The latest three
pre-upgrade snapshots are retained after successful deployments. Maintain
separate off-device backups and monitor free space.

The service journal records changes. For push alerts, set the optional private
HTTPS ntfy topic URL and token in the root-only environment file. Use a topic
with publish and subscribe permissions restricted. Messages include deployment
status, repository, revision or error class. No inventory is sent. Delivery
failure leaves deployment state intact. For GitHub-side failures, subscribe
to GitHub Actions and Dependabot notifications separately.

### Operate the managed stack

To check for a new release immediately, run
`sudo systemctl start guardian-update.service`. An unchanged digest leaves the
containers alone. Stopping the timer pauses updates only.

For routine operations after a successful install, paste this shortcut into
each new SSH session. It reads the accepted digest and mode from local state.

```sh
guardian_managed() (
  set -eu
  cd /opt/guardian
  state=$(sudo cat /var/lib/guardian/state.json)
  image=$(printf '%s' "$state" | jq -er 'select(.pending == null) | .current.image')
  mode=$(printf '%s' "$state" | jq -er .mode)
  if [ "$mode" = live ]; then
    if sudo grep -qx GUARDIAN_AGENT_ENV=1 /etc/guardian/update.env; then
      set -- -f agent.yaml "$@"
    fi
    set -- -f compose.yaml -f live.yaml "$@"
  else
    set -- -f compose.yaml "$@"
  fi
  sudo env GUARDIAN_IMAGE="$image" docker compose "$@"
)
guardian_managed ps
guardian_managed logs --tail=60 api worker
```

Before stopping services or editing settings, run
`sudo systemctl stop guardian-update.timer` and check
`sudo systemctl is-active guardian-update.service`. Wait for `inactive`.
For a failed or pending update follow [recovery](#4-recovery-rehearsal).

- **Pause monitoring** with `guardian_managed stop api worker`. Resume with
  `guardian_managed start api worker`.
- **Change live settings** with `sudoedit /etc/guardian/live.yaml`.
  Keep the same mode and default data directory. Validate and recreate
  the services so Docker picks up the updated file.

```sh
guardian_managed run --rm --no-deps migrate python -c 'from guardian.config import load; c=load(); raise SystemExit(c.mode!="live" or str(c.data_dir)!="data")'
```

If validation succeeds, run

```sh
guardian_managed up -d --no-deps --force-recreate api worker
```

After either operation, confirm fresh samples via [step 7](pi-setup.md#7-check-and-operate-guardian)
and resume polling with `sudo systemctl start guardian-update.timer`.
To keep polling off across reboots, use `sudo systemctl disable --now guardian-update.timer`.
For host service changes, re-run the reviewed installer while the timer is stopped.

## 4. Recovery rehearsal

Start with a disposable database on a development machine after building
the frontend. From the project root run

```sh
uv run --locked pytest -q tests/integration/test_operations.py tests/integration/test_release.py tests/unit/test_updates.py
```

The offline tests use synthetic releases, temporary SQLite files, the
in-process API and mocked Docker, registry and ntfy calls. They exercise
first install, two builds, retention, rollback, restoration, restart and
credential redaction. Check that the dashboard tests ran without skips.

### Owner check on a clean ARM64 host

Use a separate disposable Pi or a spare boot disk with empty managed
storage. Keep the existing live Pi running. Follow the new installation
instructions in section 3 with `GUARDIAN_MODE=fixture`. Confirm `uname -m`
reports `aarch64`. Check the dashboard's simulated-data label and compare
the displayed build and API build against the accepted run.

```sh
sudo jq -e 'select(.mode == "fixture" and .pending == null) | .current.run' /var/lib/guardian/state.json
curl -fsS http://127.0.0.1:8000/releasez | jq '{mode,build,complete,oldest}'
```

Rehearse [backup and restoration](#managed-backups) while still on the first
release. Check that the earlier samples survive and new readings appear.
If alerts are enabled, run the [private notification test](#private-notification-test).
Record the build numbers, readiness, history and alert outcomes without
copying inventory or secrets.

### Roll back a signed release

On a disposable fixture installation, deploy two successive successful main
runs. Verify that the digest and run increase in `/var/lib/guardian/state.json`,
samples persist, the UI is reachable only locally and the journal shows both
successful updates. Confirm the signature check rejects an incorrect identity.

A failed migration or health check triggers restoration of the previous
database and local image. The failed digest is quarantined. A first-install
failure leaves the stack stopped. An interrupted update leaves a pending
journal entry and the next run attempts recovery before contacting GHCR.
If restoration itself fails, stop the timer, preserve the entire state
directory and inspect the journal and local images before retrying. Do not
delete the journal, prune rollback images or reset the release counter.
After a fix, dispatch a **new** main run to publish a higher numbered release.

To revert a previously accepted release, first stop the timer and wait
for the service to finish. **This discards measurements collected since the
last upgrade.** Make an independent backup first. Run the following only
when that loss is acceptable and a previous release exists.

```sh
sudo systemctl stop guardian-update.timer
sudo systemctl is-active guardian-update.service  # wait until inactive
sudo systemd-run --wait --pipe --working-directory=/opt/guardian \
  -p EnvironmentFile=/etc/guardian/update.env -p UMask=0077 \
  /usr/bin/python3 -I /opt/guardian/update.py --restore-previous-and-discard-new-data
curl -fsS http://127.0.0.1:8000/readyz
sudo systemctl start guardian-update.timer
```

The updater restores the paired SQLite snapshot, clears incompatible journal
pages and checks the old version against fresh samples. The high-water mark
prevents automatic downgrade. If GitHub is unavailable the existing stack
continues running. Host OS, Docker, Cosign and updater security patches remain
separate administrative responsibilities.

### Managed backups

These commands require the updated **host** updater. A signed image update
alone leaves `/opt/guardian/update.py` unchanged. To install the reviewed
host changes, pause the update timer, wait for the service to be inactive,
run `sudo deploy/install.sh` from the checkout, then resume the timer if
it was enabled. Keep the existing mode and environment file.

Use this helper in the Pi SSH session. It reads the existing root-only
settings without putting credentials on the command line.

```sh
guardian_maintenance() {
  sudo systemd-run --quiet --wait --pipe --working-directory=/opt/guardian \
    -p EnvironmentFile=/etc/guardian/update.env -p UMask=0077 \
    /usr/bin/python3 -I /opt/guardian/update.py "$@"
}
guardian_maintenance --backup
```

The backup uses SQLite's online backup API, including committed WAL pages.
It requires a current release and no pending operation. If an update holds
the lock, wait for it to finish. Record the printed path under
`/var/lib/guardian/manual-<run>-<timestamp>`. Keep the entire directory,
including `release.json`, private. The checksum detects accidental changes.
Only restore copies from trusted storage. Back up configuration and secrets
separately. Keep an encrypted copy off the Pi. Manual backups persist until
you remove them, independently of hourly retention and automatic snapshot
rotation. Monitor free space.

**Restoring discards all later measurements and edits.** It can also bring
back enabled monitors and pending investigation jobs. Check the current
network authorization and cloud settings before restoring. Use this only
for a backup of the **currently accepted image** on the same installation.
For an image change, use the paired rollback procedure above.

1. Stop the timer and wait for `guardian-update.service` to be inactive.
   Make a separate backup of the current data if available.
2. Set `backup_name` to the saved directory's basename. Leave out the path.
   Confirm the name and expected data loss before running the restore.

```sh
guardian_maintenance --restore-backup-and-discard-new-data "${backup_name:?set the saved directory name}"
curl -fsS http://127.0.0.1:8000/readyz
sudo jq '{run: .current.run, highest, pending, failed}' /var/lib/guardian/state.json
```

3. Check for fresh samples, the expected earlier history, an unchanged
   release and no pending operation. Resume the timer if previously enabled.
   If startup fails, leave the timer stopped and preserve the journal and
   snapshot. The next updater run retries pending recovery before polling.

The updater checks the image metadata, checksum, SQLite structure, references
and migration revision before stopping the stack. After replacement it runs
migrations and checks readiness and new collector samples. With both the
updated host and image installed, it also compares the API build with the
expected run. Existing pre-upgrade snapshots without checksums still receive
the database checks.

### Private notification test

Only if you want push alerts, configure `GUARDIAN_NTFY_URL` and
`GUARDIAN_NTFY_TOKEN` in `/etc/guardian/update.env` with mode 0600. Use
a private HTTPS topic with one path segment, without embedded credentials,
query parameters or fragments. Subscribe privately and use the helper above.

```sh
guardian_maintenance --test-notification
```

Expect **Guardian update notification test** on the subscriber. A zero
exit status means the server accepted the request. Confirm receipt
separately. The test leaves the stack and journal untouched. Redirects
and non-2xx responses fail the test. Delivery failures during ordinary
updates do not change the deployment outcome.

## Dashboard update history

Open **Settings → System → Software updates**. Refresh status reads the
latest host report. It does not trigger deployment. The running build
comes from the API. The accepted build comes from host state. The last
known stable build is the most recent verified build seen in the last
20 completed updater checks. Its timestamp matters when registry access
or signature checks fail. A failure before verification cannot establish
the current stable build number.

The host exports only timestamps, build numbers, outcome, stage and
fixed error categories to the existing read-only status mount. An
interrupted process may leave the previous check visible. Check the
timer and journal if the report stops updating. Manual maintenance
and adoption are separate from the scheduled update history.

Existing managed installations need a one-time refresh of the host
files from a reviewed checkout containing this change. Follow the
[managed backup instructions](#managed-backups) for the host installer.
The next completed updater check starts the history. Earlier checks
cannot be reconstructed from the old status file.
