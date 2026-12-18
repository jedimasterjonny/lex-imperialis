# wordpress

WordPress as rootful podman quadlets — the `wordpress` (Apache/PHP) container,
its `wordpress-db` mariadb database, and a `wordpress-valkey` object cache —
served at its own `wordpress_domains` via a caddy public site block. Core
and uploads persist in the `wordpress-html` volume, the database in
`wordpress-db`; each container self-heals via a healthcheck.

`wordpress_timezone` renders as `TZ=` into both env files. The site's own
timezone is a database option, so it moves log timestamps and mariadb's `NOW()`,
not the times the site displays.

## Database

`wordpress-db` runs the official mariadb image on `wordpress-backend.network`
and creates `wordpress_db_name` and `wordpress_db_user` on first init from
`db.env`, with `MARIADB_ROOT_HOST=localhost` so new initialisations create only
`'root'@'localhost'` (existing installs must drop `'root'@'%'` once
out-of-band). wordpress `Requires`/`After` it, so the database unit starts
first; wordpress reconnects until mariadb accepts connections, so a cold first
boot self-heals. `MARIADB_AUTO_UPGRADE` runs `mariadb-upgrade` when the image is
a newer major than the data dir, so a renovate mariadb bump migrates the system
tables on the next restart with no manual step.

## Database backups

That in-place upgrade can fail — `HealthOnFailure=kill` + `Restart=on-failure`
then restart-loops the database — and `podman_backup`'s only net is a cold raw
`/var/lib/mysql` copy a newer engine may refuse to mount. So
`wordpress-db-dump.timer` runs `/usr/local/bin/wp-db-dump` daily: a `mariadb-dump
--single-transaction --databases` of `wordpress_db_name`, authenticating as
`wordpress_db_user` from `app.env`, into the `wordpress-db-dump`
volume — never the docroot — which `podman_backup`'s restic sweep then captures
alongside the raw datadir. The dump is engine-portable SQL;
`docs/disaster-recovery.md` covers loading it to recover from a broken upgrade.
Run `wp-db-dump` by hand to dump on demand.

An `ExecStopPost` hook on the service writes each run's outcome to
`wordpress_textfile_dir/wordpress-db-dump.prom` — `wordpress_db_dump_success`
(1/0, from systemd's `$SERVICE_RESULT`) and
`wordpress_db_dump_last_run_timestamp_seconds`. node_exporter scrapes that file (its
`node_exporter_textfile_directory` must match), and the `prometheus` role's
`WordpressDbDumpFailed` / `WordpressDbDumpOverdue` rules turn a failed or stale DR
dump into an alert — without it the wrapper's keep-the-last-good-dump-on-failure
behaviour hides a broken dump until the disaster it exists to cover.

## Update alerting

`wordpress-update-check.timer` runs `/usr/local/sbin/wp-update-check.sh` every six
hours: through the `wp` wrapper it counts the pending core, plugin, theme, and
translation updates — translations summed across the core, plugin, and theme
language scopes, matching wp-admin's Updates screen — and writes them to
`wordpress_textfile_dir/wordpress-updates.prom` as
`wordpress_updates_available{type="core|plugins|themes|translations"}`, alongside
`wordpress_update_check_success` (1/0) and
`wordpress_update_check_last_run_timestamp_seconds`. A failed check still publishes:
success flips to 0 and the last-good counts carry forward, so a transient wp-cli or
wordpress.org blip neither masks a pending update nor resets its alert window.
Before publishing a failure it retries once, `wordpress_update_check_retry_delay`
(90s) later: the check's own cache refresh lets Jetpack Sync report a pending
plugin update, WordPress.com pushes it over XML-RPC within seconds, and a later
query in the same run loads the plugin mid-swap and fatals. A failure that
persists fails the retry too and publishes 0.
node_exporter scrapes the file (its `node_exporter_textfile_directory` must match),
and the `prometheus` role's `WordpressUpdateAvailable` rule alerts per type once an
update has been pending for a day — long enough for WordPress's own minor-core
auto-updates to clear first. `WordpressUpdateCheckFailed` /
`WordpressUpdateCheckOverdue` cover a check that errored or stopped running, so a
broken checker can't mask a real pending update. The role only reports updates;
apply them with `wp core update`, `wp plugin update` (and so on) or through wp-admin.

## Critical CSS alerting

`wordpress-boost.timer` runs `/usr/local/sbin/wp-boost.sh` every six
hours — offset 20 minutes from the update check so the two `wp` containers don't
start on the same tick — reading Jetpack Boost's `critical_css_state`, its
`critical_css_suggest_regenerate` flag and the stored `jb_store_css` posts into
`wordpress_textfile_dir/wordpress-boost.prom` as `wordpress_boost_installed`,
`wordpress_boost_critical_css_generated`,
`wordpress_boost_critical_css_updated_timestamp_seconds`,
`wordpress_boost_critical_css_providers{status="success|error"}`,
`wordpress_boost_critical_css_stored_bytes` and
`wordpress_boost_critical_css_regenerate_suggested` — Boost's own regenerate
flag, set on a plugin toggle, theme switch or page save and cleared by a
regeneration — alongside the usual
`wordpress_boost_success` / `_last_run_timestamp_seconds` pair. A failed
check carries the last-good values forward, as the update check does.

Boost's free tier generates critical CSS in the browser, so nothing on the host
can regenerate it: the role reports, and `WordpressBoostCriticalCssMissing` /
`WordpressBoostCriticalCssStale` clear when the operator regenerates from the
Boost admin page. Both cover a state `status` alone hides — a plugin update
resets it while the previously stored CSS is still served, and it reads
`generated` even when individual providers failed. The error count is published
without a rule: a provider whose pages carry no external stylesheet fails every
run. The role does not manage the plugin, so `wordpress_boost_installed` is 0 on
a WordPress host without Boost and `WordpressBoostCriticalCssMissing` gates on
it; `WordpressBoostCriticalCssStale` gates on
`wordpress_boost_critical_css_generated` instead, so a never-generated install
raises one alert rather than two. `WordpressBoostCriticalCssRegenerateSuggested`
relays Boost's own regenerate flag once it has stood a week: the two rules
above can't see it, since the state stays `generated` and the timestamp recent,
and a page save alone sets it, so anything shorter would fire on every content
edit. `WordpressBoostFailed` /
`WordpressBoostOverdue` cover the check itself — the script always exits 0, so
the overdue rule is what catches a stopped timer or a deleted script.

## Secrets

`wordpress_db_password` and `wordpress_db_root_password` are vault-sourced and
rendered into two `0600`, `no_log` files under `/etc/wordpress`: `db.env` carries
every `MARIADB_*` value (root password included) and is read only by the
`wordpress-db` quadlet, while `app.env` carries the `WORDPRESS_DB_*` creds the web
container, the `wp` cli, and the dump authenticate with.
Both are read via `EnvironmentFile=`/`--env-file`, so no password reaches a
world-readable unit file, and the split keeps `MARIADB_ROOT_PASSWORD` out of the
web container's environment — a webshell there can't read it. Left empty, the
stack stays uninitialised. MariaDB sets the passwords only on first init —
rotating one means an in-container `ALTER USER` or resetting the `wordpress-db`
volume.

`wordpress_valkey_password` is optional and vault-sourced; leaving it empty keeps
Valkey unauthenticated for the keyless default and removes
`/etc/wordpress/valkey.acl` and `/etc/wordpress/valkey.env`. When set, the role
renders both with `no_log`: `valkey.acl` (`0600`, `999:1000`, matching the
image's `valkey` user) mounted at `/etc/valkey/users.acl:ro,Z`, and `valkey.env`
(`0600`, `root:root`) carrying `VALKEYCLI_AUTH` for the healthcheck and exec
probes. `app.env` also sets `WORDPRESS_VALKEY_PASSWORD` so WordPress reads
`WP_REDIS_PASSWORD` from the environment rather than from disk.

## Object cache

`wordpress-valkey` runs valkey on `wordpress-backend.network` as a pure object
cache — memory capped at `wordpress_valkey_maxmemory` with LRU eviction, no
volume, no persistence. When `wordpress_valkey_password` is set, the ACL
authenticates the `default` user and drops dangerous, admin, and scripting
commands while keeping `INFO` and `FLUSHDB`
(`+@all -@dangerous -@admin -@scripting +info +flushdb`). The role pre-wires
`WP_REDIS_HOST`/`WP_REDIS_PORT`/`WP_REDIS_GRACEFUL` (and, when authenticated,
`WP_REDIS_DISABLE_GROUP_FLUSH` so `redis-cache` avoids Lua `EVAL` group flushes
plus the `WP_REDIS_PASSWORD` env lookup) into `WORDPRESS_CONFIG_EXTRA`, so on a
fresh install the only manual step is installing and enabling the Redis Object
Cache plugin (via `wp`, below, or wp-admin). Without graceful the drop-in
`wp_die()`s on an unreachable cache; with it wordpress only `Wants` the cache
and an outage costs speed, not the site.

Those other constants only land on a fresh, role-generated config — a migrated
install keeps its own. Set `WP_REDIS_GRACEFUL` there
(`wp config set WP_REDIS_GRACEFUL true --raw`) before repointing `WP_REDIS_HOST`.
When `wordpress_valkey_password` is set and an existing `wp-config.php` does not
reference `WORDPRESS_CONFIG_EXTRA` or the corresponding constant, the role
inserts the `env`-backed `WP_REDIS_PASSWORD` (never a plaintext password) and
`WP_REDIS_DISABLE_GROUP_FLUSH` definitions before `wp-settings.php`.
`wp redis status` shows the connection; nothing alerts on a silent fallback.

## Scheduled tasks

`DISABLE_WP_CRON` takes wp-cron off visitor page-loads; a `wordpress-cron.timer`
runs `wp cron event run --due-now` every 5 minutes instead, so scheduled tasks
fire on a fixed cadence regardless of traffic. On a migrated install set it in
wp-config directly (`wp config set DISABLE_WP_CRON true --raw`) — the bundled
constant only lands on a fresh, role-generated config.

An `ExecStopPost` hook on the service writes each run's outcome to
`wordpress_textfile_dir/wordpress-cron.prom` — `wordpress_cron_success` (1/0, from
systemd's `$SERVICE_RESULT`) and `wordpress_cron_last_run_timestamp_seconds`.
node_exporter scrapes that file (its `node_exporter_textfile_directory` must
match), and the `prometheus` role's `WordpressCronFailed` / `WordpressCronOverdue`
rules alert on a run that hard-failed or a timer that has stopped firing — so a
silently stalled cron surfaces instead of scheduled posts and tasks quietly
ceasing.

## Behind Caddy

Caddy forwards plain HTTP to `wordpress:80`, terminating TLS at the edge when
`wordpress_tls` is set. The official image already trusts `X-Forwarded-Proto`,
so WordPress detects HTTPS behind the proxy and stops emitting `http://` URLs. The role writes a
`sites-public/wordpress.caddy` block routing every name in `wordpress_domains`;
with `wordpress_tls` (default) the caddy global `acme_dns` certifies them via
DNS-01. The block sets deferred `X-Content-Type-Options: nosniff`,
`X-Frame-Options: SAMEORIGIN`,
`Content-Security-Policy: frame-ancestors 'self'`, `Referrer-Policy`, and
`Permissions-Policy` headers (deferred so Caddy replaces headers WordPress
itself emits on `wp-login.php` and `wp-admin/` rather than duplicating them),
strips the upstream `X-Powered-By` and `Server` headers, caps
`request_body` at `68MiB`, and on the TLS vhost adds a one-year
`Strict-Transport-Security` header with `includeSubDomains; preload`. Static assets (matched by extension) carry a one-year
immutable `Cache-Control`; `readme.html` and `license.txt` 404 so they can't
leak the core version. A read-only must-use plugin
(`files/wordpress-hardening.php`, mounted at `wp-content/mu-plugins/`) sets
`DISALLOW_FILE_EDIT` and denies `edit_files`/`edit_plugins`/`edit_themes` via
`map_meta_cap` (covering migrated `wp-config.php` installs too), drops the
generator meta and feed `<generator>` elements, narrows the user-disclosure
surface — denying anonymous `/wp-json/wp/v2/users` enumeration, dropping the
users sitemap provider, stripping `author_name`/`author_url` from oEmbed
responses, and redirecting `?author=N` and the `/author/<slug>/` archives home
before they leak a login slug — and neuters XML-RPC pingback (stripping its
methods and `X-Pingback` header) and `system.multicall` (subclassing
`wp_xmlrpc_server` via `wp_xmlrpc_server_class`, since
`IXR_Server::setCallbacks()` adds `system.multicall` after `xmlrpc_methods`
runs; XML-RPC itself stays on for Jetpack). It also pins Jetpack
Boost's concatenated CSS/JS to Boost's static cache: behind Cloudflare the
plugin's loopback 404 tester never reaches the origin, and every Boost update
deletes the option a hand fix left set, so without the
`jetpack_boost_minify_use_static_cache_urls` filter the bundles silently fall
back to PHP delivery at `/_jb_static/`. Point DNS for each name at the host.

`wordpress_origin_pull` adds Cloudflare's zone-level Authenticated Origin Pulls
to the block: `client_auth` in `require_and_verify` mode against Cloudflare's
published global origin pull CA (`files/`, deployed to
`/etc/caddy/cloudflare-origin-pull-ca.pem`, expires 2029-11-01). Because that CA
is shared across all Cloudflare accounts rather than exclusive to one zone, it
acts as defence-in-depth alongside an IP-range origin firewall (tenant-exclusive
origin auth would require per-hostname AOP with a custom CA), while configuring
`client_auth` also makes Caddy enforce SNI/Host agreement and reject
mismatched-SNI requests from foreign zones. It needs `wordpress_tls` — asserted,
because caddy will not parse TLS policies on an `http://` site and an unparsable
Caddyfile crash-loops every site on the host — and the zone's `tls_client_auth`
setting live first: on here while the edge still sends no certificate takes the
site down, 520 on every request.

## wp-cli

`/usr/local/bin/wp` runs the official `wordpress:cli` image against the live
stack — the web container's volumes, the database credentials, and the network —
so `wp <command>` manages the site. Rootful podman, so run it as root. Turn on
the object cache with:

```bash
wp plugin install redis-cache --activate
wp redis enable
```

## Hardening

`wordpress-backend.network` (`Internal=true`, `10.89.1.0/24`) isolates
`wordpress-db` and `wordpress-valkey` with no external routing and no attachment
to `caddy.network`. `wordpress` is dual-homed on `caddy.network` (reverse proxy
and outbound internet) and `wordpress-backend.network`.

Each container runs `NoNewPrivileges` and drops every capability, adding back
only what its image needs: `wordpress-db` keeps `CHOWN`/`DAC_OVERRIDE` (datadir
ownership) and `SETUID`/`SETGID` (the entrypoint's drop to the mysql user);
`wordpress` also keeps `FOWNER` (unpacking core) and `NET_BIND_SERVICE` (apache
on `:80`); `wordpress-valkey` starts as the `valkey` user and keeps none. A
renovate image bump that needs a new capability surfaces as a failed healthcheck.

`wordpress-valkey` runs with `ReadOnly=true` and a `noexec,nosuid,nodev` tmpfs
on `/tmp`. `wordpress` runs with `ReadOnly=true` and `noexec,nosuid,nodev` tmpfs
mounts on `/tmp`, `/run/apache2`, and `/var/lock/apache2`; `wordpress-html`
remains writable and `DISALLOW_FILE_MODS` stays unset. `wordpress-db` retains a
writable root filesystem.

Each quadlet disables core dumps (`Ulimit=core=0`) and caps resources:
`wordpress` and `wordpress-db` at `PidsLimit=128`, `MemoryMax=1G`, and
`CPUQuota=200%`; `wordpress-valkey` at `PidsLimit=64`, `MemoryMax=512M`
(headroom above the `256mb` `wordpress_valkey_maxmemory` default so LRU evicts
before the cgroup OOM-kills it), and `CPUQuota=100%`.

`files/99-hardening.ini` mounts at
`/usr/local/etc/php/conf.d/99-hardening.ini:ro,Z` (web container only; `wp`
mounts `wordpress-html` and the mu-plugin explicitly rather than via
`--volumes-from`) to harden PHP runtime settings (disabling `expose_php`,
`allow_url_include`, `display_errors`, and shell/process execution functions
including `proc_open`, capping `upload_max_filesize` at `64M` and
`post_max_size` at `68M`, and enforcing `HttpOnly`, `Secure`, and
`SameSite=Lax` session cookies).

Three apache drop-ins (`files/uploads-no-exec.conf`,
`files/wp-includes-no-exec.conf`, and `files/wp-content-cache-no-exec.conf`,
mounted `:ro,Z` into `conf-enabled/`) disable PHP execution with
`AllowOverride None` and deny `.php`, `.PHP`, `.phtml`, and `.phar` (403) under
`wp-content/uploads`, `wp-includes`, `wp-content/cache`,
`wp-content/boost-cache`, and `wp-content/upgrade`, while keeping static assets
served and `wp-content/uploads` writable. Enforced in apache, not only the caddy
edge, so an attacker `.htaccess` `AddType` cannot slip a `.png` webshell past an
edge rule.

The caddy block 404s sensitive dotfiles and the rest of what core only
includes — `/wp-config.php*`, `/wp-load.php*`, `/.env*`, `/.git`, `/.git/*`,
`/.htaccess*`, `wp-settings.php`, `wp-admin/includes/`, the `wp-content` cache
drop-ins — along with `wp-config-sample.php`, the installer, `wp-cron.php`
(replaced by `wordpress-cron.timer`), `wp-content/debug.log`, and the Apache
`PATH_INFO` forms of `wp-login.php` and `xmlrpc.php` (`/file.php/*`), so
scanners can no longer run include-only files out of context into a 500 or slip
past exact-path rules. Install a fresh site with `wp core install`, not the web
installer.

Both `/usr/local/bin/wp` and `/usr/local/bin/wp-db-dump` run ephemeral containers
with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit=128`,
and `--memory=512m`. `wp` attaches to both `caddy` and `wordpress-backend`;
`wp-db-dump` attaches only to `wordpress-backend`, runs as `--user 999:999`, and
mounts `wordpress-db-dump:/dump:U`.

## Deploy

Wire it after `podman` and `caddy`. Set `wordpress_domains` to the public names,
the DB passwords (and `wordpress_valkey_password`) in the vault, and — for TLS (`wordpress_tls`, the default) —
caddy's `caddy_cloudflare_api_token` scoped to that zone; set
`wordpress_tls: false` for plain HTTP instead. Behind Cloudflare, turn the
zone's `tls_client_auth` setting on — not the similarly named per-hostname
`origin_tls_client_auth` enablement, which sends no certificate — and only then
set `wordpress_origin_pull`.

```yaml
roles:
  - common
  - sshd
  - firewalld
  - podman
  - caddy
  - wordpress
```
