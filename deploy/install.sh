#!/bin/sh
# Run on the Pi from a reviewed checkout. Does not start or enable the service.
set -eu
cd "$(dirname "$0")"
fail() {
    echo "Guardian install failed. $*" >&2
    exit 1
}
test "$(id -u)" = 0 || fail 'Run sudo ./deploy/install.sh on the Pi.'
test "$(uname -m)" = aarch64 || fail 'The managed installer requires 64-bit ARM Linux (aarch64).'
test -f guardian-adopt.service || fail 'Missing deploy/guardian-adopt.service. Update the checkout on the Pi.'
for tool in docker skopeo cosign systemctl python3; do
    command -v "$tool" >/dev/null || fail "Missing $tool on root's PATH. See docs/updates.md under Install the verification tools."
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || fail 'Python 3.11 or newer is required.'
docker compose version
install -d -m 0755 /opt/guardian /etc/guardian
install -d -m 0700 /var/lib/guardian
install -d -m 0755 /var/lib/guardian/status
install -d -m 0700 -o 10001 -g 10001 /var/lib/guardian/data
install -m 0644 compose.yaml live.yaml agent.yaml update.py /opt/guardian/
install -m 0644 guardian-update.service guardian-update.timer guardian-adopt.service /etc/systemd/system/
if [ ! -e /etc/guardian/update.env ]; then
    install -m 0600 update.env.example /etc/guardian/update.env
fi
systemctl daemon-reload
for unit in guardian-adopt.service guardian-update.service guardian-update.timer; do
    state=$(systemctl show "$unit" --property=LoadState --value) || fail "Cannot check $unit."
    test "$state" = loaded || fail "$unit has load state $state. Check /etc/systemd/system/$unit."
    echo "Loaded $unit"
done
echo 'Installation complete. No services started. Review /etc/guardian/update.env.'
echo 'Existing live clone? Follow docs/signed-releases.md to move your history with guardian-adopt.service.'
echo 'New installation? Follow docs/updates.md for guardian-update.service.'
