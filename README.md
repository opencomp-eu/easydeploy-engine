# Easy Deploy Engine

Shared **Caddy on :443** and **`easydeploy-net`** for running multiple Easy Deploy kits on one VPS.

Each product kit can use `proxy.mode: integrate` to emit a Caddy fragment; this engine assembles them and runs a single `easydeploy_caddy` container.

Kits stay independent: you can still clone [opencloud-easy-deploy](https://github.com/opencomp-eu/opencloud-easy-deploy) (or Kanidm, or Matrix) and run `bash wizard.sh` on its own. The engine is the **one-VPS** path that clones those repos as siblings and runs their wizards for you.

## Deployment paths

A workspace runs one of two collaboration paths on a shared core. Kanidm (sign-in) and Stalwart (mail) run on both paths.

| Path (`engine.stack`) | Collaboration kits | Webmail | Calendar and contacts |
|---|---|---|---|
| `opencloud-matrix` | OpenCloud (files, office), Matrix (chat, calls) | Bulwark | Stalwart (CalDAV, CardDAV) |
| `nextcloud` | [Nextcloud](https://github.com/opencomp-eu/nextcloud-easy-deploy) with Euro-Office, Talk (high-performance backend), Deck | Nextcloud Mail (IMAP to Stalwart) | Nextcloud |

The wizard asks for the path first. In `engine.yaml`, set `engine.stack`; when it is unset, the engine picks `nextcloud` if `services.nextcloud` is enabled and `opencloud-matrix` otherwise. Enabling a kit from the other path is an error. On the Nextcloud path the engine also turns Bulwark off in the Stalwart kit.

On the Nextcloud path, Talk's Janus and TURN servers bind host ports directly: open TCP+UDP 3478, UDP 20000-29999 and UDP 49152-49400 in the firewall (see [docs/integrated-vps.md](docs/integrated-vps.md#talk-on-the-nextcloud-path)). The engine stops an apply in which two kits want the same host port, and lists the ports in its summary.

Either path can add **[Headscale](https://github.com/opencomp-eu/headscale-easy-deploy)**, a private Tailscale network for staff devices. Devices join with `tailscale up --login-server https://vpn.<domain>` and sign in through Kanidm with a passkey or password and TOTP; members of the Kanidm group `tailnet-users` may join, or everyone with an account when `identity.consumers.headscale.members: everyone`. The VPS joins the tailnet itself (as `server.tailnet.<domain>`), so staff reach it and its services over the private network. Add-on kits live in `ADDON_KITS` in `scripts/stacks.py`: they apply last and never decide the path.

Paths live in [`scripts/stacks.py`](scripts/stacks.py): which kits a path has, their apply order, and the kit settings it enforces. Per-kit wiring lives in adapters under [`scripts/integrations/`](scripts/integrations/): `IdentityConsumer` (sign in through Kanidm) and `MailConsumer` (a webmail client of Stalwart). Retiring a path means deleting its `Stack`, its kits in `KIT_CATALOG`, its adapters, and its row in `wizard.sh`.

## Identity

[Kanidm](https://kanidm.com/) is the organisation identity source. Users, groups, and authentication live there. Applications do **not** keep their own account databases for normal login.

```
                    EasyDeploy
                        │
                        ▼
                     Kanidm
                  users / groups
                  authentication
                  OIDC / LDAP
                        │
              ┌─────────┼─────────┐
              │         │         │
             OIDC      OIDC      LDAP
              │         │         │
          OpenCloud   Matrix    Stalwart       (opencloud-matrix)
          Nextcloud ──IMAP──────► Stalwart       (nextcloud)
```

See [docs/integrated-vps.md](docs/integrated-vps.md) and [kanidm-easy-deploy/docs/identity.md](../kanidm-easy-deploy/docs/identity.md).

## Quick start (integrated VPS)

```bash
git clone --recurse-submodules https://github.com/opencomp-eu/easydeploy-engine.git
cd easydeploy-engine
bash wizard.sh
```

The wizard can:

1. Ask for the deployment path (`opencloud-matrix` or `nextcloud`; or pass `--stack`).
2. Clone that path's kits next to this repo (if they are not already there), or **update existing checkouts** to `engine.kit_branch`, with `git clone --recurse-submodules --branch <branch>`.
3. Run each kit’s `wizard.sh` (domains, admin user, …).
4. Switch those kits to `proxy.mode: integrate`.
5. Apply Kanidm then apps, wire OIDC, LDAP, and (on the Nextcloud path) Nextcloud Mail to Stalwart, and start shared Caddy.

The clone branch defaults to `master`. Override it with `engine.kit_branch` in `engine.yaml`, `--branch`, or the wizard prompt.

Re-run a kit `apply.sh`, then engine `apply.sh`, whenever a fragment or domain changes. Re-run `bash wizard.sh` to add a service. For version bumps, `bash update.sh`.

Power users can skip the wizard: write `engine.yaml`, put each service’s `deploy.yaml` in `kits/`, and run `bash apply.sh`.

## Non-interactive (YAML-first)

Same model as a kit: desired state in YAML, `apply.sh` converges.

```bash
git clone --recurse-submodules https://github.com/opencomp-eu/easydeploy-engine.git
cd easydeploy-engine
cp engine.yaml.example engine.yaml
# enable kanidm + opencloud + matrix + stalwart in engine.yaml

# One-time: clone kits so you can copy examples (or let the first apply.sh clone them)
bash apply.sh --ensure-dependencies   # fails until deploy YAML exists — that's ok

cp ../kanidm-easy-deploy/deploy.yaml.example kits/kanidm.yaml
cp ../opencloud-easy-deploy/deploy.yaml.example kits/opencloud.yaml
cp ../matrix-easy-deploy/deploy.yaml.example kits/matrix.yaml
cp ../stalwart-easy-deploy/deploy.yaml.example kits/stalwart.yaml
# edit domains, users, auth in kits/*.yaml  (do not commit secrets)

bash apply.sh
```

`apply.sh` then:

1. Clones missing sibling kits on `engine.kit_branch` (`--sync-kits` also updates existing clones).
2. Copies `kits/<name>.yaml` → `<kit>/deploy.yaml` when that file exists (override with `services.<name>.deploy`).
3. Sets `proxy.mode: integrate` on each kit.
4. Writes identity sidecars, applies Kanidm then apps, starts shared Caddy.

Later changes: edit `kits/opencloud.yaml` (or `engine.yaml`) and run `bash apply.sh` again.

**Updates:** `bash update.sh` pulls the engine and enabled kit repos, merges new `tag` / `tools_tag` pins from each kit’s `deploy.yaml.example` into your operator YAML (`kits/*.yaml` or kit `deploy.yaml`), then runs each kit’s `update.sh` (and shared Caddy). Each repo keeps `<state_dir>/update.lock` (git SHA, `deploy.yaml` / identity sidecars, image IDs). If nothing changed, the engine prints `Nothing to update` and does not restart containers. Default output is a short summary (git, image pins, apply result, Docker). Use `--verbose` for the full kit/Compose log, `--force` to ignore locks, `--skip-tags` to keep your current image pins, or `--skip-git` when not using git checkouts.

**Automatic updates:** `apply.sh` and `update.sh` install `easydeploy-update.timer`, which runs `bash update.sh --unattended` every night at 04:00 (plus up to 30 minutes of random delay), after the 03:00 backup. It is on by default; turn it off or move it in `engine.yaml`:

```yaml
auto_update:
  enabled: true
  calendar: "*-*-* 04:00:00"
  randomized_delay: 30min
```

The unattended run:

- runs as the user who owns the engine checkout, not root;
- takes `~/.easydeploy-engine.lock`, the same lock OpenComp platform jobs hold, so it never applies on top of another run (if the lock stays busy for an hour it skips and exits 75);
- waits while the engine backup service is still running;
- keeps a checkout that is pinned to a commit (detached `HEAD`, as OpenComp does with `ENGINE_GIT_COMMIT`) on that commit, and still updates kits and images;
- removes dangling images afterwards so repeated pulls do not fill the disk;
- writes `.easydeploy-engine/auto-update.json` (`outcome` is `ok`, `failed`, or `skipped`).

```bash
systemctl list-timers easydeploy-update.timer
journalctl -u easydeploy-update --since yesterday
cat .easydeploy-engine/auto-update.json
sudo systemctl start easydeploy-update.service   # run it now
```

Kit repositories pin their app images in `deploy.yaml.example` and compose files; a self-hosted Renovate run (a GitHub Actions workflow in this repository, signed in as OpenComp's own GitHub App, see [docs/renovate.md](docs/renovate.md)) opens pull requests for new versions. Each kit's `renovate.json` extends [`renovate/easydeploy.json`](renovate/easydeploy.json). Patch, minor, and digest updates merge on their own once CI passes and the release is three days old; major versions, and upgrades that need a data migration (Kanidm and Stalwart minor versions, Postgres majors), wait for a person. Whatever lands on `master` reaches every server on its next nightly run.

**Try a branch** on a machine that is already deployed:

```bash
bash update.sh --branch feature/auditing
```

That checks the branch out on the engine and every enabled kit, stores it as `engine.kit_branch`, and applies. Local edits to tracked files block the switch. `engine.yaml`, kit `deploy.yaml`, and `kits/*.yaml` are left as they are, apart from `kit_branch`. A branch that is missing on any enabled kit, or a checkout with commits that were never pushed, stops the switch before anything moves. Later `bash update.sh` stays on that branch. Return with `bash update.sh --branch master`.

The first time, the `update.sh` already on the server has to be one that understands `--branch`. From `master`, check the engine out once, then run it:

```bash
git fetch origin
git checkout feature/auditing
bash update.sh --branch feature/auditing
```

`--skip-kits` only reloads Caddy / identity sidecars without touching kit stacks.

If `kits/<name>.yaml` is absent, the kit’s own `deploy.yaml` is used — so you can still keep config in each repo.

## Backups

Copy the backup block from `engine.yaml.example` into `engine.yaml` and set
`backup.enabled: true`. The engine plan stores `engine.yaml`, `.easydeploy-engine`,
and the Caddy Docker volumes in Borg. Each enabled kit remains responsible for
its own data and repository, keyed with the kit's own `BORG_PASSPHRASE`, so a
kit's archives open the same way whether the engine or the kit made them.

When `backup.schedule.enabled` is true in `engine.yaml`, the engine timer backs
up the engine and then every enabled kit; `apply.sh` turns off each kit's own
`backup.schedule` so nothing is backed up twice. With the engine schedule off,
kits keep their own timers.

```bash
bash backup.sh                         # engine, then enabled kits
bash backup.sh --list
bash backup.sh --export /var/backups/portable --encrypt
bash backup.sh --schedule               # engine and kit systemd timers
bash restore.sh --latest --yes           # engine only
bash restore-all.sh --latest --yes       # engine, then all enabled kits
bash restore-all.sh --archive engine_2026-01-01T03:00:00 --yes   # an older workspace backup
bash bootstrap-from-backup.sh /mnt/backup/engine-backup-2026-01-01T03:00:00.tar.gz --yes
```

`restore-all.sh --archive` and `--latest` pick, for every kit, the archive taken
by the same engine backup run, and refuse to start if any kit is missing one.

`--export DIR` writes one portable archive per service into `DIR`; use
`restore-all.sh --file DIR --yes` to restore that set on a fresh host. Use
`--cold` for a consistent Caddy volume snapshot when the engine is serving
traffic.

Restoring an engine backup also restores the audit log to that archive. During
an investigation, export first: `bash audit.sh export --since YYYY-MM-DD -o incident.jsonl`.

## Audit

The engine keeps an audit log on this VPS so an operator can answer, after the
fact, who read a file, who signed in, and when. It is not part of the Kanidm
admin UI. Query it over SSH:

```bash
bash audit.sh query --action file.read --since 2026-09-01
bash audit.sh query --actor alice --object Contracts/acme.pdf
bash audit.sh status
bash audit.sh verify
```

Audit is on by default (`audit.enabled` in `engine.yaml`). Retention is 365
days unless you change it. `audit.hold: true` stops deletion during an
investigation. Details, including what Matrix and Stalwart cannot record, are
in [docs/audit.md](docs/audit.md).

## Guarded access

With the Headscale kit enabled, `access.mode: private` makes the workspace reachable only from devices on its tailnet:

```yaml
access:
  mode: private        # public (default) | private
  public_hosts: []     # extra sites to leave public
  share_links: false   # true: Nextcloud public share links keep working for everyone
```

- **Web apps.** Every Caddy site except the Headscale login server and the Kanidm sign-in host is gated. Requests from outside the tailnet get a small "This workspace is private" page (HTTP 403, header `X-Easydeploy-Access: private`). People sign in at Kanidm to add a new device, so that host stays public; the Kanidm admin site is gated.
- **Mail clients.** IMAP, POP3, submission and ManageSieve (110, 143, 465, 587, 993, 995, 4190) accept connections only from `tailscale0` and this server's containers. Port 25 stays public, so mail keeps arriving.
- **IPv6.** Docker's userland proxy carries public IPv6 to Caddy from the Docker gateway, which Caddy cannot tell apart from this server's own containers. HTTPS over public IPv6 is therefore rejected; browsers fall back to IPv4 straight away.
- **MagicDNS.** Inside the tailnet, each gated hostname resolves to this server's tailnet addresses, so devices reach it over WireGuard. Devices must accept Tailscale DNS (the default).
- **Device policy.** The Headscale kit switches to a guarded policy: people's devices reach this server and their own devices, not other people's. A `policy.file` in the kit's deploy.yaml still wins.
- **Share links.** With `share_links: true`, the Nextcloud site lets anyone open its public share pages (`/s/…`, downloads, public WebDAV and previews) and the static files they load. Sign-in, the apps and the APIs stay gated. Opening a shared document in Euro-Office still needs the tailnet, because the office site is gated.
- **Lockout guard.** Switching from public to private fails unless at least one person's device is connected to the tailnet. Switching back to public always works (the engine is driven over public SSH, which is never gated).

The firewall lives in the `EDE-ACCESS-FWD` (from `DOCKER-USER`) and `EDE-ACCESS-IN` (from `INPUT`) chains; `easydeploy-access.service` re-applies it after a reboot or a Docker restart. It needs Docker's iptables firewall backend.

What stops working for people outside the tailnet: public share links (unless `share_links: true`), federation (Nextcloud federated sharing, Matrix), Talk guest links, and anything else that relies on a gated site being reachable from the internet.

## Kit contract

A kit the engine can clone and run looks like this (Kanidm, OpenCloud, Matrix, and Stalwart already do):

| File | Role |
|------|------|
| `wizard.sh` | Interactive setup; writes `deploy.yaml` |
| `apply.sh` | Converge config and start that kit’s stack |
| `update.sh` | Pull git (unless `--skip-git`), skip if `update.lock` matches, otherwise apply |
| `deploy.yaml` | Operator config (created by the wizard) |

`wizard.sh` also accepts `--from-engine` (used by this wizard): set `proxy.mode: integrate` and write `deploy.yaml` without applying — the engine applies in order.

Checkout layout (siblings of this repo), cloned on `engine.kit_branch` (default `master`):

- `../kanidm-easy-deploy` ← `https://github.com/opencomp-eu/kanidm-easy-deploy.git`
- `../opencloud-easy-deploy` ← `https://github.com/opencomp-eu/opencloud-easy-deploy.git`
- `../matrix-easy-deploy` ← `https://github.com/opencomp-eu/matrix-easy-deploy.git`
- `../stalwart-easy-deploy` ← `https://github.com/opencomp-eu/stalwart-easy-deploy.git`
- `../nextcloud-easy-deploy` ← `https://github.com/opencomp-eu/nextcloud-easy-deploy.git`
- `../headscale-easy-deploy` ← `https://github.com/opencomp-eu/headscale-easy-deploy.git` (optional add-on)

## `engine.yaml`

See [engine.yaml.example](engine.yaml.example). Each enabled service needs:

- `path` — root of the kit checkout
- `fragment` — relative path to the Caddy snippet (written by that kit’s apply)

### Identity wiring (Kanidm + OpenCloud / Matrix / Stalwart / Nextcloud)

When Kanidm and an app kit are enabled, `apply.sh` writes integration sidecars so you do **not** have to paste OIDC/LDAP config by hand:

1. Kanidm OAuth2 client → `.kanidm-easy-deploy/integration/oidc-clients.d/<id>.yaml`
2. OpenCloud IdP settings → `.opencloud-easy-deploy/integration/oidc-provider.yaml`
3. Matrix MAS upstream → `.matrix-easy-deploy/integration/oidc-provider.yaml`
4. Stalwart directory → `.stalwart-easy-deploy/integration/identity-provider.yaml`
5. Nextcloud `user_oidc` provider → `.nextcloud-easy-deploy/integration/oidc-provider.yaml`
6. Nextcloud Mail provisioning (Stalwart IMAP, SMTP, Sieve) → `.nextcloud-easy-deploy/integration/mail.yaml`
7. Headscale OIDC → `.headscale-easy-deploy/integration/oidc-provider.yaml` (issuer, client ID, and a reference to Kanidm's `oidc-secrets.d/headscale.yaml`). The client's scope map is limited to the Kanidm group `tailnet-users`, which Kanidm creates with the operator in it, or to every person with `identity.consumers.headscale.members: everyone`. The client sets `require_mfa`, so Kanidm keeps multi-factor sign-in required for the people who can join.

Stalwart and Headscale start before the shared Caddy, so on a fresh deploy Kanidm is not reachable yet. After Caddy starts, the engine runs `apply.sh --reload-identity` in each, and they load Kanidm then.

The Nextcloud client is confidential. Its secret does not exist until Kanidm applies, so the provider sidecar holds a reference to Kanidm's `oidc-secrets.d/nextcloud.yaml`, which the Nextcloud kit reads when it applies. The client also declares a `nextcloud-admins` Kanidm group; Kanidm creates it, adds the first operator account, and maps members to Nextcloud's `admin` group.

Nextcloud Mail signs in to Stalwart as `<mailbox>%<recovery admin>` (Stalwart master-user login), so users never type a mail password. The mail sidecar references Stalwart's recovery admin password in `.stalwart-easy-deploy/secrets.yaml`.

When Stalwart/Bulwark is enabled, apply also writes **embed** sidecars so OpenCloud and Element can load inside Bulwark's inline iframe. Those use `bulwark.domain` from the Stalwart kit (or `identity.consumers.stalwart.webmail` / `embed.frame_ancestors` in `engine.yaml`). The Kanidm sidecar lets that same origin frame the login page, and Stalwart's Caddy adds the Kanidm origin to Bulwark's `frame-src`, so Element's sign-in redirect is not blocked inside the iframe. Each kit can add more origins in `embed.frame_ancestors` or set `embed.managed: false`.

Then re-apply Kanidm, then the app kit (the engine wizard does this order for you).

Kanidm OIDC issuers are **per client**: `https://idm.example.com/oauth2/openid/opencloud` and `https://idm.example.com/oauth2/openid/matrix`. Stalwart/Bulwark uses `/oauth2/openid/stalwart-webui` for webmail SSO; IMAP/SMTP clients use a Stalwart app password. Create one for a Kanidm person with:

```bash
bash app-password.sh alice
bash app-password.sh alice --description "iPhone"
```

The command prints the secret once. Use the person's mail address as the IMAP/SMTP username.

**Same VPS:** kit wizards ask “Use Kanidm on this VPS?” when they find `../kanidm-easy-deploy/deploy.yaml` (the engine wizard auto-accepts).

**Split VPS:** leave the app off this engine; set `auth.oidc` (OpenCloud) or `features.sso` (Matrix) or `identity` (Stalwart) on the other host. On the Kanidm host you can still register a remote client with:

```yaml
identity:
  consumers:
    opencloud:
      domain: cloud.other-vps.example
    matrix:
      domain: matrix.other-vps.example
    stalwart:
      hostname: mail.other-vps.example
      mail_domain: other-vps.example
```

**Opt out:** `identity.wire: false`, or `auth.oidc.managed: false` / `auth.oidc.provider: keycloak` on OpenCloud or Nextcloud, or `features.sso.managed: false` / a non-Kanidm `features.sso.providers` list on Matrix, or `identity.managed: false` on Stalwart, or `auth.oidc.managed: false` on Headscale. `mail.managed: false` on Nextcloud stops the Nextcloud Mail wiring.

## MVP limits

- Network name must be `easydeploy-net`.
- Warns if known standalone Caddy containers still exist.

## Development

```bash
uv sync --dev
uv run pytest
```

See also [docs/integrated-vps.md](docs/integrated-vps.md) and each kit’s integration docs.

## Licence

Copyright (C) 2026 OpenComp ApS.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See [LICENSE](LICENSE).

SPDX-License-Identifier: AGPL-3.0-or-later

This repository contains deployment tooling only. The software it installs (container images) is licensed by its own authors under their own terms.
