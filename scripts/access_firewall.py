#!/usr/bin/env python3
"""Guarded access firewall: mail-client ports and public IPv6 HTTPS only via tailscale0.

Standard library only: easydeploy-access.service runs it with the system
python3 at boot, after Docker has created its chains.

    python3 scripts/access_firewall.py apply --mode private
    python3 scripts/access_firewall.py apply --state .easydeploy-engine/access.json

Two chains per address family, rebuilt on every run:

- EDE-ACCESS-FWD, jumped from DOCKER-USER: traffic Docker forwards to a
  container after DNAT, which is how public IPv4 reaches published ports.
  Drops connections to the mail-client ports unless they came in on
  tailscale0 or from a container. Port 25 is never touched.
- EDE-ACCESS-IN, jumped from INPUT: traffic for Docker's userland proxy,
  which is how public IPv6 reaches published ports. Caddy sees those
  connections from the Docker gateway, so it cannot tell them from this
  server's own containers; HTTPS over public IPv6 is therefore rejected
  (browsers fall back to IPv4 at once) along with the mail-client ports.

Both drop tailnet source addresses that did not arrive on tailscale0.
Public mode removes the chains and their jumps.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

CHAIN_FWD = "EDE-ACCESS-FWD"
CHAIN_IN = "EDE-ACCESS-IN"
TAILSCALE_IF = "tailscale0"
# IMAP, POP3 (plain and TLS), submission (TLS and STARTTLS), ManageSieve.
MAIL_CLIENT_PORTS = (110, 143, 465, 587, 993, 995, 4190)
TAILNET = {4: "100.64.0.0/10", 6: "fd7a:115c:a1e0::/48"}
# Container and host traffic: Docker bridges and the loopback.
TRUSTED_INTERFACES = ("lo", TAILSCALE_IF, "br-+", "docker0")
IPTABLES = {4: ("iptables", "iptables-nft", "iptables-legacy"), 6: ("ip6tables", "ip6tables-nft", "ip6tables-legacy")}


class FirewallError(RuntimeError):
    pass


# A non-root user's PATH often lacks the sbin directories iptables lives in;
# sudo runs it by name through its own secure_path.
SBIN_PATH = os.pathsep.join(("/usr/local/sbin", "/usr/sbin", "/sbin"))


def _which(binary: str) -> str | None:
    return shutil.which(binary, path=os.pathsep.join((os.environ.get("PATH", ""), SBIN_PATH)))


def _prefix() -> list[str]:
    return [] if os.geteuid() == 0 else ["sudo", "-n"]


def run(binary: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    command = [binary, "-w", *args]
    if os.geteuid() == 0:
        command[0] = _which(binary) or binary
    result = subprocess.run([*_prefix(), *command], capture_output=True, text=True)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise FirewallError(f"{binary} {' '.join(args)} failed: {detail}")
    return result


def docker_iptables(family: int) -> str | None:
    """The iptables binary whose tables hold Docker's DOCKER-USER chain, if any."""
    for binary in IPTABLES[family]:
        if _which(binary) and run(binary, "-S", "DOCKER-USER", check=False).returncode == 0:
            return binary
    return None


def any_iptables(family: int) -> str | None:
    return next((binary for binary in IPTABLES[family] if _which(binary)), None)


def forward_rules(family: int) -> list[list[str]]:
    rules = [["-s", TAILNET[family], "!", "-i", TAILSCALE_IF, "-j", "DROP"]]
    rules += [["-i", name, "-j", "RETURN"] for name in TRUSTED_INTERFACES]
    for port in MAIL_CLIENT_PORTS:
        rules.append([
            "-p", "tcp", "-m", "conntrack", "--ctstate", "DNAT",
            "--ctproto", "tcp", "--ctorigdstport", str(port), "-j", "DROP",
        ])
    return rules


def input_rules(family: int) -> list[list[str]]:
    rules = [["-i", name, "-j", "RETURN"] for name in TRUSTED_INTERFACES]
    rules.append(["-s", TAILNET[family], "-j", "DROP"])
    ports = list(MAIL_CLIENT_PORTS)
    if family == 6:
        ports.insert(0, 443)
    rules.append([
        "-p", "tcp", "-m", "multiport", "--dports", ",".join(str(port) for port in ports),
        "-m", "conntrack", "--ctstate", "NEW", "-j", "REJECT", "--reject-with", "tcp-reset",
    ])
    if family == 6:
        rules.append(["-p", "udp", "--dport", "443", "-j", "REJECT"])
    return rules


def ensure_chain(binary: str, chain: str, rules: list[list[str]], parent: str) -> None:
    if run(binary, "-S", chain, check=False).returncode != 0:
        run(binary, "-N", chain)
    run(binary, "-F", chain)
    for rule in rules:
        run(binary, "-A", chain, *rule)
    if run(binary, "-C", parent, "-j", chain, check=False).returncode != 0:
        run(binary, "-I", parent, "1", "-j", chain)


def remove_chain(binary: str, chain: str, parent: str) -> None:
    while run(binary, "-C", parent, "-j", chain, check=False).returncode == 0:
        run(binary, "-D", parent, "-j", chain)
    if run(binary, "-S", chain, check=False).returncode == 0:
        run(binary, "-F", chain)
        run(binary, "-X", chain)


def apply(mode: str) -> list[str]:
    """Make the firewall match mode. Returns what it did, for the apply log."""
    if mode not in ("public", "private"):
        raise FirewallError(f"unknown access mode {mode!r}")
    notes: list[str] = []
    for family in (4, 6):
        docker = docker_iptables(family)
        binary = docker or any_iptables(family)
        if binary is None:
            if mode == "private" and family == 4:
                raise FirewallError("iptables is required for Guarded access")
            continue
        if mode == "public":
            remove_chain(binary, CHAIN_IN, "INPUT")
            if docker:
                remove_chain(docker, CHAIN_FWD, "DOCKER-USER")
            continue
        if docker is None and family == 4:
            raise FirewallError(
                "Docker's DOCKER-USER chain was not found, so published mail ports cannot be "
                "limited to the tailnet. Guarded access needs Docker's iptables firewall backend."
            )
        ensure_chain(binary, CHAIN_IN, input_rules(family), "INPUT")
        if docker:
            ensure_chain(docker, CHAIN_FWD, forward_rules(family), "DOCKER-USER")
        notes.append(f"IPv{family}: mail-client ports{' and HTTPS' if family == 6 else ''} only via {TAILSCALE_IF}")
    return notes


def mode_from_state(path: Path) -> str:
    try:
        return str(json.loads(path.read_text()).get("mode") or "public")
    except (OSError, ValueError, AttributeError):
        return "public"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    apply_cmd = sub.add_parser("apply")
    group = apply_cmd.add_mutually_exclusive_group(required=True)
    group.add_argument("--mode", choices=("public", "private"))
    group.add_argument("--state", type=Path, help="JSON file with the recorded access mode")
    args = parser.parse_args()
    mode = args.mode or mode_from_state(args.state)
    try:
        for note in apply(mode):
            print(note)
    except FirewallError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
