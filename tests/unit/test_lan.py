import errno
import json
import os
from unittest.mock import MagicMock, Mock

import pytest
import yaml

from deploy.lan import setup


@pytest.mark.parametrize("address", [
    "0.0.0.0/0", "0.0.0.0/24", "127.0.0.1/24", "169.254.1.1/24", "203.0.113.1/24",
    "192.168.1.0/24", "192.168.1.255/24", "192.168.1.73", "10.0.0.2/8", "10.0.0.2/31",
    "172.32.0.2/24", "::1/128", "guardian.local", "192.168.1.73/24\nbind 0.0.0.0",
])
def test_reject_invalid_listener(address):
    with pytest.raises(ValueError):
        setup.lan_address(address)


def test_bound_to_one_private_subnet():
    address = setup.lan_address("192.168.1.73/26")
    config = setup.render(address)
    assert "basic_auth" not in config and "@HASH@" not in config
    assert "uri /api/v1/admin/verify" in config
    assert "|assistant(/clear)?|" in config
    assert "request_header -Authorization" in config
    assert "bind 192.168.1.73\n" in config
    assert "not remote_ip 192.168.1.64/26\n" in config
    assert "not header Origin https://192.168.1.73:8443" in config
    assert "auto_https disable_redirects" in config and "tls internal" in config
    assert "admin off" in config and "reverse_proxy 127.0.0.1:8000" in config
    assert config.index("respond @outside") < config.index("forward_auth") < config.index("reverse_proxy")
    proxy = yaml.safe_load((setup.HERE / "compose.yaml").read_text())["services"]["proxy"]
    assert proxy["read_only"] and proxy["cap_drop"] == ["ALL"]
    assert proxy["user"] == "10002:10002"
    assert not any("docker.sock" in mount or "guardian/data" in mount for mount in proxy["volumes"])


def test_require_current_address_and_loopback_isolation(monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(setup.sys, "stdin", Mock(isatty=lambda: True))
    address = setup.lan_address("192.168.1.73/24")
    runner = Mock(return_value="27.5.0")
    monkeypatch.setattr(setup.subprocess, "check_output", runner)
    with pytest.raises(SystemExit, match="Docker Engine"):
        setup.check_host(address)
    for ip, prefix in [("192.168.1.71", 24), ("192.168.1.73", 26)]:
        runner.side_effect = ["28.1.0", json.dumps([{
            "addr_info": [{"local": ip, "prefixlen": prefix}],
        }])]
        with pytest.raises(SystemExit, match="active interface"):
            setup.check_host(address)


def test_preserve_installed_port(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "CONFIG", tmp_path)
    assert setup.installed_port() == 8443
    (tmp_path / "Caddyfile").write_text("https://192.168.1.73:9443 {\n")
    assert setup.installed_port() == 9443


def test_keep_basic_auth_until_guardian_protects_data(monkeypatch):
    runner = Mock(return_value=Mock(returncode=0, stdout=b"200"))
    monkeypatch.setattr(setup.subprocess, "run", runner)
    with pytest.raises(SystemExit, match="Existing proxy unchanged"):
        setup.require_guardian_login()


@pytest.mark.parametrize("port", ["0", "443", "65536", "8443/path"])
def test_invalid_port_before_host_checks(monkeypatch, port):
    monkeypatch.setattr(setup.sys, "argv", ["setup.py", "192.168.1.73/24", "--port", port])
    with pytest.raises(SystemExit) as error:
        setup.main()
    assert error.value.code == 2


def test_port_conflict_before_build_and_allow_reinstall(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "CONFIG", tmp_path)
    monkeypatch.setattr(setup.sys, "argv", ["setup.py", "192.168.1.73/24"])
    monkeypatch.setattr(setup, "check_host", Mock())
    sock = MagicMock()
    monkeypatch.setattr(setup.socket, "socket", sock)
    bind = sock.return_value.__enter__.return_value.bind
    bind.side_effect = OSError(errno.EADDRINUSE, "Address already in use")
    build = Mock()
    monkeypatch.setattr(setup.subprocess, "run", build)
    with pytest.raises(SystemExit, match="192.168.1.73:8443 is already in use.*--port"):
        setup.main()
    build.assert_not_called()
    bind.assert_called_once_with(("192.168.1.73", 8443))
    (tmp_path / "Caddyfile").write_text("https://192.168.1.73:8443 {\n")
    ip = setup.lan_address("192.168.1.73/24").ip
    monkeypatch.setattr(setup.subprocess, "check_output", Mock(side_effect=[b"", b"container"]))
    with pytest.raises(SystemExit, match="already in use"):
        setup.check_port(ip, 8443)
    setup.check_port(ip, 8443)


@pytest.mark.parametrize("status", [b"401", b"200"])
def test_only_publish_certificate_after_challenge(tmp_path, monkeypatch, status):
    config = tmp_path / "etc" / "lan"
    monkeypatch.setattr(setup, "CONFIG", config)
    monkeypatch.setattr(setup, "DATA", tmp_path / "private" / "data")
    monkeypatch.setattr(setup.sys, "argv", ["setup.py", "192.168.1.73/24", "--port", "9443"])
    monkeypatch.setattr(setup, "check_host", Mock())
    monkeypatch.setattr(setup, "check_port", Mock())
    monkeypatch.setattr(setup.time, "sleep", Mock())
    monkeypatch.setattr(os, "chown", Mock())
    monkeypatch.setattr(os, "umask", Mock())

    def command(args, **kwargs):
        if args[0] == "curl":
            if args[-1].startswith("http://127.0.0.1:8000/"):
                code = b"200" if args[-1].endswith("/session") else b"401"
                return setup.subprocess.CompletedProcess(args, 0, code)
            assert args[-1] == "https://192.168.1.73:9443/api/v1/overview"
        output = b"public certificate" if "exec" in args else status
        return setup.subprocess.CompletedProcess(args, 0, output)

    runner = Mock(side_effect=command)
    monkeypatch.setattr(setup.subprocess, "run", runner)
    public = config.parent / "lan-root.crt"
    if status == b"401":
        setup.main()
        assert public.read_bytes() == b"public certificate"
        assert (config / "Caddyfile").stat().st_mode & 0o777 == 0o640
        rendered = (config / "Caddyfile").read_text()
        assert "https://192.168.1.73:9443 {" in rendered
        assert "not header Origin https://192.168.1.73:9443" in rendered
        assert "8443" not in rendered
    else:
        with pytest.raises(SystemExit, match="Proxy stopped.*Expected HTTP 401.*200"):
            setup.main()
        assert not public.exists()
        runner.assert_any_call([*setup.COMPOSE, "stop"], check=True)
