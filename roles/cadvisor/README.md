# cadvisor

[cAdvisor](https://github.com/google/cadvisor) as a podman quadlet on the host
network, exporting per-container metrics on `{{ cadvisor_listen_ip }}:{{ cadvisor_port }}`
(default `:8080`).

The container is unprivileged. `--cgroupns=host` and read-only binds of `/`
(`/rootfs`) and `/sys` let it read every container's cgroup, filesystem, and
machine stats rather than only its own.

It does **not** mount the podman API socket. Doing so gave cadvisor's native
podman factory the `name` and `image` labels, but an API socket is
root-equivalent whatever the mount options claim — `:ro` does not prevent a
write, and `DropCapability=all` does not fence it — so a moved image digest was
arbitrary root on the host. Prometheus reconstructs both labels from the cgroup
id at ingest instead (see the `cadvisor` job's `metric_relabel_configs` in
`roles/prometheus`), which is why the leaf cgroup layout is pinned in this role's
`verify`. Consequently `podman.socket` no longer needs enabling for monitoring;
this role neither enables nor disables it.

It drops every Linux capability (`DropCapability=all`) and bars privilege
escalation (`NoNewPrivileges=true`). Reading cgroup and machine stats through the
world-readable `/sys` and `/rootfs` binds as root needs no capability back. The
root filesystem is mounted read-only (`ReadOnly=true`) with a
`noexec,nosuid,nodev` tmpfs on `/tmp`, core dumps are disabled
(`Ulimit=core=0`), and resources are capped (`PidsLimit=128`, `MemoryMax=256M`,
`CPUQuota=100%`).

`--security-opt=label=disable` lifts SELinux `container_t` confinement. On an
enforcing host it otherwise denies the inotify watch on `/sys/fs/cgroup`, which
crashes cadvisor. A non-enforcing host (e.g. the incus molecule container)
ignores it.

Where the host's DMI system UUID is unreadable, the host's `/etc/machine-id` is
also bound read-only: cadvisor's system-UUID lookup otherwise falls back to the
image's own copy, which is absent, and logs the miss at every machine-info refresh.

OOM-event detection is off: it reads `/dev/kmsg`, which an unprivileged container
cannot, so `container_oom_events_total` stays flat. The rest of the collectors
are unaffected.

## Tuning

cAdvisor is heavyweight at its defaults. The role lengthens
`--housekeeping_interval` to 30s (from 1s), sets `--store_container_labels=false`,
and `--disable_metrics` drops the high-cardinality collectors the dashboard does
not read (`percpu`, `process`, `sched`, the per-protocol network counters, …),
keeping `cpu`, `cpuLoad`, `memory`, `network`, `disk`, `diskIO`, and `oom_event`.

## Exposure

`cadvisor_listen_ip` controls the bind. A public host sets it to a private IP
(e.g. a WireGuard address) so cadvisor never listens on its public interface;
pair that with a source-scoped `firewalld` rule. Opening the port for the
scraper is the playbook's job, not the role's.

The image (`cadvisor_image`) is pinned by digest; renovate bumps it.
