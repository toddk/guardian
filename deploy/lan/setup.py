"""Install the optional HTTPS proxy on a Linux Docker host. Run from a reviewed clone."""
import argparse
import errno
import getpass
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = Path("/etc/guardian/lan")
DATA = Path("/var/lib/guardian-lan/data")
COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
IMAGE = "guardian-lan:local"
DEFAULT_PORT = 8443
PRIVATE = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_address(value: str) -> ipaddress.IPv4Interface:
    address = ipaddress.IPv4Interface(value)
    subnet = address.network
    if not (24 <= subnet.prefixlen <= 30 and any(subnet.subnet_of(n) for n in PRIVATE)
            and address.ip not in (subnet.network_address, subnet.broadcast_address)):
        raise ValueError("Use the Pi's private IPv4 address with its /24 to /30 prefix")
    return address


def render(address: ipaddress.IPv4Interface, hashed: str, port: int = DEFAULT_PORT) -> str:
    if not re.fullmatch(r"\$2[aby]\$[0-9]{2}\$[A-Za-z0-9./]{53}", hashed):
        raise ValueError("Invalid password hash")
    template = (HERE / "Caddyfile.template").read_text()
    return (template.replace("@ORIGIN@", f"https://{address.ip}:{port}")
            .replace("@ADDRESS@", str(address.ip))
            .replace("@SUBNET@", str(address.network)).replace("@HASH@", hashed))


def port_conflict(ip: ipaddress.IPv4Address, port: int) -> str:
    return (f"TCP {ip}:{port} is already in use. Check sudo ss -ltnp 'sport = :{port}' "
            "or rerun setup with --port and a free port.")


def check_port(ip: ipaddress.IPv4Address, port: int) -> None:
    # Bind briefly without listening or sending traffic. Allow an in-place
    # password change when our current proxy holds the requested address.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((str(ip), port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                sys.exit(f"Cannot bind {ip}:{port}. {exc.strerror}")
            current = CONFIG / "Caddyfile"
            if (current.is_file() and f"https://{ip}:{port} {{" in current.read_text().splitlines()
                    and subprocess.check_output([
                        *COMPOSE, "ps", "--status", "running", "-q", "proxy",
                    ]).strip()):
                return
            sys.exit(port_conflict(ip, port))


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
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="HTTPS port (default %(default)s)")
    args = parser.parse_args()
    address, port = args.address, args.port
    if not 1024 <= port <= 65535:
        parser.error("--port must be between 1024 and 65535")
    check_host(address)
    check_port(address.ip, port)
    subprocess.run([*COMPOSE, "build", "--pull"], check=True)
    config = render(address, password_hash(), port)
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
    url = f"https://{address.ip}:{port}"
    public = CONFIG.parent / "lan-root.crt"
    pending = CONFIG / "lan-root.new"
    reason = "Could not read the proxy's public certificate."
    for _ in range(30):
        time.sleep(1)
        # Read only the public certificate via the unprivileged container.
        cert = subprocess.run([
            *COMPOSE, "exec", "-T", "proxy", "cat", "/data/caddy/pki/authorities/local/root.crt",
        ], check=False, capture_output=True)
        if cert.returncode:
            continue
        pending.write_bytes(cert.stdout)
        check = subprocess.run([
            "curl", "--disable", "--noproxy", "*", "-s", "--max-time", "3", "--cacert", str(pending),
            "-o", "/dev/null", "-w", "%{http_code}", url + "/",
        ], check=False, capture_output=True)
        if check.returncode:
            reason = f"curl exited with code {check.returncode} checking {url}."
        elif check.stdout != b"401":
            reason = f"Expected HTTP 401 from {url}, got {check.stdout.decode().strip()}."
        else:
            pending.replace(public)
            public.chmod(0o644)
            print(f"HTTPS login verified at {url} (user guardian). Public certificate: {public}")
            return
    subprocess.run([*COMPOSE, "stop"], check=True)
    logs = subprocess.run([*COMPOSE, "logs", "--tail=30", "proxy"], check=False, capture_output=True)
    if f"{address.ip}:{port}: bind: address already in use".encode() in logs.stdout:
        reason = port_conflict(address.ip, port)
    sys.exit(f"HTTPS login check failed. Proxy stopped. {reason} "
             "Inspect docker compose -f deploy/lan/compose.yaml logs.")


if __name__ == "__main__":
    main()
