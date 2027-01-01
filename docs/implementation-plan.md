# Implementation plan

## Where to resume

On 2026-12-29 the owner confirmed Pi verification of milestones 4.12
through 4.14. Milestone 5.1 adds the opt-in integration framework.
Validate its interface readings on the Pi before relying on them.
The next planned integration is DNS telemetry in 5.2.

**Milestone 4 has passed the local fixture rehearsal.** The clean ARM64
installation and signed rollback still need owner verification.

On 2026-12-19 the owner confirmed live clone adoption on the Pi at run 66.
The timer then verified and deployed signed run 68 (commit `fdfac8f92420`).
Both managed containers were running, readiness returned `ok`, and the
updater reported no pending or failed release. The dashboard build label
was added separately in `7ed8249` and still needs confirmation on the Pi.

Continue with the [owner rehearsal](updates.md#owner-check-on-a-clean-arm64-host)
on a disposable fixture installation. Keep the live Pi running. Verify
private update notifications if enabled.

## 1. Working network observer

- [x] Create engineering rules, architecture, threat model and setup instructions.
- [x] Add typed configuration, migrations, WAL persistence and a separate scheduler.
- [x] Implement fixture inventory and probes, live Linux probes and opt-in passive discovery.
- [x] Add read-only API, same-origin dashboard, pagination and freshness indicators.
- [x] Exercise restart persistence, migration round trip, restricted targets and mocked probes.
- [x] Provide Docker Compose, ARM64 CI build configuration and manual Pi validation steps.
- [x] Resolve and commit uv.lock in a connected environment. Run Ruff and mypy.
- [ ] Verify browser rendering, native loopback serving, Docker startup and ARM64 build.
- [ ] Run the [manual Pi checklist](pi-validation.md) with operator authorization.

### Original milestone 1 verification

| Command or check | Result |
| --- | --- |
| `.venv/bin/python -m pytest -q` | 32 passed on macOS arm64, Python 3.13.2 |
| `.venv/bin/alembic upgrade head` and `.venv/bin/alembic current` | Revision 001 at head |
| `python3 -m pip --python .venv check` | No broken requirements |
| `npm ci --offline`, `npm test`, `npm run build` in frontend | Clean cached install, 2 tests passed, TypeScript and Vite build passed |
| `docker compose config --quiet` | Passed |
| Fixture smoke test | Separate worker, temporary SQLite, accelerated intervals. Second worker rejected. ASGI returned 200 for dashboard, readiness, overview, inventory and metrics. Samples grew from 5 to 11 and devices from 4 to 5. |

The shell could not resolve PyPI and uv 0.8.22 panicked initializing macOS
system configuration during offline locking. Python packages came from cached
wheels. Direct versions and runtime constraints are pinned in pyproject.toml.
Ruff and mypy were unavailable. The sandbox denied Uvicorn's loopback bind
and Docker daemon access. No real network probes or discovery were performed.
CI has been defined but has not run here.

## 1.5. Automated maintenance and delivery

- [x] Add weekly Dependabot monitoring and an owner script for GitHub security settings and a protected main branch.
- [x] Restrict automated merges to tested, verified Dependabot version changes.
- [x] Add ARM64 fixture tests, Trivy scans, GHCR publishing and keyless signing.
- [x] Add systemd polling, verification, offline smoke tests, SQLite snapshots, readiness checks, rollback and optional notifications.
- [x] Test policy decisions and recovery locally with simulated GitHub, registry and Docker calls.
- [x] Generate and commit uv.lock and pass connected CI.
- [ ] Review remaining temporary transitive constraints before relaxing them.
- [x] Publish signed builds from protected main and verify timed deployment on the Pi.
- [ ] Confirm the intended Dependabot auto-merge setting separately from release publishing.
- [ ] Validate alerts and rollback on a disposable installation.

See [delivery and recovery](updates.md). Configuration in source does not activate remote settings.

## 2. Deterministic incidents

- [x] Add event and incident migrations, deduplication, recovery hysteresis and baselines.
- [x] Test simulated outages, repeated events, recovery and insufficient evidence.
- [x] Add retention and aggregation jobs plus an incident feed with evidence.

[Rule behavior and demo](incidents.md) · [Pi upgrade](pi-setup.md#upgrading-an-existing-pi-to-incident-history)

## 3. Bounded investigation

- [x] Build a durable queue, leases, policy dispatcher, fake provider and opt-in model.
- [x] Validate evidence, enforce budgets and test unavailable providers and restart recovery.
- [x] Expose authenticated investigation controls and audit history.

[Investigation setup and limits](investigations.md). Real SDK, live model and
Pi deployment checks still need a connected environment and explicit opt-in.

## 3.5. Enhanced device discovery and inventory

- [x] Add opt-in targeted ARP resolution, mDNS hostname hints and offline vendor lookup.
- [x] Add authenticated labels, trust settings, address history and an edit log.
- [x] Monitor selected devices with evidence-based incidents and optional tab notifications.
- [ ] Verify on the Pi with authorized devices and the updated HTTPS proxy.

[Pi migration and setup](device-inventory.md)

## 3.6. Device troubleshooting

- [x] Compare a selected device check with gateway, DNS, HTTPS and incident history.
- [x] Show peer replies, IP changes, uncertainty and suggested checks locally.
- [x] Offer an authenticated review of saved evidence with the configured investigator.
- [ ] Verify a monitored device and the updated HTTPS proxy on the Pi.

[Device troubleshooting walkthrough](device-troubleshooting.md)

## 3.7. Signed releases and Pi migration

- [x] Resolve the CI lint and dependency issues and refresh runtime packages.
- [x] Check main's release readiness and provide explicit opt-in publishing.
- [x] Verify the signature and annotations before promotion and check the stable digest.
- [x] Transfer the stopped clone's live database and WAL from a read-only volume.
- [x] Test invalid data, preflight refusal, failed startup and interrupted migration locally.
- [x] Run the ARM64 transfer rehearsal in CI and publish from protected main.
- [x] Verify live adoption, scheduled polling, signature verification and successful upgrade on the Pi.
- [x] Show the running API version and GitHub Actions build number in the dashboard header.
- [ ] Compare the dashboard build number with `current.run` on the Pi after deployment.
- [ ] Verify notifications and rehearse rollback on disposable hardware or a fixture installation.

[Publish and move an existing Pi](signed-releases.md)

## 4. Operational hardening

- [x] Provide opt-in [authenticated LAN access over HTTPS](lan-access.md).
- [x] Verify authenticated LAN HTTPS access and post-deployment readiness on the Pi.
- [x] Verify authenticated edits and investigation audit history across fixture restore and restart.
- [x] Check log redaction, backup rotation, retention and private update alerts with mocked delivery.
- [x] Add [online backups and same-release restoration](updates.md#managed-backups) with preflight checks.
- [x] Check the expected build and fresh probe batches during managed startup.
- [x] Answer [local follow-up questions](investigations.md#ask-about-this-run) from audited probe history.
- [ ] Verify a clean signed ARM64 deployment, rollback and new samples on disposable owner hardware.
- [ ] Confirm private ntfy receipt on the subscriber if configured.

The [offline rehearsal](updates.md#4-recovery-rehearsal) runs Alembic,
fixture collection, the in-process API and SQLite WAL recovery with simulated
release and Docker operations. No live probes, real alerts or Pi changes
are involved. Install the updated host updater separately from the signed
image to use the new maintenance commands.

## 4.5. External service monitoring

- [x] Add migration 005, authenticated service management, device links and edit history.
- [x] Collect bounded DNS and HTTPS checks and read Statuspage, RSS, Atom and optional IsDown reports.
- [x] Separate service incidents, recovery and tab alerts from network health.
- [x] Compare linked checks with device evidence and add bounded investigator reads.
- [x] Test fixture persistence, provider failures and mocked network boundaries.
- [ ] Verify the updated host updater, proxy, browser alerts and authorized live destinations on the Pi.

[Configuration and upgrade](services.md)

## 4.6. Settings and administration

- [x] Add migration 006, local owner enrollment, recovery and expiring sessions.
- [x] Support signed-in service, device and investigation actions alongside legacy tokens.
- [x] Persist validated preferences and pick them up in the API and single worker.
- [x] Show storage, collector health, host snapshot metadata and recent administrator activity.
- [x] Exercise upgrade, restart, access control and sensitive changes with synthetic data.
- [ ] Rehearse the signed upgrade, proxy refresh, browser setup and recovery on ARM64.

[Administrator setup and upgrade](administration.md)

## 4.7. Single login and Settings dialog

- [x] Require a session before loading dashboard data, including through SSH.
- [x] Keep local enrollment, recovery, session expiry and password changes.
- [x] Replace the proxy password with Guardian session checks, preserve the configured port and check API compatibility before installation.
- [x] Open Settings in a modal with keyboard dismissal and focus restoration.
- [x] Check protected reads, offline release validation and proxy behavior with fixtures.
- [ ] Verify the signed update and proxy refresh on the owner's Pi.

## 4.8. Local Ollama investigations

- [x] Select a private laptop address and installed model in Settings with explicit owner consent.
- [x] Verify Ollama local-only mode before each prompt, reject redirects and keep jobs bound to one provider.
- [x] Reuse the evidence limits, decision validation, tool policies, audit history and bounded retries.
- [x] Exercise a multi-step investigation, provider failures and settings changes with synthetic data.
- [x] Add a separate local Muse Inference provider for Muse Glimmer with LAN scope and consent checks.
- [ ] Verify inference time and report quality with the owner's laptop and authorized Pi.
- Cloud escalation is outside this release.

[Ollama setup](ollama.md) · [Muse Inference setup](muse-inference.md)

## 4.9. Device inventory and service associations

- [x] Add migration 007, searchable inventory, custom categories and edit history.
- [x] Search retained IPs and preserve identity by interface and MAC through address changes.
- [x] Link and unlink monitored services from either editor and track link timing.
- [x] Exercise migration, restart, filtering, IP reuse, atomic edits and mobile layout with fixtures.
- [ ] Verify the host updater, signed migration and live inventory on the Pi.

[Inventory and deployment notes](device-inventory.md)

## 4.10. Service search and device dialogs

- [x] Filter services by destination, linked device and latest checks.
- [x] Separate website results from provider reports and keep alerts independent of filters.
- [x] Edit devices and services in dialogs and preserve inventory filters.
- [ ] Verify the updated dashboard on the Pi.

## 4.11. Network restriction detection

- [x] Authorize DNS comparisons and a fixed HTTPS destination in Monitoring.
- [x] Compare UDP and TCP at the gateway and public resolver with independent HTTPS.
- [x] Report policy codes, repeated failures, recurrence hints and evidence in the dashboard.
- [x] Include minimized evidence in investigations and explain the Pi's limited perspective.
- [x] Exercise consent, bounded probes, independent backoff, restart, recovery and release checks offline.
- [ ] Validate the comparisons on an authorized Pi and router.

[Configuration and interpretation](incidents.md#network-restriction-detection)

## 4.12. Update management dashboard

- [x] Show running, accepted and last verified stable builds, check history and safe failure details.
- [x] Exercise offline installation, failure, restart and redaction with synthetic host data.
- [x] Refresh the Pi host updater and verify a real timer check.

[Dashboard update history](updates.md#dashboard-update-history)

## 4.13. Historical network health

- [x] Compare 24 hours, 7 days and 30 days of retained checks and warning incidents.
- [x] Inspect hourly or daily success rates, latency, gaps, skips and incident frequency.
- [x] Validate weighted totals and periods with missing measurements on temporary databases.
- [x] Check coverage on the owner’s Pi.

## 4.14. Ask Guardian

- [x] Queue owner questions and follow-ups using bounded network health snapshots.
- [x] Require Ollama or local simulation, validate citations and prohibit active probes.
- [x] Show evidence, support clearing a conversation and allow the two protected proxy actions.
- [x] Exercise restart, provider isolation, authentication, mobile layout and conversation deletion offline.
- [x] Refresh the Pi proxy and confirm answer quality with the owner's laptop.

[Ask Guardian](ask-guardian.md)

## 5. Optional integrations

### 5.1. Integration framework and Settings UI

- [x] Add a typed registry for read-only sources with separate live and synthetic readers.
- [x] Require explicit owner consent for activation. Clear stored readings on disable.
- [x] Schedule optional sources independently in the worker and isolate failures.
- [x] Show local interface counters, changes, freshness and errors in Settings → Integrations.
- [x] Verify opt-in, restart, counter resets, failures, revocation and mobile layout offline.
- [ ] Verify access to the configured Linux interface in the live Pi worker.

[Integration setup and validation](integrations.md)

### 5.2. DNS telemetry

- [ ] Evaluate documented read-only Pi-hole and AdGuard Home interfaces.
- [ ] Define credential handling, user consent and aggregation limits before connecting a resolver.
- [ ] Explain visibility gaps for clients using other resolvers or encrypted DNS.

Later candidates include documented read-only router and gateway adapters,
service correlation and security advisories. No undocumented router APIs.
