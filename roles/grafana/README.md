# grafana

Grafana as a Podman quadlet container, behind caddy, provisioned with a
Prometheus datasource and canned dashboards: **Node Exporter Full**
([1860](https://grafana.com/grafana/dashboards/1860)), **Docker monitoring**
([15798](https://grafana.com/grafana/dashboards/15798)), **Blackbox Exporter**
([16124](https://grafana.com/grafana/dashboards/16124)), and unpoller's
**USG** ([11313](https://grafana.com/grafana/dashboards/11313)), **USW**
([11312](https://grafana.com/grafana/dashboards/11312)) and **UAP**
([11314](https://grafana.com/grafana/dashboards/11314)) Insights.

## Behind caddy

No published port. The container joins `caddy.network` and drops
`/etc/caddy/sites/grafana.caddy`, so caddy serves it at `grafana.<domain>` under
the wildcard vhost. caddy must be applied first (it owns the network and the
sites dir).

## Provisioning

- **Datasource** — `provisioning/datasources/prometheus.yml`, a default
  Prometheus at `grafana_prometheus_url`, with `grafana_datasource_uid` as its
  `uid`. That is a constant rather than a tunable because the dashboards are
  rewritten to point at it — see below.
- **Dashboards** — `provisioning/dashboards/default.yml` points at
  `/etc/grafana/dashboards`, where the role writes each `grafana_dashboards` entry
  fetched from grafana.com at its pinned revision, and mounts the directory
  `ro,Z` so the provisioner can watch it under enforcing SELinux.
- **The datasource placeholder is rewritten on the way in.** A grafana.com export
  names its datasource with an `__inputs` placeholder that the file provisioner
  does not substitute; the role rewrites those to `grafana_datasource_uid`. Upper
  case only; the task's comment says why.

State lives in the `grafana-data` named volume, handed to the image's `grafana`
user (472) with `:U`.

The container's podman healthcheck against `/api/health` is the restart backstop, not
the monitor (see `roles/CLAUDE.md`); monitoring is the blackbox probe of the same endpoint.

## Hardening

The container runs with `User=472:472` (pinned explicitly rather than relying on
the image's `USER`), `NoNewPrivileges`, `DropCapability=all`, a read-only root
filesystem (`Tmpfs=/tmp:rw,noexec,nosuid,nodev`), `PidsLimit=512`, and
`Ulimit=core=0`. The systemd unit caps resources at `MemoryMax=1G` and
`CPUQuota=200%`.

Non-secret `GF_*` environment variables in the quadlet pin the server domain and
root URL to `grafana.<domain>`, keep `GF_SERVER_ENFORCE_DOMAIN=false` (so
`HealthCmd` can probe `http://localhost:3000/api/health`; caddy enforces the
vhost), set `Secure` (via `grafana_cookie_secure`) and `SameSite=lax` cookies,
disable Gravatar, embedding, anonymous auth, sign-ups, org creation, reporting,
and update checks, and enable `GF_SECURITY_CONTENT_TYPE_PROTECTION`.
`GF_SECURITY_STRICT_TRANSPORT_SECURITY` is `false` because caddy sets HSTS on
the wildcard TLS vhost.

## Variables

- `grafana_prometheus_url` — Prometheus datasource URL (default datasource).
- `grafana_admin_password` — admin password, vault-sourced, rendered `no_log`
  into `/etc/grafana/env`. Empty leaves the image default (`admin`/`admin`).
  **First-init only**: it is read when Grafana creates the admin user, so setting
  it later re-renders the env file and restarts the container while the running
  instance keeps the password it already has. Changing a live one also needs
  the `grafana cli` reset in [`docs/secret-rotation.md`](../../docs/secret-rotation.md).
- `grafana_domain` — vhost domain; follows `caddy_domain`.
- `grafana_cookie_secure` — sets `GF_SECURITY_COOKIE_SECURE` (`true` by default,
  as caddy terminates TLS).

The image (`grafana_image`) is pinned by digest and each dashboard revision
(`grafana_dashboards`) by a custom datasource in `renovate.json`; renovate bumps
all of them.
