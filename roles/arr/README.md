# arr

Media automation stack as rootful podman quadlets. Each webui is proxied at
`<app>.<arr_domain>` via the caddy snippet contract (`plex` sits on its own
isolated `plex.network` with `32400/tcp` published and is proxied via
`host.containers.internal:32400`). Config lives in per-app named volumes; media
lives under `arr_data_root` as `media/<type>` libraries beside a
sibling `downloads`. `arr_enabled` picks which apps a host runs (default: all),
so the stack can come up one container at a time; dropping an app stops its
container and removes the generated unit. A netns joiner needs its owner enabled
too (the role asserts this). Unit changes bounce only the apps they touch.

## Health: probe over the network, exec only to restart

The rule and its rationale are in `roles/CLAUDE.md`. Applied here: monitoring is the
blackbox probe (`prometheus_probe_targets`), raising `ProbeDown`. A healthcheck
exists only to restart a wedged container, so an app that must never be auto-killed
carries none at all — the two columns below are not independent.

| app | monitored by | healthcheck (⇒ restarts) |
| --- | --- | --- |
| radarr, sonarr, lidarr, prowlarr | probe of `/ping` via caddy | yes |
| transmission | probe via caddy, `http_2xx_or_401` (the RPC is auth-walled) | yes |
| flaresolverr | **nothing** — no port, no vhost, unreachable off the host | yes |
| wireguard | `WireguardTunnelDown`, off the restart cycle its healthcheck drives | yes |
| beets | probe via caddy | **none** — never kill a running import |
| plex | probe of `:32400/identity` (published on host; also proxied via caddy) | **none** — never kill a running transcode |
| tautulli | probe of `/status` via caddy | yes |
| recyclarr | nothing — its `/livez` is unprobed; `QuadletNotRunning` catches a server that will not start | none |

transmission is the one restarting app with state to lose: a `SIGKILL` forces a
re-verify of active torrents. The kill only fires after ~15m of a dead RPC, by which
point that costs less than staying wedged. A plain stop must not kill it either: its
finish script waits for the daemon to flush after `transmission-remote --exit`, and
s6 would `SIGKILL` that wait at 5 s, so the role mounts a `timeout-finish` of
`arr_transmission_stop_grace_ms` into the service dir. That grace holds only if
podman waits for it — its own default `SIGKILL`s the container 10 s after
`SIGTERM` — so the unit sets `StopTimeout=` to `arr_transmission_stop_timeout`,
past the grace and under systemd's 90 s.

## Apps

- **radarr / sonarr / lidarr** — the importers; mount the whole data tree,
  so imports hardlink from `downloads` into the libraries on one
  filesystem; netns-confined to the tunnel (below).
- **prowlarr** — indexer management; talks only to the other apps' APIs,
  no media mount; netns-confined to the tunnel (below).
- **flaresolverr** — Cloudflare-challenge solver for prowlarr; a
  headless-browser proxy with no media mount and, being an unauthenticated
  URL-fetcher, no proxy snippet. Netns-confined to the tunnel like the apps it
  serves (below) and bound to `HOST=127.0.0.1`, with the wireguard kill-switch
  `input` chain default-drop and omitting TCP `8191` as defence in depth, so
  prowlarr reaches it on localhost while nothing on `caddy.network` or `wg0`
  can, and its own fetches ride the VPN.
- **beets** — mounts the whole tree (`data: root`) to catalog the music
  library and screen `downloads` into staging for lidarr to import.
- **plex** — runs on an isolated Podman bridge (`plex.network`,
  `arr_plex_network_subnet`, `Options=isolate=strict`) publishing only
  `32400:32400/tcp` and proxied at `plex.<arr_domain>` via
  `host.containers.internal:32400`; optional `arr_plex_advertise_ip` sets
  `ADVERTISE_IP` so PMS advertises the host's LAN/proxy URL rather than its
  bridge IP. Pins `VERSION=docker`, mounts the libraries `:ro,noexec,nosuid,nodev`
  at their native flat paths (`/movies`, `/tv`, `/music`) to match its restored
  database, passes `/dev/dri/renderD128` through for hardware transcoding, caps
  resources (`MemoryMax=6G`, `CPUQuota=300%`, `PidsLimit=512`, `Ulimit=core=0`),
  and transcodes into the `plex-transcode` volume, which solar's play excludes
  from `podman_backup`.
- **tautulli** — Plex activity and history; talks only to plex, over the LAN
  at the host's `:32400`. Runs as UID `3011` (avoiding `homepage_uid: 3010`;
  LSIO chowns `/config` on restart). No media mount, and not on the tunnel. Two
  runtime settings it owns, neither codified: the Plex connection, and **Enable
  API** under Settings → Web Interface, which its setup wizard leaves off. With
  the API off `/api/v2` answers 404 and homepage's widget reads as an API error,
  while `/status` — unauthenticated, and what the probe watches — stays green.
- **recyclarr** — TRaSH-guides sync over the importers' APIs; no media
  mount, no webui. Runs with a read-only root filesystem (`ReadOnly=true`) and a
  `/tmp:rw,noexec,nosuid,nodev` tmpfs. Its config is repo-rendered (see
  **Recyclarr config**); the importer API keys it talks to are repo-owned (see
  **API keys**).
- **transmission** — mounts `downloads` only, keeping the libraries out of
  the torrent client's reach; netns-confined to the tunnel (below).
- **wireguard** — owns the tunnel netns; no media.

## Least privilege

Every app runs as its own host uid. The importers, beets, transmission and
plex carry the shared `arr` group; the rest get a per-app group. The harder
boundary is the mount — a container can't reach what it never mounts. lscr.io
images drop their service to `PUID`/`PGID`; recyclarr runs under quadlet
`User=`. flaresolverr keeps the image's own non-root user with no host account —
it patches its bundled chromedriver in place under `/app`, writable only to that
user, and mounts nothing on the host.

Every container also drops all capabilities and sets `NoNewPrivileges=true`, then
adds back only its minimum. The lscr.io s6 images keep `CHOWN`, `SETGID` and
`SETUID` to chown `/config` and drop to `PUID`/`PGID`, plus `KILL` so the root s6
supervisor can still signal that dropped service on shutdown (without it a stop
hangs to the timeout, then a hard kill); beets, transmission and plex also add
`DAC_OVERRIDE` because their init writes into the already-chowned `/config` as
root. wireguard runs its service as root, so it needs no `KILL`, and adds
`NET_ADMIN` for the tunnel. flaresolverr and recyclarr run as a non-root user and
add nothing back. Molecule asserts each set — `EffectiveCaps` for the lscr.io
images (root at the container level), `BoundingCaps` for the non-root-user
flaresolverr and recyclarr where `EffectiveCaps` is always empty — so widening
the caps or dropping `NoNewPrivileges` fails CI.

Every app also carries explicit `PidsLimit`, `Ulimit=core=0`, `MemoryMax` and
`CPUQuota` limits (with `recyclarr` adding `ReadOnly=true` and a hardened `/tmp`
tmpfs); molecule asserts each against the running container and unit.

Data dirs are setgid `2775`, each owned by the app that fills it; with
`UMASK=002` files land group-writable, so the rw apps co-write and
hardlink across each other's output. plex's membership is read-only —
`:ro,noexec,nosuid,nodev` mounts enforce it.

## Music library catalog

A `beets-library.timer` runs `beets-library.sh` daily (`arr_beets_library_oncalendar`):
an incremental `beet import -A` then `beet update` over `arr_beets_music_dir`, so
the standing catalog (`/config/musiclibrary.blb` in the beets volume) tracks what
lidarr adds. Catalog only — `import -A` adds albums as-is, `plugins: []` disables
the image config's write-capable hooks, and write/copy/move are off, so no media
file is ever touched. Import runs before update so a transient `update` failure
can't block new additions.

The catalog config renders to `arr_beets_config_dir` on the host and bind-mounts
read-only into beets at `/config/managed`; the script `podman exec`s into the
running container so every path is `/data/...`. It skips cleanly when beets is
down, or up but its init has not yet remapped `abc` from the image's placeholder
uid (so a boot-time catch-up can't fail the unit), and when beets stops or
restarts under it mid-run — a container bump landing on the tick, a backup
stopping it — since the next run redoes what was cut short; the pipeline's
script does the same. The oneshot is ordered `After=beets.service` with `TimeoutStartSec=1h`, and the
timer is `Persistent=true`. The container's own
`beet web` UI keeps using its default `/config` config, untouched.

## Music pipeline

beets screens each completed music download before lidarr imports it, so a
no-match album never reaches the library. lidarr owns acquisition and the final
import; beets owns the tags, lidarr owns the filenames and folder layout
(`renameTracks` ON). beets tags a **copy**, not the download, so the torrent keeps
seeding the original. The screening beets is a stateless tagger — it keeps no library
(the wrapper hands `beet import` a throwaway scratch DB under `/tmp`, discarded each
run); the only standing beets DB is Stage A's catalog (`/config/musiclibrary.blb`).

`beets-pipeline.timer` runs `beets-pipeline.sh` every
`arr_beets_pipeline_oncalendar` (10 min; `TimeoutStartSec=30min`) in two phases
split across the container boundary:

1. **Screen each download once (in-container).** `beets-pipeline-inner.sh`
   (POSIX `sh`, `/data/...` paths, fed over `podman exec -i` with no lidarr
   credentials) walks each *settled* album folder under `arr_beets_download_dir`
   (untouched for `arr_beets_stable_minutes`, skipping symlinks), copies it with
   `cp -RP --` to `arr_beets_staging_dir`, and runs `beet import` on the copy. A
   match is left staged for phase 2; a no-match copy goes to
   `arr_beets_quarantine_dir`. A `/config/pipeline/screened` marker (kept while
   the download is on disk) stops re-screening; the download itself is never
   touched. The phase is skipped when MusicBrainz is unreachable or 5xx, so an
   outage can't mass-quarantine matchable albums. Loose single files (not in a
   folder) aren't screened — handle by hand.
2. **Drive staged copies into lidarr (on host, `/data` ops in-container).**
   `beets-pipeline.sh` (using `arr_beets_pipeline_packages`: `curl` and `jq`)
   keeps the lidarr HTTP calls and poke counters on the host while delegating
   every `/data` listing, audio check, removal, and move to `lidarr-rejected`
   back into `beets` via `beets-pipeline-inner.sh` (`--user abc`, `umask 002`,
   no lidarr credentials, validated single-segment basenames), so host root
   never touches `arr_data_root`. It sends container paths (`/data/...`) in
   `DownloadedAlbumsScan` (`importMode: Move`), so lidarr moves the copy into
   the library, renaming and organising it. When `arr_beets_lidarr_url` begins
   with `http://lidarr:`, the wrapper resolves `wireguard`'s `caddy.network` IP
   via `podman inspect` (lidarr shares `wireguard`'s netns, and the kill-switch
   permits bridge-subnet TCP `8686`), re-resolving after transient failures; any
   other URL is used verbatim. A 2xx is *queued*, not *imported*, so it re-pokes
   until the staged copy has emptied of audio (lidarr moved it out), then drops
   the now-empty dir. A copy lidarr keeps queuing but never imports (unmonitored
   artist, profile mismatch) or 4xx-rejects goes to `<quarantine>/lidarr-rejected`
   after `arr_beets_poke_cap` ticks; a 5xx or unreachable lidarr is transient
   and never counts against the cap. Poke counters live on the host in
   `arr_beets_poke_dir` (`/var/lib/arr-beets-pokes`, `0750 root:root`), outside
   `arr_data_root` so `beets` cannot read or alter them.

The lidarr key is read at runtime from the 0600 `/etc/arr/lidarr.env` the lidarr
container already uses (`EnvironmentFile=-`) and stays on the host: it is passed
to `curl` over stdin via `-H @-` (never on argv) and never passed into
`podman exec`; the non-secret URL is templated into the wrapper. A failed *run* surfaces via node_exporter's
`beets-pipeline.service` unit state; the screening *backlog* does not (a
quarantine-everything run still exits 0), so an `ExecStopPost` hook
(`arr_beets_metric_script`) publishes `beets_pipeline_quarantine_albums` (no-match,
awaiting hand-processing) and `beets_pipeline_lidarr_rejected_albums` (matched but
lidarr refused) as node_exporter textfile gauges (`arr_beets_metric_textfile_dir`)
for the prometheus role to alert on.

### Runtime lidarr invariants (not codified — set via the lidarr API)

The pipeline depends on lidarr settings this role does not manage:

- **Completed-download handling OFF** — beets must screen an album before lidarr
  commits, so lidarr cannot auto-import (ARR-AUDIT §G).
- **`renameTracks` ON** — lidarr renames and organises each `importMode: Move`
  import into `Artist/Album`, so the staged copy leaves staging and lands in the
  library with a consistent layout. With it off, lidarr drops the files flat in the
  artist folder and the wrapper's "did it move?" check still works, but the library
  loses its album structure — so this one is load-bearing for layout.
- **Download client "remove completed" OFF** — keep lidarr from removing the
  torrent; the pipeline never relies on lidarr touching the download.

Codifying these in-app settings is ARR-AUDIT §H (the arr-config layer), out of
scope here.

### Quarantine re-injection

Hand-process a quarantined album in place, then move it into
`arr_beets_staging_dir`; phase 2 finds it there and hands it to lidarr (phase 2 keeps
no state — the import is detected by the copy emptying of audio once lidarr moves it).
Don't move it back under `arr_beets_download_dir`: its screened marker would skip it.

## API keys

The Servarr apps (radarr, sonarr, lidarr, prowlarr) enforce Forms UI auth via
`<APP>__AUTH__METHOD=Forms` and `<APP>__AUTH__REQUIRED=Enabled` in their
units (keeping `/ping` unauthenticated for probes), and take their API key from
the repo, not a self-generated `config.xml` value. `arr_api_keys` (vault-sourced)
renders each app's key to a 0600 `/etc/arr/<app>.env`, which the unit reads as
`<APP>__AUTH__APIKEY` — the key never touches the world-readable unit, and the
env value overrides the config-file key at runtime. An empty key leaves the app
to generate its own, so molecule converges with no vault. Vault replaces the
whole dict; seed it with each app's current key so prowlarr and recyclarr keep
working across the cutover.

Every enabled app gets a file whatever its key holds, and the file carries the
key line only for a key that is set, so clearing a key in the vault empties that
app's file on the next converge rather than leaving the revoked key readable on
disk. Emptied, it is inert: the unit reads it only for a keyed app, and the
beets pipeline, which reads `lidarr.env` whatever the state, takes no line as no
key.

## Recyclarr config

recyclarr's config renders from the repo to `arr_recyclarr_config_dir` and
bind-mounts read-only over its `/config` volume (which keeps the TRaSH-guide
cache and the server's sync state). `configs/movies.yml` (radarr) and
`configs/tv.yml` (sonarr) hold the quality profiles, custom-format scores and the
local deviations (x265 neutral, SDR-no-WEBDL on UHD, DV/HDR10+ boosts);
`secrets.yml` renders the `!secret` API keys from `arr_api_keys`, 0600 and owned
by the recyclarr uid so the container user reads it over the bind; `settings.yml`
carries the sync schedule and pins text logging, which the server otherwise drops
for JSON whenever its console is not a terminal. A `secrets.yml` or
`settings.yml` change restarts recyclarr (single-file binds, so the recreate picks
up the new inode — and the settings are read only at startup); the config edits
ride the directory bind and apply on the next scheduled sync, which the server
itself runs at `arr_recyclarr_cron_schedule`. arbites re-renders it, so the repo
owns recyclarr's config, not the volume.

v9 made recyclarr a server rather than a container cron, which costs three
things. It runs the schedule itself, from `settings.yml` — there is no crontab in
the image any more. It validates every config file before it listens and exits on
any error, so a bad config crash-loops the unit instead of failing one sync. And
it will not start without an API key for its HTTP API; nothing outside the
container calls that API, so the role generates a key into a 0600
`/etc/arr/recyclarr.env` on first converge and leaves it alone thereafter. A sync
by hand is `podman exec recyclarr recyclarr sync` — container arguments no longer
run CLI commands.

## Apps behind WireGuard

The wireguard container owns the network namespace; radarr, sonarr, lidarr,
prowlarr, flaresolverr and transmission each join it via
`Network=container:wireguard` and have no network of their own. Their internet
traffic (indexers, trackers, metadata lookups, torrent peers) rides the tunnel;
local traffic does not.

- **Namespace owner** — wireguard sits on `caddy.network`, carries `NET_ADMIN`
  and `net.ipv4.conf.all.src_valid_mark=1`, and bind-mounts
  `/etc/wireguard/wg0.conf` read-only into wg-quick's conf dir. It advertises a
  `NetworkAlias` for each enabled joiner with a proxied port, computed from the
  `netns:` membership rather than a hand-kept list. That owner membership is
  load-bearing: a joiner has no `caddy.network` interface of its own, so the
  owner's alias is what lets caddy reach each webui; joiners reach each other on
  localhost in the shared netns (so prowlarr reaches flaresolverr, which carries
  no port and so no alias).
- **Routing split** — wg-quick's `suppress_prefixlength 0` policy rule pushes
  only default-route traffic into wg0: each app's internet traffic rides the
  tunnel, while the podman subnet resolves from the main table, so caddy
  proxies every webui at its alias without touching the VPN.
- **Lifecycle** — each joiner is `Requires`/`After`/`PartOf` the wireguard
  service: it starts after the tunnel exists and restarts whenever wireguard
  does. Quadlet's `--sdnotify=conmon` signals ready as soon as `/init` starts,
  ahead of s6 init and `wg-quick`, so `wireguard.service` gates active state on
  `ExecStartPost` (`arr-wireguard-ready`, 30s monotonic bound). It fails hard if
  `table inet killswitch` never loads; once the kill-switch is active, it waits
  within the remaining budget for `1.1.1.1` to route via `wg0`, then warns and
  succeeds if a WAN/DNS outage prevents tunnel bring-up so joiners stay active
  behind the drop-all firewall and recover via `HealthCmd` + `PartOf`.
  `Notify=healthy` cannot replace this because `HealthCmd` fails by design on
  the blackhole config. Config, kill-switch and unit changes all fold into
  `Restart the arr app containers` so simultaneous edits bounce wireguard once;
  PartOf carries every joiner with it, so joiners skip direct restart whenever
  wireguard restarts.
- **Auto-recovery** — wireguard carries a healthcheck (`ping -I wg0`, bound to
  the tunnel so a downed `wg0` cannot fail open over `eth0`);
  sustained failure kills the container so systemd's `Restart=on-failure`
  rebuilds it and PartOf bounces every joiner into the fresh netns. The
  template forces it off when `arr_wireguard_conf` is empty, so the blackhole
  isn't restart-looped. It runs at 90s, tighter than the backstop cadence the
  rest of the stack gets: every app in the stack shares this netns, so a dead
  tunnel takes the whole stack's egress with it, and it is worth paying the exec
  cost more often to catch that. It is also the one probe that *cannot* be a
  network probe — egress through the tunnel is only observable from inside the
  netns.
- **Endpoint refresh** — wg-quick resolves the peer hostname once and it names a
  rotating pool, so the tunnel outlives the member it is pinned to; until now only
  the auto-recovery kill cleared that, bouncing every joiner for a fault one
  `wg set` fixes. `arr-wireguard-refresh.timer` re-points the peer in place every
  30s (`arr_wireguard_refresh_interval`, in `vars/main.yml` beside the healthcheck
  that sizes it), gated on `FailingStreak`, then on the config still naming a host
  — an IP literal is the blackhole, left alone — then on egress probed with that
  check's own `cmd`. It moves off the address in use, not onto whatever the pool
  answered with. Not a backstop: a re-point that does not take fails the next
  healthcheck and the kill proceeds as before. `files/arr-wireguard-refresh`
  argues the gates and their order. A tick logs only a re-point
  (`journalctl -t arr-wireguard-refresh`) or a failure (`-u`);
  `systemctl list-timers` shows it is still ticking.
- **Kill-switch** — two layers. First, `wireguard-killswitch.sh` mounts at
  `/custom-cont-init.d/10-killswitch` and loads `table inet killswitch` (`policy
  drop` on `input`, `output` and `forward`) ahead of `svc-wireguard`. On `input`
  it permits `lo`, `established,related`, and the five proxied joiner ports
  (`7878`, `8686`, `8989`, `9091`, `9696`) from the discovered `caddy.network`
  IPv4 subnet on `eth0` (blocking unsolicited `wg0` ingress and flaresolverr's
  `8191`, and failing closed if the bridge route cannot be parsed). On `output`
  it permits `lo`,
  `wg0`, the discovered `caddy.network` IPv4 subnet on `eth0` (with TCP/UDP port
  53 dropped for `skuid != 0` so joiners cannot leak DNS via `aardvark-dns`
  while root `wg-quick` can still resolve endpoints), and `fwmark`-tagged UDP
  packets (honouring `[Interface]` `FwMark` last-wins within 32-bit non-zero
  bounds, defaulting to `51820`, so `arr-wireguard-refresh` re-points pass).
  `arr_wireguard_conf` must include an explicit `DNS =` outside `caddy.network`,
  as non-root queries to `aardvark-dns` are dropped. Because `wg-quick` manages
  only `wg-quick-wg0`, this holds for both IPv4 and IPv6 if `wg-quick up` fails
  or `wg0` later drops, under the existing capability set. Second, an empty
  `arr_wireguard_conf` generates a blackhole config (`AllowedIPs = 0.0.0.0/0`,
  TEST-NET endpoint) so `wg0` comes up dead from first boot; real config arrives
  from vault under `no_log`. Molecule converges the blackhole and proves TCP,
  unmarked UDP, and non-root DNS containment with `wg0` both up and torn down.
- **Kernel module** — persisted via `/etc/modules-load.d/wireguard.conf`,
  modprobed only when `/sys/module/wireguard` is absent. The molecule
  instance is unprivileged with no kmod; prepare loads the module on the host
  instead.
- **SELinux** — the container's `ip` logs `module_request` denials at each
  wireguard start: the image's init and wg-quick look up interfaces that do not
  exist yet, and a missing name looked up with `NET_ADMIN` makes the kernel ask
  to autoload `netdev-<name>`. No such module exists and the tunnel comes up, so
  it is accepted. The only grant is the `domain_kernel_load_modules` boolean,
  which lets every domain on the host trigger an autoload — never that. Revisit
  only if a request names anything but `netdev-<name>`, or wg0 never comes up
  at a start that logs it.
- **RPC auth** — `arr_transmission_username`/`arr_transmission_password`
  (vault) render to a 0600 `EnvironmentFile`; the LSIO image turns RPC auth on
  and sets the rpc user/password from them. Both empty (the default) leaves
  auth off, so molecule converges with no vault — and empties the file, so
  clearing them in the vault takes the old password off the host instead of
  stranding it there. The file carries the pair only when both are set: a blank
  pair would enable auth on an empty password. The healthcheck is
  credential-free — it treats the auth 401 as "responding", and its blackbox probe
  does the same, via the exporter's `http_2xx_or_401` module. Enabling auth 401s
  the radarr/sonarr/lidarr download-client connections until each carries the
  same creds: set those on every app's Transmission client (API/UI) when first
  enabling auth; the role does not manage the *arr-side download-client config.
