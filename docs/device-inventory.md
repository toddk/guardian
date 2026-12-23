# Device discovery and monitoring

Use **Device inventory** to find, organize and edit observed devices.
Discovery is optional. In live mode, open **Settings → Devices** to review
discovery and monitoring before enabling either.

## Find and organize a device

1. Search by friendly name, hostname, MAC, IP, manufacturer hint, interface,
   category, label or monitored service name. Search runs across all pages.
   Paste a MAC with colons, hyphens or no separators. A complete IPv4
   address matches retained observations, including previous leases.
   A partial address searches the last observed IP.
2. Combine category, trust, monitoring and service filters. Select
   **Uncategorized** to find devices you have not organized yet.
3. Select a device row to open its dialog. Confirm its MAC and interface
   in **Details** before editing. Switch to **Diagnostics** or **History**
   without losing your draft. Close or press Escape to discard unsaved
   edits and return to the filtered list.
   Give it a friendly name, choose or type a category such as Fitness,
   and use the separate label for a room or group. Clear the category
   to return it to Uncategorized. Select trust and optional monitoring,
   then **Save device**. Edit history records the saved metadata.
4. Under **Linked services**, select one or more existing services and
   save. Clear a checkbox to unlink. If the list is empty, first use
   **Monitored services → Add service**. The inventory links take you to
   the service's latest checks and published reports. A link records an
   owner-selected relationship. It never inspects a device's traffic.

### What happens when DHCP changes an address

Guardian keeps a stable inventory ID for each combination of collector
interface and MAC. A new observation of that pair updates its last IP and
preserves its settings, service links and retained history. Searching an
old IP can return multiple devices when DHCP reuses addresses. **Formerly**
marks a historical match. Compare the MACs before choosing a record.

A changed or randomized MAC or a different interface can result in a
separate record. A MAC may be shared or spoofed. Guardian does not merge
records by hostname, vendor or IP, assign IPs or modify DHCP leases.
An address change becomes visible only when observed. A discovery target
entered as a fixed IP stays fixed. See **Observations and address changes**
for retained evidence. The last observed IP alone cannot confirm reachability.

## Upgrade an existing Pi

### 1. Back up and update

For a managed Pi, refresh the [host updater and make a backup](updates.md#managed-backups)
before deploying the signed release with migration 007. Older host scripts
cannot verify schema 007 snapshots. The application update does not replace
the host updater. If the application already updated, refresh the host files
before the next backup or release. Existing labels, trust settings, service
links and device IDs are preserved. Devices start uncategorized.

For a clone, follow the [step 7 backup](pi-setup.md#7-check-and-operate-guardian)
using your existing live shortcut. After this revision reaches your branch,
run the following on the Pi.

```sh
cd ~/guardian
git pull --ff-only
git log -1 --oneline
```

For [managed releases](updates.md#operate-the-managed-stack), wait for a
release containing migration 007 before using categories. The managed
updater runs the migration. Use the managed instructions to apply config
changes in place of the clone commands in step 4.

### 2. Choose what to collect

Run `sudoedit /etc/guardian/live.yaml`. Keep your interface, gateway,
subnet and external settings. Edit the existing keys instead of adding a
second `live` block. Start with the following on a LAN you administer.

```yaml
inventory_seconds: 300
live:
  # Keep your other live settings here.
  discovery: true
  mdns: true
  arp_targets: []
  monitoring: true
```

- **Passive only** — Set `discovery: true`, leave `arp_targets: []` and set
  `mdns` and `monitoring` to false. Guardian reads the Pi's IPv4 neighbor
  cache. Compare with `ip -4 neigh show dev eth0`.
- **Local names** — Enable `mdns` to request service and hostname hints by
  multicast on the configured interface. Some devices never advertise a name.
- **Specific devices** — If the Peloton is missing, look up its current
  IPv4 address on its network settings screen or your router. If you
  authorize periodic checks of that address, put it in the list, for
  example `arp_targets: [192.168.1.84]`. Replace this example with the
  actual address. Remove entries you no longer want checked. Addresses
  can be reassigned, so review the list when DHCP assignments change.
- **Availability** — Enable `monitoring` to allow individual selections in
  the dashboard. No device is selected automatically. Setting it back to
  false pauses checks while preserving your selections.

Any active option requires an inventory interval of at least 60 seconds.
The default is five minutes. To disable all discovery, clear the list and
set all three switches to false.

### 3. Enable editing

Skip token setup if you [sign in to Guardian](administration.md)
or already use a management token for investigations.
For a read-only installation, skip this step and omit `-f deploy/agent.yaml`
in step 4. Device editing works with the investigator disabled.

For a new token, generate a random value in a private terminal and save it
in your password manager. This is a separate credential from the HTTPS login.

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
sudo touch /etc/guardian/api.env /etc/guardian/worker.env
sudo chown root:root /etc/guardian/api.env /etc/guardian/worker.env
sudo chmod 0600 /etc/guardian/api.env /etc/guardian/worker.env
sudoedit /etc/guardian/api.env
```

In the API file, add `GUARDIAN_ADMIN_TOKEN=` followed immediately by the
generated value on the same line. Preserve existing credentials. A new
worker file can stay empty. Managed installations also need
`GUARDIAN_AGENT_ENV=1` as described in [investigation setup](investigations.md).

### 4. Deploy the new image from a clone

Run these commands from `~/guardian`. Stop if any command fails. The
configuration check should print `live`. Migration 004 preserves existing
devices and adds monitoring, hostname and edit history. Keep the volume.

```sh
guardian_live() {
  sudo docker compose -f compose.yaml -f deploy/live.yaml -f deploy/agent.yaml "$@"
}
guardian_live config --quiet
guardian_live build api
guardian_live run --rm --no-deps migrate python -c 'from guardian.config import load; print(load().mode)'
guardian_live down
guardian_live up -d --no-build
guardian_live ps -a
guardian_live logs --tail=30 migrate worker
curl -fsS http://127.0.0.1:8000/readyz
```

Allow the first collection to finish before retrying readiness. For later
config edits, validate as above and run
`guardian_live up -d --no-deps --force-recreate api worker`.

### 5. Refresh the HTTPS proxy for edits

An older [LAN proxy](lan-access.md) blocks PATCH requests. Both clone and
managed users who edit devices over HTTPS need to rerun the proxy installer
from the updated checkout. Use your current Pi address, prefix and port.
For the wired Pi on port 9443, run

```sh
sudo python3 deploy/lan/setup.py 192.168.1.73/24 --port 9443
```

The installer reuses
the stored certificate authority. Reload the dashboard at your usual URL.
SSH tunnel users can skip this step.

## Monitor a device

1. Select its name under **Device inventory**. Verify the MAC against the
   device or router before assigning a name. A vendor hint can identify a
   network adapter manufacturer and may have little connection to the brand.
2. Enter a friendly name such as **Peloton Bike**, an optional label such as
   **Home gym**, and a trust status.
   Trust labels are local notes. They have no effect on network access.
3. Select **Monitor replies**, and save. Check
   the next inventory round for **Replied**. The panel includes paginated
   address history, reachability checks and device edits.
4. Optionally enable desktop alerts for this tab and grant browser permission.
   Keep the tab running. Reloading turns desktop alerts off. The persistent
   **Incidents** feed works even with the browser closed.

After a confirmed reply at an address, three consecutive timeouts at that
address open one low-confidence incident. Two consecutive confirmed replies
close it. An inconclusive check breaks the streak. Deselecting a device
archives any ongoing alert as an observation without claiming recovery.
Existing [automatic investigations](investigations.md) can run for new
open incidents, including device alerts, if enabled.

**What a missed reply means** — The Pi did not receive the expected ICMP
reply. Sleep, filtering, address changes or Wi-Fi trouble are possible.
A working network connection to the bike cannot establish whether its app
can reach a particular service. If it never replies, Guardian will show the
results without generating a recurring outage alert.

Choose **Investigate device** to [compare the same round with other devices
and network checks](device-troubleshooting.md).

## Collection limits and privacy

Guardian sends one ICMP echo per distinct approved address each round.
This triggers [Linux ARP resolution](https://man7.org/linux/man-pages/man7/arp.7.html)
when needed and reuses the kernel cache. The target list holds up to 16
unique usable local addresses. Monitoring can add up to eight selected
devices, with four checks in flight and a 12-second inventory deadline.
The worker uses the existing unprivileged ping binary. It never enumerates
the subnet or queries router credentials.

The [mDNS](https://www.rfc-editor.org/rfc/rfc6762#section-6.7) option sends
a [service enumeration question](https://www.rfc-editor.org/rfc/rfc6763#section-9)
and up to 16 reverse questions per round, rotating through larger lists. Only matching local replies are
considered. Names appear only with a corresponding neighbor entry.
Other LAN devices can see the questions. Docker includes Debian's
[offline IEEE registry](https://packages.debian.org/bookworm/all/ieee-data/filelist).
Native Linux users can install `ieee-data` for the same vendor hints.
Locally administered addresses receive no manufacturer guess.

**Last observed** records when an entry was seen in the cache. A stale entry
can remain there after a device disconnects. Guardian groups observations by
interface and MAC. Spoofing or MAC rotation can confuse that grouping. It
skips ambiguous checks and does not transfer labels solely by IP or hostname.
Raw checks and observations follow `raw_days` with the latest observation
retained for each device. Edit history follows `incident_days`. Current
labels and the last known hostname remain in the inventory.

## Try it offline

In [native fixture mode](../README.md#native-development), supply a temporary
management token to the API process and use `inventory_seconds: 10` and
`fixture_outage: true` in a temporary fixture configuration. Select **Studio
laptop** for monitoring. After a successful round, a repeating sequence
simulates missed replies and recovery. **Kitchen speaker** changes its
simulated address. No live discovery or external requests are made.
