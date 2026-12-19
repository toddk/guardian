import asyncio
import ssl
from collections.abc import Awaitable, Callable
from ipaddress import IPv4Address
from time import perf_counter

import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx

from guardian.collectors import Check, Neighbor, Probe, Watch, discovery, linux
from guardian.config import Live, public


class Failure(Exception):
    pass


async def ping(scope: Live, timeout: float, address: IPv4Address | None = None) -> None:
    destination = address or scope.gateway
    if not scope.permitted(destination):
        raise ValueError("ping outside authorized scope")
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-n", "-I", scope.interface, "-c", "1", "-W", str(timeout), str(destination),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin"},
        )
    except FileNotFoundError:
        raise Failure("ping_missing") from None
    except PermissionError:
        raise Failure("ping_exec_denied") from None
    except OSError:
        raise Failure("ping_start_failed") from None
    try:
        status = await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if status:
        raise Failure("timeout" if status == 1 else "ping_unavailable")


async def resolve(scope: Live, host: str, source: str, timeout: float) -> list[IPv4Address]:
    resolver = dns.asyncresolver.Resolver(configure=False)
    resolver.nameservers = [str(scope.resolver)]
    try:
        answer = await resolver.resolve(host + ".", "A", source=source, lifetime=timeout)
    except dns.resolver.NXDOMAIN:
        raise Failure("nxdomain") from None
    except dns.resolver.NoNameservers as exc:
        raise Failure("servfail" if "SERVFAIL" in str(exc) else "resolver_error") from None
    return [IPv4Address(record.to_text()) for record in answer]


async def https(host: str, address: IPv4Address, source: str, timeout: float) -> None:
    # Connect to the checked literal. Preserve the original name for TLS and HTTP.
    transport = httpx.AsyncHTTPTransport(local_address=source, trust_env=False)
    async with httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False,
                                 follow_redirects=False) as client:
        async with client.stream("HEAD", f"https://{address}/", headers={"Host": host},
                                 extensions={"sni_hostname": host}) as response:
            if response.status_code >= 400:
                raise Failure(f"http_{response.status_code}")


def classify(exc: Exception) -> str:
    if isinstance(exc, Failure):
        return str(exc)
    if isinstance(exc, (TimeoutError, dns.exception.Timeout, httpx.TimeoutException)):
        return "timeout"
    cause: BaseException | None = exc
    while cause:
        if isinstance(cause, ssl.SSLError):
            return "tls"
        if isinstance(cause, ConnectionRefusedError):
            return "refused"
        cause = cause.__cause__
    return "network_error"


class LiveCollector:
    def __init__(self, scope: Live, timeout: float,
                 watches: Callable[[], list[Watch]] = list) -> None:
        self.watches = watches
        self.mdns_offset = 0
        self.scope = scope
        self.timeout = timeout

    async def measure(self, kind: str, target: str, action: Callable[[], Awaitable[None]]) -> Probe:
        resolver = None if kind == "gateway" else str(self.scope.resolver)
        start = perf_counter()
        try:
            async with asyncio.timeout(self.timeout):
                await action()
        except (Failure, OSError, dns.exception.DNSException, httpx.HTTPError) as exc:
            return Probe(kind, target, self.scope.interface, resolver, "error", None, classify(exc))
        elapsed = round((perf_counter() - start) * 1000, 2)
        return Probe(kind, target, self.scope.interface, resolver, "ok", elapsed)

    async def external(self, host: str, source: str) -> list[Probe]:
        if host not in self.scope.allowed_hosts:
            raise ValueError("unapproved host")
        addresses: list[IPv4Address] = []

        async def lookup() -> None:
            answers = await resolve(self.scope, host, source, self.timeout)
            if not answers or not all(map(public, answers)):
                raise Failure("blocked_address")
            addresses.extend(answers)

        dns_result = await self.measure("dns", host, lookup)
        if not addresses:
            return [dns_result, Probe("https", host, self.scope.interface, str(self.scope.resolver),
                                      "skipped", None, "dns_failed")]
        result = await self.measure("https", host,
                                    lambda: https(host, addresses[0], source, self.timeout))
        return [dns_result, result]

    async def device_ping(self, ip: str) -> str:
        try:
            async with asyncio.timeout(1.5):
                await ping(self.scope, 1, IPv4Address(ip))
            return "ok"
        except Failure as exc:
            return str(exc)
        except TimeoutError:
            return "timeout"

    async def collect(self, job: str) -> list[Neighbor | Probe | Check]:
        source = linux.source_address(self.scope, inventory=job == "inventory")
        if job == "inventory":
            watches = self.watches() if self.scope.monitoring else []
            async with asyncio.timeout(12):
                rows = await discovery.inventory(self.scope, source, watches, self.device_ping,
                                                 self.mdns_offset)
                self.mdns_offset += 16
                return rows
        if job == "gateway":
            return [await self.measure("gateway", str(self.scope.gateway),
                                       lambda: ping(self.scope, self.timeout))]
        pairs = await asyncio.gather(*(self.external(host, source)
                                       for host in self.scope.allowed_hosts))
        return [probe for pair in pairs for probe in pair]
