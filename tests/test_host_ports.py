from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts import host_ports


def _kit(root: Path, name: str, data: dict) -> dict:
    kit = root / f"{name}-easy-deploy"
    kit.mkdir()
    (kit / "deploy.yaml").write_text(yaml.safe_dump(data))
    return {"name": name, "path": kit}


def test_talk_defaults_match_the_nextcloud_kit():
    example = Path(__file__).resolve().parents[2] / "nextcloud-easy-deploy" / "deploy.yaml.example"
    if not example.is_file():
        pytest.skip("nextcloud-easy-deploy is not checked out next to the engine")
    talk = yaml.safe_load(example.read_text())["talk"]
    assert int(talk["turn"]["port"]) == host_ports.TALK_TURN_PORT
    assert host_ports._range(talk["janus"]["port_range"], (0, 0)) == host_ports.TALK_JANUS_PORTS
    assert host_ports._range(talk["turn"]["relay_port_range"], (0, 0)) == host_ports.TALK_RELAY_PORTS


def test_default_talk_and_headscale_ports_do_not_clash(tmp_path):
    enabled = [
        _kit(tmp_path, "nextcloud", {"talk": {"enabled": True}}),
        _kit(tmp_path, "headscale", {"headscale": {"domain": "vpn.acme.test"}}),
    ]
    host_ports.check_conflicts(enabled, tmp_path)
    assert host_ports.firewall_lines(enabled, tmp_path) == [
        "TCP 3478 (Talk TURN)",
        "UDP 3478 (Talk TURN)",
        "UDP 20000-29999 (Talk media (Janus))",
        "UDP 49152-49400 (Talk TURN relays)",
        "UDP 3479 (Headscale DERP STUN)",
        "UDP 41641 (tailscaled (this server on the tailnet))",
    ]


def test_headscale_stun_on_the_talk_port_is_rejected(tmp_path):
    enabled = [
        _kit(tmp_path, "nextcloud", {"talk": {"enabled": True, "turn": {"port": 3478}}}),
        _kit(tmp_path, "headscale", {"derp": {"enabled": True, "stun_port": 3478}}),
    ]
    with pytest.raises(ValueError, match=r"UDP 3478 \(Talk TURN\) and UDP 3478 \(Headscale DERP STUN\)"):
        host_ports.check_conflicts(enabled, tmp_path)


def test_janus_range_over_tailscaled_is_rejected(tmp_path):
    enabled = [
        _kit(tmp_path, "nextcloud", {"talk": {"janus": {"port_range": "41000-42000"}}}),
        _kit(tmp_path, "headscale", {}),
    ]
    with pytest.raises(ValueError, match="tailscaled"):
        host_ports.check_conflicts(enabled, tmp_path)


def test_disabled_components_claim_nothing(tmp_path):
    enabled = [
        _kit(tmp_path, "nextcloud", {"talk": {"enabled": False}}),
        _kit(tmp_path, "headscale", {"derp": {"enabled": False}, "node": {"enabled": False}}),
        _kit(tmp_path, "kanidm", {}),
    ]
    assert host_ports.claimed_ports(enabled, tmp_path) == []


def test_older_turn_port_key_is_read(tmp_path):
    enabled = [_kit(tmp_path, "nextcloud", {"talk": {"turn_port": 3480}})]
    assert str(host_ports.claimed_ports(enabled, tmp_path)[0]) == "TCP 3480 (Talk TURN)"
