# Raspberry Pi 5 native validation checklist

For initial installation and daily operation, start with the
[Raspberry Pi guide](pi-setup.md). This checklist covers a separate native
development setup and manual checks.

These are owner checks. No hardware validation has been performed.

1. Use 64-bit Raspberry Pi OS Lite with Ethernet, local SSD if available,
   and a non-root account. Verify `uname -m` reports `aarch64`. Install Python
   3.13, uv, Node 22.17+ and npm for native execution. Install Linux ping
   and interface tools with `sudo apt install iputils-ping iproute2`.
   Use `umask 077` before creating the native data directory.
2. Copy the project to the Pi without local data, virtual environments,
   dependencies or secrets. Follow the native README commands. Alternatively
   use Docker Compose v2 for the fixture check. Verify the initial samples
   appear, a later poll adds points, and restarting preserves observations.
3. For headless access run `ssh -N -L 8000:127.0.0.1:8000 user@pi-host`
   on your workstation. Open http://127.0.0.1:8000 there. Keep the bind
   address unchanged. Stop the fixture processes before switching modes.
4. Only for a network you own or administer, inspect `ip -4 addr` and
   `ip -4 route`. Confirm the intended interface, subnet, gateway and egress.
   Copy the example to `config/guardian.yaml`. Set mode to live and uncomment
   the live mapping, replacing all example values with explicitly approved
   values. Select two independent hosts that permit occasional synthetic
   HEAD requests and a public resolver reachable on port 53. Leave discovery
   disabled initially.
5. Export `GUARDIAN_CONFIG=config/guardian.yaml` in both terminals. Repeat
   the native migration, worker and API commands. Confirm the dashboard label
   changes to live and no fixture rows appear. Check the gateway, resolver,
   vantage and HTTPS results via `/api/v1/metrics`. If ping lacks permissions,
   review the OS ping configuration. Do not run the worker as root.
6. Optionally enable `discovery: true` and restart the worker and API. Check
   that observations come only from the configured interface and subnet.
   An empty cache is possible. Do not generate scans to populate it.
7. Stop the worker. Confirm collector freshness becomes stale and readiness
   returns 503 after the interval plus grace. Restart it and verify recovery
   and persisted history. Stop both processes and verify normal internet use.
   Record the OS version, outcomes and any permission issues without raw
   identifiers.
