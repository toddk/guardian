# Reading Guardian incidents

The dashboard shows open incidents first, then the most recently updated
activity. Select a row to see timestamps, the original measurements,
a suggested check and, for recovered incidents, the recovery evidence.
The filter separates **Open**, **Recovered** and **Observations**.
Confidence is a qualitative assessment of the evidence. Guardian makes
no router changes. Only [opt-in investigations](investigations.md) can contact a model.

## How to interpret the rules

| Signal | What Guardian observed | What to check |
| --- | --- | --- |
| Gateway | Three consecutive gateway probe errors | A local ping launch error points to the worker. A timeout alone cannot show that the router is offline. |
| External | At least one HTTPS error in each of three consecutive rounds | Compare targets and error codes. A single site can fail while other services work. |
| [Network restriction](#network-restriction-detection) | Three matching comparison rounds | Review access schedules, resolver health and filtering rules. |
| DNS | At least one DNS error other than NXDOMAIN in each of three consecutive rounds | A successful HTTPS check in the triggering round supports a narrower diagnosis. Without it, the cause is uncertain. |
| Latency | Three successive successful checks above the threshold for that series | Compare the measured times, median and 95th percentile with other series. |
| Collector | A previously completed job missed its deadline, or three attempts failed before its first completion | Inspect the worker logs and check whether Guardian was stopped for maintenance. |
| Monitored device | Three consecutive missed replies after a confirmed response | Review [reachability history](device-inventory.md) and check for sleep, filtering or an address change. |
| New device | First observation of an interface and MAC pair | Review the inventory. This is informational and never counts as an open incident. |

The gateway, DNS and HTTPS rules count collection rounds. Multiple targets
failing together produce one incident per protocol and configured target set.
Failures can affect different hosts across rounds. Guardian records all
results for that protocol in the opening rounds. A skipped HTTPS check
after DNS failure or an inconclusive DNS result cannot prove recovery.
Two consecutive healthy rounds for the same scope mark an incident
recovered. A new failure during recovery resets the recovery count.
Changing targets or the resolver creates a different scope. Checks against
new targets cannot establish recovery of the old ones.

The worker persists pending evidence, so an ordinary restart preserves a
short streak. A stale interval or a collector exception breaks it. Scheduling
includes jitter and retries at 2×, 4× and then 8× the configured interval.
Three failed checks can therefore take substantially longer than three
normal intervals. The API reports stale timestamps even when the entire
worker is down. The worker records a
complete worker stoppage when collection resumes. Two completed collections
confirm recovery, even when the targets themselves are unhealthy.

## Latency baselines

Each protocol, target, interface and resolver has its own baseline. Until
20 successful samples are available, the dashboard shows insufficient
evidence and the sample count. The rolling window includes up to 60
successful readings. The threshold is the largest of these three values.

- Twice the median
- Median plus 10 milliseconds
- The 95th percentile

Guardian compares a sample against the previous baseline. It freezes the
baseline during sustained high readings and excludes readings above the
previous threshold when refreshing the window. Failures are not latency
samples. A slow result is evidence about a synthetic check from the Pi,
not a measurement of bandwidth or an individual application's behavior.

## Try an outage safely

On a development machine with the [native dependencies](../README.md#native-development)
installed and the frontend built, run this from the repository root. This
uses a separate, temporary fixture database. No LAN access is required.

```sh
demo=$(mktemp -d)
export GUARDIAN_CONFIG="$demo/demo.yaml"
printf 'mode: fixture\ndata_dir: "%s"\ngateway_seconds: 5\nfixture_outage: true\n' "$demo" > "$GUARDIAN_CONFIG"
uv run alembic upgrade head
PYTHONPATH=src .venv/bin/python -m guardian.worker &
worker=$!
uv run uvicorn guardian.api:create_app --factory --no-access-log --app-dir src --host 127.0.0.1 --port 8010
```

Open [the demo](http://127.0.0.1:8010). Each new fixture worker simulates
four initial timeouts, then successful checks. Expect one open incident
after about 30 seconds and recovery after about two minutes. Expand the
recovered row to see three opening samples and two recovery samples.
Stop the API with Ctrl+C and end the demo in the same terminal.

```sh
kill "$worker"
unset GUARDIAN_CONFIG
```

The automated offline release test runs the same sequence without waiting
for the scheduler. Live configuration rejects `fixture_outage: true`.

## History and retention

The worker updates UTC hourly totals for each series in the same transaction
as the raw data. The current hour is partial. Hourly results include sample,
error and skip counts plus mean and maximum latency for timed checks.

At worker startup and hourly thereafter, Guardian expires history using
these top-level settings in the active YAML file.

```yaml
raw_days: 14
hourly_days: 90
incident_days: 180
```

The raw limit covers probes and device observations. Inventory retains the
latest observation per device. The hourly limit applies to completed hours.
The incident limit runs from recovery or first observation. Open incidents
keep their evidence and any required latency reference. Evidence snapshots
include original record identifiers and timestamps, so details remain
readable after raw data expires. Store backups securely. Deleting old rows
allows SQLite to reuse space and may leave the file size unchanged.

## Network restriction detection

This optional check runs only in live mode. It describes what Guardian
can reach from its configured interface. Other devices may have different
access rules, even if they share the same Wi-Fi.

1. Open **Settings → Monitoring**. Confirm that the gateway provides DNS
   and review the public resolver and approved hostnames. Put the public
   hostname you want to compare first.
2. Under **Network restriction detection**, choose a direct HTTPS check.
   Cloudflare uses `one.one.one.one` at `1.1.1.1`. Google uses `dns.google`
   at `8.8.8.8`. Only choose destinations you are authorized to test.
3. Confirm network authorization, enter the administrator password and
   save. Select **Off** and save again to stop future checks. A check
   already underway may finish.

Each round sends four A queries for the first name, using UDP and TCP
port 53 at both the configured gateway and Guardian's public resolver.
The worker also sends an HTTPS HEAD request to the chosen fixed address
with certificate verification for its hostname and redirects disabled.
This checks one external path even when DNS fails. Guardian never uses
that address to resolve names or route application traffic. The checks
run on the existing scheduler at the external interval with a 60-second
minimum, jitter and independent exponential backoff up to eight times
the interval. They do not gate release readiness.

### Reading the comparison

The dashboard shows the latest round. Three consecutive rounds with
the same pattern open a restriction incident. Two consecutive rounds
with public A answers on all four DNS checks confirm DNS recovery.
A different or inconclusive pattern interrupts the streak. Changing
the comparison or switching it off retires an open incident as an
observation when the worker processes the change.

| Result | Interpretation |
| --- | --- |
| DNS extended error 15, 16, 17 or 18 | A resolver reports a policy decision. Guardian discards the free text. |
| UDP or TCP fails on both resolvers while the other protocol succeeds | A transport-specific restriction is possible. |
| Both public resolver checks fail while both gateway checks work | The public resolver or path to it may be unavailable or restricted. |
| All four DNS checks time out or are refused while direct HTTPS works | DNS disruption is more likely than a total loss of connectivity. |
| Only gateway DNS fails | Confirm the gateway offers DNS before suspecting a policy. |
| DNS and direct HTTPS fail together | Insufficient evidence to attribute this to filtering. |

Here, transport failures mean timeouts, connection refusals or DNS
REFUSED responses. A missing name, private answer or server error alone
does not trigger a restriction incident. A failed direct HTTPS check
can reflect trouble at the comparison endpoint itself.

If the same pattern opens on at least three distinct dates within
30 minutes of the current opening time, Guardian suggests checking for
a schedule. It considers up to 256 matching openings over 14 days in
the configured time zone, falling back to UTC. The hint cannot establish
intent or identify a specific product. Review the original timestamps,
gateway and website samples, then compare another device.

The same incident can be investigated with Ollama. The model receives
aliases, check types, numeric timings, safe error codes and a recurrence
count when available. Normal provider permissions apply. The model
cannot initiate these comparison checks.

## Health history

Open **Health history** beside Network overview. Pick 24 hours, 7 days
or 30 days. Select Gateway, DNS or HTTPS and choose success or mean
latency. Select a bar or use Earlier and Later to inspect a period.
Incidents shows new warning incidents across all types, excluding
informational observations. A zero means no retained warning was found.

Periods include the current partial hour. Longer views group hourly
rows into consecutive 24-hour spans. Times use the dashboard time zone.
Success counts successful attempts across all retained targets and
interfaces. More frequently checked targets carry more weight. Latency
averages are weighted by the number of timed samples. Skipped probes
are listed separately. Missing measurements, including expired history,
leave gaps. These percentages measure probe results, not uptime.
