# Open Guardian from your home network

Open Guardian on the Pi's wired address and configured HTTPS port.
The examples use **https://192.168.1.73:8443/**. If you already use
**https://192.168.1.73:9443/**, keep that address and port throughout.
Only the selected IPv4 subnet can connect. Each browser needs to trust
the Pi certificate. Sign in with the Guardian administrator password.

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

Upgrade the application to a signed release with single login before
replacing an existing proxy. On the Pi, check the running API.

```sh
curl -fsS http://127.0.0.1:8000/api/v1/admin/session
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/v1/overview
```

Expect enrollment and session flags from the first request and 401 from
the second. The installer also checks the session verification endpoint
and stops before replacing the proxy if the running API lacks protection.
Build 80 still needs its existing proxy. After a rollback to an older
build, use an SSH tunnel until you restore a compatible version.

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

Use your chosen port in every URL, certificate check and firewall rule.
If you omit the port, setup reuses the port in the installed Guardian
Caddyfile, defaulting to 8443 on a fresh installation. Keep the original
IP and prefix when upgrading. The installer reuses the local certificate
authority, validates the replacement and restarts the proxy. Wait for
**Guardian login required** followed by your HTTPS address.

The installer requires Docker Engine 28 or newer. The proxy binds only
the chosen private IPv4 address, restricts clients to the approved /24
through /30 subnet and checks the origin of browser edits. Caddy asks
Guardian to verify the session before forwarding protected requests.
The login page and its assets are public within the subnet. If a browser
still prompts for a username, verify the installed proxy and port.
Keep guest networks isolated.

## 3. Trust the certificate on your Mac

**On your Mac**, copy the public certificate over your existing trusted SSH
connection. Replace `youruser` and the address. Check the SSH host identity
if prompted. Keep the file for later removal of trust.

```sh
scp youruser@192.168.1.73:/etc/guardian/lan-root.crt ~/guardian-lan.crt
curl --cacert ~/guardian-lan.crt -sS -o /dev/null -w '%{http_code}\n' https://192.168.1.73:8443/api/v1/overview
curl --cacert ~/guardian-lan.crt -fsS https://192.168.1.73:8443/api/v1/admin/session
```

Expect **401** for the overview and a JSON response with session flags
for the second command. Stop if certificate verification fails.

[Caddy's local certificate authority](https://caddyserver.com/docs/running#local-https-with-docker)
renews the server certificate. Its private keys stay on the Pi. Trusting a
certificate authority grants it the ability to issue certificates, so limit
trust to SSL for this Pi's address in your macOS user account.

```sh
security add-trusted-cert -r trustRoot -p ssl -s 192.168.1.73 \
  -k "$HOME/Library/Keychains/login.keychain-db" "$HOME/guardian-lan.crt"
open https://192.168.1.73:8443/
```

Approve the Keychain prompt. In Safari, [sign in or enroll](administration.md). Confirm **Live data** and advancing timestamps. Close the SSH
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
- **Change password** — Open **Settings → Security**. If locked out, use **Forgot password?** with a local recovery code.
- **Change IP** — Repeat step 2,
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
