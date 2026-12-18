"""Install the optional HTTPS proxy on a Linux Docker host. Run from a reviewed clone."""
import argparse
import getpass
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = Path("/etc/guardian/lan")
DATA = Path("/var/lib/guardian-lan/data")
COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
IMAGE = "guardian-lan:local"
PRIVATE = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_address(value: str) -> ipaddress.IPv4Interface:
    address = ipaddress.IPv4Interface(value)
    subnet = address.network
    if not (24 <= subnet.prefixlen <= 30 and any(subnet.subnet_of(n) for n in PRIVATE)
            and address.ip not in (subnet.network_address, subnet.broadcast_address)):
        raise ValueError("Use the Pi's private IPv4 address with its /24 to /30 prefix")
    return address


def render(address: ipaddress.IPv4Interface, hashed: str) -> str:
    if not re.fullmatch(r"\$2[aby]\$[0-9]{2}\$[A-Za-z0-9./]{53}", hashed):
        raise ValueError("Invalid password hash")
    return (HERE / "Caddyfile.template").read_text().replace(
        "@ADDRESS@", str(address.ip)
    ).replace("@SUBNET@", str(address.network)).replace("@HASH@", hashed)


def check_host(address: ipaddress.IPv4Interface) -> None:
    if sys.platform != "linux" or os.geteuid() or not sys.stdin.isatty():
        sys.exit("Run with sudo in a terminal on the Linux Pi.")
    version = subprocess.check_output(
        ["docker", "version", "--format", "{{.Server.Version}}"], text=True
    )
    if int(version.split(".")[0]) < 28:
        sys.exit("Upgrade Docker Engine to 28 or later for loopback port isolation.")
    interfaces = json.loads(subprocess.check_output(["ip", "-j", "-4", "address", "show", "up"]))
    if not any(info["local"] == str(address.ip) and info["prefixlen"] == address.network.prefixlen
               for interface in interfaces for info in interface["addr_info"]):
        sys.exit("Address and prefix must match an active interface. Check ip -4 -brief address.")


def password_hash() -> str:
    password = getpass.getpass("New dashboard password (16–72 printable ASCII characters): ")
    if not (16 <= len(password) <= 72 and password.isascii() and password.isprintable()
            and password.strip() == password):
        sys.exit("Use 16–72 printable ASCII characters without leading or trailing spaces.")
    if password != getpass.getpass("Confirm dashboard password: "):
        sys.exit("Passwords differ.")
    return subprocess.check_output([
        "docker", "run", "--rm", "-i", "--network", "none", "--cap-drop", "ALL",
        IMAGE, "caddy", "hash-password", "--bcrypt-cost", "12",
    ], input=password, text=True).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", type=lan_address, help="Pi IP/prefix, e.g. 192.168.1.42/24")
    address = parser.parse_args().address
    check_host(address)
    subprocess.run([*COMPOSE, "build", "--pull"], check=True)
    config = render(address, password_hash())
    CONFIG.parent.mkdir(mode=0o755, exist_ok=True)
    os.umask(0o077)
    CONFIG.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    os.chown(DATA, 10002, 10002)
    candidate = CONFIG / "Caddyfile.new"
    candidate.write_text(config)
    os.chown(candidate, 0, 10002)
    candidate.chmod(0o640)
    subprocess.run([
        "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
        "--tmpfs", "/data:uid=10002,gid=10002", "--tmpfs", "/config:uid=10002,gid=10002",
        "-v", f"{candidate}:/etc/caddy/Caddyfile:ro", IMAGE,
        "caddy", "validate", "--config", "/etc/caddy/Caddyfile",
    ], check=True)
    candidate.replace(CONFIG / "Caddyfile")
    subprocess.run([*COMPOSE, "up", "-d", "--no-build", "--force-recreate"], check=True)
    url = f"https://{address.ip}:8443"
    public = CONFIG.parent / "lan-root.crt"
    pending = CONFIG / "lan-root.new"
    for _ in range(30):
        time.sleep(1)
        # Read only the public certificate via the unprivileged container.
        cert = subprocess.run([
            *COMPOSE, "exec", "-T", "proxy", "cat", "/data/caddy/pki/authorities/local/root.crt",
        ], capture_output=True)
        if cert.returncode:
            continue
        pending.write_bytes(cert.stdout)
        check = subprocess.run([
            "curl", "--disable", "--noproxy", "*", "-s", "--max-time", "3", "--cacert", str(pending),
            "-o", "/dev/null", "-w", "%{http_code}", url + "/",
        ], capture_output=True)
        if check.returncode == 0 and check.stdout == b"401":
            pending.replace(public)
            public.chmod(0o644)
            print(f"HTTPS login verified at {url} (user guardian). Public certificate: {public}")
            return
    subprocess.run([*COMPOSE, "stop"], check=True)
    sys.exit("HTTPS login check failed. Proxy stopped. Inspect docker compose -f deploy/lan/compose.yaml logs.")


if __name__ == "__main__":
    main()
