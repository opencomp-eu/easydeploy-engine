from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.integrations.headscale import build_headscale_client
from scripts.oidc_wire import wire_identity
from scripts.stacks import ADDON_KITS, NEXTCLOUD, OPENCLOUD_MATRIX, apply_order, resolve_stack

CLIENTS = Path(".kanidm-easy-deploy/integration/oidc-clients.d")
HS_SIDECAR = Path(".headscale-easy-deploy/integration/oidc-provider.yaml")


def _kit(root: Path, name: str, data: dict) -> Path:
    kit = root / f"{name}-easy-deploy"
    kit.mkdir()
    (kit / "deploy.yaml").write_text(yaml.safe_dump(data))
    return kit


def _enabled(tmp_path: Path, headscale: dict | None = None) -> list[dict]:
    kanidm = _kit(tmp_path, "kanidm", {"kanidm": {"domain": "idm.test.example"}})
    hs = _kit(tmp_path, "headscale", headscale or {"headscale": {"domain": "vpn.test.example"}})
    return [
        {"name": "kanidm", "path": kanidm, "fragment_rel": "x", "oidc": {}},
        {"name": "headscale", "path": hs, "fragment_rel": "x", "oidc": {}},
    ]


def test_headscale_client_is_confidential_and_limited_to_tailnet_users():
    client = build_headscale_client("vpn.test.example")
    assert client["public"] is False
    assert client["redirect_uris"] == ["https://vpn.test.example/oidc/callback"]
    assert client["scope_group"] == "tailnet-users"
    assert client["groups"] == ["tailnet-users"]
    assert client["operator_groups"] == ["tailnet-users"]
    assert client["require_mfa"] is True


def test_headscale_client_for_everyone_keeps_the_group_for_switching_back():
    client = build_headscale_client("vpn.test.example", members="everyone")
    assert client["scope_group"] == "idm_all_persons"
    assert client["groups"] == ["tailnet-users"]


def test_headscale_members_setting_is_read_from_engine_yaml(tmp_path: Path):
    enabled = _enabled(tmp_path)
    notes = wire_identity({"identity": {"consumers": {"headscale": {"members": "everyone"}}}}, enabled, tmp_path)
    client = yaml.safe_load((enabled[0]["path"] / CLIENTS / "headscale.yaml").read_text())
    assert client["scope_group"] == "idm_all_persons"
    assert any("everyone with a workspace account" in line for line in notes)


def test_headscale_members_setting_rejects_unknown_values():
    from scripts.integrations.headscale import members_mode

    with pytest.raises(ValueError):
        members_mode({"members": "anyone"})


def test_wire_headscale(tmp_path: Path):
    enabled = _enabled(tmp_path)
    notes = wire_identity({}, enabled, tmp_path)
    kanidm, hs = enabled[0]["path"], enabled[1]["path"]

    client = yaml.safe_load((kanidm / CLIENTS / "headscale.yaml").read_text())
    assert client["client_id"] == "headscale"
    provider = yaml.safe_load((hs / HS_SIDECAR).read_text())
    assert provider["issuer"] == "https://idm.test.example/oauth2/openid/headscale"
    assert provider["client_secret"] == {
        "file": str(kanidm / ".kanidm-easy-deploy/integration/oidc-secrets.d/headscale.yaml"),
        "key": "client_secret",
    }
    assert any("Wired Headscale" in line for line in notes)


def test_wire_headscale_opt_out(tmp_path: Path):
    enabled = _enabled(
        tmp_path,
        {"headscale": {"domain": "vpn.test.example"}, "auth": {"oidc": {"managed": False}}},
    )
    notes = wire_identity({}, enabled, tmp_path)
    assert not (enabled[1]["path"] / HS_SIDECAR).exists()
    assert any("Headscale OIDC wiring skipped" in line for line in notes)


def test_remote_headscale_registers_client_only(tmp_path: Path):
    kanidm = _kit(tmp_path, "kanidm", {"kanidm": {"domain": "idm.test.example"}})
    enabled = [{"name": "kanidm", "path": kanidm, "fragment_rel": "x", "oidc": {}}]
    config = {"identity": {"consumers": {"headscale": {"domain": "vpn.other.example"}}}}
    wire_identity(config, enabled, tmp_path)
    client = yaml.safe_load((kanidm / CLIENTS / "headscale.yaml").read_text())
    assert client["redirect_uris"] == ["https://vpn.other.example/oidc/callback"]


@pytest.mark.parametrize("stack", [OPENCLOUD_MATRIX, NEXTCLOUD])
def test_headscale_is_an_addon_on_every_path(stack):
    kits = ["kanidm", *stack.suite, "headscale"]
    assert resolve_stack({"engine": {"stack": stack.name}}, kits) is stack
    assert apply_order(kits, stack)[-1] == "headscale"


def test_addon_does_not_pick_the_path():
    assert "headscale" in ADDON_KITS
    assert resolve_stack({}, ["kanidm", "headscale"]) is OPENCLOUD_MATRIX
    assert resolve_stack({}, ["kanidm", "nextcloud", "headscale"]) is NEXTCLOUD
