# Automated updates and recovery

The developer stack in the repository root stays independent. The managed
stack uses its own project name and data under `/var/lib/guardian`. Choose
one stack per host. They use the same loopback port. Switching stacks does
not transfer existing data. Back up existing installations separately first.

## 1. Bootstrap the repository once

Use a connected development machine with Python 3.12+, uv, Node 22 and the
GitHub CLI. From the repository root, run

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
but deliberately fails the required check. Run a PR through CI before turning
on enforcement. Confirm the job called `observer` passes.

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
gh variable set GUARDIAN_RELEASES --repo toddk/guardian --body true
gh workflow run ci.yml --repo toddk/guardian --ref main
```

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
  audits even when no upstream fix exists. A manual main run rebuilds base
  layers when an OS fix ships without a tag change.
- Only protected main can publish. A separate job uploads the tested image
  archive to `ghcr.io/toddk/guardian:sha-<commit>`, signs its digest and promotes
  it to `stable` after rechecking main. Tags can move. Each appliance deploys
  the verified digest. Treat workflow, installer and branch policy changes as
  privileged operations.

## 3. Install on a Pi

Use a dedicated 64-bit Linux Pi with systemd, Python 3.11+, Docker Engine
with Compose v2, Skopeo and Cosign 3 on the system PATH. Use trusted package
sources and verified releases. Confirm Docker can run linux/arm64 images.
For a private package, use a dedicated read-only package credential with
access to this package via `sudo docker login ghcr.io`. Verify root's Skopeo
and Cosign can read the same package. Protect Docker credentials on disk.

From a reviewed checkout run

```sh
sudo deploy/install.sh
sudoedit /etc/guardian/update.env
sudo systemctl start guardian-update.service
sudo journalctl -u guardian-update.service -n 60
curl -fsS http://127.0.0.1:8000/readyz
sudo systemctl enable --now guardian-update.timer
```

The installer copies the reviewed host files and installs the timer. It
does not start a service. Use fixture mode for the first rehearsal. Every
15 minutes plus jitter the host looks up stable, verifies the exact main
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

### Live mode is a separate opt-in

For a **fresh** deployment only, after reviewing the network authorization
steps in [Pi validation](pi-validation.md), install a live configuration
at `/etc/guardian/live.yaml` readable by container group 10001 (owner root,
mode 0640). Keep the default data directory and set `GUARDIAN_MODE=live` in
the host environment file before the first service run. Only the worker
uses host networking. Verify Linux ping socket permissions for group 10001
and passive discovery on the actual Pi. No privileged container is used.
Configuration, mode, and host service updates require owner review.
Changing the mode or repository of a recorded deployment fails closed.
Re-run the reviewed installer to upgrade host files while the timer is stopped.

## 4. Recovery rehearsal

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
