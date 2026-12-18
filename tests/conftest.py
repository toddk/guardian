import pytest

from guardian.config import Live


@pytest.fixture
def scope() -> Live:
    return Live.model_validate({
        "cidr": "192.168.1.0/24", "interface": "eth0", "gateway": "192.168.1.1",
        "resolver": "9.9.9.9", "allowed_hosts": ["one.example", "two.example"],
    })


@pytest.fixture
def anyio_backend():
    return "asyncio"
