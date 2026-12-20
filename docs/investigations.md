# Investigating incidents

Guardian keeps collecting measurements and evaluating deterministic rules
with investigations disabled. Choose **Local simulation** for a scripted
rehearsal, [Ollama](ollama.md) for inference on a trusted LAN laptop, or
**OpenAI** for explicitly authorized cloud inference. These choices leave
router settings, trust decisions and incident state unchanged.

## Try an offline investigation

On a development machine, follow the [outage demo](incidents.md#try-an-outage-safely)
with one extra top-level line in its temporary YAML file, before starting
the worker and API.

```yaml
agent_provider: fake
```

The third consecutive failure opens an incident and queues one job. Expand
the incident to see **Investigations**. The local simulation checks probe
history and baselines, then records a short report. Expand the run to see
the evidence IDs, arguments, results and policy decisions. After two good
checks the incident recovers independently. A new manual investigation
can include the recovery evidence. A run's original assessment stays in
its audit record.

### Ask about this run

Expand a run with a probe history lookup. Select a question about failed
checks, DNS replies or HTTPS response times. The dashboard uses the last
successful `get_probe_history` call from that run, up to 12 samples from the
hour before the lookup. Match the cited IDs to the tool results below.
Skipped checks do not count as attempts. A later investigation can cover
a different time window from the original incident. These three questions
run entirely in the tab and cannot request probes or contact a model.

For manual requests, [sign in to Guardian](administration.md).
For legacy token access in native mode, set `GUARDIAN_ADMIN_TOKEN` in
the API process environment before starting it. Use a separate, random
management token of at least 32 ASCII characters. Generate one with
`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` in a private
terminal and save it in a password manager. Use this token only for direct loopback API requests. Never enter an OpenAI key in the dashboard.

## Upgrade an existing live Pi from a clone

These steps use [Pi setup path A](pi-setup.md#a-run-from-your-clone).
Back up the database first using [step 7](pi-setup.md#7-check-and-operate-guardian).
After this revision is available on your branch, run these on the Pi.

```sh
cd ~/guardian
git pull --ff-only
git log -1 --oneline
sudoedit /etc/guardian/live.yaml
```

Keep the existing network settings. Add these **top-level** keys, aligned
with `mode`. Start with the local provider.

```yaml
agent_provider: fake
agent_auto: true
agent_active_probes: false
agent_max_calls: 8
agent_seconds: 60
agent_token_limit: 32000
```

For manual control, create two root-only files. Both must exist when using
the optional Compose override. Keep the worker file empty for fake mode.
The API file contains one line, `GUARDIAN_ADMIN_TOKEN=` followed by the
random token from your password manager.

```sh
sudo touch /etc/guardian/api.env /etc/guardian/worker.env
sudo chown root:root /etc/guardian/api.env /etc/guardian/worker.env
sudo chmod 0600 /etc/guardian/api.env /etc/guardian/worker.env
sudoedit /etc/guardian/api.env
```

Use this replacement for the step 6A shortcut in each new SSH session.
It includes the credential files. Use only the reviewed checkout.

```sh
cd ~/guardian
guardian_live() {
  sudo docker compose -f compose.yaml -f deploy/live.yaml -f deploy/agent.yaml "$@"
}
guardian_live config --quiet
guardian_live build api
```

Once the build succeeds, stop the old stack and start the new one.
Migration 003 adds jobs, runs and tool audit tables. Keep the volume.

```sh
guardian_live down
guardian_live up -d --no-build
guardian_live ps -a
curl -sS http://127.0.0.1:8000/readyz
```

Open the dashboard via [LAN HTTPS](lan-access.md) or the SSH tunnel. Expand a past
incident or device observation and request a simulation. New open incidents
are queued automatically. Older incidents and informational device notices
require a manual request. Set `agent_auto: false` for manual requests only.
Without an API token, manual requests require an administrator session.

## Optional cloud model

**This step sends data to OpenAI and may incur API charges.** The application
accepts the OpenAI provider only in live mode. Set `agent_provider: openai`
and start with `agent_auto: false`. In `sudoedit /etc/guardian/worker.env`,
set `GUARDIAN_MODEL` to a model available to your project that supports
structured Responses API output, and set `OPENAI_API_KEY` to a dedicated
project key. Use one `NAME=value` per line. Keep the API token and the
worker key separate. Never put secrets in YAML, shell history or Git.

After changing environment files or YAML, recreate the services using the
shortcut above.

```sh
guardian_live config --quiet
guardian_live up -d --no-build --force-recreate
```

Test one manual request. Review its evidence and token counts before
enabling automatic cloud jobs. Use `agent_provider: disabled` and recreate
the services to stop investigations. The worker leaves pending jobs paused
while disabled. Switching between enabled providers cancels jobs for the
old provider after any active lease expires. Review queued work before
reenabling. Stop and recreate the worker to revoke an in-flight configuration.

For the managed Pi path, install the updated host scripts with the timer
stopped, use the same two credential files, and add `GUARDIAN_AGENT_ENV=1`
to `/etc/guardian/update.env` before the next signed deployment. The updater
then includes `agent.yaml` only in live mode. See [managed operations](updates.md#operate-the-managed-stack)
to reapply settings to a release that already contains migration 003.
The updater leaves an unchanged digest alone.

Native cloud workers require `uv sync --extra cloud` and
`PYTHONPATH=src uv run --extra cloud python -m guardian.worker`. Docker
images include the pinned SDK. To test the SDK separately, set the two
worker environment variables in a private shell and run the following
only if you authorize one billable synthetic request. This script reads
no Guardian database, credentials from a file or local network data.

```sh
GUARDIAN_REAL_SMOKE=1 PYTHONPATH=src uv run --extra cloud python scripts/smoke_openai.py
```

## Device reviews

[Investigate device](device-troubleshooting.md) offers a separate manual
review of a selected check. Each device permits one pending review and
one new request per minute. A review includes relative timing, a numeric
device identifier, anonymous peer results and incident categories. The
dispatcher only permits recording findings for these snapshots. Automatic
device alerts also receive related evidence when the opening check is still
available and follow the usual incident tool policy.

## Privacy and limits

- Guardian sends the incident number, category, state, synthetic target
  aliases, result codes, timing statistics and evidence IDs. Requested
  read tools may also send recent event categories, relative ages and
  numeric device identifiers. These identifiers can link repeated
  observations. No device names, raw IP or MAC addresses, hostnames,
  resolver addresses, free-text incident summaries, browsing data or raw
  DNS answers enter the model context.
- The [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/ref/run/)
  runs one structured decision at a time. Guardian disables tracing,
  requests [store=false](https://openai.github.io/openai-agents-python/ref/model_settings/),
  and sends only to the fixed Responses endpoint. Review your provider's
  data controls separately. No model receives a general shell, URL fetcher
  or direct database connection. Findings are untrusted suggestions.
- The dispatcher can read up to 10 devices, 10 observations for a known
  device in the last day, 10 events in the last day, 10 baselines or 12
  probe results from the last hour. It validates every cited evidence ID
  against the current run. A resolved report requires measured recovery.
- Extra diagnostic traffic defaults off. If `agent_active_probes: true`,
  the model may request one of the configured host aliases for DNS or
  HTTPS, or the configured gateway for ping. Each alias has a 60-second
  cooldown. Live diagnostics reuse the collector's scope and timeouts.
  Fixture diagnostics never send traffic.
- One run at a time, at most eight decisions including recording findings,
  and at most 60 seconds per attempt. The token setting limits each
  attempt. A conservative byte-based reservation can stop a request early.
  Recorded usage comes from completed responses. Interrupted requests may
  incur charges without returning usage. This is not a daily spending cap.
- Transient failures retry after 30 and 120 seconds, up to three attempts.
  Each attempt has its own budget. An expired lease records an interrupted
  run and permits another attempt. Policy failures stop immediately.
  Credentials omitted or a model outage leave monitoring independent.
- The API port stays on loopback. The [optional HTTPS proxy](lan-access.md)
  uses the Guardian login. Signed-in readers can view sanitized run
  history. The POST requires an administrator session or bearer token plus a UUID `Idempotency-Key`.
  Retry an uncertain request with the same UUID. Concurrent new requests
  return 409, and additional manual jobs for the same incident within
  60 seconds return 429. The API never returns the management token.
  Docker administrators can inspect container environments. Avoid sharing
  output from `docker inspect` or expanded Compose configuration.
