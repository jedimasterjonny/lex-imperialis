# Secret rotation

Rotation-on-exposure is a hard rule: a secret that reaches a commit is
compromised — rotate it, don't just delete it (scrubbing history does not undo
exposure). This is the per-secret runbook. For the vault model see the README's
Secrets section; for recovery see [disaster-recovery.md](disaster-recovery.md).

## The order that never locks you out

**Mint the new value at the provider first, leave the old one live, push it,
verify, and only then revoke the old.** Revoking before a clean apply leaves the
host authenticating with a value you just killed.

Commands run from the repo root with the venv active
(`. .venv/bin/activate`) — `ansible-vault` and `ansible-playbook` are not on PATH
otherwise, though every `make` target sources it for you.

Standard rotation for a host-rendered vault secret:

1. Mint the replacement at the issuer; leave the old value active.
2. `ansible-vault edit inventory/group_vars/all/vault.yml --vault-password-file .vault_pass` — replace the variable, then **merge the re-encrypted vault to `main` before applying**. `arbites` hard-resets its clone to `origin/main` every 15 minutes, so a commit sitting on a branch is invisible to it and the next reconcile re-renders the old value fleet-wide. If a rotation must be applied from a branch, hold the reconciler with `sudo touch /var/lib/arbites/pause` and remove it after step 5 — not `systemctl disable --now`, which freezes the timestamp metric and trips `ArbitesStale`.
3. `make apply PLAY=<host>` — re-renders the 0600 `EnvironmentFile`/config and restarts the workload where there is one. The restic rows have no service to restart; their check is in the row.
4. Verify the service is healthy on the new value.
5. Revoke the old value at the provider.

`make check`/`--diff` will not leak the value — every secret-rendering task sets
`no_log`. Don't strip it to "see the diff".

**When a workload moves host, rotation follows the play, not the file.** The
apply column names where the secret is rendered *now*; the old host keeps the
0600 file it was last given, and no play touches it again. So rotating after a
move leaves the superseded value live on the host the role left, indefinitely.
Decommission the old host's copy at the same time the role moves — see the
role-removal note in `CLAUDE.md`.

## Host-rendered vault secrets

Each rotates by the standard procedure above; the table gives the issuer, the
apply target, and any wrinkle.

| Vault variable | Mint a new… | Apply | Wrinkle |
| --- | --- | --- | --- |
| `solar_cloudflare_api_token` | Cloudflare token scoped strictly to `jonnyoc.uk` (Zone:Read, DNS:Edit) | `PLAY=solar` | Gates solar's DNS-01 wildcard (`caddy_domain`) and homepage TLS. caddy serves persisted certs from the `caddy-data` volume and touches the token only at renewal, so it stays healthy for weeks on a dead one — verify at Cloudflare before revoking, not by a green container |
| `rogue_trader_cloudflare_api_token` | Cloudflare token scoped strictly to `emmasedit.com` (Zone:Read, DNS:Edit) | `PLAY=rogue-trader` | Gates emmasedit.com's DNS-01 cert on rogue-trader. Same renewal-only caveat as solar's token — verify at Cloudflare before revoking, not by a green container |
| `r2_reclusiam_readonly_access_key_id` / `r2_reclusiam_readonly_secret_access_key` | R2 API token, **Object Read only**, scoped to the `reclusiam` bucket — under R2 → Manage API tokens, not the Cloudflare API token page | `PLAY=auspex` | The `r2_mirror` probe's own pair, and deliberately not the Admin Read & Write one the Hyper Backup tasks hold: this host must not be able to delete the copy it watches. It only lists, so a wrong or revoked key is not silent — the probe fails closed and `R2MirrorProbeFailed` raises after two daily runs. Two variables, one token: rotate both together |
| `r2_librarium_readonly_access_key_id` / `r2_librarium_readonly_secret_access_key` | R2 API token, **Object Read only**, scoped to the `librarium` bucket — under R2 → Manage API tokens | `PLAY=auspex`, `PLAY=scholam` | Shared by `auspex`'s `r2_mirror` probe and `scholam`'s `r2_pull` mirror — deliberately separate from the Object Read & Write token in GCP Secret Manager so no homelab host can write or delete `librarium`. Verify on both hosts (`sudo systemctl start r2-mirror.service` on `auspex`, `sudo systemctl start r2-pull.service` on `scholam`) before revoking the old token. Two variables, one token: rotate both together |
| `alertmanager_discord_webhook_url` | Discord incoming webhook | `PLAY=auspex` | Fire a test alert and see it land — a botched rotation otherwise surfaces via the deadman only days later, off the periodic exercise (cadence with the alertmanager role) |
| `alertmanager_deadman_ping_url` | healthchecks.io check ping URL | `PLAY=auspex` | Confirm the new check goes green; cadence per the alertmanager README — a tighter grace makes Discord blips flap the check |
| `unpoller_api_key` | UniFi Network API key, in the controller's admin settings | `PLAY=auspex` | Passphrase-grade rather than read-only telemetry — see the role README. Verify on `unpoller_prometheus_cache_age_seconds`: the apply restarts the poller, so it starts at `-1` and leaves it only on the first successful poll — a refused key pins it there. The scrape stays green either way. The integration API returns WiFi passphrases in plaintext to any holder that can reach the controller, so an *exposed* key means rotating the WiFi passphrase at the controller too — off-repo, and every client re-joins |
| `grafana_admin_password` | self-chosen | `PLAY=solar` | **First-init only** — an already-provisioned Grafana also needs `sudo podman exec -i grafana grafana cli admin reset-admin-password --password-from-stdin` to match (`grafana cli`, a subcommand; there is no `grafana-cli` binary in the image), the password typed at its prompt. The same apply re-renders homepage's env, so its Grafana widget 401s until the reset lands — the tile stays green, since its monitor is `/api/health` |
| `arr_api_keys` | self-chosen, 32 hex chars, one per app | `PLAY=solar` | The repo owns the key — `<APP>__AUTH__APIKEY` from the env file wins over `config.xml`, so the UI's "Reset API Key" writes a value the running app ignores. Dict replaced whole: re-supply all keys, then fix prowlarr's stored connections for any rotated app. Rotating **prowlarr's own** key breaks the other way — every prowlarr-synced indexer in radarr/sonarr/lidarr authenticates to prowlarr with it, and the 6-hourly Application Indexer Sync will not repair it (the app returns the key masked and the equality check treats `********` as a match). Force it: prowlarr → Settings → Apps → Sync App Indexers |
| `arr_transmission_username` / `arr_transmission_password` | self-chosen RPC creds | `PLAY=solar` | Container re-applies auth on restart; verify RPC goes 401 → authed, then re-enter the creds on radarr's, sonarr's and lidarr's Transmission client — each stores its own copy, no play touches them, and grabs stop silently if they are missed |
| `arr_wireguard_conf` | commercial VPN provider portal (new WG key/peer) | `PLAY=solar` | Confirm the tunnel handshakes and egress is the VPN IP; the kill-switch holds if it fails |
| `solar_plex_token` | not portal-minted — read `PlexOnlineToken` from the Plex server's `Preferences.xml` | `PLAY=solar` | No per-token revoke: step 5 is a device sign-out, and signing out everywhere signs the *server* out too, so the replacement has to be read back afterwards. Homepage's Plex widget is the only consumer — its `/identity` monitor is unauthenticated and stays green, only the widget body empties |
| `solar_tautulli_api_key` | Tautulli → Settings → Web Interface → API key, regenerated in place — the old value dies on save, so step 5 is already done and the widget errors until step 3 lands | `PLAY=solar` | Homepage's Tautulli widget is the only consumer; its `/status` monitor is unauthenticated and stays green. The first key, after Tautulli's first start, is read back the same way |
| `rogue_trader_wordpress_db_password` | self-chosen MariaDB app password | `PLAY=rogue-trader` | **First-init only, and the apply misses the live copy** — the play rewrites `db.env`/`app.env`, which only the nightly dump reads; the migrated `wp-config.php` holds its own literal the image entrypoint never rewrites. Run each `ALTER` in `sudo podman exec -it -e MYSQL_HISTFILE=/dev/null wordpress-db mariadb -uroot -p`; without the variable the client saves the passwords to the container's `/root/.mariadb_history`. Keep the site up with MariaDB multi-auth: `ALTER USER 'wordpress'@'%' IDENTIFIED VIA mysql_native_password USING PASSWORD('<old>') OR mysql_native_password USING PASSWORD('<new>')`, apply, `sudo wp config set DB_PASSWORD --prompt` on the host, the new password typed at its first prompt and Ctrl-D at the second, verify, then re-`ALTER` to the new password alone. A straight cutover takes emmasedit.com down until `wp-config.php` is edited, and step 4 will not catch it |
| `rogue_trader_wordpress_db_root_password` | self-chosen MariaDB root password | `PLAY=rogue-trader` | Same first-init caveat and client. Fresh initialisations set `MARIADB_ROOT_HOST=localhost` so only `'root'@'localhost'` exists (`ALTER USER 'root'@'localhost' IDENTIFIED BY '<new>'`); an existing instance that still carries `'root'@'%'` should drop it (`DROP USER IF EXISTS 'root'@'%'`). Nothing authenticates as root at runtime (the healthcheck has its own account), so verify with `sudo podman exec wordpress-db sh -c 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb -u root -e "SELECT 1"'` — `disaster-recovery.md`'s dump-load step relies on it |
| `rogue_trader_valkey_password` | self-chosen Valkey ACL password | `PLAY=rogue-trader` | Rendered on every apply into `valkey.acl`, `valkey.env`, and `app.env`; handlers restart `wordpress-valkey` then `wordpress`, and `WP_REDIS_GRACEFUL` absorbs the brief mismatch between restarts. Verify with `sudo podman healthcheck run wordpress-valkey` and `sudo wp redis status` — a broken client auth falls back silently without alerting |
| `arbites_github_token` | GitHub PAT — fine-grained with Deployments: read and write on this repo, or classic scoped `repo_deployment` | `PLAY=scholam` | Telemetry only: it posts the reconcile's deployment record to the `Segmentum Solar` environment and nothing else, so a lapsed or revoked token degrades to a journal warning while applies carry on — no alert fires, and the environment simply stops gaining deployments. Verify by merging anything an apply reads — not a docs- or CI-only change — and watching the record appear. A fine-grained token expires on a fixed date, so it rotates on GitHub's calendar rather than on exposure |
| `solar_restic_password` / `scholam_restic_password` / `rogue_trader_restic_password` / `auspex_restic_password` | self-chosen, one per host | `PLAY=<host>` | **Repo-side, and the order is inverted — see below.** One key per host by design: a host must not be able to open another's repos |

**First-init caveat.** MariaDB and Grafana bake the password in on first
container init, so a vault edit + apply alone will not change an already-running
store — pair it with the in-service change (`ALTER USER` / `grafana cli`),
or reset the volume (destroys data).

**The restic rows invert the standard order.** `restic key add` authenticates
with the repository's *current* key, and step 3 overwrites `/etc/restic/password`
with the new one — so an add attempted afterwards cannot open the repo, and
`restic key remove` is then unreachable too, because restic refuses to remove the
key it is currently using. On an exposure rotation the compromised key stays valid
permanently. Note also that step 2 is enough on its own to trigger this: arbites
applies `main` within ~15 minutes, so the merge *is* the apply.

Add first, and split the add from the remove across a mirror run:

1. While the old key is still the rendered one, add the new one to every repo that
   host owns — two on solar and rogue-trader (podman and home, one host key opens
   both), one each on scholam (home) and auspex (podman); paths in
   [backups.md](backups.md), and `/etc/restic` is
   `0700 root` so these need sudo:
   `sudo restic -r <repo> --password-file /etc/restic/password key add --new-password-file <file>`.
2. Edit the vault and merge it; the reconcile applies it.
3. Wait for `offsite_mirror_task_last_success_timestamp_seconds` to advance. The
   Hyper Backup tasks are plain mirrors of the repo root, `keys/` included, and run
   weekly — until one runs, the off-site copy holds only the old key while the vault
   holds only the new passphrase, so the one protection against losing the NAS opens
   to neither.
4. `restic key list`, then `restic key remove <old ID>`. That it succeeds is the
   check — there is no service to restart, so step 4's health check does not apply.
   Revocation reaches the off-site copy on the mirror run after that.

If the new password is ever lost mid-rotation, the old one is still in git — under
the pre-rekey vault password if `<prev>` predates a rekey:
`git show <prev>:inventory/group_vars/all/vault.yml | ansible-vault view -`.

`rogue_trader_wireguard_conf` is rendered by `roles/wireguard_client` on every
converge, so it does have an apply path — but it is the one rotation that can
lock the operator out of a public box, because SSH to it rides the tunnel being
re-keyed. So the new key goes live on the host at runtime first, under a timer
that reverts it, and on the gateway last; the apply only persists what is
already running:

0. Pause the reconciler on scholam for the whole procedure:
   `sudo touch /var/lib/arbites/pause`. Once step 6 has persisted the new key
   from a branch, a reconcile off `main` re-renders the old one and drops the
   tunnel. A paused run still exits a clean success, so nothing alerts.
1. Mint on rogue-trader, as root, into tmpfs: `install -d -m 0700 /run/wg-rekey`,
   then `wg genkey`, `wg genpsk` and `wg pubkey` into it. On a branch, replace
   only the `PrivateKey` and `PresharedKey` lines of the vault value. Keep the
   tunnel address, or the exporter binds, the storage-box forward, the NFS export
   allowlist and the scrape targets all move with it.
2. Copy the keyfile (`/etc/NetworkManager/system-connections/wg0.nmconnection`)
   to `/root`, then arm the revert:
   `systemd-run --on-active=15min --unit=wg-rekey-revert nmcli connection up wg0`.
   Re-activation resets a runtime key to the profile's.
3. Switch at runtime, detached from the SSH session about to stall:
   `systemd-run --on-active=5s wg set wg0 private-key /run/wg-rekey/key peer
   <gateway public key> preshared-key /run/wg-rekey/psk`, the gateway key being
   the keyfile's `[wireguard-peer.…]` header. The tunnel goes quiet.
4. In UniFi, paste the new public key and PSK into rogue-trader's WireGuard
   client, save, and **confirm the auto-rollback prompt**. Unconfirmed, the
   gateway restores the old peer five minutes later while the UI goes on showing
   the new one, and the tunnel drops with nothing on the host to explain it. To
   abort, paste the old pair back; the timer restores the host.
5. Confirm the handshake (`sudo wg show`), and that the NFS mount, the
   storage-box forward and both exporter binds recover. The forward fails
   silently — its socket sets `FreeBind` — so check it rather than waiting to be
   told. Stop `wg-rekey-revert.timer`, and watch the handshake refresh past the
   five-minute mark before going on.
6. Apply the play from the branch over the tunnel. The keyfile changes and the
   role re-activates onto the keys already running, a one-second flap. Arm a
   second timer first that restores the `/root` copy, reloads, re-activates and
   repeats step 3; cancel it once step 5's checks pass again.
7. Merge, confirm `main` carries the vault, then
   `sudo rm /var/lib/arbites/pause`; the next reconcile changes nothing on
   rogue-trader. Reboot to prove the key loads from the profile, then shred the
   `/root` copy, which holds the old private key.

Adding, changing or removing the `PresharedKey` alone is a re-key in the same
lockout class and takes the same procedure. If the tunnel will not come back,
the way in is Hetzner's console: reset the root password, log in on the web
console, and `passwd -l root` when done.

`rogue_trader_storagebox_endpoint` is vaulted for topology, not secrecy: it names
the storage box account, which is what an attacker would need to aim at the box.
Nothing mints it and it does not rotate — it changes only if the box is replaced,
which means an `ansible-vault edit` and `make apply PLAY=rogue-trader`
(`roles/storagebox_gateway` consumes it as `storagebox_gateway_target`). It is
rendered into `ExecStart=` in a 0644 unit, so the task sets `no_log` to keep it
out of `--diff`; it is not hidden on the host, since the proxy carries it in argv
regardless. Vaulting keeps it out of the public repo, not off the box.

`unpoller_url` and `alertmanager_discord_channel_url` are vaulted on the same
basis — topology, not credentials — and rotate only if the thing they name moves.

## Tooling tokens (vault vars, not rendered to a host)

Resolved from the vault at run time by `bin/vault-var.sh`, so one
`ansible-vault edit` covers every consumer at once — no host holds a copy. Rotate
with the mint → `ansible-vault edit` → verify → revoke order.

`make tofu-plan` proves only that the new value authenticates and can **read**. It
will not catch a Hetzner token minted read-only or a Cloudflare token short a
ruleset permission, and it never touches the CI copies — so land a real terraform
change and watch that apply go green before revoking. Run
`make tofu-init` first: a merged provider bump leaves `.terraform/`
stale, and a `Required plugins`/`invalid_grant` failure there is that or expired
gcloud ADC, not the new token.

CI cannot read the vault, so each of these has a mirrored CI copy that must be set
in the same pass or the next run authenticates with the revoked token.

| Vault variable | Mint a new… | CI copy | Verify |
| --- | --- | --- | --- |
| `terraform_cloudflare_api_token` | Cloudflare token over jonnyoc.uk, jonnyoc.co.uk and emmasedit.com — zone permissions only: DNS Edit, Zone Settings Edit, Single Redirect Edit, Zone WAF Edit, Cache Rules Edit, and SSL and Certificates Edit (no Account / R2 permissions; `reclusiam` is decoupled from state) | `gh secret set CLOUDFLARE_APPLY_API_TOKEN --env 'Segmentum Obscurus'` | `make tofu-plan`, then a real apply |
| `hcloud_token_emmas_edit` | Hetzner Read&Write token, **emmas-edit** project | `gh secret set HCLOUD_APPLY_TOKEN --env 'Segmentum Obscurus'` | `make tofu-plan` |
| `hcloud_token` | Hetzner Read&Write token, **molecule test** project | `gh secret set MOLECULE_HCLOUD_TOKEN` | `make test-hetzner ROLE=motd` |

The read-only `CLOUDFLARE_PLAN_API_TOKEN` and `HCLOUD_PLAN_TOKEN` repo secrets
have no vault copy — mint and `gh secret set` them alone. They serve every
non-push event, not just PR plans: `workflow_dispatch` and the weekly drift check
too. They must mirror the write tokens' scope in *read* form, because a plan
refreshes rulesets, zone settings, DNSSEC and the Hetzner firewall — DNS read
alone is not enough (no R2 permissions: `reclusiam` is out of state). Verify
with `gh workflow run terraform.yml`, not by re-running an open PR: `discover`
skips the plan job for any PR whose non-`.md` diff misses `terraform/`, and the
gate still reports green.

The two `--env 'Segmentum Obscurus'` rows need Environments: write on the workstation PAT —
without it `gh secret set --env` 403s on the public-key fetch it must make first.
Grant it, or set those two in Settings → Environments → Segmentum Obscurus.

`hcloud_token_emmas_edit` has the widest reach — every OpenTofu run (including the
`hcloud_server` data source behind the emmasedit apex, and rogue-trader's
firewall), `bootstrap/rogue-trader.yml`, `bin/packer.sh`'s MicroOS build and any
ad-hoc `hcloud` CLI read it — but every one resolves the vault at run time, so the
single `ansible-vault edit` covers them all and only the CI copy needs setting
separately. Do not confuse it with `hcloud_token`: two distinct Hetzner tokens for
two different projects, rotated independently. `make test-hetzner` honours an
already-exported `HCLOUD_TOKEN` over the vault, so unset it first or the run proves
nothing about the token you just rotated.

## The vault password (`.vault_pass`)

The master key — it decrypts everything and lives in **three** places that must
stay in lockstep. CI is deliberately not among them: no workflow holds a vault
password, so the vault is operator-only. Keep the old passphrase until every copy
is updated, and neither passphrase in a file under `/home` named anything but
`.vault_pass` — `home_backup` excludes `*vault?pass*` only as a backstop; a copy the glob misses
enters the next snapshot and both off-site copies. Update all three places in one
pass:

0. `sudo touch /var/lib/arbites/pause`. Arbites reads `origin/main`, never the
   working tree, so between the rekey and the merge it holds one password and the
   vault another — and a reconcile that cannot decrypt aborts before its first
   task, fleet-wide, raising `ArbitesFailed`.
1. `ansible-vault rekey inventory/group_vars/all/vault.yml` (old → new).
2. Overwrite the local `.vault_pass`, and confirm `make check` decrypts.
3. Commit and merge the re-encrypted vault, so `origin/main` and the new password agree.
4. Re-seed scholam's `/etc/arbites/vault_pass` (0600 root), or the next reconcile cannot decrypt.
5. Update the password manager.
6. `sudo rm /var/lib/arbites/pause`, then confirm the journal shows an *apply* — an
   unchanged HEAD short-circuits to success without ever reading the vault, so
   "the reconcile went green" is not by itself proof it can decrypt.

## Keyless GCP auth — no rotation

GCP auth (the Firebase deploy, the `exactis` Cloud Run deploy, and the `tofu`
plan/apply jobs) is Workload Identity Federation: GitHub's OIDC token is
exchanged for short-lived credentials each run. There is **no stored key to
rotate** — this covers GCP only; the stored provider tokens above and the
out-of-band secrets below are separate.

To revoke access, set `disabled = true` on the service account: an in-place update,
so it lands through the normal PR → merge apply. Removing its `workloadIdentityUser`
binding in `terraform/infra-shared.tf` instead is a *delete*, which CI's
destructive-plan gate refuses and branch protection then blocks — that one needs a
local `make tofu-apply`. Note `tofu_apply_wif` is self-revoking: it strips the
binding CI's own apply identity depends on.

## exactis (GCP Secret Manager, R2 and age)

`terraform/gcp-exactis.tf` manages five empty Secret Manager shells in
`jonnyoc-exactis` with zero `secret_version` resources in state: three app
secrets accessed only by `exactis-runtime` (`session-password`,
`app-password-hash`, `house-price-region`) and two R2 backup credentials
accessed only by `exactis-backup` (`r2-backup-access-key-id`,
`r2-backup-secret-access-key`).

**No trailing newline.** `SESSION_PASSWORD` and `HOUSE_PRICE_REGION` are read
verbatim without `.trim()`, so always strip newlines when adding a version
(`printf '%s' "$VALUE" | gcloud secrets versions add … --data-file=-`).

**Rotating app secrets (`session-password`, `app-password-hash`,
`house-price-region`).** Cloud Run resolves `:latest` Secret Manager env vars
only on container start, so adding a version does nothing until a new revision
starts — and an idle previous revision can still accept cookies signed under
the old `SESSION_PASSWORD`. Follow this sequence without skipping step 5:

1. Add the new secret version with no trailing newline:

   ```bash
   printf '%s' "$NEW_VALUE" | gcloud secrets versions add <NAME> \
     --project=jonnyoc-exactis --data-file=-
   ```

2. Record the revision currently serving:

   ```bash
   OLD_REV=$(gcloud run services describe exactis \
     --region=europe-north2 --project=jonnyoc-exactis \
     --format='value(status.latestReadyRevisionName)')
   ```

3. Force a new revision with 100% traffic on latest — never `--set-secrets` for
   a single secret, which strips the other mounted secrets (`--update-labels`
   is ignored by OpenTofu so drift checks stay clean):

   ```bash
   gcloud run services update exactis \
     --region=europe-north2 --project=jonnyoc-exactis \
     --update-labels="rotated-at=$(date -u +%Y%m%d%H%M%S)" \
     --to-latest --quiet
   ```

4. Verify 100% of traffic sits on the new revision and (for `session-password`)
   an old session cookie redirects to `/login`.
5. Delete the old revision immediately and destroy the superseded secret
   version:

   ```bash
   gcloud run revisions delete "$OLD_REV" \
     --region=europe-north2 --project=jonnyoc-exactis --quiet
   gcloud secrets versions destroy <OLD_VER> \
     --secret=<NAME> --project=jonnyoc-exactis --quiet
   ```

**R2 (`librarium`) write vs read-only token split.** `librarium` is
decoupled from `reclusiam` and uses two distinct bucket-scoped R2 API tokens
(under R2 → Manage API tokens), neither able to touch `reclusiam`:

- **Object Read & Write** scoped strictly to `librarium` — stored only in
  GCP Secret Manager (`r2-backup-access-key-id` and
  `r2-backup-secret-access-key`), readable only by `exactis-backup` SA, never in
  `vault.yml` or on any homelab host. Rotate by minting a replacement token,
  adding both new Secret Manager versions (no trailing newline), running
  `gcloud run jobs execute exactis-backup --region=europe-north2 --project=jonnyoc-exactis --wait`
  (Cloud Run Jobs resolve `:latest` per execution) and confirming the archive
  lands in R2, then destroying the old Secret Manager versions and revoking the
  old R2 token.
- **Object Read only** scoped strictly to `librarium` — held in `vault.yml` as
  `r2_librarium_readonly_access_key_id` and
  `r2_librarium_readonly_secret_access_key`, used by `auspex`'s `r2_mirror` probe
  and `scholam`'s `r2_pull` mirror. It cannot write or delete objects in
  `librarium`. Rotate by the standard vault procedure (`PLAY=auspex` and
  `PLAY=scholam`), verify with `sudo systemctl start r2-mirror.service` on
  `auspex` and `sudo systemctl start r2-pull.service` on `scholam`, and revoke
  the old token.

**`age` backup encryption keypair.** The `exactis-backup` Cloud Run Job carries
only the non-secret public key (`AGE_RECIPIENT` in `terraform/gcp-exactis.tf`);
the private key lives only in the password manager (never in GCP, git, or
`vault.yml`). To rotate:

1. Generate a fresh keypair (`age-keygen`) in `tmpfs` and save the new private
   key in the password manager **alongside** the old one (retaining the old key
   to decrypt historical archives).
2. Update `AGE_RECIPIENT` in `terraform/gcp-exactis.tf`, apply, trigger
   `gcloud run jobs execute exactis-backup --region=europe-north2 --project=jonnyoc-exactis --wait`,
   and confirm the fresh archive decrypts with the new private key.
3. Keep the old private key until archives encrypted to it age out of R2
   `librarium` and `scholam-home-backup` / `port-wander` / `reclusiam` — or, on
   private-key exposure, purge old archives once a fresh export under the new
   key is verified.

## Out-of-band secrets

Secrets that are not in the vault:

- **Hetzner storage box SSH credential** — held by DSM Hyper Backup on the NAS; nothing in this repo reads it. Rotate in the Hetzner Console and in all three Hyper Backup tasks together — the credential is stored per task, and a missed one fails at its next weekly run (`OffsiteMirrorTaskFailed`, not the 8-day overdue warning). Losing it with the NAS costs a sub-account password reset, not the off-site copy; the `disaster-recovery.md` prerequisite is the Hetzner Console login for the storage box project, which is what buys that back.

- **`/etc/offsite-mirror/id_ed25519`** (auspex) — the NAS probes' shared SSH identity, minted by the `offsite_mirror` role and authorised on the `jonny` DSM account with `restrict,command="/usr/local/bin/nas-probe.sh"` (root-owned script outside `~jonny`). Both timers authenticate with `StrictHostKeyChecking=yes` against the pre-seeded `/etc/offsite-mirror/known_hosts` and send only a fixed dispatch token (`offsite` or `raid`) to `nas-probe.sh`, which outputs the filtered Hyper Backup task metadata or `/proc/mdstat` and nothing else — no interactive shell, forwarding, or arbitrary command execution. Rotate by deleting both halves on `auspex` and re-applying (the `creates:` guard mints a fresh pair), then replacing the key in `~jonny/.ssh/authorized_keys` on the NAS while preserving the `restrict,command="/usr/local/bin/nas-probe.sh"` prefix; DSM is not managed from here, so that half is by hand. Order does not matter much here because both probes fail closed: until the new key is trusted `nas_raid_success` and `offsite_mirror_success` read 0, raising `NasRaidProbeFailed` after 90m and `OffsiteMirrorProbeFailed` after 25h.

- **`/etc/arbites/ssh/id_arbites`** — the reconcile timer's own SSH identity, distinct from the operator's key so either rotates alone (it cannot be vaulted: the reconciler needs it to reach the fleet). Rotation is fleet-wide, and the public half is declared, not placed by hand: add the new key to `common_ansible_authorized_keys` in `inventory/group_vars/all/authorized_keys.yml` and apply, re-seed the private half via the arbites bootstrap, then confirm a reconcile. Order matters — authorise before switching, or the first host the timer reaches refuses it. **Removing the old key is the same edit:** both declared lists are exclusive, so dropping the entry and applying strips the key from every host, with nothing to delete by hand. That cuts both ways — the old key stops working the moment the converge lands, so do not drop it until the replacement is seeded and a reconcile has been confirmed on the new one. Three first-boot seeds carry it too — `bootstrap/host.sh`, `bootstrap/rogue-trader.bu` and `bootstrap/auspex-user-data.yaml` (where it is unlabelled, so grepping for the comment misses it) — and each needs the same commit; `host.sh` is read from `main`, so the rotation has to be merged before the next rebuild. Skip them and a rebuilt host comes back trusting the retired key and unknown to the timer until a converge strips it. See the role's README.

- **The operator's fleet SSH key** (`~jonny/.ssh/id_ed25519` on scholam) — restore it from the password manager or `scholam-home-backup` on a rebuild, since nothing connects without it (`disaster-recovery.md` scholam step 4). What an operator-run play connects as, and registered with Hetzner Cloud as `rogue-trader-key`. Since arbites took its own identity no timer holds it — but it is still not interactive-only: `claude-remote-control.service` and `antigravity-cli-daemon.service` run as this user with no `SSH_AUTH_SOCK`, and the `unattended-author` pipeline applies through the same path, so **a passphrase breaks all three** and an agent loaded in a terminal does not reach a lingering user unit. Leave it bare unless you are prepared to wire an agent into those units and unlock it at each boot. Rotating it reaches further than the arbites key: it sits in **both** lists in `inventory/group_vars/all/authorized_keys.yml`, and all three of `bootstrap/host.sh`, `bootstrap/rogue-trader.bu` and `bootstrap/auspex-user-data.yaml` seed it at first boot — skip those and a rebuilt host comes back trusting the retired key until a converge strips it, which for auspex is the documented recovery path rather than a remote case.
- **dev workstation claude.ai OAuth token** (`~/.claude/.credentials.json`, under `claudeAiOauth`; the same file holds the MCP server tokens) — rotate by re-running `claude` and `/login` as the dev user; it is a session token, not a vault secret. `~/.claude.json` beside it holds only account metadata and per-project trust — that is the file the `dev` role rewrites under `no_log`, and it carries no token.
- **`CLAUDE_OAUTH_TOKEN`** (repo secret) — the subscription token the `claude review` workflow authenticates with. A distinct credential from the one above, and expiring: when it lapses the `review` job goes red on the next labelled major. Rotate with `claude setup-token`, then `gh secret set CLAUDE_OAUTH_TOKEN`.

- **`AUTOFIX_APP_KEY`** (repo secret) — the GitHub App private key the go.sum autofix mints a short-lived `contents: write` token from, so its amend re-triggers `site-gate`. `AUTOFIX_APP_ID` beside it is public App metadata, not a credential. An App holds up to 25 private keys at once, so the standard order applies: generate the new key in the App's settings, `gh secret set AUTOFIX_APP_KEY`, let one PR prove it, then delete the old key — generating does not revoke. On exposure, suspend or uninstall the App: the workflow's `contents: write` pin binds only tokens it mints, not a holder of the raw key.

- **The two laptop SSH keys** — `jonny@Jonnys-MacBook-Pro.local` and `jonnyoc@corp-mb`, both in `common_authorized_keys` and so both able to open the owner account on scholam, solar and auspex; `bootstrap/auspex-user-data.yaml` seeds both, and the MacBook key is registered at Hetzner Cloud as `jonny-mbp`. A lost or stolen laptop is the likeliest fleet-credential exposure there is. Nothing is minted, so the order is revoke-first: delete the line from the list and apply — the list is exclusive, so that is the revocation. The residues are the auspex seed, since recovery there is a reflash, and the Hetzner registration, which nothing in this repo passes but which is selectable when a server is built by hand in the Console.

- **R2 (`reclusiam`) S3 access key, Admin Read & Write** — the credential the DSM Hyper Backup jobs authenticate to the R2 bucket with, and distinct from the read-only pair `r2_mirror` uses in the table above. Admin rather than object-scoped because Hyper Backup's target wizard lists the account's buckets before it will offer one, which an object-scoped token cannot do. It lives in each Hyper Backup task on the NAS and nowhere else — deliberately not in the vault, as the storage box credential is not: a token that can delete every object in the last-resort copy should not also be reachable through the one password that unlocks every backup. Losing it with the NAS costs minting a replacement in the Cloudflare dashboard, not the copy, and the read-only pair is enough to confirm the copy is still there while you do. Rotate under R2 → Manage API tokens, update every task that holds it, then delete the old token — generating a new one does not revoke the old. It is an S3 key pair, unrelated to the Cloudflare API tokens elsewhere in this document: it reaches this one bucket and nothing else in the account.

- **The Cloudflare WordPress plugin's purge token** (emmasedit.com) — an API token over that one zone with Zone → Cache Purge: Purge and Zone → Zone: Read, held in `wp_options` on rogue-trader as `cloudflare_api_key` (with `cloudflare_api_email` beside it) and nowhere else. Not in the vault, and not `terraform_cloudflare_api_token` reused: it exists so the plugin's "Auto Purge Content On Update" can clear the HTML that `terraform/edge-emmasedit-com.tf`'s `cache_html` rule holds at the edge for two hours, and a leak lets someone empty that cache and read zone metadata, nothing more. Rotate by minting the replacement in the Cloudflare dashboard, pasting it into wp-admin → Settings → Cloudflare after the plugin's own Log out, then deleting the old token — minting does not revoke. The daily database dump carries it into the restic repos, so a restore brings it back and a rotation needs no repo change.

- **The workstation's gcloud ADC** (`~/.config/gcloud/application_default_credentials.json`) — an org-owner refresh token the GCS state backend and the google providers authenticate as for any *local* `tofu` run. Keyless CI covers CI, not this. Revoke first: `gcloud auth application-default revoke`, then `... login` — `revoke` acts on whatever the file holds and deletes it, so after a login it takes out the new token. A plan erroring `invalid_grant` on `google_project.*` while the Cloudflare and Hetzner diff prints above it is a stale login, not a rotation failure.

- **`/etc/arr/recyclarr.env`** (solar) — the API key recyclarr's server demands for its own HTTP API, minted by the `arr` role on first converge rather than vaulted because nothing outside the container reads it. The API port is unproxied but sits on `caddy.network`, so the key is what stops anything else on that network driving a sync or reading the config through it. Rotate by deleting the file and re-applying: the role writes a fresh key and the handler recreates the container. There is no second half to update, and no window to get wrong.
