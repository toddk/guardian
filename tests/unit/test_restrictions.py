from ipaddress import IPv4Address
from unittest.mock import patch

import dns.edns
import dns.message
import dns.rcode
import dns.rrset
import pytest

from guardian.collectors import live
from guardian.restrictions import KINDS, assess

SOURCE = "192.168.1.73"


@pytest.mark.anyio
async def test_fixed_targets_and_real_dns_messages(scope):
    async def answer(query, where, source, timeout):
        assert where in {"192.168.1.1", "9.9.9.9"} and source == SOURCE
        assert timeout == 2 and query.question[0].name.to_text() == "one.example."
        response = dns.message.make_response(query)
        response.answer.append(dns.rrset.from_text("one.example.", 60, "IN", "A", "8.8.8.8"))
        return dns.message.from_wire(response.to_wire())

    with patch.object(live.dns.asyncquery, "udp", side_effect=answer) as udp, \
            patch.object(live.dns.asyncquery, "tcp", side_effect=answer) as tcp, \
            patch.object(live, "https") as https:
        assert await live.LiveCollector(scope, 2).restrictions(SOURCE) == []
        assert not (udp.called or tcp.called or https.called)
        enabled = scope.model_copy(update={"restriction_control": "1.1.1.1"})
        checks = await live.LiveCollector(enabled, 2).restrictions(SOURCE)
        assert udp.await_count == tcp.await_count == 2
        https.assert_awaited_once_with("one.one.one.one", IPv4Address("1.1.1.1"), SOURCE, 2)
        assert all(s.status == "ok" for s in checks)
        assert [s.resolver for s in checks] == ["192.168.1.1"]*2 + ["9.9.9.9"]*2 + [None]


@pytest.mark.anyio
@pytest.mark.parametrize(("code", "expected"), [(15, "ede_blocked"), (16, "ede_censored"),
                                                 (17, "ede_filtered"), (18, "ede_prohibited"),
                                                 (0, "dns_refused")])
async def test_policy_signals_discard_untrusted_text(code, expected):
    async def answer(query, *args, **kwargs):
        response = dns.message.make_response(query)
        response.set_rcode(dns.rcode.REFUSED)
        response.use_edns(options=[dns.edns.EDEOption(code, "private text")])
        return response

    with patch.object(live.dns.asyncquery, "udp", side_effect=answer):
        with pytest.raises(live.Failure) as failure:
            await live.compare_dns("one.example", "9.9.9.9", False, SOURCE, 2)
        assert str(failure.value) == expected


@pytest.mark.parametrize(("errors", "signal"), [
    (["timeout", "refused"]*2 + [None], True),
    (["timeout", "refused"]*2 + ["timeout"], None),
    (["timeout", None]*2 + [None], True),
    ([None, "dns_refused"]*2 + [None], True),
    ([None, None, "timeout", "timeout", None], True),
    (["timeout", "timeout", None, None, None], None),
    (["nxdomain"]*4 + [None], None),
    (["servfail"]*4 + [None], None),
    (["ede_filtered"] + [None]*4, True),
    ([None]*4 + ["timeout"], False),
])
def test_signal_limits(errors, signal):
    samples = [{"probe_type": kind, "error_code": error, "status": "error" if error else "ok"}
               for kind, error in zip(KINDS, errors, strict=True)]
    assert assess(samples).signal is signal
    assert assess(samples[:-1]).signal is None
