# Open Guardian from your home network

After a one-time setup, bookmark **https://192.168.1.73:8443/** and sign
in as `guardian`. You can close SSH and use the dashboard from your home
Wi-Fi or Ethernet. Substitute the Pi's wired address throughout this guide.
Only devices on the selected IPv4 subnet can reach the dashboard through
the proxy. Each browser needs the certificate setup and the dashboard password.

This works with either [Pi deployment](pi-setup.md#6-start-live-monitoring).
The optional Caddy container runs separately. Guardian keeps port 8000 on
loopback so the existing health checks, updater and SSH tunnel keep working.
Leave router port forwarding off. Do not expose either port to the internet.

## 1. Check the running Pi

SSH into your Pi. Once this change is on your branch, run the following
from your checkout.

```sh
cd ~/guardian
git pull --ff-only
git log -1 --oneline
ip -4 -brief address
curl -fsS http://127.0.0.1:8000/readyz
```

Look for a line like `eth0 UP 192.168.1.73/24`. Choose the wired address,
including the prefix after the slash. If your Pi also has Wi-Fi, use the
same wired address in every step. Reserve it for the Pi in your router's
DHCP settings to keep your bookmark working. Use the Pi's address, never
the router's address.

For [device edits](device-inventory.md#5-refresh-the-https-proxy-for-edits),
rerun the proxy installer after updating to the version that supports PATCH.

For [manual device reviews](device-troubleshooting.md), rerun the installer
after updating to allow the device investigation POST route. The local
report uses existing read access.

For [service monitoring](services.md), rerun the installer to enable the
authenticated create, edit and remove routes. Existing device and
investigation permissions remain separate.

If you use **manual investigations**, deploy this revision of the dashboard
before using that button over HTTPS. For a clone, use the
[update procedure](pi-setup.md#7-check-and-operate-guardian) with your usual
Compose files, including the agent override if enabled. For managed updates,
wait for a release containing the change. Viewing the dashboard works with
an existing running Guardian.

## 2. Enable HTTPS on the Pi

Review the files in `deploy/lan/`, then run this from `~/guardian`.

```sh
sudo python3 deploy/lan/setup.py 192.168.1.73/24
```

**If port 8443 is already in use**, check the listener on the Pi with
`sudo ss -ltnp 'sport = :8443'`. You can leave that service running and
choose another free TCP port between 1024 and 65535. For example, run

```sh
sudo python3 deploy/lan/setup.py 192.168.1.73/24 --port 9443
```

Use your chosen port in place of 8443 throughout this guide, including
the firewall rule, both curl commands and the browser bookmark. Pass the
same `--port` whenever you rerun setup. Docker keeps the configured port
across restarts.

Choose a unique dashboard password of 16–72 printable ASCII characters
and save it in a password manager. Use a different password from your Pi
account and any management token. The installer builds the proxy, stores
a bcrypt hash, checks the configuration and verifies the HTTPS login
challenge. Wait for **HTTPS login verified**.

The installer requires [Docker Engine 28 or newer](https://docs.docker.com/engine/network/port-publishing/)
for loopback isolation. It accepts an active private IPv4 address with a
matching /24 through /30 prefix. The proxy binds only that address on
TCP 8443, checks the [connecting peer's IP](https://caddyserver.com/docs/caddyfile/matchers#remote-ip)
and requires [a browser login](https://caddyserver.com/docs/caddyfile/directives/basic_auth)
for dashboard and API requests. An existing host firewall must allow TCP
8443 from that subnet. Keep guest networks isolated.

## 3. Trust the certificate on your Mac

**On your Mac**, copy the public certificate over your existing trusted SSH
connection. Replace `youruser` and the address. Check the SSH host identity
if prompted. Keep the file for later removal of trust.

```sh
scp youruser@192.168.1.73:/etc/guardian/lan-root.crt ~/guardian-lan.crt
curl --cacert ~/guardian-lan.crt -sS -o /dev/null -w '%{http_code}\n' https://192.168.1.73:8443/
curl --cacert ~/guardian-lan.crt -fsS -u guardian https://192.168.1.73:8443/readyz
```

Expect **401** without credentials. The second command prompts for your
dashboard password and should print Guardian's readiness status. Stop if
the certificate check fails. Don't bypass a browser warning.

[Caddy's local certificate authority](https://caddyserver.com/docs/running#local-https-with-docker)
renews the server certificate. Its private keys stay on the Pi. Trusting a
certificate authority grants it the ability to issue certificates, so limit
trust to SSL for this Pi's address in your macOS user account.

```sh
security add-trusted-cert -r trustRoot -p ssl -s 192.168.1.73 \
  -k "$HOME/Library/Keychains/login.keychain-db" "$HOME/guardian-lan.crt"
open https://192.168.1.73:8443/
```

Approve the Keychain prompt. In Safari, enter **guardian** and your dashboard
password. Confirm **Live data** and advancing timestamps. Close the SSH
connection. The browser can remember the login for the session. Use a
private window and close it when finished on a shared machine.

Other browsers and operating systems may have separate trust stores.
Only install the public certificate on devices you control. If you cannot
restrict trust to the Pi and do not want wider trust, use the
[SSH tunnel](pi-setup.md#4-try-the-dashboard-with-simulated-data) on that device.

## Operation and troubleshooting

- **No connection** — Check the wired IP, port 8443, and whether your client
  is on the same subnet. Guest Wi-Fi or client isolation may block access.
  On the Pi run `sudo docker compose -f deploy/lan/compose.yaml ps` and
  `sudo docker compose -f deploy/lan/compose.yaml logs --tail=30`.
- **Certificate warning** — Check both clocks, the exact IP in the URL and
  the certificate copied over SSH. Use the IP, even if `guardian.local` works
  for SSH. Repeat step 3 if you replaced the proxy's certificate authority.
- **403** — The source address, action or browser origin failed a proxy
  check. Use the exact bookmarked URL. Refresh the proxy rules after upgrading
  and [sign in to Guardian](administration.md) for administrative actions.
- **502** — Check Guardian's loopback readiness from step 1. The proxy
  may stay up while the application is stopped or being updated.
- **Change password or IP** — Repeat step 2. For an address change,
  remove the old trust setting on the Mac, then repeat step 3. The proxy
  restarts with Docker after a reboot and reuses its private state in
  `/var/lib/guardian-lan/data`. Protect that directory. Never transfer its
  private keys to clients.
- **Update the proxy** — Dependabot checks the proxy image weekly. The Pi's
  application updater manages Guardian separately. After reviewing and
  pulling proxy changes, repeat step 2 to rebuild and apply them.

To turn off LAN access, run this **on the Pi**. Monitoring continues.

```sh
cd ~/guardian
sudo docker compose -f deploy/lan/compose.yaml down
```

To remove the trust setting **on the Mac**, run

```sh
security remove-trusted-cert "$HOME/guardian-lan.crt"
```
