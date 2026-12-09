"""Ports kits bind directly on the host, so two kits never claim the same one.

Most kits publish through Caddy on 80/443. A few bind host ports themselves:

- Nextcloud Talk (nextcloud-easy-deploy): TURN/STUN on TCP+UDP ``talk.turn.port``,
  Janus media on UDP ``talk.janus.port_range`` and TURN relays on UDP
  ``talk.turn.relay_port_range``. Janus and eturnal use the host network.
- Headscale: STUN for its embedded DERP relay on UDP ``derp.stun_port``, and
  the server's own tailscaled on UDP 41641 (host network).

Defaults are kept in step with each kit (nextcloud-easy-deploy scripts/talk.py,
headscale-easy-deploy scripts/apply.py). The check runs on the kits' deploy.yaml
before any kit applies, so a clash fails the apply with both owners named
instead of a container that cannot bind its port.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.integrations.common import deploy_mapping, resolve_kit_path, to_bool

TALK_TURN_PORT = 3478
TALK_JANUS_PORTS = (20000, 29999)
TALK_RELAY_PORTS = (49152, 49400)
HEADSCALE_STUN_PORT = 3479
TAILSCALED_PORT = 41641


@dataclass(frozen=True)
class HostPorts:
    owner: str
    protocol: str  # "tcp" | "udp"
    first: int
    last: int

    def overlaps(self, other: HostPorts) -> bool:
        return self.protocol == other.protocol and self.first <= other.last and other.first <= self.last

    def __str__(self) -> str:
        ports = str(self.first) if self.first == self.last else f"{self.first}-{self.last}"
        return f"{self.protocol.upper()} {ports} ({self.owner})"


def _range(value: Any, default: tuple[int, int]) -> tuple[int, int]:
    text = str(value or "").strip()
    if not text:
        return default
    low, _, high = text.partition("-")
    try:
        return int(low), int(high or low)
    except ValueError:
        return default  # the kit's own apply reports the bad value


def talk_ports(kit_root: Path) -> list[HostPorts]:
    talk = deploy_mapping(kit_root, "talk")
    if not to_bool(talk.get("enabled", True)):
        return []
    turn = talk.get("turn") if isinstance(talk.get("turn"), dict) else {}
    janus = talk.get("janus") if isinstance(talk.get("janus"), dict) else {}
    port = int(turn.get("port") or talk.get("turn_port") or TALK_TURN_PORT)
    janus_ports = _range(janus.get("port_range"), TALK_JANUS_PORTS)
    relay_ports = _range(turn.get("relay_port_range"), TALK_RELAY_PORTS)
    return [
        HostPorts("Talk TURN", "tcp", port, port),
        HostPorts("Talk TURN", "udp", port, port),
        HostPorts("Talk media (Janus)", "udp", *janus_ports),
        HostPorts("Talk TURN relays", "udp", *relay_ports),
    ]


def headscale_ports(kit_root: Path) -> list[HostPorts]:
    ports: list[HostPorts] = []
    derp = deploy_mapping(kit_root, "derp")
    if to_bool(derp.get("enabled", True)):
        stun = int(derp.get("stun_port") or HEADSCALE_STUN_PORT)
        ports.append(HostPorts("Headscale DERP STUN", "udp", stun, stun))
    if to_bool(deploy_mapping(kit_root, "node").get("enabled", True)):
        ports.append(HostPorts("tailscaled (this server on the tailnet)", "udp",
                               TAILSCALED_PORT, TAILSCALED_PORT))
    return ports


READERS = {"nextcloud": talk_ports, "headscale": headscale_ports}


def claimed_ports(enabled: list[dict], project_root: Path) -> list[HostPorts]:
    ports: list[HostPorts] = []
    for service in enabled:
        reader = READERS.get(service["name"])
        if reader is not None:
            ports.extend(reader(resolve_kit_path(service, project_root)))
    return ports


def check_conflicts(enabled: list[dict], project_root: Path) -> None:
    ports = claimed_ports(enabled, project_root)
    clashes = [
        f"{a} and {b}"
        for index, a in enumerate(ports)
        for b in ports[index + 1:]
        if a.owner != b.owner and a.overlaps(b)
    ]
    if clashes:
        raise ValueError(
            "Two services want the same host port: " + "; ".join(clashes)
            + ". Change one of them in its deploy YAML (kits/<name>.yaml)."
        )


def firewall_lines(enabled: list[dict], project_root: Path) -> list[str]:
    """Host ports to open in the firewall, besides 80/443 and the mail ports."""
    return [str(port) for port in claimed_ports(enabled, project_root)]
