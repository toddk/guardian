# Install Guardian on a Raspberry Pi

Start here for a new Raspberry Pi 5 with Ethernet. You'll open the dashboard
on your computer, check that simulated data works, then choose how to run
Guardian on your network. You can do the first four steps without a published
Guardian release. Docker supplies the application dependencies.

**Already running 64-bit Raspberry Pi OS with Docker Compose?** SSH into
the Pi and [start with the clone](#3-clone-guardian).

## 1. Prepare the Pi

**On your computer**, use [Raspberry Pi Imager](https://www.raspberrypi.com/documentation/computers/getting-started.html)
to write **Raspberry Pi OS Lite (64-bit)** to an SSD or microSD card.
Writing erases the selected drive. In Imager, set the hostname to
`guardian`, create your own user, and enable SSH with your public key.
Connect Ethernet to your home network and power on the Pi.

In Terminal, replace `youruser` with the account you created. If
`guardian.local` doesn't resolve, use the Pi's address from your router.

```sh
ssh youruser@guardian.local
```

**On the Pi**, check the architecture and update the OS.

```sh
uname -m
dpkg --print-architecture
sudo apt update
sudo apt full-upgrade
```

Expect `aarch64` and `arm64`. If either differs, check the OS image before
continuing. Reboot with `sudo reboot` and reconnect over SSH.

**Run the remaining commands on the Pi unless marked otherwise.**

## 2. Install Git and Docker

```sh
sudo apt install git ca-certificates curl iproute2 python3 nano
```

Skip the next block if Docker Engine and the Compose plugin are already
installed. On a fresh 64-bit Raspberry Pi OS installation, use
[Docker's Debian package repository](https://docs.docker.com/engine/install/debian/).
If you have an older Docker installation, follow Docker's instructions for
conflicting packages first.

```sh
sudo install -d -m 0755 /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod 0644 /etc/apt/keyrings/docker.asc
. /etc/os-release
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF_DOCKER
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: $VERSION_CODENAME
Components: stable
Architectures: arm64
Signed-By: /etc/apt/keyrings/docker.asc
EOF_DOCKER
sudo apt update
sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
```

Check that the daemon responds and Compose prints a version.

```sh
sudo docker info --format '{{.ServerVersion}}'
sudo docker compose version
```

## 3. Clone Guardian

```sh
cd ~
git clone https://github.com/toddk/guardian.git
cd ~/guardian
git log -1 --oneline
```

For a private repository, use a read-only Git credential when prompted or
clone with an authorized SSH key. Keep credentials out of the URL. If you
already have a checkout, just enter it and check the revision. Review the
source before running its build or installer.

## 4. Try the dashboard with simulated data

```sh
sudo docker compose build api
sudo docker compose up -d --no-build
sudo docker compose ps -a
curl -sS http://127.0.0.1:8000/readyz
```

All three services use the same image. The first build can take several
minutes. Expect `migrate` to exit with code 0, `api` and `worker` to stay up,
and readiness to return `{"status":"ok"}`. Retry the curl command after a
few seconds if the worker is still starting. For errors, run
`sudo docker compose logs --tail=60 migrate api worker`.

**On your computer**, open a second terminal and keep this connection open.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8000:127.0.0.1:8000 youruser@guardian.local
```

On the Pi, run `sudo docker compose exec api python -m guardian.enroll` on
first use. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and enter
the code to create the administrator. Fixture and live databases have
separate accounts. Look for **Fixture data**,
four initial devices and five checks. Select the gateway and wait about
30 seconds for another sample. Closing the tunnel with Ctrl+C leaves
Guardian running. Reopen it whenever you want the dashboard. Keep the
API on loopback.

**Back on the Pi**, stop the demo before continuing. This preserves its
Docker volume. The demo uses a separate database from live monitoring.

```sh
cd ~/guardian
sudo docker compose down
```

## 5. Configure your network

Only enable live mode for a network you administer and targets you approve.
The following commands display the Pi's existing configuration locally.

```sh
ip -4 route
ip -4 -brief address
```

For example, these two route lines give you all three LAN settings.

```text
default via 192.168.1.1 dev eth0
192.168.1.0/24 dev eth0 proto kernel scope link src 192.168.1.42
```

| Setting | Example | Where to find it |
| --- | --- | --- |
| `interface` | `eth0` | Device after `dev` on the default route |
| `gateway` | `192.168.1.1` | Address after `default via` |
| `cidr` | `192.168.1.0/24` | Network at the start of the matching connected route |

The address after `src` belongs to the Pi. Guardian requires a private IPv4
network from /24 through /30 containing both the Pi and gateway. If your
routes don't match those constraints, stay in fixture mode until you can
confirm an authorized scope.

Create the file once. If it already exists, edit it in place.

```sh
sudo install -d -m 0755 /etc/guardian
sudo test -e /etc/guardian/live.yaml || sudo install -m 0640 -o root -g 10001 /dev/null /etc/guardian/live.yaml
sudoedit /etc/guardian/live.yaml
```

Paste the complete example below and replace the values with yours.
If the editor is nano, save with Ctrl+O, press Enter and exit with Ctrl+X.
Choose one approved public IPv4 DNS resolver and two to four independent
hostnames that permit periodic HTTPS checks. The resolver receives queries
for those names. Each host receives a HEAD request after successful DNS.
Use lowercase hostnames without a scheme, port or path.

```yaml
mode: live
gateway_seconds: 30
external_seconds: 60
inventory_seconds: 300
timeout_seconds: 3
live:
  interface: eth0
  cidr: 192.168.1.0/24
  gateway: 192.168.1.1
  resolver: 9.9.9.9
  allowed_hosts: [www.cloudflare.com, www.google.com]
  discovery: false
```

Leave `discovery` off for the first check. When you're ready to inventory
devices, set it to `true` and reapply the configuration. Guardian reads the
Pi's IPv4 neighbor cache. Devices can be absent even when they're online.
See [enhanced discovery and monitoring](device-inventory.md) for migration
004, targeted checks, mDNS, device editing and alerts.

## 6. Start live monitoring

**Choose one path.** Both use the file from step 5 and the same dashboard URL.
They store history separately. To keep existing data when moving from A to B,
follow [the one-time move](signed-releases.md) before starting the managed stack.

### A. Run from your clone

Use this path if you have no signed release yet. From `~/guardian`, define
this shortcut in each new SSH session. It selects the live settings every time.

```sh
cd ~/guardian
guardian_live() {
  sudo docker compose -f compose.yaml -f deploy/live.yaml "$@"
}
guardian_live config --quiet
guardian_live run --rm --no-deps migrate python -c 'from guardian.config import load; print(load().mode)'
```

Check that the last line says `live`. This only loads the configuration.
The next command starts the authorized probes.

```sh
guardian_live up -d --no-build
guardian_live ps -a
```

Use the shortcut for all further Compose operations. Plain `docker compose up`
selects fixtures. Docker restarts the API and worker after reboot unless you
stopped them. You control updates for this installation.

### B. Use signed releases and automatic updates

Choose this for an unattended Pi once the repository owner has
[published the first signed release](updates.md#1-bootstrap-the-repository-once).
The installer needs `ghcr.io/toddk/guardian:stable`. Cloning alone cannot
publish it. The updater fetches images directly, so routine updates
require no Git pulls on the Pi.

Follow [managed installation](updates.md#3-install-on-a-pi) and return here.
**Set `GUARDIAN_MODE=live` before the first managed start.** The managed
updater records the mode. Step 4 is a safe way to rehearse with fixtures
without enrolling this host in managed fixture mode.

## 7. Check and operate Guardian

[Optional investigation setup and migration 003](investigations.md#upgrade-an-existing-live-pi-from-a-clone)
covers local simulation, manual requests and the OpenAI provider. If you
enable credentials, use that guide’s extended Compose shortcut for future
operations.

```sh
curl -sS http://127.0.0.1:8000/readyz
curl -fsS http://127.0.0.1:8000/releasez | python3 -m json.tool
df -h /
```

Expect `"mode": "live"`. Review your targets after signing in. Reopen
the SSH tunnel from step 4 or [enable LAN access over HTTPS](lan-access.md)
for direct browser access without a tunnel. Check that the dashboard says **Live data** and
the gateway timestamp advances. Live history starts empty. See
[incident evidence and retention](incidents.md) for what to expect.

| Task | From the clone (A) | Managed (B) |
| --- | --- | --- |
| View status | `guardian_live ps -a` | `sudo docker ps --filter label=com.docker.compose.project=guardian-managed` |
| See logs | `guardian_live logs --tail=60 api worker` | `sudo journalctl -u guardian-update.service -n 60` for updates, see [service operations](updates.md#operate-the-managed-stack) for app logs |
| Change settings | `sudoedit /etc/guardian/live.yaml`, validate as in step 6A, then `guardian_live up -d --no-build --force-recreate` | [Reapply the managed configuration](updates.md#operate-the-managed-stack) |
| Stop and start | `guardian_live down`, then `guardian_live up -d --no-build` | [Pause and resume](updates.md#operate-the-managed-stack) |
| Update | Back up first, then `git pull --ff-only`, review changes, `guardian_live build api`, `guardian_live up -d --no-build --force-recreate` | Check `sudo systemctl list-timers guardian-update.timer` |

Avoid `down -v`, which removes the local stack's database volume. For a
consistent copy of the local live database, pause writes first. These
commands are for path A only. Run them from the same session as step 6A.

```sh
backup="$HOME/guardian-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$backup"
guardian_live stop api worker
worker=$(guardian_live ps -a -q worker)
sudo docker cp "$worker:/app/data/." - > "$backup/data.tar"
guardian_live start api worker
tar -tf "$backup/data.tar"
```

Check that the archive lists `live.sqlite3`. Protect backups like your
inventory and copy them off the Pi.

### If something looks wrong

- **Browser won't connect.** Check readiness on the Pi first. If that works,
  check the SSH terminal. If your computer's port 8000 is busy, change only
  the first `8000` in the tunnel to `18000` and browse to port 18000.
- **Readiness reports `collector_unavailable`.** Check the worker logs, route,
  YAML indentation and file permissions. The containers run as group 10001.
  A live configuration must be readable by that group.
- **Readiness reports `degraded`.** The worker collected a failed probe.
  Inspect the error on the dashboard. For `ping_unavailable`, check
  `cat /proc/sys/net/ipv4/ping_group_range` for group 10001. Avoid granting
  privileged access to the worker.
- **Inventory stays empty.** Check `discovery`, reapply the file and compare
  with `ip -4 neigh show`. Only eligible cached entries on the configured
  interface and subnet can appear.

### Gateway shows an error but the router sign-in page opens

Guardian sends one ICMP echo from the Pi. A browser uses HTTP or HTTPS.
The sign-in page can work even if the container cannot launch ping or the
router does not answer ICMP. Check the Pi's default route first.

```sh
ip -4 route show default
```

If you see `default via 192.168.1.1 dev eth0`, use `192.168.1.1` and `eth0`
for the gateway and interface. If there are multiple routes, check which
interface you intend to monitor before changing anything.

For step 6A run the following from the Pi. For step 6B use the
[managed shortcut](updates.md#operate-the-managed-stack) and replace
`guardian_live` with `guardian_managed`. These checks send no probes.

```sh
cd ~/guardian
guardian_live exec -T worker sh -c 'id; cat /proc/sys/net/ipv4/ping_group_range; ping -V'
guardian_live exec -T worker python -c 'import socket; socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP).close(); print("ICMP socket OK")'
```

- **No version printed.** A missing binary (`ping_missing`) or blocked
  launch (`ping_exec_denied`) can appear as `network_error` on older
  builds. If the version check says “Operation not permitted”, a file
  capability on the image's ping executable can conflict with the worker's
  dropped capabilities. Use a current rebuilt image. For other launch
  failures (`ping_start_failed`), check the worker logs and host resources.
- **Version works, socket check fails.** Check whether the two limits in
  `ping_group_range` include a group printed by `id` (normally 10001).
  The [Linux ping socket policy](https://docs.kernel.org/networking/ip-sysctl.html)
  applies to the host network namespace. Review the host policy before
  changing group access. Leave the worker unprivileged.
- **Both checks pass.** To see ping's own diagnostic for your authorized
  gateway, repeat Guardian's single check inside the worker. Substitute
  your configured interface and address.

```sh
guardian_live exec -T worker ping -n -I eth0 -c 1 -W 3 192.168.1.1
```

A timeout means Guardian received no reply in time. Compare the DNS and
HTTPS results before concluding the gateway or internet is down. A
`ping_unavailable` result means ping started but reported a local error.

## Upgrading an existing Pi to incident history

**Back up before starting the new worker.** Migration 002 rolls up your
existing measurements by UTC hour. The worker then starts applying retention.
It keeps 14 days of raw measurements by default. If you want a longer window,
set `raw_days` in `/etc/guardian/live.yaml` before the upgrade. See
[retention settings](incidents.md#history-and-retention).

For step 6A, once the changes are on your branch, reopen the SSH session,
define `guardian_live` as in step 6A and complete the [step 7 backup](#7-check-and-operate-guardian).
From `~/guardian`, update and review the code, then rebuild the shared image.

```sh
git pull --ff-only
git log -1 --oneline
guardian_live build api
guardian_live down
guardian_live up -d --no-build
guardian_live ps -a
guardian_live logs --tail=40 migrate worker
curl -sS http://127.0.0.1:8000/readyz
curl -fsS 'http://127.0.0.1:8000/api/v1/incidents?limit=5'
```

Continue only after each command succeeds. The one-shot migration should
exit with code 0. Do not remove the volume. For step 6B, the
[managed updater](updates.md) snapshots the database and runs the migration
as part of deployment. After either path, refresh the browser. The dashboard
should show an Incidents section. An empty list is normal. Rules evaluate
new batches, so past failures and known devices do not generate backdated
alerts. An extended stop can itself appear as delayed collection.
