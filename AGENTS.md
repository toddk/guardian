# Guardian engineering rules

Read guardian-implementation.md and docs/implementation-plan.md before changing scope.
Implement one milestone at a time. Keep interfaces typed and dependencies injectable.
Use Python 3.12+, uv, Alembic migrations, UTC and transactional SQLite WAL on local disk.
Keep one collector scheduler separate from the API. Guardian must never mediate traffic.

Default to synthetic fixtures. Never discover the developer's LAN or contact external
targets during tests. Live probes require explicit authorized targets and interface,
bounded work, timeouts and backoff. No broad scans, router changes, packet capture,
arbitrary commands or generic URL tools. Treat device data and model output as untrusted.
Keep inventory local, cloud access opt-in and secrets out of logs, source and API.
Keep management loopback-only until authentication and TLS are available.
Do not infer identity from vendor/IP or outages from absence. Label fixtures and uncertainty.

Run the README checks. Test migrations and restarts against temporary databases and
mock network boundaries. Report unrun checks and hardware limitations explicitly.
