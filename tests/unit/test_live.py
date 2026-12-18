import asyncio
import ssl
from ipaddress import IPv4Address
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import dns.resolver
import httpx
import pytest
from pydantic import ValidationError

from guardian.collectors import linux, live
from guardian.config import Live, Settings

SOURCE = "192.168.1.2"
PUBLIC = IPv4Address("1.1.1.1")


@pytest.mark.parametrize("change", [
    {"cidr": "192.168.0.0/16"}, {"cidr": "192.168.1.2/24"}, {"cidr": "garbage"},
    {"gateway": "192.168.1.255"}, {"gateway": "10.0.0.1"}, {"resolver": "127.0.0.1"},
    {"resolver": "169.254.169.254"}, {"interface": "-c"}, {"interface": "eth0;id"},
    {"allowed_hosts": ["127.0.0.1", "two.example"]},
    {"allowed_hosts": ["https://test.example/", "two.example"]},
    {"allowed_hosts": ["one.example", "one.example"]}, {"discovery": "yes"},
])
def test_reject_scope(scope, change):
    with pytest.raises(ValidationError):
        Live.model_validate({**scope.model_dump(), **change})


def test_explicit_live(scope):
    with pytest.raises(ValidationError):
        Settings.model_validate({"mode": "live"})
    with pytest.raises(ValidationError):
        Settings(live=scope)
    assert Settings().database != Settings(mode="live", live=scope).database


def test_passive_inventory(scope):
    assert linux.neighbors(scope, Path("missing")) == []
    enabled = scope.model_copy(update={"discovery": True})
    rows = linux.neighbors(enabled, Path("tests/fixtures/arp"))
    assert [r.ip for r in rows] == ["192.168.1.77"]


@pytest.mark.anyio
@pytest.mark.parametrize("exit_code,expected", [(0, None), (1, "timeout"), (2, "ping_unavailable")])
async def test_gateway(scope, exit_code, expected):
    proc = AsyncMock(returncode=exit_code)
    proc.wait.return_value = exit_code
    with patch.object(linux, "source_address", return_value=SOURCE), \
            patch.object(asyncio, "create_subprocess_exec", return_value=proc) as spawn:
        result, = await live.LiveCollector(scope, 2).collect("gateway")
    assert spawn.call_args.args == ("ping", "-n", "-I", "eth0", "-c", "1", "-W", "2", "192.168.1.1")
    assert result.error_code == expected
    assert result.status == ("ok" if exit_code == 0 else "error")


@pytest.mark.anyio
@pytest.mark.parametrize("error,expected", [
    (FileNotFoundError(), "ping_missing"),
    (PermissionError("Operation not permitted"), "ping_exec_denied"),
    (OSError("cannot spawn"), "ping_start_failed"),
])
async def test_gateway_launch_failure(scope, error, expected):
    with patch.object(linux, "source_address", return_value=SOURCE), \
            patch.object(asyncio, "create_subprocess_exec", side_effect=error):
        result, = await live.LiveCollector(scope, 2).collect("gateway")
    assert result.status == "error"
    assert result.latency_ms is None
    assert result.error_code == expected


@pytest.mark.anyio
@pytest.mark.parametrize("address", ["::1", "169.254.169.254", "127.0.0.1", "192.168.1.5",
                                     "224.1.2.3", "100.64.0.1"])
async def test_rebinding_and_denied_hosts(scope, address):
    collector = live.LiveCollector(scope, 1)
    with patch.object(live, "resolve") as resolve, patch.object(live, "https") as request:
        with pytest.raises(ValueError):
            await collector.external("other.example", SOURCE)
        resolve.assert_not_called()
        if address == "::1":
            # There is no AAAA lookup or IPv6 transport in the collector.
            with pytest.raises(ValidationError):
                Live.model_validate({**scope.model_dump(), "resolver": address})
            return
        resolve.return_value = [PUBLIC, IPv4Address(address)]
        lookup, check = await collector.external("one.example", SOURCE)
        assert lookup.error_code == "blocked_address" and check.status == "skipped"
        request.assert_not_called()


@pytest.mark.anyio
async def test_pinned_https_and_dns(scope):
    calls = []

    async def respond(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/"})

    with patch.object(live.dns.asyncresolver, "Resolver") as factory, \
            patch.object(httpx, "AsyncHTTPTransport", return_value=httpx.MockTransport(respond)):
        resolver = factory.return_value
        record = Mock()
        record.to_text.return_value = str(PUBLIC)
        resolver.resolve = AsyncMock(return_value=[record])
        results = await live.LiveCollector(scope, 2).external("one.example", SOURCE)
        assert resolver.nameservers == ["9.9.9.9"]
        resolver.resolve.assert_awaited_once_with("one.example.", "A", source=SOURCE, lifetime=2)
    assert all(r.status == "ok" for r in results)
    request, = calls
    assert request.method == "HEAD" and str(request.url) == "https://1.1.1.1/"
    assert request.headers["host"] == request.extensions["sni_hostname"] == "one.example"


@pytest.mark.anyio
async def test_failed_dns_and_slow_probe(scope):
    collector = live.LiveCollector(scope, 0.01)
    with patch.object(live.dns.asyncresolver.Resolver, "resolve", side_effect=dns.resolver.NXDOMAIN), \
            patch.object(live, "https") as request:
        lookup, check = await collector.external("one.example", SOURCE)
        assert lookup.error_code == "nxdomain" and check.status == "skipped"
        request.assert_not_called()
    result = await collector.measure("gateway", str(scope.gateway), lambda: asyncio.sleep(1))
    assert result.error_code == "timeout"


@pytest.mark.anyio
@pytest.mark.parametrize("exc,code", [(ssl.SSLError(), "tls"), (ConnectionRefusedError(), "refused"),
                                      (httpx.ReadTimeout("read"), "timeout")])
async def test_endpoint_failure(scope, exc, code):
    with patch.object(live, "resolve", return_value=[PUBLIC]), \
            patch.object(live, "https", side_effect=exc):
        lookup, check = await live.LiveCollector(scope, 1).external("one.example", SOURCE)
        assert lookup.status == "ok" and check.error_code == code


def test_linux_source_must_be_in_scope(scope):
    with patch.object(linux.sys, "platform", "linux"), \
            patch.object(linux.socket, "socket"), patch.object(linux.fcntl, "ioctl") as ioctl:
        ioctl.return_value = bytes(20) + IPv4Address("10.0.0.1").packed
        with pytest.raises(ValueError):
            linux.source_address(scope)
        ioctl.return_value = bytes(20) + IPv4Address(SOURCE).packed
        assert linux.source_address(scope) == SOURCE


def test_outage_scenario_is_fixture_only(scope):
    with pytest.raises(ValidationError):
        Settings(mode="live", live=scope, fixture_outage=True)
    with pytest.raises(ValidationError):
        Settings(raw_days=0)
