# caddy

Reverse proxy for the fleet's containers: one podman quadlet on
`caddy.network`, a wildcard vhost (`caddy_wildcard`, default on) and/or
explicit public site blocks, plus a `http://localhost` health endpoint
answering 204 — which the container's own podman healthcheck probes as its restart
backstop, not as the monitor (see `roles/CLAUDE.md`); monitoring is the blackbox probe,
which reaches every proxied service through this proxy. Anything matching no site —
an unknown subdomain
or a foreign `Host` — gets a 404, not Caddy's default empty 200.

## Snippet contract

Backend roles drop `/etc/caddy/sites/<role>.caddy` containing named-matcher +
`handle` pairs:

```caddyfile
@app host app.home.arpa
handle @app {
  reverse_proxy app:8080
}
```

The Caddyfile imports every snippet inside a single wildcard vhost — one
wildcard cert, so service names never reach the public CT logs. Matcher
names must be unique across snippets, hosts derive from `caddy_domain`, and
backends sit on `caddy.network` to resolve by container name. Set
`caddy_wildcard: false` on a host with no such backends.

A dropped snippet inherits `/etc/caddy`'s `httpd_config_t` from Ansible,
unreadable to the container under enforcing SELinux; the `Restart caddy` handler
must recreate (not reload), since only the `:ro,Z` mount's relabel on start makes
the new file readable.

## Proxied hosts with no role

`caddy_proxied_hosts` maps a subdomain to an upstream this repo does not
deploy, and is the one `sites/` snippet caddy drops itself — everything else
there comes from the role that owns the backend. The point is the cert: the
fleet's wildcard is already issued, so fronting a LAN appliance with it beats
the untrusted self-signed cert the appliance serves.

```yaml
caddy_proxied_hosts:
  nas:
    upstream: https://appliance.lan:5001
    insecure: true
```

`insecure` skips verification on the upstream hop, which is exactly what an
appliance serving that self-signed cert needs. It is a LAN hop to a known host
and the browser still gets a trusted cert, but it is off by default — set it
only where the upstream's own cert is the reason for proxying.

It requires an `https://` upstream. caddy refuses the pairing with `http://`
("upstream address scheme is HTTP but transport is configured for HTTP+TLS"),
and since a Caddyfile that will not parse crash-loops the proxy that every
service on the host sits behind, the role asserts it rather than letting the
typo reach caddy.

## Public sites

A role serving its own public domain (an apex, not a wildcard subdomain) drops
a full site block at `/etc/caddy/sites-public/<role>.caddy`, imported at the
top level:

```caddyfile
emmasedit.com, www.emmasedit.com {
  reverse_proxy app:80
}
```

The block author picks the scheme: an `http://` prefix stays off ACME, while a
bare (HTTPS) address is certified by the global `cert_issuer` via DNS-01 (so the
cert is issued before any A record points here) — which needs
`caddy_cloudflare_api_token` covering that zone, or issuance fails at startup.

## TLS

Gated on `caddy_cloudflare_api_token`:

- **Set** — the vhost is `*.<caddy_domain>`, certified via DNS-01 through
  the cloudflare module in `ghcr.io/caddybuilds/caddy-cloudflare`.
- **Empty** — the default: the same vhost on plain HTTP
  (`http://*.<caddy_domain>`).

The issuer is named explicitly (`cert_issuer acme`) to carry a 2m
`propagation_delay` and a 10m `propagation_timeout`: Cloudflare can take minutes
to publish an API write to its authoritative nameservers, and certmagic's 2m
default expires first, failing every renewal with `timed out waiting for record
to fully propagate`. As a sub-block of `acme_dns` those options are silently
dropped, so the molecule scenario asserts them in the *adapted* config, not the
rendered Caddyfile. Naming the issuer also drops caddy's default ZeroSSL
fallback, which cannot be restored without a ZeroSSL credential.

## Hardening

The container runs `NoNewPrivileges` and drops every capability except
`NET_BIND_SERVICE`, which it needs to bind `:80`/`:443`. Its root filesystem is
read-only (`ReadOnly=true`) with a `noexec,nosuid,nodev` tmpfs on `/tmp`
(leaving `caddy-data` and `caddy-config` writable), core dumps are disabled
(`Ulimit=core=0`), and resources are capped (`PidsLimit=128`, `MemoryMax=256M`,
`CPUQuota=200%`).

`caddy_publish_ports` lists the quadlet `PublishPort=` mappings (default
`["80:80", "443:443", "443:443/udp"]`). Because `PublishPort` forwards via
netavark DNAT and bypasses firewalld zone port rules, override it with an
explicit host address and protocol (such as `<ip>:443:443/tcp` or
`[<ipv6>]:443:443/tcp`) when scoping exposure to one interface or closing unused
ports. `caddy.network` pins `Subnet=10.89.0.0/24` so host `firewalld_policies`
can isolate it.

`caddy_network_ipv6_subnet` (default `""`) optionally adds `IPv6=true` and a
second `Subnet=` to `caddy.network`. It is opt-in because enabling IPv6 on a
podman bridge causes netavark to set `net.ipv6.conf.all.forwarding=1`, which
suppresses SLAAC Router Advertisements on LAN hosts unless `accept_ra=2` is
configured. When any `caddy_publish_ports` entry carries a bracketed IPv6 host
address, the role fails closed before modifying `caddy.container` or restarting
caddy if `caddy_network_ipv6_subnet` is empty or if an already-created `caddy`
podman network on disk has `ipv6_enabled: false`. Because quadlet runs
`podman network create --ignore`, migrating an already-provisioned host from
IPv4-only to dual-stack requires removing the old network once after the updated
`caddy.network` quadlet lands (`systemctl stop caddy-network.service && podman
network rm caddy && systemctl daemon-reload`), then re-applying the play (or
rebooting) to recreate the network dual-stack and start dependent units.

The Caddyfile sets `admin off` globally — config updates always recreate the
container (to re-apply the `:ro,Z` SELinux relabel), so port `2019` is never
needed. The wildcard vhost stamps default security headers (`?` + `defer`:
`X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy` with
`frame-ancestors 'self'`, `Referrer-Policy`, `Permissions-Policy`), leaving any
header an upstream emits intact, plus a one-year `Strict-Transport-Security`
header when TLS is on.

Global HTTP server timeouts (`servers { timeouts { ... } }`) are set via
`caddy_read_header_timeout` (`10s`), `caddy_read_body_timeout` (`120s`,
leaving headroom for 64 MB WordPress uploads on slower links),
`caddy_write_timeout` (empty by default so streaming backends and large
downloads are not cut off; `rogue-trader` sets `120s`), and
`caddy_idle_timeout` (`2m`). An empty value omits its directive; leaving all
four empty omits the `servers` block.

## Production setup

In the vault:

- `caddy_domain` — a name under the `jonnyoc.uk` zone, not a zone itself.
- `caddy_cloudflare_api_token` — covering that zone: Zone→Read, DNS→Edit. The
  fleet's token also covers `emmasedit.com` for rogue-trader's caddy.

Point wildcard DNS for `*.<caddy_domain>` at the host. A malformed token
stops caddy at startup.
