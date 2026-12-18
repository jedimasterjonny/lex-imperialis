# uptime_kuma

[Uptime Kuma](https://github.com/louislam/uptime-kuma) as a Podman quadlet on an
isolated bridge network: a second watch on the fleet's services, with the status
page and per-monitor history the Prometheus/Alertmanager pair does not keep. The
monitors, notifications and status pages are entered in its UI and live in its
database; this role stands the server up and declares nothing about what it
watches.

## Isolated network and published port

The container sits on `uptime-kuma.network` (`Subnet=10.89.0.0/24`,
`Options=isolate=strict`) instead of `Network=host`, pinning the subnet so host
`firewalld_policies` can isolate host-bound traffic while keeping host loopback
services unreachable and retaining outbound LAN, WAN and DNS access for monitors. Inside the container
the server binds `0.0.0.0` on `uptime_kuma_listen_port`; `PublishPort` forwards
`uptime_kuma_listen_host`:`uptime_kuma_listen_port` over TCP via netavark DNAT,
bypassing firewalld zone port rules. `uptime_kuma_listen_host` alone controls
which host interface exposes the port: loopback by default, or the LAN address
when fronted by caddy on another host via `caddy_proxied_hosts`.

## Database

`UPTIME_KUMA_DB_TYPE=sqlite` in the unit skips the first-run database page: the
choice is written to `db-config.json` in the volume on every start, and the
`slim` image carries no embedded MariaDB, so SQLite is the only local option.
The first visit still creates the admin account.

`/app/data` is the `uptime-kuma-data` named volume, `:U` so rootful podman hands
it to the image's `node` user. It holds the database — every monitor, status
page and notification — and on `auspex` nothing copies it: the host runs no
`podman_backup`, and unlike the TSDB beside it this is hand-entered, not derived.

## Contract

- The `slim-rootless` image: no Chromium (no real-browser monitors) and no
  apprise, and the process runs as `node`. `verify` asserts the user, since a
  bump onto the non-rootless tag would run it as root with everything else
  still green.
- `DropCapability=all` and `NoNewPrivileges`. No `NET_RAW`, so ping monitors
  cannot work; HTTP, TCP and DNS ones can.
- Read-only root filesystem (`ReadOnly=true`) with a `noexec,nosuid,nodev`
  tmpfs on `/tmp` (leaving `/app/data` writable on `uptime-kuma-data`),
  `Ulimit=core=0`, `PidsLimit=128`, `MemoryMax=512M` and `CPUQuota=100%`.
- The healthcheck is the image's own `extra/healthcheck` binary — shipped, but
  not declared as a `HEALTHCHECK` the OCI export keeps — named in the unit at
  the 5m backstop cadence with `HealthOnFailure=kill`. It reads the same bind
  the server does and exits 0 on any HTTP answer, so a fresh instance's setup
  redirect passes it. Monitoring is the blackbox probe of the UI from the
  scraper (`prometheus_probe_targets`), which raises `ProbeDown`.
- `TZ` is `Europe/London` and `verify` asserts the zone the container resolved.

## Variables

- `uptime_kuma_listen_host`, `uptime_kuma_listen_port` — host address and port
  published for the UI; loopback and `3001` by default. Inside the container the
  server binds `0.0.0.0` on `uptime_kuma_listen_port`.
- `uptime_kuma_timezone` — the server's default timezone, which notifications
  and the log are stamped in.

The image (`uptime_kuma_image`) is pinned by digest; renovate bumps it.
