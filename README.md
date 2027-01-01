# Guardian

A local network observer for a Raspberry Pi or development machine. The default
dashboard shows **simulated data**. No API key, router access, root privileges
or network discovery is needed to run fixtures.

## First time on a Raspberry Pi?

Follow the **[Raspberry Pi installation and operations guide](docs/pi-setup.md)**.
It covers SSH, cloning, Docker, a simulated dashboard, live network settings,
updates, backups and troubleshooting. You can run from a clone before the
first signed release is available.

**Already running Guardian?** [Enable HTTPS on your home network](docs/lan-access.md)
to open the dashboard directly in a browser without keeping an SSH tunnel open.

## Run the demo on a development machine

From the project root with Docker Compose v2 installed, run

```sh
docker compose up --build
```

In another terminal, run `docker compose exec api python -m guardian.enroll`
for a first-use code. Open [Guardian](http://127.0.0.1:8000/) and create the
administrator or sign in with the existing password. The one-shot migration should exit
successfully. A separate worker writes to the shared local volume. The initial
batch has four devices and five checks. Select a probe to plot its history.
The UI polls every five seconds. Expect another gateway sample in about 30
seconds and a new guest device after about five minutes. Stop with
`docker compose down`. The named volume persists. The default Compose file runs fixtures only.

## Monitored services

[Set up service monitoring](docs/services.md) to compare website access
with published outages, review history and link services to devices.
[Sign in or create the administrator](docs/administration.md), then open **Settings → Manage services**.
Signed-in owners can manage services without editing a configuration file.
Refresh the managed updater before migration 007 and the LAN proxy for HTTPS edits.

## Device inventory

[Search and organize inventory](docs/device-inventory.md) by category,
trust, monitoring and linked service. Select a device name to edit it and
link monitored services. Guardian tracks the same interface and MAC across
IP changes. A full IPv4 search also finds retained previous addresses.
Refresh the [managed host updater](docs/updates.md#managed-backups) before
schema 007 so it can verify future snapshots.

Select a monitored device and choose **Investigate device** to
[compare its replies with network checks and incidents](docs/device-troubleshooting.md).
The local report works without a model or extra probes.

## Network restriction detection

Open **Settings → Monitoring** in live mode to opt into
[DNS and direct HTTPS comparisons](docs/incidents.md#network-restriction-detection).
Guardian highlights possible filtering, protocol differences and recurring
patterns seen from the Pi. It never changes your DNS settings or router.

## Optional integrations

Open **Settings → Integrations** to enable [network interface counters](docs/integrations.md).
The Pi worker reads local packet, error and drop totals on the configured
interface. Fixture mode shows simulated counters.

## Dashboard tools

- **Settings → System → Software updates** shows the running build and
  [host update history](docs/updates.md#dashboard-update-history). Existing
  installations need a one-time host updater refresh to record checks.
- **Health history** compares [success rates, latency and incident frequency](docs/incidents.md#health-history)
  over 24 hours, 7 days or 30 days.
- **Ask Guardian** answers [network history questions](docs/ask-guardian.md)
  with Ollama or the offline simulator. Refresh the LAN proxy to enable
  chat submissions on an existing HTTPS installation.

## Incident history

Select a dashboard incident to inspect its opening measurements and recovery
checks. New device observations are informational. See [incident rules and
the offline outage demo](docs/incidents.md) for thresholds and examples.

**Upgrading an existing Pi?** [Back up before migration 002](docs/pi-setup.md#upgrading-an-existing-pi-to-incident-history).
The first worker start applies retention to existing data.

## Optional investigations

[Run Ollama on your laptop](docs/ollama.md) to investigate incidents on your LAN.
For Muse Glimmer, use the separate [Muse Inference setup](docs/muse-inference.md).
Choose the matching local provider in **Settings → Investigations**. Guardian sends
minimized evidence to that laptop and never escalates a local-model job to OpenAI.
You can also [simulate investigations or configure OpenAI](docs/investigations.md).
Investigations are disabled by default. The dashboard shows evidence,
recommendations and tool history for each attempt. On an existing Pi,
back up and apply migration 003 before enabling the worker.
When a run includes probe history, open **Ask about this run** for local
answers about errors, DNS and HTTPS timing with cited evidence IDs.

## Automated updates

Already running Guardian from a Pi clone? [Publish a signed image and
move your live history](docs/signed-releases.md) before enabling polling.

[Set up GitHub and Pi delivery](docs/updates.md) for Dependabot, ARM64 releases,
signature verification, offline checks and database rollback. The development
Compose stack above is independent of the managed deployment. Production
publishing and automatic merges require explicit repository settings.

The dashboard header shows the running API version and GitHub Actions
build number. Compare it with the Guardian workflow run or the Pi's
`current.run` after deployment. Builds outside CI show **Local build**.

The managed host updater supports [online SQLite backups, same-release
restoration and a private notification test](docs/updates.md#managed-backups).
Install the updated host files separately from the application image.

## Native development

Use Python 3.13 (project minimum 3.12), SQLite 3.35+, uv and Node 22.17+
on macOS or Linux. Install dependencies with access to PyPI and npm.

```sh
uv sync
(cd frontend && npm ci && npm run build)
uv run alembic upgrade head
PYTHONPATH=src uv run python -m guardian.worker
```

In a second terminal from the same directory run

```sh
uv run uvicorn guardian.api:create_app --factory --no-access-log --app-dir src --host 127.0.0.1 --port 8000
```

On first use, run `PYTHONPATH=src uv run python -m guardian.enroll`
in another terminal with the same configuration. Open the same URL
and enter the code. Build the UI before starting the API and restart the API
after rebuilding. To use the preinstalled local environment in this workspace,
replace `uv run` with the executable prefix `.venv/bin/` (e.g.
`PYTHONPATH=src .venv/bin/python -m guardian.worker`). Stop each process with Ctrl+C.

By default the database is `data/fixture.sqlite3`. To change settings copy
`config/guardian.example.yaml` to `config/guardian.yaml` and export
`GUARDIAN_CONFIG=config/guardian.yaml` for migrations, worker and API alike.
Environment files are examples only. Run migrations before starting either process
and whenever switching modes. Keep the database on local disk. Use separate
data directories when monitoring different networks.

See [native Pi validation checklist](docs/pi-validation.md) before enabling live
probes. Keep the API on loopback. Do not expose it on your LAN.
Default retention is 14 days for raw metrics, 90 days for hourly data and
180 days for recovered incidents and device notices.

## Verify

```sh
(cd frontend && npm ci && npm test && npm run build)
uv run pytest -q
uv run ruff check src tests migrations deploy scripts
uv run mypy src
docker compose config --quiet
```

Build the UI first so pytest can exercise the dashboard during the offline
[recovery rehearsal](docs/updates.md#4-recovery-rehearsal). The tests use
temporary databases and mock network boundaries. Runtime pins and uv
constraints are in `pyproject.toml` and resolved versions are in `uv.lock`.
See [validation notes](docs/implementation-plan.md) for outstanding checks.

## Local API

Dashboard reads require an owner session even on loopback. Health and
release checks remain available locally to the updater. The HTTPS proxy
uses Guardian sessions and strips legacy bearer credentials.

| Path | Result |
| --- | --- |
| `/healthz` | API process status |
| `/readyz` | 503 for missing schema or missing/stale worker, 200 with degraded status for failed probes |
| `/releasez` | Aggregate release readiness, build and oldest batch timestamp |
| `/api/v1/admin/session` | Enrollment and sign-in flags for the login screen |
| `/api/v1/overview` | Version, build number, mode, known device count, latest batches and collector freshness |
| `/api/v1/devices` | Known devices and most recent addresses |
| `/api/v1/devices/inventory` | Filtered page, total, categories and service options. Supports `q`, `category`, `trust`, `monitored`, `service`, `limit`, `offset` |
| `/api/v1/devices/{id}` | Device, observations, checks and edit history |
| `/api/v1/devices/{id}/diagnostics` | Local comparison for the latest check or a retained `check_id` |
| `/api/v1/devices/{id}/investigations` | Manual reviews for this device and their comparison times |
| `POST /api/v1/devices/{id}/investigate?check_id=N` | Review evidence with admin session or token and UUID idempotency key |
| `PATCH /api/v1/devices/{id}` | Admin session or token required to change name, label, category, trust, monitoring or service links |
| `GET/POST /api/v1/admin/settings` | Read or update preferences with an administrator session |
| `GET /api/v1/health-history` | Hourly or daily summaries for `days` set to 1, 7 or 30 |
| `GET/POST /api/v1/assistant` | Owner conversation by thread UUID or a new local history question |
| `POST /api/v1/assistant/clear` | Delete completed conversation records by thread UUID |
| `/api/v1/metrics` | Newest first, optional `probe_type`, `target` and `minutes` (1–20160, default 60) |
| `/api/v1/metrics/hourly` | Hourly series, optional `probe_type`, `target` and `days` (1–3650, default 7) |
| `/api/v1/incidents` | Open first, optional `state` of `open`, `recovered` or `observed` |
| `/api/v1/incidents/{id}` | Incident, supporting evidence and recovery samples |
| `/api/v1/incidents/{id}/investigations` | Job history and attempt IDs |
| `/api/v1/agent-runs/{id}` | Structured outcome, sanitized input and tool audit |
| `POST /api/v1/incidents/{id}/investigate` | Authenticated manual request with UUID idempotency key |

Lists accept `limit` (1–200) and `offset`. Timestamps use UTC. The UI displays
local time. A device can remain in inventory after it stops appearing.

[Architecture](docs/architecture.md) · [Threat model](docs/threat-model.md) ·
[Milestones](docs/implementation-plan.md)
