# podman

Container runtime for the quadlet roles: podman plus aardvark-dns — only
recommended by zypper, but required for containers on a podman network to
resolve one another — and `/etc/containers/systemd`, where backend roles
drop their units.

Installs through `ansible.builtin.package`, so it serves `auspex` on Raspberry Pi
OS as well as the openSUSE hosts; the three package names are the same under
both. The role creates `/etc/containers/containers.conf.d` rather than assuming
it: libcontainers-common supplies it on openSUSE, while neither Debian's `podman`
nor its `golang-github-containers-common` ships or creates it.
`/etc/containers/systemd`, `netavark-firewalld-reload.service` and quadlet itself
are all present on Debian unchanged.

## Container store on a device

`podman_storage_device` mounts a block device at `/var/lib/containers`, ahead of
the install so the store is created on the device rather than shadowed by it.
Images and every named volume follow from the one fstab entry. Empty by default,
so the role is unchanged on the hosts that keep their store on root; only
`auspex` sets it, to `LABEL=containers` — its NVMe, since podman's store there
holds a year of continuously-written Prometheus TSDB and an SD card is the wrong
medium for that.

`nofail` is deliberate: a monitoring host that will not boot without its data
disk is worse than one that boots degraded. The cost is that the failure is
silent — podman writes to the root filesystem under the empty mount point and
everything appears to work. `findmnt /var/lib/containers` is what says otherwise
by hand, and `ContainerStoreMountMissing` is what says it unattended.

**Adopting a device on a host that already has a store is not a converge.** The
task mounts before the install so a *fresh* host builds its store on the device,
but a host that has been running podman already has one, and mounting a blank
filesystem over it hides the lot: every image, and every named volume with it.
Nothing breaks loudly — podman simply reports an empty store, re-pulls each
image, and the old one sits orphaned underneath the mount point still consuming
the disk it was moved off.

**Pause `arbites` for the whole procedure** — `touch /var/lib/arbites/pause` on
scholam. The apply below is not really an apply: merging is what schedules it,
and the root timer picks up `main` within 15 minutes whether or not the seeding
has finished. A reconcile landing mid-copy shadows the store it was meant to
move, and one landing during the reclaim — units stopped, device unmounted, `rm`
in flight — remounts the device underneath the delete, which is unrecoverable.

The filesystem and its label are made by hand, not by this role; the play var
only names the result:

```bash
mkfs.ext4 -L containers /dev/<partition>
```

Then seed the device, with podman idle:

```bash
systemctl stop <every quadlet unit on the host>
mount /dev/disk/by-label/containers /mnt
rsync -aHAX /var/lib/containers/ /mnt/
umount /mnt
```

then apply, confirm `findmnt /var/lib/containers` names the new device and
`podman images` is intact, and only then reclaim the shadowed copy: stop the
units again and `umount /var/lib/containers`.

**Check `findmnt /var/lib/containers` returns nothing before deleting anything.**
A unit that did not actually stop holds the store and the umount fails `EBUSY` —
at which point the delete lands on the live NVMe copy rather than the shadowed
one. Once it is confirmed unmounted, delete what is revealed underneath,
`mount -a`, start the units, and remove the `arbites` pause.

The mount arm is unexercised in CI: an incus container cannot be given a block
device. Molecule asserts the guard instead — that the empty default leaves fstab
alone, so nothing here can write a mount onto the three other hosts that run this
role and have no such device.

## The journal on the store's device

`podman_storage_journal` keeps the systemd journal persistent, on the store's
device. Off by default; only `auspex` sets it. Raspberry Pi OS ships
`40-rpi-volatile-storage.conf` (`Storage=volatile`) to spare the SD card, so its
journal, and with it `podman logs` for every quadlet, was lost at each weekly
`autoupdate` reboot.

`/var/lib/containers/journal` is bind-mounted at `/var/log/journal`, and
`/etc/systemd/journald.conf.d/50-storage.conf` sets `Storage=persistent` and
`SystemMaxUse=4G`. journald merges `/etc`, `/run` and `/usr/lib` drop-ins in one
lexical order by file name, so `50-` outranks the vendor's `40-` from a different
directory. Check with `systemd-analyze cat-config systemd/journald.conf`.

The bind is `nofail`. systemd gives a bind mount `RequiresMountsFor=` its source,
so it requires the store's mount — undocumented in `systemd.mount(5)`, measured on
257, and pinned by molecule — and `systemd-journal-flush.service` carries
`RequiresMountsFor=/var/log/journal`. With the device missing, the store mount
fails and so does the bind; the flush never runs, and journald stays volatile in
`/run`, never writing to the card. The boot pays only the store mount's 90 s
device wait, and `ContainerStoreMountMissing` raises it. A device
that turns up after the wait is mounted by the next converge, bind included, but
journald stays in `/run` until `journalctl --flush` or the next boot.

On the first apply, journald restarts to read the drop-in and is then told to
flush. A journal that has only ever been volatile has no
`/run/systemd/journal/flushed`, so the restart alone would leave it in `/run`
until the next boot. The flush moves the current boot's entries onto the device;
earlier boots are already gone. `systemd-tmpfiles` applies the `adm` read ACL to
the new directory at the next boot, so until then reading the journal needs
`sudo`.

Molecule stages the vendor drop-in on the Debian platform and asserts journald
wrote through the bind, that the flush requires the bind, and that
`local-fs.target` only wants it. The device-missing boot is unexercised: an incus
container has no device to remove and does not boot through fstab.

## Memory cgroup controller

The Raspberry Pi firmware prepends `cgroup_disable=memory` to whatever
`/boot/firmware/cmdline.txt` holds, so auspex boots with
`cgroup.controllers` reading `cpuset cpu io pids`. Every
`container_memory_*` series cadvisor exports there is 0, and no quadlet on
the host could take a `MemoryMax=`. The role appends `cgroup_enable=memory`
to that line: the kernel runs `__setup` handlers in command-line order and
`cgroup_disable`/`cgroup_enable` are exact inverses on the same static key,
so the later one wins and the firmware's copy is always earlier.

`cgroup_memory=1`, which the Pi documentation pairs with it, is not a kernel
parameter — the real one is `cgroup.memory=`, taking only
`nosocket`/`nokmem`/`nobpf`. An unrecognised `name=value` with no dot in it
becomes an environment variable for PID 1, so it is left out.

**The controller appears at the next boot, not at the apply.** Nothing here
reboots; `autoupdate`'s weekly timer does, unconditionally on a successful run.

Guarded on the file rather than a fact, since what gates it is the firmware boot
partition and no fact reports that. `backrefs` with a regexp that matches only a
line *without* the parameter is what keeps it idempotent, and what keeps it from
appending a line of its own — the firmware reads only the first line, so a second
silently drops every parameter on it, `root=` included, and a Pi that will not
boot has no console to say why. `validate` re-checks the same two properties, one
line and `root=` still on it, before the file is moved into place. Molecule's
Debian platform stages a firmware-style line for the task to work on.

## OCI runtime

`podman_runtime` is written to `/etc/containers/containers.conf.d/10-runtime.conf`
and installed as the package of the same name. It is crun fleet-wide, since
Tumbleweed and the Tumbleweed-based MicroOS both package it and crun is lighter
than runc on the exec path — the path every container healthcheck takes. runc is
never removed: podman hard-requires it. The `10-` prefix is load-bearing — it has
to outrank libcontainers-common's `00-suse-containers.conf`, which pins runc.
Belt and braces on Debian, whose `podman` `Depends: crun | runc` and so already
reports `runtime=crun` before the drop-in lands.

**On MicroOS the image must ship crun before this role first runs.** A package
installs into a new snapshot, so a host whose image lacks crun stays on the old
root without it while the drop-in already names crun — every container then fails
to start until the next reboot. `packer/stage2-provision.yml` reads
`podman_packages` from this role, so rebuilding the image bakes crun in; rebuild
first, then converge.

A container records its runtime at creation, so writing the file moves nothing
that is already running. Each container adopts it whenever its unit next restarts,
since quadlet's `ExecStart` is `podman run --replace --rm`. The role does not force
that: it would fire on whichever unattended `arbites` tick first saw the
change, and plex and beets are not safe to kill mid-transcode or mid-import. Left
alone, a container with a volume in the backup turns over at whichever comes
first of the weekly `autoupdate` reboot and `podman_backup`'s quiesce; one
without — cadvisor, the exporters, auspex's prometheus with its volume excluded
— and everything on scholam, which runs no backup, waits for the reboot. To
land it sooner, restart the units by hand.

Reverting the commit is *not* a rollback: it deletes the task, not the file, so the
drop-in stays and containers keep coming back on crun. To go back, delete
`10-runtime.conf` — which uncovers the SUSE drop-in's runc again — and recreate the
containers.

`podman info` reports the *configured* runtime, so it reads `crun` the moment the
file lands, whatever the running containers are still on. The per-container truth
is `podman inspect --format '{{ .OCIRuntime }}' <name>`.

Where SELinux is enabled, every container start under crun logs one kernel line,
SELinux refusing a cgroup2 mount (`mount invalid` …
`different security settings`): cgroup2 has a single superblock, and crun asks
for security settings that differ from the superblock's. crun's mount trips it —
runc on the same kernel logs none — and it first appeared with the update that
brought crun 1.30.1 and a new kernel together. The container starts regardless;
the only cost is dmesg churn, heaviest where a container starts on a timer. It
is upstream's to fix, so the repo changes nothing and it is no reason to go back
to runc: recheck at the next crun update, and look harder only if the line ever
sits beside a container that fails to start.

The netavark firewalld-reload listener is enabled, so a firewalld reload
reapplies netavark's rules instead of dropping published ports and
inter-container networking.

`podman.socket` is kept stopped and disabled when present: nothing in the fleet
reads the podman API socket (cadvisor reads cgroups directly).

NetworkManager is told to leave podman's bridges (`podman*`) unmanaged via
`conf.d/podman.conf`, so tearing down the last container bridge doesn't fire an NM
event that unmounts the `_netdev` NFS shares — which otherwise breaks the
`podman_backup` run and the arr-stack restart. Skipped where NM is absent.

A weekly timer (Saturday 06:10, persistent) runs
`/usr/local/sbin/podman-image-prune.sh`, so superseded quadlet image pulls don't
accumulate. The script prunes root's store, then every passwd user holding a
store under `~/.local/share/containers` — an operator's ad-hoc `podman run`
otherwise accumulates images nothing reclaims. Users are enumerated at run time,
so one who takes up rootless podman between converges is covered.

Every prune goes through `systemd-run`, a rootless one adding `--uid` and
`PAMName=login`. The PAM session is not optional: podman pins a store to the
`/run/user/$uid` runroot recorded when it was created and refuses to open it
under any other, and that directory exists only while its user holds a session
or lingers. `--collect` is likewise required rather than tidy — without it a
failed transient unit stays loaded and trips `SystemdUnitFailed` under an opaque
`run-uNNNN` name.

That session typically costs a rootless prune an SELinux denial, accepted rather
than fixed. pam_selinux sets the exec context outright, so podman starts in
`unconfined_t` instead of transitioning to `container_runtime_t`; rootless
podman then re-execs itself in a new mount namespace, where its binary's mount is
foreign, so the kernel treats the exec as nosuid, and the policy grants
`unconfined_t` `nnp_transition` but not `nosuid_transition`. A refused default
transition falls back to the caller's domain rather than failing the exec, so the
re-exec carries on in `unconfined_t` and the prune completes in the same run that
logs the denial. An `allow` would move the re-exec into `container_runtime_t` — a
behaviour change to silence a log line. Revisit only if a rootless prune fails
beside it.

The account plays connect as (`podman_prune_skip_user`, from `ansible_user`) is
skipped by name, and the run logs the skip. Its uid differs across the fleet, so
no uid cut-off would separate it. Every fleet container is rootful, so any store
under it comes from a stray unprivileged `podman` call. Pruning it does harm: the
prune's PAM session ends with its scope abandoned, still holding rootless
podman's pause process, which keeps the account's user manager running until
reboot. A stray store is deleted by hand.

A prune lists unused images, then removes them, so a `podman run` that claims
one in between fails the whole prune with `image is in use` (exit 125). The
schedule cannot avoid it: `wordpress-cron`'s 5-minute timer counts from boot, so
its phase drifts across any fixed prune time, and systemd's default one-minute
`AccuracySec` merges the two wakeups when they fall close together (rogue-trader,
2026-11-07). So each prune is retried once on 125. The retry lists the images
again and finds the claimed one in use. A `RuntimeMaxSec` kill is not retried,
so a wedged store still costs one bound.

A store its owner has left unusable never stops the others being pruned: the run
logs it, carries on, and exits non-zero at the end. `SystemdUnitFailed` does not
exclude this unit, so that raises a warning without a bespoke metric or rule.

Molecule proves the rootful prune, that enumeration finds a store created after
converge, and that the skipped account's store is logged as skipped and never
pruned. It asserts nothing about the rootless prune's outcome: whether a
container can run rootless podman at all varies by host, so that is green on one
runner and a reported skip on another. Reclaim from a rootless store is proven
against a real host instead.

## Healthcheck events

podman logs a `health_status` event on every healthcheck run, at notice, past
the `LogLevelMax=notice` it sets on its transient healthcheck unit.
`healthcheck_events = false` in `containers.conf.d/20-healthcheck-events.conf`
turns them off. Nothing reads them: `HealthOnFailure=` acts inside the run, and
a kill still logs as the quadlet unit's `status=137` and its failure. What goes
is the `health_status=unhealthy` line ahead of that. The transient units are
named `<container id>-<random>`, and quadlet recreates the container on every
start, so no drop-in can reach them by name.

Molecule runs a 1s healthcheck three times and asserts that only the probe's
own `start` event reached the journal.

## AppArmor runtime profile

`podman_apparmor_disabled_profiles` disables named OCI runtime profiles under
`/etc/apparmor.d/` (matching their kernel names in
`/sys/kernel/security/apparmor/profiles`): `[podman_runtime]` on Debian and `[]`
on openSUSE, which runs SELinux rather than AppArmor.

Debian's `apparmor` package ships `/etc/apparmor.d/crun` (and `runc`) with
`flags=(unconfined)`. Running `crun` under a named profile causes its
`change_onexec` to stack every container as `containers-default-*//&crun`
instead of `containers-default-*`. Single-process containers still receive
`SIGTERM` from unconfined `conmon`, whereas intra-container `SIGTERM` in
multi-process containers fails `containers-default-*`'s
`peer=containers-default-*` rule and stops time out to `SIGKILL`.

Symlinking `/etc/apparmor.d/disable/<name>` to `/etc/apparmor.d/<name>` causes
`apparmor.service` and `apparmor` package upgrades to skip the profile. `crun`
then runs unconfined, while every container stays confined under unstacked
`containers-default-*`. Creating `/etc/apparmor.d/disable` and using
`force: true` with `follow: false` lets this role run cleanly whether `apparmor`
is installed before `podman` (as `common` does on `auspex`) or after it.

The symlink only prevents future loads. Outside containers, when
`ansible_facts['apparmor']['status'] == 'enabled'`, the role reads
`/sys/kernel/security/apparmor/profiles` and unloads any listed profile still
loaded in the kernel via `/usr/sbin/apparmor_parser -R /etc/apparmor.d/<name>`.
As with `10-runtime.conf`, running containers are not restarted; any container
started before the unload keeps its stacked label until its next restart or
reboot. Reverting the commit or dropping a profile from
`podman_apparmor_disabled_profiles` leaves its symlink on disk — to re-enable
`crun`, remove `/etc/apparmor.d/disable/crun` and run
`/usr/sbin/apparmor_parser -r /etc/apparmor.d/crun`.

Molecule installs `apparmor` after `podman` on the Debian platform so the first
converge proves pre-seeding ahead of `dpkg` and the idempotence pass proves the
steady state with `apparmor` present. Verify asserts the symlink, runs
`apparmor_parser --skip-kernel-load --skip-cache --verbose` on `crun` and `runc`
to prove the parser skips `crun` while still parsing `runc`, and asserts no
symlink is created on openSUSE. The live kernel unload is skipped inside
containers and unexercised in CI.

## aardvark-dns reload and forwarding check

aardvark-dns < 1.17 (Debian 13) never watches `/etc/resolv.conf` and only
re-reads it on start or `SIGHUP`. aardvark-dns >= 1.17 (Tumbleweed) registers a
single-file inotify watch on `/etc/resolv.conf`: when NetworkManager or
`netconfig` atomically replaces the file across a link blip — first with no
nameservers, then with the real ones on link-up — unlinking the old inode
destroys the watch (`IN_IGNORED`) and leaves aardvark-dns with an empty upstream
list, silently dropping every forwarded query until it receives `SIGHUP` or
restarts.

`/etc/NetworkManager/dispatcher.d/90-aardvark-dns-reload` closes that gap by
sending `SIGHUP` on `dns-change` and on `up`, `dhcp4-change`, `dhcp6-change`,
and `reapply` for any non-empty interface except `lo`, `podman*`, and `veth*`.
Once `/etc/resolv.conf` holds a non-comment `nameserver` entry, it checks
`/run/containers/networks/aardvark-dns` first (real rootful hosts) and
`/run/containers/storage/networks/aardvark-dns` second (user-namespace
fallback), signalling the first `aardvark.pid` whose `/proc/<pid>/comm` still
reads `aardvark-dns` and logging each reload under syslog tag
`aardvark-dns-reload`. Skipped where `/etc/NetworkManager/dispatcher.d` is
absent.

`podman-dns-check.timer` (`OnBootSec=2min`, `OnUnitInactiveSec=20min`) runs
`/usr/local/sbin/podman-dns-check`, a stdlib Python 3 host probe that resolves
the active aardvark-dns directory using the same primary/fallback order and
PID check, sends `. IN NS` UDP queries in parallel to up to three host
nameservers from `/etc/resolv.conf` (5 s budget, stopping on the first valid
reply) and, if one answers, queries every non-internal (`*%int` excluded)
bridge gateway in that directory in parallel with a 1.5 s budget. It exits 0
when aardvark-dns is not running, no non-internal bridge is registered, or no
host upstream returns a `NOERROR` answer with records or `TC=1`, suppressing
pages during a WAN or router outage. Failing gateways are retried once after
0.5 s with a 5 s budget — matching aardvark-dns's sequential upstream failover
— after re-checking upstream reachability, before exiting 1.

`podman-dns-check.service` runs as root with `CapabilityBoundingSet=` and
filesystem/network sandboxing rather than `DynamicUser=yes` because the
`/run/containers/storage` fallback is `0700 root:root`. `LogLevelMax=notice`
and `SyslogLevel=notice` suppress clean ticks while keeping failure lines in
the journal. `SystemdUnitFailed` does not exclude this unit;
`OnUnitInactiveSec=20min` keeps a failed run in `failed` past its `for: 15m`
window rather than flipping back to `activating` mid-window and resetting the
alert.

Molecule stages `/etc/NetworkManager/dispatcher.d` on both platforms and proves
the idle path, primary-path preference for `/run/containers/networks/aardvark-dns`
alongside the user-namespace fallback, live forwarding on a regular bridge while
skipping an `--internal` one, failure detection and recovery via
`SIGSTOP`/`SIGCONT`, dispatcher event filtering and `SIGHUP` survival, and
recycled-PID protection across both paths.
