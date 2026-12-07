"""Headscale (private Tailscale network) ↔ Kanidm. Optional add-on on every path.

People add a device to the tailnet with ``tailscale up --login-server
https://<headscale.domain>``; the browser step signs them in through Kanidm.

Sidecar under .headscale-easy-deploy/integration/:
- oidc-provider.yaml: issuer, client id, and a reference to the client secret
  Kanidm writes when it applies, so the Headscale kit reads it then.

Who may sign in is ``identity.consumers.headscale.members`` in engine.yaml:
``group`` (default) limits the client's scope map to the Kanidm group
``tailnet-users``, which the operator account joins on apply; ``everyone``
lets every person with a workspace account join. Either way the client asks
Kanidm to require multi-factor sign-in (passkey, or password and TOTP) for
the people who can join.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.integrations.base import IdentityConsumer, WireContext
from scripts.integrations.common import (
    KANIDM_SSO_NAME,
    consumer_should_skip,
    kanidm_issuer_url,
    kanidm_secret_path,
    read_required_domain,
    secret_ref,
    write_sidecar,
)

HEADSCALE_STATE = Path(".headscale-easy-deploy")
PROVIDER_SIDECAR = HEADSCALE_STATE / "integration" / "oidc-provider.yaml"
DEFAULT_CLIENT_ID = "headscale"
CALLBACK_PATH = "/oidc/callback"
OIDC_SCOPES = ["openid", "profile", "email"]
TAILNET_USERS_GROUP = "tailnet-users"
ALL_PERSONS_GROUP = "idm_all_persons"
MEMBER_MODES = ("group", "everyone")


def members_mode(cfg: dict) -> str:
    value = str(cfg.get("members") or "group").strip().lower()
    if value not in MEMBER_MODES:
        raise ValueError(
            f"identity.consumers.headscale.members must be one of {', '.join(MEMBER_MODES)}; got {value!r}"
        )
    return value


def build_headscale_client(
    domain: str, *, client_id: str = DEFAULT_CLIENT_ID, members: str = "group"
) -> dict[str, Any]:
    origin = f"https://{domain.strip().rstrip('/')}"
    return {
        "client_id": client_id,
        "client_name": "Tailnet (Headscale)",
        "public": False,
        "prefer_short_username": True,
        "landing_url": f"{origin}/",
        "redirect_uris": [origin + CALLBACK_PATH],
        "scopes": list(OIDC_SCOPES),
        # Kanidm refuses sign-in for anyone outside this group. With
        # members: group, joining is something an administrator grants per
        # person; the group is kept either way so switching back is instant.
        "scope_group": ALL_PERSONS_GROUP if members == "everyone" else TAILNET_USERS_GROUP,
        "groups": [TAILNET_USERS_GROUP],
        "operator_groups": [TAILNET_USERS_GROUP],
        # A device on the tailnet reaches every app under Guarded access, so
        # a stolen password alone must not be enough to add one.
        "require_mfa": True,
    }


def build_headscale_provider(
    kanidm_domain: str,
    *,
    client_id: str = DEFAULT_CLIENT_ID,
    secret_file: Path,
) -> dict[str, Any]:
    host = kanidm_domain.strip().rstrip("/")
    return {
        "provider": "kanidm",
        "name": KANIDM_SSO_NAME,
        "domain": host,
        "issuer": kanidm_issuer_url(host, client_id),
        "client_id": client_id,
        "client_secret": secret_ref(secret_file, "client_secret"),
        "scopes": list(OIDC_SCOPES),
        "group": TAILNET_USERS_GROUP,
    }


def read_headscale_domain(kit_root: Path) -> str:
    return read_required_domain(kit_root, "Headscale", "headscale", "domain", "vpn.example.com")


class HeadscaleConsumer(IdentityConsumer):
    kit = "headscale"
    label = "Headscale"
    default_client_id = DEFAULT_CLIENT_ID
    skip_note = "Headscale OIDC wiring skipped (auth.oidc.managed: false or non-Kanidm provider)."

    def should_skip(self, kit_root: Path, service: dict) -> bool:
        return consumer_should_skip(kit_root, service)

    def wire_local(self, ctx: WireContext, kit_root: Path) -> list[str]:
        client_id = self.client_id(ctx)
        cfg = ctx.consumer_cfg(self.kit)
        members = members_mode(cfg)
        domain = str(cfg.get("domain") or "").strip() or read_headscale_domain(kit_root)
        client_path = ctx.write_client(build_headscale_client(domain, client_id=client_id, members=members))
        provider_path = kit_root / PROVIDER_SIDECAR
        write_sidecar(
            provider_path,
            build_headscale_provider(
                ctx.kanidm_domain,
                client_id=client_id,
                secret_file=kanidm_secret_path(ctx.kanidm_root, client_id),
            ),
        )
        return [
            f"Wired Headscale ({domain}) → Kanidm ({ctx.kanidm_domain}) as client {client_id!r}; "
            + (
                "everyone with a workspace account can join the tailnet."
                if members == "everyone"
                else f"members of {TAILNET_USERS_GROUP!r} can join the tailnet."
            ),
            f"  Kanidm client definition: {client_path}",
            f"  Headscale provider definition: {provider_path}",
        ]

    def wire_remote(self, ctx: WireContext) -> list[str] | None:
        cfg = ctx.consumer_cfg(self.kit)
        domain = str(cfg.get("domain") or "").strip()
        if not domain:
            return None
        client_id = self.client_id(ctx)
        ctx.write_client(build_headscale_client(domain, client_id=client_id, members=members_mode(cfg)))
        return [
            f"Wired remote Headscale ({domain}) client {client_id!r} into Kanidm "
            f"(split-VPS). Configure Headscale's oidc block on the other host."
        ]
