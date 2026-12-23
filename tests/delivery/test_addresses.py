"""Where deliveries may go: the operator's setting, as adapters see it (vts-y2f6)."""
from __future__ import annotations

import asyncio
import socket

import pytest

from vts.core.config import Settings, _real_load_yaml_overrides, get_settings
from vts.delivery import contract, registry
from vts.delivery.addresses import apply_address_policy


@pytest.fixture(autouse=True)
def _restore():
    before = contract._address_policy
    yield
    contract.set_address_policy(before)


def _resolve_to(monkeypatch, *addresses: str) -> None:
    async def _lookup(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr(asyncio.base_events.BaseEventLoop, "getaddrinfo", _lookup)


@pytest.mark.asyncio
async def test_nothing_is_restricted_by_default():
    apply_address_policy(Settings())
    assert await contract.checked_addresses("127.0.0.1", 80) is None
    assert not contract.addresses_restricted()


@pytest.mark.asyncio
async def test_a_public_host_gives_the_addresses_to_connect_to(monkeypatch):
    apply_address_policy(Settings(delivery_allow_private_addresses=False))
    _resolve_to(monkeypatch, "93.184.216.34", "93.184.216.35", "93.184.216.34")
    assert await contract.checked_addresses("wiki.example", 443) == ["93.184.216.34", "93.184.216.35"]


@pytest.mark.parametrize("addresses", [["192.168.1.5"], ["93.184.216.34", "10.0.0.1"], ["::1"], []])
@pytest.mark.asyncio
async def test_a_host_that_leads_inside_is_refused(monkeypatch, addresses):
    apply_address_policy(Settings(delivery_allow_private_addresses=False))
    _resolve_to(monkeypatch, *addresses)
    with pytest.raises(contract.AddressNotAllowed, match="wiki.lan"):
        await contract.checked_addresses("wiki.lan", 443)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.1", "2130706433", "localhost", "::1"])
@pytest.mark.asyncio
async def test_every_spelling_of_this_machine_is_refused(host):
    apply_address_policy(Settings(delivery_allow_private_addresses=False))
    with pytest.raises(contract.AddressNotAllowed):
        await contract.checked_addresses(host, 80)


@pytest.mark.parametrize("host", ["wiki..example", "a" * 64 + ".example"])
@pytest.mark.asyncio
async def test_an_impossible_name_does_not_resolve(host):
    apply_address_policy(Settings(delivery_allow_private_addresses=False))
    with pytest.raises(OSError, match="is not a host name"):
        await contract.checked_addresses(host, 80)


def test_the_setting_is_read_from_the_config_file_and_reaches_the_adapters(monkeypatch, tmp_path):
    # conftest keeps config.yaml out of the tests; this one is about it.
    monkeypatch.setattr("vts.core.config._load_yaml_overrides", _real_load_yaml_overrides)
    monkeypatch.setattr("vts.core.config._DEFAULT_CONFIG_PATH", tmp_path / "absent.yaml")
    (tmp_path / "config.yaml").write_text("delivery:\n  allow_private_addresses: false\n")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    monkeypatch.setattr(registry, "_entry_points", lambda: [])
    monkeypatch.setattr(registry, "_CACHE", None)
    monkeypatch.setattr(registry, "_INCOMPATIBLE", None)
    try:
        registry.list_adapters()
        assert contract.addresses_restricted()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
