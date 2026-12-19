from dataclasses import replace
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, patch

import dns.message
import dns.rrset
import pytest
from pydantic import ValidationError

from guardian.collectors import Check, Neighbor, Watch, discovery
from guardian.collectors.live import LiveCollector
from guardian.config import Live, Settings

SOURCE = "192.168.1.2"
ITEM = Neighbor("Unlabeled device", "eth0", "192.168.1.45", "00:12:34:56:78:90", "linux_arp")
WATCH = Watch(1, ITEM.interface, ITEM.mac, ITEM.ip, 123)


def active(scope, **options):
    return Live.model_validate({**scope.model_dump(), "discovery": True, **options})


@pytest.mark.parametrize("options", [
    {"discovery": False, "mdns": True}, {"discovery": False, "monitoring": True},
    {"discovery": False, "arp_targets": [ITEM.ip]}, {"arp_targets": ["10.0.0.5"]},
    {"arp_targets": ["192.168.1.255"]}, {"arp_targets": ["192.168.1.1"]},
    {"arp_targets": [ITEM.ip, ITEM.ip]}, {"arp_targets": ["example.org"]},
    {"arp_targets": [f"192.168.1.{i}" for i in range(5, 22)]},
    {"monitoring": "true"}, {"mdns": 1},
])
def test_discovery_scope(scope, options):
    with pytest.raises(ValidationError):
        active(scope, **options)


def test_interval_guard(scope):
    with pytest.raises(ValidationError):
        Settings(mode="live", live=active(scope, mdns=True), inventory_seconds=59)


def test_offline_manufacturer_lookup(tmp_path):
    data = tmp_path / "oui.csv"
    data.write_text('Registry,Assignment,Organization Name\nMA-L,001234,"Test, Inc."\n')
    with patch.object(discovery, "vendors", return_value=discovery.vendors(data)):
        assert discovery.manufacturer(ITEM.mac) == "Test, Inc."
        assert discovery.manufacturer("02:12:34:56:78:90") is None
        assert discovery.manufacturer("ff:ff:ff:ff:ff:ff") is None
        assert discovery.manufacturer("00:12:35:56:78:90") is None


@pytest.mark.anyio
async def test_no_packets_by_default(scope):
    with patch("guardian.collectors.linux.source_address", return_value=SOURCE), \
            patch("guardian.collectors.linux.neighbors", return_value=[]), \
            patch("guardian.collectors.live.ping") as ping, \
            patch.object(discovery, "mdns_names") as mdns:
        for config in (scope, active(scope)):
            assert await LiveCollector(config, 2, lambda: [WATCH]).collect("inventory") == []
        ping.assert_not_called()
        mdns.assert_not_called()


@pytest.mark.anyio
async def test_kernel_resolution_merges_with_name_and_monitor(scope):
    probe = AsyncMock(return_value="ok")
    config = active(scope, arp_targets=[ITEM.ip, SOURCE], monitoring=True, mdns=True)
    with patch("guardian.collectors.linux.neighbors", side_effect=[[], [ITEM], [ITEM]]), \
            patch.object(discovery, "mdns_names", return_value={ITEM.ip: "bike.local"}):
        row, check = await discovery.inventory(config, SOURCE, [WATCH], probe)
    probe.assert_awaited_once_with(ITEM.ip)
    assert row.hostname == "bike.local" and row.source == "arp_ping"
    assert check == Check(WATCH, ITEM.ip, "ok")


@pytest.mark.anyio
async def test_no_identity_from_reused_address_or_unconfirmed_reply(scope):
    config = active(scope, monitoring=True)
    probe = AsyncMock(return_value="ok")
    other = replace(ITEM, mac="00:12:34:56:78:91")
    with patch("guardian.collectors.linux.neighbors", return_value=[other]):
        result = await discovery.inventory(config, SOURCE, [WATCH], probe)
    assert result[-1].status == "unknown"
    probe.assert_not_called()
    with patch("guardian.collectors.linux.neighbors", return_value=[]):
        result = await discovery.inventory(config, SOURCE, [WATCH], probe)
    assert result[-1].reason == "unconfirmed_mac"
    changed = replace(ITEM, ip="192.168.1.47")
    with patch("guardian.collectors.linux.neighbors", return_value=[changed]):
        result = await discovery.inventory(config, SOURCE, [WATCH], probe)
    assert result[-1] == Check(WATCH, changed.ip, "ok")


def test_malformed_or_out_of_scope_monitor(scope):
    for update in ({"ip": SOURCE}, {"ip": "8.8.8.8"}, {"interface": "wlan0"}):
        assert discovery.target(scope, SOURCE, replace(WATCH, **update), []) is None


def test_mdns_names_are_hints_from_matching_responses_only():
    peer = IPv4Address(ITEM.ip)
    reverse = peer.reverse_pointer + "."
    query = dns.message.make_query(reverse, "PTR", flags=0)
    response = dns.message.make_response(query)
    response.answer.append(dns.rrset.from_text(reverse, 10, "IN", "PTR", "Bike.local."))
    questions = {query.id: reverse}
    assert discovery.reply_name(response.to_wire(), peer, questions) == "bike.local"
    assert discovery.reply_name(response.to_wire(), peer, {}) is None
    assert discovery.reply_name(response.to_wire(), IPv4Address(SOURCE), questions) is None
    assert discovery.reply_name(b"truncated", peer, questions) is None
    for value in ("<b>.local", "1.2.3.4", "foo.local.evil", "foo/bar.local", "a"*70+".local"):
        assert discovery.hostname(value) is None


@pytest.mark.anyio
async def test_mdns_scoped_and_bounded(scope):
    replies = []
    peers = [f"192.168.1.{i}" for i in range(30, 60)]

    async def send(sock, wire, destination):
        assert destination == ("224.0.0.251", 5353)
        query = dns.message.from_wire(wire)
        name = str(query.question[0].name)
        if name == IPv4Address(peers[0]).reverse_pointer + ".":
            msg = dns.message.make_response(query)
            msg.answer.append(dns.rrset.from_text(name, 30, "IN", "PTR", "printer.local."))
            replies.append((msg.to_wire(), (peers[0], 5353)))

    async def receive(sock, size):
        if replies:
            return replies.pop()
        raise TimeoutError

    with patch("guardian.collectors.discovery.socket.socket") as factory, \
            patch("guardian.collectors.discovery.asyncio.get_running_loop") as loop:
        guard = factory.return_value.__enter__.return_value
        loop.return_value.sock_sendto = AsyncMock(side_effect=send)
        loop.return_value.sock_recvfrom = AsyncMock(side_effect=receive)
        names = await discovery.mdns_names(active(scope, mdns=True), SOURCE, peers)
        guard.bind.assert_called_once_with((SOURCE, 0))
        assert names == {peers[0]: "printer.local"}
        assert loop.return_value.sock_sendto.await_count == 17


def test_active_inventory_requires_directly_connected_range(scope):
    from guardian.collectors import linux

    interface = bytes(20) + IPv4Address(SOURCE).packed
    with patch.object(linux.sys, "platform", "linux"), patch.object(linux.socket, "socket"), \
            patch.object(linux.fcntl, "ioctl") as ioctl:
        ioctl.side_effect = [interface, bytes(20) + IPv4Address("255.255.255.192").packed]
        with pytest.raises(ValueError, match="directly connected"):
            linux.source_address(active(scope, monitoring=True), inventory=True)


@pytest.mark.anyio
async def test_blocked_mdns_keeps_passive_inventory(scope):
    with patch("guardian.collectors.linux.neighbors", return_value=[ITEM]), \
            patch.object(discovery, "mdns_names", side_effect=PermissionError):
        result = await discovery.inventory(active(scope, mdns=True), SOURCE, [], AsyncMock())
    assert result[0].ip == ITEM.ip


@pytest.mark.anyio
async def test_rotate_names_on_larger_inventories(scope):
    rows = [replace(ITEM, ip=f"192.168.1.{n}") for n in range(10, 40)]
    collector = LiveCollector(active(scope, mdns=True), 2)
    with patch("guardian.collectors.linux.source_address", return_value=SOURCE), \
            patch("guardian.collectors.linux.neighbors", return_value=rows), \
            patch.object(discovery, "mdns_names", return_value={}) as mdns:
        await collector.collect("inventory")
        await collector.collect("inventory")
    queried = {ip for call in mdns.await_args_list for ip in call.args[2][:16]}
    assert queried == {row.ip for row in rows}
