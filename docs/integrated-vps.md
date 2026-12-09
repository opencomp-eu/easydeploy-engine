# Integrated VPS (one host, many services)

## Architecture

- **easydeploy-engine** — one Caddy, ports 80/443, Docker network `easydeploy-net`
- **Kanidm** — organisation identity (users, groups, OIDC, LDAP)
- **Product kits** — own Compose stacks; in `integrate` mode they join `easydeploy-net` and write a Caddy fragment under their state dir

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
          OpenCloud   Matrix    Stalwart
```

Kanidm is the source of truth. Do not create independent accounts in the applications.

## Deployment paths

One VPS runs one collaboration path (`engine.stack`). Kanidm and Stalwart are shared by both.

- **`opencloud-matrix`** — OpenCloud, Matrix, Stalwart with Bulwark webmail.
  Apply order: Kanidm, Matrix, OpenCloud, Stalwart.
- **`nextcloud`** — Nextcloud (Euro-Office, Talk, Deck, calendar, contacts) and
  Stalwart without Bulwark. Nextcloud Mail is the webmail: the engine writes a
  `mail.yaml` sidecar so every Kanidm user whose email is on the Stalwart
  domain gets a mailbox in Nextcloud Mail with no password prompt.
  Apply order: Kanidm, Stalwart, Nextcloud.

```
   Kanidm ──OIDC (user_oidc)──► Nextcloud ──IMAP/SMTP/Sieve (master user)──► Stalwart
      └────────────LDAP + OIDC directory──────────────────────────────────────┘
```

### Talk on the Nextcloud path

Nextcloud Talk runs with its high-performance backend: a signaling server
behind shared Caddy at `https://<nextcloud domain>/standalone-signaling/`,
Janus for call media, and eturnal for TURN and STUN. Janus and eturnal use the
host network, so they are the only kit services besides Headscale that bind
host ports outside Caddy. Open them in the cloud firewall:

| Port | Protocol | For |
|---|---|---|
| 3478 | TCP and UDP | TURN and STUN |
| 20000-29999 | UDP | Media straight to Janus |
| 49152-49400 | UDP | TURN relays |

Calls also work with only 3478 and the relay range open (media then relays
through TURN). The engine refuses an apply where two kits want the same host
port (for example Headscale's `derp.stun_port` on 3478), and its summary lists
every host port in use. Call recording is off by default; turn it on with
`talk.recording.enabled: true` in `kits/nextcloud.yaml` (about 1 GB of RAM while
a call is recorded). See the [Nextcloud kit README](https://github.com/opencomp-eu/nextcloud-easy-deploy#talk-high-performance-backend).

In private access mode the Nextcloud site, and so the signaling path, is
tailnet-only. TURN stays reachable on the public address (it only relays for
clients holding credentials from Nextcloud), and devices on the tailnet also
reach Janus on the server's tailnet address.

Switching path on an existing VPS is not a migration. Stop the old kits, move
data yourself, then re-run `bash wizard.sh --stack <path>`.

## Apply order

Preferred: `bash wizard.sh` in **easydeploy-engine**, or non-interactive `engine.yaml` + `kits/*.yaml` + `bash apply.sh`.

Standalone kits are unchanged: clone `opencloud-easy-deploy` (or Kanidm) anywhere and run `bash wizard.sh` there.

Manual equivalent:

1. Clone kits as siblings of the engine (or let the engine wizard clone them).
2. Create `engine.yaml` and enable services.
3. Configure each enabled kit's `deploy.yaml` (or `kits/<name>.yaml`).
4. Run `bash apply.sh` in **easydeploy-engine**. It writes identity and mail
   sidecars, forces integrate mode and the path's kit settings, applies kits in
   the path's order (Kanidm first), and finally reloads shared Caddy.
5. After changing domains or adding a service, re-run the engine apply.

## Backups and restore

Enable the `backup:` block in `engine.yaml` (see
`engine.yaml.example`) before creating Borg backups. The engine backup contains
`engine.yaml`, `.easydeploy-engine`, and the named Caddy data/config volumes;
each enabled kit is backed up using its own repository and plan.

```bash
bash backup.sh --cold
bash backup.sh --export /var/backups/portable
bash restore.sh --latest --yes       # engine only
bash restore-all.sh --latest --yes   # engine followed by kits
```

Portable exports are named `<service>-backup-<UTC timestamp>.tar.gz` (or
`.tar.gz.age` with `--encrypt`). On a fresh host, run
`bootstrap-from-backup.sh <engine-archive> --yes`; to restore a complete
export directory, use `restore-all.sh --file <directory> --yes`.

## Audit

`apply.sh` starts an audit collector for the kits enabled on this host.
File reads, sign-ins, mail submission and delivery, and chat login or room
membership are stored under `.easydeploy-engine/audit` and kept for 365 days
(`audit.retention_days`, `audit.hold`). Ask questions with `bash audit.sh`.
The log is not shown in the Kanidm admin UI. See [audit.md](audit.md).

A restore of the engine backup rewinds this log to the archive. Export it
before restoring during an incident.

## Kanidm on your existing box

If Kanidm already runs in **standalone** mode with `kanidm_caddy`, `bash wizard.sh` in the engine will switch it to integrate and start shared Caddy. Manual equivalent:

1. Edit `deploy.yaml`: `proxy.mode: integrate`
2. `bash apply.sh` in kanidm-easy-deploy (stops `kanidm_caddy`, joins `easydeploy-net`)
3. Enable Kanidm in `engine.yaml`, then `bash apply.sh` in easydeploy-engine

DNS stays the same (`idm.yourdomain` → this host). Only the container serving TLS changes.

## Identity wiring

When Kanidm and OpenCloud, Matrix, or Stalwart are enabled, the engine writes **integration sidecars** (it does not rewrite your `deploy.yaml` files):

- Kanidm client: `<kanidm>/.kanidm-easy-deploy/integration/oidc-clients.d/<id>.yaml`
- OpenCloud IdP: `<opencloud>/.opencloud-easy-deploy/integration/oidc-provider.yaml`
- Matrix MAS: `<matrix>/.matrix-easy-deploy/integration/oidc-provider.yaml`
- Stalwart directory: `<stalwart>/.stalwart-easy-deploy/integration/identity-provider.yaml`
- OpenCloud embed parents: `<opencloud>/.opencloud-easy-deploy/integration/embed.yaml`
- Matrix/Element embed parents: `<matrix>/.matrix-easy-deploy/integration/embed.yaml`
- Kanidm embed parents: `<kanidm>/.kanidm-easy-deploy/integration/embed.yaml`

The embed sidecars list the Bulwark webmail origin so OpenCloud and Element can be shown inline in webmail. Kanidm's sidecar lets webmail frame the OAuth login, and also lists the OpenCloud, Matrix, and Element origins so a session-refresh iframe nested inside those apps is allowed. Re-apply after changing `bulwark.domain` or an app hostname.

Apply order after enabling both (handled by engine `wizard.sh` and `apply.sh`):

1. Engine writes identity sidecars.
2. Engine applies Kanidm, which registers OAuth2 clients.
3. Engine applies OpenCloud / Matrix / Stalwart, which consume provider sidecars.
4. Engine assembles and reloads shared Caddy.

Kanidm OIDC issuers are per client, for example `https://idm.example.com/oauth2/openid/opencloud`. Stalwart selects the Kanidm OIDC directory (`stalwart-webui`) so Bulwark can SSO. IMAP/SMTP password binds are rejected by that directory; use a Stalwart app password for Thunderbird or phones (`bash app-password.sh <kanidm-username>` in the engine). Set `identity.auth_directory: ldap` on the Stalwart kit to keep Kanidm-password login instead. The portal **Webmail** tile lands on Bulwark.

**Same VPS, no YAML client block:** kit wizards ask “Use Kanidm on this VPS?” when they find `../kanidm-easy-deploy/deploy.yaml`.

**Split VPS:** OpenCloud `deploy.yaml` keeps `auth.oidc` pointing at the remote Kanidm issuer; Matrix keeps `features.sso.provider: kanidm`. On the Kanidm host, either add the client in `deploy.yaml` or:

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

**Opt out of wiring:** `identity.wire: false`, OpenCloud `auth.oidc.managed: false` / `provider: keycloak`, Matrix `features.sso.managed: false` / a non-Kanidm provider list, or Stalwart `identity.managed: false`.

## Troubleshooting

| Symptom | Check |
|--------|--------|
| Engine removes Kanidm containers | Both kits used Compose project name `compose` (directory basename). Fixed: unique `COMPOSE_PROJECT_NAME` per kit. Re-apply Kanidm, then engine. |
| `SSL_ERROR_INTERNAL_ERROR_ALERT` on a new domain | Caddy was not reloaded after adding a kit fragment. Run `bash apply.sh` in easydeploy-engine (reloads Caddy), or `docker exec easydeploy_caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`. Also confirm DNS A/AAAA for that domain. |
| Engine apply: missing fragment | Run kit `apply.sh` with `integrate` mode first |
| :443 already in use | Stop standalone `kanidm_caddy` / Matrix `caddy` / OpenCloud Caddy / `stalwart_caddy` |
| 502 from Caddy | Kit container on `easydeploy-net`? `docker network inspect easydeploy-net` |
| App login does not reach Kanidm | Confirm the issuer is the **client-specific** URL (`/oauth2/openid/<client_id>`), then re-apply Kanidm then the app kit |
