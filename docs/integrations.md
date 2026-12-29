# Optional integrations

Open **Settings → Integrations**. Each source is off by default.
The current release includes network interface counters. Resolver and
router adapters are future work.

## Network interface counters

1. On a live installation, confirm the displayed interface matches the
   interface you configured for Guardian. Fixture mode uses simulated
   readings and never reads host counters.
2. Select **Enable network interface counters** and confirm authorization.
   Enter your administrator password and choose **Save integrations**.
3. Leave Settings open or return later. The worker applies the change
   between checks. Totals appear after one successful reading. The next
   reading, approximately one minute later, adds changes for each counter.

A rising receive error count is a reason to check the interface, cable
and link statistics. Drops and errors alone cannot identify a bad cable,
an ISP outage or filtering. The counters describe the selected interface
on the Guardian host. They include other applications on that host and
cannot measure every device on a switched network.

A counter decrease, long gap or clock reversal starts a new comparison.
The display shows the last good totals if the latest read fails. Check
worker health for delayed samples. If the source is unavailable, verify
that the configured interface and its statistics are readable inside the
Linux worker. No extra network privileges or Docker socket access are needed.

To stop collection, uncheck the source, enter the administrator password
and save. Guardian removes the reading from the active database. Existing
backups can retain earlier readings. Changing the authorized interface,
subnet, gateway or resolver resets UI overrides to host defaults.

## Scope and storage

The worker reads six integer counters from the selected interface's
Linux statistics directory. It never reads packet contents, contacts a
vendor, or changes the network. Results stay local and are excluded from
model evidence, incident counts and release readiness. The worker keeps
a single snapshot per source in SQLite and applies raw-data retention.
Checks run with jitter, the configured timeout and independent exponential
backoff up to eight times the normal interval.

**Adding an adapter** requires code review. Register its descriptor,
counter allowlist, interval and separate live and fixture readers in
`src/guardian/adapters/`. The browser can select only registered IDs.
The API exposes descriptors in authenticated settings and the latest
enabled readings in the overview. It accepts no commands, file paths,
credentials or target URLs through the integration selector.
