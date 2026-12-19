# Observer architecture

Alembic creates a local SQLite database for each mode. The worker and API open
independent SQLAlchemy engines with WAL, foreign keys and a five-second busy
timeout. Migration 001 stores Unix seconds in UTC. The API converts these to
ISO timestamps. Only the worker writes measurement data. A transaction commits
each batch and its collector status together.

The worker holds an advisory file lock per database. A monotonic scheduler starts
all enabled jobs immediately, waits for one job at a time and adds ±5% jitter
after completion. A failed batch backs off by 2×, 4× then 8×. Collector status
distinguishes an exception from a completed measurement reporting a failure.
Freshness allows for backoff, jitter and the timeout budget of other jobs.
The dashboard polls the API every five seconds. Latest probes are selected
from the last completed batch for each job. History is bounded by time and
page size. Failure samples break the plotted line.

| Job | Default cadence | Live evidence |
| --- | --- | --- |
| Gateway | 30 s | One Linux ping on the configured interface |
| External | 60 s | DNS A lookup followed by HTTPS HEAD per host, 2–4 hosts concurrently |
| Inventory | 300 s | Optional read of completed entries from the kernel IPv4 ARP table |

Latency is elapsed time for the whole operation. Gateway timing includes process
startup. HTTPS timing includes connection and TLS setup. DNS failure skips
HTTPS for that target, so the two observations are dependent. A 3xx response
demonstrates a responding HTTP server and is never followed. A 4xx or 5xx is
recorded as a probe error. Probe failures alone cannot establish an outage.

The fixture implementation uses documentation addresses and a deterministic
sequence. Live inventory groups observations by interface and MAC within a
database. This is a heuristic. MAC rotation can yield multiple rows, spoofing
or reuse can conflate devices, and IP changes do not establish a new identity.
The ARP table can be stale and omits many devices. Trust starts unknown.

Migration 004 adds [device management and monitoring](device-inventory.md).
The single inventory job optionally enriches cache observations with mDNS
and offline manufacturer hints. It deduplicates targeted checks and records
separate availability evidence. The API audits operator edits and can retire
an alert when monitoring stops. Local display names never become probe targets.

FastAPI serves the compiled React dashboard from the same origin. The default Compose
worker has networking disabled. Native Linux supplies the interface address,
ping binary and ARP table for live mode. Monitoring runs independently of the optional investigator.

The [optional Pi HTTPS proxy](lan-access.md) runs as an independent Compose
project on Linux host networking. It binds one private IPv4 address, checks
the direct peer's subnet and authenticates browser requests. It forwards to
the loopback API shared by both deployment paths. The proxy has no database,
Docker socket or agent credential mount.

## Incident processing

Migration 002 adds events, incidents, pending rule evidence, latency baselines
and per-hour summaries. It backfills aggregates from existing raw data.
The worker evaluates each batch in the same transaction as the probes,
observations and heartbeat. An event records the opening evidence. Each
incident links to one event and has a unique active key while open.
The second healthy round records recovery evidence on the incident.
See [rules and retention](incidents.md).

The API builds a [device comparison](device-troubleshooting.md) in a single
read transaction anchored to a retained check. For an authenticated review,
it records an informational event, observed incident and manual job in one
write transaction. Device alerts remain independent of those observations.

## Investigations

Migration 003 adds a persistent job queue with a single running lease.
Automatic work is enqueued in the same transaction that opens an incident.
A separate asyncio task in the existing worker consumes one job at a time.
The API can enqueue an authenticated manual request. No database transaction
spans a model call or diagnostic. Each attempt persists a minimized context,
token usage, tool decisions and validated outcome. Completed audit history
expires with its incident. Pending jobs defer incident deletion. See
[investigations](investigations.md) for privacy, limits and configuration.

## Delivery

The root Compose file defaults to fixtures. A local Linux build can opt
into live monitoring with the explicit `deploy/live.yaml` override. The independent
managed stack under deploy/ uses a signed ARM64 release digest, a host
systemd timer and a local backup journal. Its optional live override gives
only the worker host networking. See [delivery and recovery](updates.md).

The [one-time migration](signed-releases.md) shares the updater lock and
journal. A verified container imports a stopped clone's database from its
read-only volume without network access. The host waits for new samples
before accepting the release. Failed or interrupted moves can restart
the original containers by their recorded IDs.
