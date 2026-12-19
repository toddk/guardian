# Troubleshoot a device

Use **Investigate device** when a device such as a Peloton stops connecting.
The local report works with the investigator disabled. Opening it reads
saved measurements without sending network probes or contacting a model.

## Update an existing Pi

Milestone 3.6 uses the same database schema (004) as 3.5. If you haven't
enabled discovery and monitoring, start with [device setup](device-inventory.md).
For a managed installation, wait for a [signed release](updates.md) containing
the change. For a clone, [back up the database](pi-setup.md#7-check-and-operate-guardian)
and use your usual `guardian_live` command with the same Compose files as
before. Once the update is on your branch, run each command in turn.

```sh
cd ~/guardian
git pull --ff-only
git log -1 --oneline
guardian_live build api
guardian_live up -d --no-build --force-recreate
guardian_live ps -a
curl -fsS http://127.0.0.1:8000/readyz
```

Stop if the build fails. If readiness takes a moment, let the worker
complete a round and retry the last command. Reload the dashboard.

The existing 3.5 HTTPS proxy supports the local report. To use **Request
review** over HTTPS, rerun the [proxy installer](lan-access.md) once
from the updated checkout. Use the Pi's existing address, prefix and port.
For the wired Pi at 192.168.1.73/24 on port 9443, run

```sh
sudo python3 deploy/lan/setup.py 192.168.1.73/24 --port 9443
```

Enter your desired dashboard password when prompted. The installer reuses
the stored certificate authority. Skip this step for an SSH tunnel.

## Example walkthrough

1. Open **Device inventory** and select the bike. Match its MAC address
   against its settings or the router. If it's missing, follow the
   [targeted discovery instructions](device-inventory.md#2-choose-what-to-collect).
2. Enable **Monitor replies** and save with the management token. Leave
   the bike awake for a round (normally five minutes). A successful reply
   gives you a point of comparison. Monitoring another known device also
   gives you a comparison on the same network.
3. When the app fails, note the time and error. Select **Investigate device**.
   Use **Compare at** to choose a check near that time. Use **Older history**
   at the bottom of the device panel to load earlier choices. **Refresh report**
   updates the latest comparison after another round.
4. Read the suggested checks and expand the evidence. Compare incident
   numbers with the **Incidents** feed. The report shows their state at
   the chosen time, so a later recovery may appear only in the feed.

| What you see | What to try |
| --- | --- |
| The bike missed several replies while peers and network probes succeeded | Wake the bike, confirm its Wi-Fi network and compare the IP and MAC with the address history. Sleep and ping filtering can also explain missed replies. |
| Several monitored devices missed replies together | Try another device on the same access point. Compare the gateway and external results from the Pi. |
| DNS failed or an HTTPS check was skipped | Check which names failed and whether the configured resolver responded. A skipped request gives no evidence about the service itself. |
| The bike replied but the app failed | Try the service on another device, check the app's error message and compare with the provider's service status. |
| No check, delayed or inconclusive | Confirm monitoring is enabled, check worker freshness and verify the address. You can still select a retained older check. |

The Pi measures its own paths. It cannot see the bike's Wi-Fi signal,
association, DNS settings, account or application session. If the device has
never been observed, Guardian has no device history to reconstruct.

## What the comparison includes

- Up to 12 device checks over the preceding 24 hours and up to seven
  other monitored devices checked in that same round. Peers are numbered
  within the comparison. Their names and addresses stay out of the report.
- The most recent gateway, DNS and HTTPS results at or before the check
  for the configured interface and targets. Each must meet its normal
  freshness limit and be at most five minutes old. Missing results remain
  unknown. Historical comparisons use today's configuration.
- Up to three observed address changes over the preceding day and eight
  device or network incidents overlapping the preceding hour. Open
  incidents take priority. Raw data expires according to `raw_days`.

Guardian only checks the existing `live.allowed_hosts` for external
services. Adding a hostname changes recurring DNS and HTTPS traffic and
incident detection. Only add targets you authorize. A successful check
of a public website cannot verify the bike's sign-in or streaming service.

## Optional review

With a [configured investigator](investigations.md) and a selected reading,
enter the management token and choose **Request review**. The local simulation
uses no external model. OpenAI receives minimized evidence and may incur
charges. This action saves a snapshot as an informational observation,
queues one review and displays its status, findings and audit trail in the
device panel. Check the comparison time beside each job.

A manual device review uses only that snapshot, even when active investigation
probes are enabled. It cannot start another check. The saved observation
and completed review follow incident retention and may outlive the raw
checks. Opening a report alone creates no observation or job.
