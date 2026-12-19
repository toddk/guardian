# Move a running Pi to signed releases

Use this walkthrough if Guardian already runs from a clone on your Pi and
you want to keep its live history. For a new Pi, follow
[the initial installation guide](pi-setup.md). The one-time move uses the
existing live configuration and local HTTPS proxy. Afterward the Pi checks
for new signed images every 15 minutes. No inbound connection is required.

## 1. Publish from GitHub

On your development machine, merge the 3.7 PR into `main`. Wait for the
**Guardian** run on that main commit to pass **observer**. A passing PR
alone does not publish. If you need a fresh main build, run
`gh workflow run ci.yml --repo toddk/guardian --ref main`.

Install the GitHub CLI if needed. From the updated checkout, run

```sh
gh auth status
python3 scripts/releases.py toddk/guardian
```

Sign in with `gh auth login` if prompted. The Python command only reads
repository status. It checks main's rulesets, the build of the current
commit, the publish job and the release switch. If protection is missing,
review [the repository setup instructions](updates.md#1-bootstrap-the-repository-once)
and `scripts/configure-github.sh`. The following **changes repository
settings** and requires administrator access. Skip it if the Guardian
ruleset already exists.

```sh
scripts/configure-github.sh toddk/guardian
python3 scripts/releases.py toddk/guardian
```

The checker expects the PR and strict GitHub Actions `observer` rules from
that script. Review existing rules before adding another ruleset. Check
that Actions can publish to the Guardian package in GHCR. Sigstore uses the
GitHub workflow identity. The repository name, identity and release metadata
can appear in public transparency logs. No private signing key is required.

When ready, enable releases and request the first signed build.

```sh
python3 scripts/releases.py toddk/guardian --enable
```

This sets `GUARDIAN_RELEASES=true` and dispatches main CI when needed.
It leaves automatic dependency merging unchanged. If dispatch fails after
the variable was set, the switch stays on. Check Actions before retrying.
To pause future publication use
`gh variable set GUARDIAN_RELEASES --repo toddk/guardian --body false`.

Wait for **publish** to succeed in [Guardian Actions](https://github.com/toddk/guardian/actions/workflows/ci.yml).
The job signs the tested digest, checks the signature against the main
workflow identity, run number and revision, then confirms the `stable` tag
points to that digest. Rerun the read-only check above. Expect
**publish success** and **releases on**. Keep the clone running until then.

## 2. Prepare the Pi

Connect to the Pi over SSH. Back up your live database using
[step 7](pi-setup.md#7-check-and-operate-guardian) and keep an off-device
copy. Leave both the original worker and API running after the backup.
Avoid starting investigations or editing devices during the move.
An interrupted cloud request can be retried.

```sh
cd ~/guardian
git switch main
git pull --ff-only
git log -1 --oneline
sudo docker compose ls
df -h /var/lib
```

Confirm the checkout includes 3.7. Note the project that runs the API
and worker (normally `guardian`). The separate proxy is `guardian-lan`.
Allow space for a second database, its SQLite journal, the new image and
future backups. Stop if you already use a managed installation.

Follow [Install the verification tools](updates.md#install-the-verification-tools)
and [Check access to the signed image](updates.md#check-access-to-the-signed-image).
Return here after `skopeo inspect` prints the digest. The installer copies
the host tools without starting services.

```sh
sudo deploy/install.sh
sudoedit /etc/guardian/update.env
```

Set the following values, editing existing lines in place.

```text
GUARDIAN_REPO=toddk/guardian
GUARDIAN_MODE=live
GUARDIAN_CLONE_PROJECT=guardian
```

Use your actual Compose project name. Keep `/etc/guardian/live.yaml`.
If your clone uses `deploy/agent.yaml` for device edits or investigations,
also set `GUARDIAN_AGENT_ENV=1` and keep both `/etc/guardian/api.env` and
`/etc/guardian/worker.env` root-only. For private deployment alerts, enter
the optional ntfy URL and token in the same root-only `update.env`.
Never paste these files into a ticket or commit them.

## 3. Move the live history once

Start **guardian-adopt** first. Starting the normal updater on an empty
host is the separate new-install path. Leave the timer off during the move.

```sh
sudo systemctl start guardian-adopt.service
sudo journalctl -u guardian-adopt.service -n 50 --no-pager
```

The service checks the running containers, named volume, live configuration,
signed ARM64 image and offline tests before downtime. It then stops the
original API and worker, mounts their volume read-only and copies the live
database and journal into the new installation. It validates the copy,
runs migrations and waits for fresh samples. The original named volume
and stopped containers remain available. Keep them until you have verified
the move and a separate backup. Avoid `docker compose down -v`.

If the journal reports a successful move, check readiness and open your
usual dashboard, for example [the wired Pi on port 9443](https://192.168.1.73:9443/).
Confirm the dashboard says **Live data**, your labels and recent history
are present, and timestamps are advancing. The existing HTTPS password,
port and certificate stay with the separate proxy.

```sh
curl -fsS http://127.0.0.1:8000/readyz
sudo jq '{mode, adopted_from, current, highest}' /var/lib/guardian/state.json
```

After verification, enable polling.

```sh
sudo systemctl enable --now guardian-update.timer
sudo systemctl list-timers guardian-update.timer
```

Use [managed operations](updates.md#operate-the-managed-stack) from now on.
The old clone and managed service share a port. Keep the old containers
stopped. Subsequent deployments take a fresh backup before migrating.
The host updater and HTTPS proxy still require separate reviewed upgrades.

## If the move fails

- **Before the original containers stop**, resolve the reported project,
  credentials, registry, configuration or verification issue. The default
  clone volume must be named `<project>_guardian-data`. The importer refuses
  other writers and a populated managed data directory.
- **During the move**, Guardian tries to stop the managed stack, set aside
  partial data under `/var/lib/guardian/failed-import-<run>-<time>` and restart the
  original containers. Check readiness before retrying. Protect any failed
  copy like your live inventory. After recovery the normal updater remains
  blocked until adoption succeeds.
- **After interruption**, check `sudo jq 'has("pending")' /var/lib/guardian/state.json`.
  If it prints `true`, run `sudo systemctl start guardian-update.service`
  once to recover, then inspect its journal. Leave the timer off. If
  recovery fails, preserve state, both databases and the old containers.
  Never clear the journal by hand.
- **After a successful move**, the original clone is a historical copy.
  Restarting it in place of the new deployment would lose access to newer
  measurements. See [managed recovery](updates.md#4-recovery-rehearsal).
