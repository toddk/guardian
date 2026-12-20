# Monitored services

Use **Monitored services → Add service** to track a website, a published
status feed, or both. A service can stand alone or link to several devices.
The same device can have multiple services. No model or subscription is
required for website, Statuspage, RSS or Atom checks.

## Upgrade and access

1. Back up before migration 005. For a managed Pi, pause the timer, wait
   for the updater to finish and follow [managed backups](updates.md#managed-backups).
   Install the reviewed host files with `sudo deploy/install.sh` before the
   signed upgrade. The new host updater recognizes revision 005 on future
   backups and rollbacks. The image does not replace the updater.
2. Use the existing [management token setup](investigations.md#upgrade-an-existing-live-pi-from-a-clone).
   In managed live mode enable the credential files with `GUARDIAN_AGENT_ENV=1`.
   The API needs `GUARDIAN_ADMIN_TOKEN` with at least 32 ASCII characters.
   The worker file can be empty. Keep the investigator disabled unless wanted.
3. Deploy the signed image through the [managed updater](updates.md#operate-the-managed-stack).
   For a native installation stop both processes, run `uv run alembic upgrade head`
   against the intended configuration, rebuild the frontend and restart both.
4. For LAN access re-run the reviewed [HTTPS proxy setup](lan-access.md)
   with the authorized address and port to install the service path rules.
   Verify readiness, build, mode and proxy login. Resume polling if previously enabled.

## Try it without network access

Use the [native demo](../README.md#native-development) in fixture mode with
the management token set only in the API environment. For a simulated
provider disruption use the [temporary outage demo](incidents.md#try-an-outage-safely)
with that token. Create a service named Studio, enter `studio.example` and
`status.example`, choose Statuspage, and link the studio laptop. Enter the
token and save. After collection, expect a reachable simulated website and
a simulated partial outage with an incident. Open **History** to review the
two sources. A fixture outage stays active for synthetic provider checks
while `fixture_outage` is true. No outbound calls occur in fixture mode.

## Configure a live monitor

Use only public destinations you are authorized to check. Enter lowercase
DNS hostnames without a scheme, port, path or credentials. The authorization
checkbox allows the worker to use these additional destinations through
the configured live interface and resolver. The original network probes
and investigator target list remain unchanged. Select the matching format
from the operator's documentation. Guardian never searches for endpoints.

| Input | Request | Meaning |
| --- | --- | --- |
| Website hostname | DNS A and HTTPS HEAD on `/` | Reachability, DNS timing, HTTP status and total duration from this worker |
| Statuspage hostname | GET `/api/v2/summary.json` | Published overall status, incident titles, affected components and active maintenance |
| RSS or Atom hostname | GET `/history.rss` or `/history.atom` | Latest notice only. A title cannot establish current health |
| IsDown service slug | GET `https://isdown.app/api/v2/services/{slug}` | Optional aggregator status |

For example, a compatible provider might document a [Statuspage summary](https://status.onepeloton.com/api).
Enter just the status hostname for provider-only monitoring. The website
can be completely different. Redirects are recorded without following them.
A site rejecting HEAD or requiring login can fail checks even when its app
works. A reachable homepage cannot verify streaming or login.

For [IsDown](https://dev.isdown.app/endpoints/3rd-party-monitors/get-status-and-outage-information-of-a-service),
a [separate account with API access](https://dev.isdown.app/quick-start) is
required. Put `GUARDIAN_ISDOWN_KEY` only in the protected worker environment
and recreate that worker. The key goes only to the fixed IsDown endpoint.
This discloses the selected service slug to IsDown. Normal DNS and HTTPS
checks disclose the chosen hostnames to the resolver and the worker's
public IP to the destination. No device names or associations are sent.

## Interpret results

The scheduler handles three services at a time, up to 20 configured services.
Intervals range from 2 to 1440 minutes with jitter and shared per-service
backoff up to 8×. Both sources are bounded by timeouts. Feed bodies are
limited to 256 KiB, without compression. An unavailable feed yields unknown
status. Results older than two intervals plus one minute show as stale.

Three consecutive website failures open a low-confidence incident. An
explicit provider disruption opens a separate incident immediately. Two
healthy readings from the same source confirm recovery. Unknown readings
and maintenance interrupt the streak. Check the affected feature and time
before attributing a device problem to an incident. **Investigate device**
includes up to eight recent linked readings at or before the selected time
for current associations that predate that comparison.

Select notification preferences per service and enable service alerts for
the browser tab. Notifications require browser permission and an open tab.
Incidents remain available independently. Service checks use raw retention.
Removing a service or changing its targets clears those checks and retires
open incidents without claiming recovery. Edit records and closed incidents
follow incident retention. Restoring a database can restore authorizations.

## API and investigation boundaries

Read `GET /api/v1/services`, `GET /api/v1/services/{id}/history` and
`GET /api/v1/services/changes`. History and audit accept limit and offset.
Use the standard management headers to POST a new service, PATCH a complete
replacement at `/api/v1/services/{id}`, or POST to
`/api/v1/services/{id}/remove`. Live creates and replacements also require
`X-Guardian-Authorize: monitor`. Changes and associations commit together.

The existing investigator can read service aliases, device links, current
status, recent checks and incidents through five audited tools. Only aliases,
source categories, relative times and normalized states are used for service
lookups. Feed text stays local. A model cannot add a service or request a
network check of a service destination. Manual device reviews remain limited
to their saved evidence.
