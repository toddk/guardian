#!/bin/sh
# Run on the Pi from a reviewed checkout. Does not start or enable the service.
set -eu
cd "$(dirname "$0")"
test "$(id -u)" = 0
test "$(uname -m)" = aarch64
for tool in docker skopeo cosign systemctl python3; do command -v "$tool"; done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'
docker compose version
install -d -m 0755 /opt/guardian /etc/guardian
install -d -m 0700 /var/lib/guardian
install -d -m 0700 -o 10001 -g 10001 /var/lib/guardian/data
install -m 0644 compose.yaml live.yaml agent.yaml update.py /opt/guardian/
install -m 0644 guardian-update.service guardian-update.timer guardian-adopt.service /etc/systemd/system/
if [ ! -e /etc/guardian/update.env ]; then
    install -m 0600 update.env.example /etc/guardian/update.env
fi
systemctl daemon-reload
echo 'Review /etc/guardian/update.env, then follow docs/updates.md for new installs or docs/signed-releases.md for existing clones.'
