"""Linux CI only. Run the proxy on loopback against a synthetic upstream."""
import ipaddress
import ssl
import subprocess
import tempfile
import threading
import time
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from deploy.lan import setup

IP = "127.0.0.1"
ORIGIN = "https://127.0.0.1:8443"
ACTION = "/api/v1/incidents/1/investigate"
LOGIN = {"Cookie": "__Host-guardian=fixture-session"}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.headers["Host"] == "127.0.0.1:8000"
        assert self.headers["X-Guardian-HTTPS"] == "1"
        assert not self.headers.get("Authorization")
        if self.path == "/api/v1/admin/verify":
            valid = self.headers.get("Cookie") == LOGIN["Cookie"]
            self.send_response(204 if valid else 401)
        else:
            self.send_response(204)
        self.end_headers()

    def do_PATCH(self):
        assert self.headers["Origin"] == "http://127.0.0.1:8000"
        assert self.headers["Cookie"] == LOGIN["Cookie"]
        assert not self.headers.get("Authorization")
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        assert self.headers["Origin"] == "http://127.0.0.1:8000"
        assert self.headers["X-Guardian-Action"] == "dashboard"
        assert "X-Guardian-Authorization" not in self.headers
        assert not self.headers.get("Authorization")
        self.send_response(202)
        self.end_headers()


def exercise(container: str) -> None:
    for _ in range(30):
        time.sleep(1)
        cert = subprocess.run([
            "docker", "exec", container, "cat", "/data/caddy/pki/authorities/local/root.crt",
        ], check=False, text=True, capture_output=True)
        if not cert.returncode:
            break
    else:
        raise RuntimeError("No certificate")
    context = ssl.create_default_context(cadata=cert.stdout)

    def request(path="/", headers=None, source=IP, method="GET"):
        conn = HTTPSConnection(IP, 8443, timeout=5, context=context, source_address=(source, 0))
        try:
            conn.request(method, path, headers=headers or {})
            return conn.getresponse().status
        finally:
            conn.close()

    for path in ["/", "/assets/app.js", "/api/v1/admin/session"]:
        assert request(path) == 204
    for path in ["/api/v1/devices", "/api/v1/overview", "/healthz", "/api/v1/admin/settings"]:
        assert request(path) == 401
        assert request(path, LOGIN) == 204
    assert request("/api/v1/overview", {"Authorization": "Basic YTpi"}) == 401
    assert request(headers={**LOGIN, "X-Forwarded-For": IP}, source="127.0.0.2") == 403
    assert request(headers={**LOGIN, "Host": "other.example"}) != 204
    assert request(headers=LOGIN, method="DELETE") == 405
    headers = {"X-Guardian-Action": "dashboard", "Idempotency-Key": "example"}
    assert request(ACTION, headers, method="POST") == 403
    assert request(ACTION, {**headers, "Origin": "https://other.example"}, method="POST") == 403
    headers["Origin"] = ORIGIN
    assert request("/", headers, method="POST") == 403
    assert request(ACTION, headers, method="POST") == 401
    assert request("/api/v1/admin/login", headers, method="POST") == 202
    assert request("/api/v1/admin/enroll", headers, method="POST") == 202
    headers.update(LOGIN)
    headers["X-Guardian-Authorization"] = "Bearer synthetic-admin-token"
    assert request(ACTION, headers, method="POST") == 202
    path = "/api/v1/devices/1"
    review = path + "/investigate?check_id=2"
    assert request(review, LOGIN, method="POST") == 403
    assert request(review, headers, method="POST") == 202
    assert request(path, headers, method="POST") == 403
    assert request(path, LOGIN, method="PATCH") == 403
    assert request(path, {**headers, "Origin": "https://other.example"}, method="PATCH") == 403
    assert request(ACTION, headers, method="PATCH") == 403
    assert request(path, headers, method="PATCH") == 200
    assert request("/api/v1/services", LOGIN, method="POST") == 403
    assert request("/api/v1/services", headers, method="POST") == 202
    assert request("/api/v1/services/1", headers, method="PATCH") == 200
    assert request("/api/v1/services/1/remove", headers, method="POST") == 202
    assert request("/api/v1/services/1/history", headers, method="POST") == 403
    assert request("/api/v1/admin/enroll", LOGIN, method="POST") == 403
    assert request("/api/v1/admin/login", headers, method="POST") == 202
    assert request("/api/v1/admin/settings", headers, method="POST") == 202
    assert request("/api/v1/admin/exec", headers, method="POST") == 403


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp, HTTPServer((IP, 8000), Fixture) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = Path(tmp) / "Caddyfile"
        config.write_text(setup.render(ipaddress.IPv4Interface(IP + "/32")))
        config.chmod(0o644)
        container = subprocess.check_output([
            "docker", "run", "-d", "--network", "host", "--cap-drop", "ALL", "--read-only",
            "--security-opt", "no-new-privileges:true", "--tmpfs", "/data:uid=10002,gid=10002",
            "--tmpfs", "/config:uid=10002,gid=10002", "-v", f"{config}:/etc/caddy/Caddyfile:ro",
            setup.IMAGE,
        ], text=True).strip()
        try:
            exercise(container)
        except Exception:
            subprocess.run(["docker", "logs", container], check=False)
            raise
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=True)
            server.shutdown()


if __name__ == "__main__":
    main()
