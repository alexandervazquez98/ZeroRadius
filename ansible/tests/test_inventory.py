import pytest
from conftest import ENABLE, PASSWORD, make_host
import yaml

from zr_runner.inventory import PLATFORMS, host_vars, render_inventory

NETWORK_OS = {
    "ios": "cisco.ios.ios",
    "nxos": "cisco.nxos.nxos",
    "aoscx": "arubanetworks.aoscx.aoscx",
    "routeros": "community.routeros.routeros",
}


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


@pytest.mark.parametrize("platform,os_name", sorted(NETWORK_OS.items()))
def test_network_cli_platforms(platform, os_name):
    v = host_vars(make_host(platform=platform))
    assert v["ansible_network_os"] == os_name
    assert v["ansible_connection"] == "ansible.netcommon.network_cli"
    assert (v["ansible_host"], v["ansible_port"], v["ansible_user"], v["ansible_password"]) == (
        "10.0.0.5", 22, "admin", PASSWORD)
    assert v["ansible_become"] is True and v["ansible_become_method"] == "enable"
    assert v["ansible_become_password"] == ENABLE


def test_no_become_without_enable_secret():
    v = host_vars(make_host(enable_secret=None))
    assert not any(k.startswith("ansible_become") for k in v)


def test_moxa_is_local_connection_with_credentials_from_host_vars():
    v = host_vars(make_host(platform="moxa", port=2222, enable_secret=None))
    assert v["ansible_connection"] == "local"
    assert "ansible_network_os" not in v
    assert (v["ansible_host"], v["ansible_port"], v["ansible_user"]) == ("10.0.0.5", 2222, "admin")


def test_platform_table_matches_the_contract():
    assert set(PLATFORMS) == {"ios", "nxos", "aoscx", "routeros", "moxa"}


def test_rendered_inventory_is_valid_yaml_with_groups_and_unsafe_secrets():
    hosts = [make_host(), make_host(name="nas-2", platform="moxa", host="10.0.0.6", enable_secret=None,
                                    password="{{ evil }}\nline: 1")]
    text = render_inventory(hosts)
    assert "!unsafe" in text
    data = yaml.load(text, Loader)
    assert set(data["all"]["hosts"]) == {"nas-1", "nas-2"}
    assert set(data["all"]["children"]) == {"ios", "moxa"}
    assert data["all"]["hosts"]["nas-1"]["ansible_password"] == PASSWORD
    assert data["all"]["hosts"]["nas-2"]["ansible_password"] == "{{ evil }}\nline: 1"
    assert data["all"]["hosts"]["nas-1"]["zr_platform"] == "ios"
