from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts import access, access_firewall

FRAGMENTS = """{
\t# global options pass through
}

vpn.acme.test {
\treverse_proxy headscale:8080
}

# kanidm-easy-deploy — identity portal
idm.acme.test {
    reverse_proxy https://kanidm:8443 {
        header_up Host {host}
    }
    log
}
# kanidm-easy-deploy — admin UI
admin.acme.test {
    reverse_proxy admin-ui:8080
    encode gzip
    log {
        output stdout
    }
}

cloud.acme.test, office.acme.test {
\tredir /.well-known/caldav /remote.php/dav/ 301 # calendar apps
\thandle_path /standalone-signaling/* {
\t\treverse_proxy nextcloud_talk_signaling:8081
\t}
\thandle {
\t\treverse_proxy nextcloud:80
\t}
}
"""
PUBLIC = {"vpn.acme.test", "idm.acme.test"}
ALLOWED = ["100.64.0.0/10", "fd7a:115c:a1e0::/48", "172.19.0.0/16"]


def test_access_defaults_to_public():
    assert access.access_settings({}).mode == "public"
    settings = access.access_settings({"access": {"mode": "Private", "public_hosts": ["https://wiki.acme.test/"]}})
    assert settings.private and settings.public_hosts == ("wiki.acme.test",)
    with pytest.raises(ValueError, match="access.mode"):
        access.access_settings({"access": {"mode": "hidden"}})


def test_private_needs_headscale_and_its_node(tmp_path: Path):
    private = access.AccessSettings(mode="private")
    with pytest.raises(ValueError, match="services.headscale"):
        access.validate_access(private, [{"name": "kanidm", "path": tmp_path}], tmp_path)
    kit = tmp_path / "headscale"
    kit.mkdir()
    (kit / "deploy.yaml").write_text("node:\n  enabled: false\n")
    with pytest.raises(ValueError, match="node.enabled"):
        access.validate_access(private, [{"name": "headscale", "path": kit}], tmp_path)
    (kit / "deploy.yaml").write_text("node:\n  enabled: true\n")
    access.validate_access(private, [{"name": "headscale", "path": kit}], tmp_path)


def test_gate_leaves_sign_in_public_and_gates_the_rest():
    text, gated = access.gate_caddyfile(FRAGMENTS, public=PUBLIC, allowed=ALLOWED)
    assert gated == ["admin.acme.test", "cloud.acme.test", "office.acme.test"]
    sites = {part.header: part for part in access.parse_sites(text) if isinstance(part, access.SiteBlock)}
    assert "@easydeploy_tailnet" not in "\n".join(sites["vpn.acme.test"].body)
    assert "@easydeploy_tailnet" not in "\n".join(sites["idm.acme.test"].body)
    assert "# global options pass through" in text
    admin = "\n".join(sites["admin.acme.test"].body)
    assert f"@easydeploy_tailnet remote_ip {' '.join(ALLOWED)}" in admin
    # Site-level directives move out of handle, nested blocks included.
    assert admin.index("log {") < admin.index("handle @easydeploy_tailnet")
    assert "output stdout" in admin.split("handle @easydeploy_tailnet")[0]
    assert "\t\treverse_proxy admin-ui:8080" in admin
    assert f"header {access.MARKER_HEADER} {access.MARKER_VALUE}" in admin
    assert "PRIVATE 403" in admin
    cloud = "\n".join(sites["cloud.acme.test, office.acme.test"].body)
    assert "\t\thandle_path /standalone-signaling/* {" in cloud
    assert "\t\t\treverse_proxy nextcloud_talk_signaling:8081" in cloud


def test_gate_is_stable_when_nothing_is_private():
    text, gated = access.gate_caddyfile(FRAGMENTS, public=PUBLIC | {"admin.acme.test", "cloud.acme.test", "office.acme.test"}, allowed=ALLOWED)
    assert gated == []
    assert "@easydeploy_tailnet" not in text


def test_gate_refuses_a_site_mixing_public_and_private_hosts():
    with pytest.raises(ValueError, match="mixes public"):
        access.gate_caddyfile("idm.acme.test, admin.acme.test {\n\trespond ok\n}\n", public=PUBLIC, allowed=ALLOWED)


def test_gate_refuses_one_line_site_blocks():
    with pytest.raises(ValueError, match="closing brace"):
        access.gate_caddyfile("admin.acme.test {\n\trespond ok }\n", public=PUBLIC, allowed=ALLOWED)


def _headscale(tmp_path: Path) -> list[dict]:
    kit = tmp_path / "headscale-easy-deploy"
    kit.mkdir()
    (kit / "deploy.yaml").write_text("headscale:\n  domain: vpn.acme.test\n")
    kanidm = tmp_path / "kanidm-easy-deploy"
    kanidm.mkdir()
    (kanidm / "deploy.yaml").write_text("kanidm:\n  domain: idm.acme.test\n")
    return [{"name": "headscale", "path": kit}, {"name": "kanidm", "path": kanidm}]


def test_public_hosts_are_the_login_server_and_sign_in(tmp_path: Path):
    enabled = _headscale(tmp_path)
    settings = access.AccessSettings(mode="private", public_hosts=("status.acme.test",))
    assert access.public_hosts(settings, enabled, tmp_path) == {"vpn.acme.test", "idm.acme.test", "status.acme.test"}


def test_sidecars_tell_headscale_the_mode_and_tailnet_names(tmp_path: Path):
    enabled = _headscale(tmp_path)
    kit = tmp_path / "headscale-easy-deploy" / ".headscale-easy-deploy" / "integration"
    private = access.AccessSettings(mode="private")
    assert access.write_access_mode(private, enabled, tmp_path) is True
    assert access.write_access_mode(private, enabled, tmp_path) is False
    assert yaml.safe_load((kit / "access.yaml").read_text()) == {"mode": "private"}
    assert access.write_tailnet_names(private, enabled, tmp_path, ["cloud.acme.test", "admin.acme.test"]) is True
    assert yaml.safe_load((kit / "dns-records.yaml").read_text())["server_names"] == ["admin.acme.test", "cloud.acme.test"]
    public = access.AccessSettings()
    assert access.write_tailnet_names(public, enabled, tmp_path, ["cloud.acme.test"]) is True
    assert yaml.safe_load((kit / "dns-records.yaml").read_text())["server_names"] == []


def test_no_sidecars_without_headscale(tmp_path: Path):
    assert access.write_access_mode(access.AccessSettings(mode="public"), [], tmp_path) is False
    assert access.write_tailnet_names(access.AccessSettings(), [], tmp_path, []) is False


def test_lockout_guard_needs_a_connected_device_when_turning_private_on(tmp_path: Path):
    state = tmp_path / "access.json"
    private = access.AccessSettings(mode="private")
    with pytest.raises(ValueError, match="no one's device is connected"):
        access.guard_lockout(private, state, count=lambda: 0)
    access.guard_lockout(private, state, count=lambda: 1)
    access.guard_lockout(access.AccessSettings(), state, count=lambda: 0)
    # Once private, re-applies (nightly updates) do not need anyone online.
    access.record_mode(private, state)
    access.guard_lockout(private, state, count=lambda: 0)


def test_person_devices_online_ignores_tagged_servers(monkeypatch):
    nodes = [
        {"name": "server", "online": True, "tags": ["tag:server"]},
        {"name": "laptop", "online": True},
        {"name": "phone", "online": False},
    ]

    class Result:
        returncode = 0
        stdout = json.dumps(nodes)
        stderr = ""

    monkeypatch.setattr(access.subprocess, "run", lambda *a, **k: Result())
    assert access.person_devices_online() == 1


def test_public_mode_never_touches_the_firewall_unless_it_was_private(tmp_path: Path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(access_firewall, "apply", lambda mode: calls.append(mode) or [])
    monkeypatch.setenv("EASYDEPLOY_SYSTEMD_UNIT_DIR", str(tmp_path / "units"))
    state = tmp_path / "access.json"
    access.reconcile_firewall(access.AccessSettings(), tmp_path, state)
    assert calls == []
    access.reconcile_firewall(access.AccessSettings(mode="private"), tmp_path, state)
    access.reconcile_firewall(access.AccessSettings(), tmp_path, state)
    assert calls == ["private", "public"]
    assert json.loads(state.read_text()) == {"mode": "public"}


def test_firewall_unit_reapplies_the_recorded_mode(tmp_path: Path):
    unit = access.firewall_unit(tmp_path, tmp_path / ".easydeploy-engine" / "access.json")
    assert f"ExecStart=/usr/bin/python3 {tmp_path}/scripts/access_firewall.py apply --state" in unit
    assert "After=docker.service" in unit and "PartOf=docker.service" in unit


def test_firewall_rules_keep_port_25_and_trust_the_tailnet():
    forward = [" ".join(rule) for rule in access_firewall.forward_rules(4)]
    assert forward[0] == "-s 100.64.0.0/10 ! -i tailscale0 -j DROP"
    assert "-i tailscale0 -j RETURN" in forward and "-i br-+ -j RETURN" in forward
    dropped = {rule.split("--ctorigdstport ")[1].split()[0] for rule in forward if "--ctorigdstport" in rule}
    assert dropped == {str(port) for port in access_firewall.MAIL_CLIENT_PORTS}
    assert "25" not in dropped
    inbound6 = " ".join(" ".join(rule) for rule in access_firewall.input_rules(6))
    assert "--dports 443,110,143" in inbound6 and "-p udp --dport 443 -j REJECT" in inbound6
    assert "443" not in " ".join(" ".join(rule) for rule in access_firewall.input_rules(4))


def test_firewall_apply_builds_chains_idempotently(monkeypatch):
    calls: list[tuple[str, ...]] = []
    existing: set[str] = {"DOCKER-USER"}

    class Result:
        def __init__(self, code: int):
            self.returncode = code
            self.stdout = self.stderr = ""

    def fake_run(binary: str, *args: str, check: bool = True):
        calls.append((binary, *args))
        if args[0] == "-S":
            return Result(0 if args[1] in existing else 1)
        if args[0] == "-N":
            existing.add(args[1])
        if args[0] == "-C":
            return Result(1)
        return Result(0)

    monkeypatch.setattr(access_firewall, "run", fake_run)
    monkeypatch.setattr(access_firewall.shutil, "which", lambda name, path=None: f"/usr/sbin/{name}")
    access_firewall.apply("private")
    inserts = [call for call in calls if call[1] == "-I"]
    assert ("iptables", "-I", "DOCKER-USER", "1", "-j", "EDE-ACCESS-FWD") in inserts
    assert ("iptables", "-I", "INPUT", "1", "-j", "EDE-ACCESS-IN") in inserts
    assert ("ip6tables", "-I", "INPUT", "1", "-j", "EDE-ACCESS-IN") in inserts


def test_firewall_refuses_private_without_docker_user(monkeypatch):
    monkeypatch.setattr(access_firewall, "docker_iptables", lambda family: None)
    monkeypatch.setattr(access_firewall, "any_iptables", lambda family: "iptables" if family == 4 else None)
    with pytest.raises(access_firewall.FirewallError, match="DOCKER-USER"):
        access_firewall.apply("private")


def test_firewall_finds_iptables_outside_a_user_path(monkeypatch):
    seen: list[str | None] = []

    def which(name, path=None):
        seen.append(path)
        return f"/usr/sbin/{name}" if path and "/usr/sbin" in path else None

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(access_firewall.shutil, "which", which)
    assert access_firewall.any_iptables(4) == "iptables"
    assert "/usr/sbin" in (seen[0] or "")


def _with_nextcloud(tmp_path: Path) -> list[dict]:
    kit = tmp_path / "nextcloud-easy-deploy"
    kit.mkdir()
    (kit / "deploy.yaml").write_text("nextcloud:\n  domain: cloud.acme.test\n")
    return [*_headscale(tmp_path), {"name": "nextcloud", "path": kit}]


def test_share_links_setting_must_be_a_boolean():
    assert access.access_settings({"access": {"mode": "private", "share_links": True}}).share_links
    with pytest.raises(ValueError):
        access.access_settings({"access": {"share_links": "yes"}})


def test_share_links_open_only_nextcloud_share_paths(tmp_path: Path):
    enabled = _with_nextcloud(tmp_path)
    off = access.AccessSettings(mode="private")
    assert access.open_paths(off, enabled, tmp_path) == {}
    on = access.AccessSettings(mode="private", share_links=True)
    paths = access.open_paths(on, enabled, tmp_path)
    assert list(paths) == ["cloud.acme.test"]
    assert "'/s/*'" in paths["cloud.acme.test"] and "/login" not in paths["cloud.acme.test"]
    without_nextcloud = [item for item in enabled if item["name"] != "nextcloud"]
    assert access.open_paths(on, without_nextcloud, tmp_path) == {}


def test_gate_with_open_paths_uses_one_expression_matcher():
    text, gated = access.gate_caddyfile(
        FRAGMENTS,
        public=PUBLIC,
        allowed=ALLOWED,
        open_paths={"cloud.acme.test": "path('/s/*')", "office.acme.test": "path('/s/*')"},
    )
    assert "cloud.acme.test" in gated
    assert (
        "\t@easydeploy_tailnet expression `remote_ip('100.64.0.0/10', 'fd7a:115c:a1e0::/48', "
        "'172.19.0.0/16') || path('/s/*')`"
    ) in text
    assert "@easydeploy_tailnet remote_ip 100.64.0.0/10" in text  # admin stays plain
