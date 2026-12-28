# common

Owner account and base tooling for every host: the account mirrors the
local Tumbleweed install (uid 1000 by default, group `users`, wheel),
no password managed, plus the distribution's bash dotfiles via the stow role.

The fleet is openSUSE bar `auspex`, which is Raspberry Pi OS, so the
OS-specific defaults are derived from `ansible_facts` rather than branched in
`tasks/`: `common_disabled_repos`, empty on Debian so the four zypper repository
tasks loop over nothing and skip; `common_selinux_required`;
`common_selinux_disabled_booleans`, empty on Debian so the boolean tasks skip;
`common_chrony_conf_dir`; `common_chrony_service`;
`common_chrony_masked_dropins`; `common_chrony_strip_pool_files`;
`common_bash_stow_package`; and `common_packages` (which adds `auditd`,
`apparmor` and `apparmor-utils` on Debian). They are defaults, so a play still
overrides any of them — which `vars/Debian.yml` would not.

Packages install through `ansible.builtin.package`. On openSUSE it dispatches to
the zypper module, whose `disable_recommends` already defaults true, so that is
behaviour-preserving; on Debian it dispatches to apt, where it cannot refresh the
package lists, so a Debian-gated `apt: update_cache` runs ahead of it. That
refresh serves the whole play rather than this role: `common` runs first
everywhere, and `autoupdate` masks `apt-daily.timer`, so nothing else would.

Wheel sudo authenticates with the member's own password — the drop-in
overrides SUSE's vendor-default `targetpw` — and is `visudo`-validated so
a broken policy never lands.

The `ansible` account's NOPASSWD grant is held the same way, at
`/etc/sudoers.d/<common_ansible_user>`. It is the widest privilege on the fleet
and was written once by whichever bootstrap built the host, then reconciled by
nothing — the same drift the key lists had, on the account those keys open.
Holding it also settles *where* it lives: cloud-init writes the identical rule as
`90-cloud-init-users`, so auspex had it under a different name from every other
host. That file is removed, after the managed one is written — the reverse order
would leave a window with no grant, and an apply failing inside it would strand
the account unable to escalate. A reflash recreates it and the next converge
takes it away again.

`common_authorized_keys` and `common_ansible_authorized_keys` declare who may
reach the owner account and the `ansible` account (`common_ansible_user`, a
constant in `vars/` — bootstrap fixes that name and the inventory connects as
it). Both are empty here and set fleet-wide in
`inventory/group_vars/all/authorized_keys.yml` — public keys, so plaintext. The
split is by principal: human devices reach a host as the owner, where sudo costs
a password, while the `ansible` account holds NOPASSWD sudo and so carries only
the control host and the reconciler. A key that needs only git access belongs on
GitHub and in neither list. Both `exclusive` flags are `true`, so that
posture is the fleet's: a key absent from a list is removed from that account on
the next converge, and auspex's cloud-init seed of five keys has already been
trimmed to the declared set. A play can also narrow a list — `rogue-trader`
replaces the owner one, since play vars beat `group_vars` rather than extending
them.

The role manages these because nothing else reconciles them. Three first-boot
seeds still write keys this file does not control — `bootstrap/host.sh`,
`bootstrap/rogue-trader.bu` and `bootstrap/auspex-user-data.yaml` — so a freshly
built host is briefly wider than the declared set. The next converge strips the
excess, but a rotation has to reach all three or a later rebuild resurrects the
retired key in the window before one runs.

`common_authorized_keys_exclusive` and `common_ansible_authorized_keys_exclusive`
make a list authoritative: anything absent from it is removed. They are separate
so the `ansible` account can be made authoritative first, while the owner's stays
additive and cannot lock the operator out of a host whose declared list is wrong.
Each task is skipped when its own list is empty — that is what keeps an unset or
mis-scoped list from meeting `exclusive` and stripping an account of every key,
including the one the play is connected on. The cost of that guard is that an
account cannot be emptied *through* the list: trimming it to `[]` skips the task
rather than revoking everything, so the last key has to go by hand.

Each list passes as one newline-joined `key:` rather than a loop. Under
`exclusive` a loop would leave only the last iteration's key, converging green
having revoked the rest.

Two things it does not hold. The file's **mode**: `authorized_key` chowns and
chmods only on a write, so a converged host whose `authorized_keys` is already
group-writable keeps it — and sshd refuses such a file, locking the account out
without the role reporting anything. And a declared key's **options**: the module
matches on the options too, so a key on disk carrying `from=` or `command=` that
the list declares bare is deleted and re-added without them, converging green
having dropped the restriction. Neither is the fleet's state today — every key on
it is a plain line — but both are gaps in what this manages now that it owns
files it did not write.

Also sets each host's hostname from the required `common_hostname`.

`common_manage_etc_hosts` (default `false`, enabled on `auspex`) asserts a
non-loopback `ansible_facts['default_ipv4']['address']`, removes any `127.0.1.1`
lines and non-canonical single-host entries for `common_hostname`, and writes
`<default_ipv4> <common_hostname>` to `/etc/hosts` — leaving `localhost`
loopback and non-`127.0.1.1` multi-hostname entries untouched. This keeps local
hostname resolution independent of router DHCP DNS without mapping
`common_hostname` to loopback. Podman snapshots `/etc/hosts` when a container
starts, so running containers pick up changes on their next restart.

Sets the SELinux mode from `common_selinux_mode` (default `enforcing`) via
`ansible.posix.selinux`, so the fleet's mode is config-as-code rather than the OS
default. Every fleet host already enforces, so it holds the mode rather than
setting it, and converges as a no-op. Gated on `ansible_facts['selinux']['status'] ==
'enabled'`, so the SELinux-less molecule containers skip it.

That module imports `python3-selinux`, which `common_packages` carries — so
`Install base packages` must stay ahead of it. **On MicroOS that ordering is not
enough**: the install lands in a new snapshot, so the image has to ship the
binding already. `packer/stage2-provision.yml` reads `common_packages` for that.

`common_selinux_required` asserts `ansible_facts['selinux']['status'] ==
'enabled'` on non-container openSUSE hosts, failing the play rather than
silently skipping when SELinux is disabled; Debian hosts and containerised
molecule instances skip. `common_selinux_disabled_booleans` holds
`domain_kernel_load_modules` and `container_manage_cgroup` off via
`/usr/sbin/setsebool -P`, reading `/sys/fs/selinux/booleans/<name>` first so
steady-state converges stay idempotent and MicroOS needs no `python3-semanage`
package.

Sets auditd's `max_log_file` to 100 MiB, against the shipped 8, masks the stock
`/etc/audit/rules.d/audit.rules` with a comment-only file (its `-D` and
`-a task,never` sort after `10-*` and suppress watches, and masking keeps future
package upgrades from restoring it), and writes
`/etc/audit/rules.d/10-hardening.rules` (`0640 root:root`, `-D`, backlog 8192 plus
watches on `sudoers`, `sudoers.d`, `ssh`, `passwd`, `shadow` and `group`) on
every host carrying `audit` (openSUSE, MicroOS included) or `auditd` (installed
on Debian via `common_packages`). `package_facts` runs after `Install base
packages` so a freshly installed `auditd` is visible on the first converge.
auditd keeps five files, and the stock 40 MiB had aged the oldest record to 4.5
days on solar and rogue-trader (7.9 and 8.8 MiB a day, measured 2026-10-14), so
a sweep looking back three weeks found its AVCs gone. Five 100 MiB files hold 45
days at the busier rate even just after a rotation. Nearly half that volume, and
two thirds on rogue-trader, is SERVICE_START/STOP from podman healthchecks and
the WireGuard refresh timers; excluding them alone would leave solar under ten
days, so nothing is excluded. The file count stays at five because
`auditd.conf(5)` warns that more files rotate slower.

Both audit rules tasks notify a handler that queries `auditd` and runs
`/usr/sbin/augenrules --load` when active outside containers. `auditd` reads
`max_log_file` at start/reload rather than through `augenrules`, so the
`auditd.conf` task notifies nothing and a size change takes effect on the next
`auditd` reload or weekly reboot. Molecule
installs `audit` on openSUSE (Debian gets `auditd` from `common_packages`) so
both platforms exercise the shipped file and the rules drop-in.

`python3-selinux` resolves through a `Provides` of a versioned rpm, so
`common_packages` is guarded on `zypper` hosts by an
`rpm --query --whatprovides --` probe rather than `package_facts`
(`roles/CLAUDE.md`); Debian skips the probe and runs apt as before. Left
unguarded, every zypper converge missed the module's name prefilter and ran
`zypper install`, refreshing repo metadata on Tumbleweed, exposing the package
to mid-week upgrades outside `autoupdate`, and opening then dropping two
`transactional-update` snapshots on MicroOS (prefilter and install) — where the
*drop* arms `sdbootutil-update-predictions.service` (snapper's
`delete-snapshot-pre` hook calls `set_update_predictions_timer`).

Creates `/var/lib/pcrlock.d`. `sdbootutil-update-predictions.service` runs after
every snapper snapshot and its `ExecStartPre` fails without that directory, which
only a TPM2 LUKS enrolment would otherwise create — so an unenrolled TPM2 host
raises `SystemdUnitFailed` on its next zypper transaction.

Installs `/etc/systemd/system/create-import-pubring.service.d/10-no-start-limit.conf`
(`[Unit]`, `StartLimitIntervalSec=0`) whenever
`/usr/lib/systemd/system/create-import-pubring.service` exists, skipping Debian
and images without the unit. `create-import-pubring.path` activates the oneshot
service on every `/usr/lib/sysimage/rpm/Packages.db` update, so multi-package
RPM transactions otherwise trip systemd's default 5 starts per 10 s limit and
strand both units failed (`SystemdUnitFailed`). Handlers flush ahead of `Install
base packages` to reload systemd and start either unit if already failed with
`start-limit-hit` or `unit-start-limit-hit`, leaving genuine failures untouched.

`common_disabled_repos` holds zypper repositories disabled — the NON-OSS and
Cisco openh264 repos, which every openSUSE host enables and none installs from.
No role otherwise adds or edits a stock repository, so what was an observation is
now held: every listed alias a host carries is disabled on each converge, and one
it does not carry is a no-op rather than a new repository. Disabled, not removed —
the definition stays on disk. Dropping an alias stops holding it disabled but does
not re-enable it, the opposite of `common_blacklisted_modules` below, which
reclaims a module when emptied.

The NON-OSS alias tracks how a host was installed rather than its distro —
`download.opensuse.org-non-oss` on the fleet's Tumbleweed installs,
`repo-non-oss` on images shipping the stock `repo-*` set, as the MicroOS and
molecule images both do — so both spellings are listed.
`community.general.zypper_repository` cannot locate a definition by its `[alias]`
section: it requires the URL, creates the repository when the alias is absent, and
matches on alias *or* URL — and each repo's baseurl is identical fleet-wide, so it
would find rogue-trader's `repo-non-oss` by URL and rename it. So the role locates
the file itself and edits it in place with `community.general.ini_file`.

The role refuses to disable a repository whose current contents match an installed
package — see the assert's message. rpm records no provenance, and the match is
version-exact, so a package installed from a repo that has since bumped it is not
caught; `zypper packages --installed-only --repo <alias>` matches by name and is
the check to run by hand. That guard is what makes the hand re-enable safe: a repo
re-enabled by hand is re-disabled by the next apply that reaches it, and since the
reconciler skips a run when `main` has not advanced, that is the next commit
rather than the next timer tick. Unless something has been installed from it —
then the assert halts `common`, the first role of each openSUSE play, so that host
converges no further, its shard of the reconcile fails, and `ArbitesFailed` goes
critical.

`common_timezone` holds every host's clock on one zone — `Europe/London` —
through `community.general.timezone`. Container `TZ=` is a separate setting and
is not this: `arr`, `homepage` and `wordpress` each keep their own, on the same
zone.

The module dispatches on `timedatectl` rather than on the distribution, so the
task needs no OS branch, and the systemd arm it then takes writes nothing but
`/etc/localtime` — which is why MicroOS takes the change outside a snapshot. That
dispatch is by exit status and not by host: `timedatectl` exits non-zero for the
first second or two of a boot, before dbus activates timedated, so a converge
landing that early takes the other arm instead.

Which matters, because that arm needs `hwclock`: auspex ships none, so it would
fail outright there, but all three openSUSE hosts carry it, and on them it sets
the right zone with `cp --remove-destination` and a stray `/etc/sysconfig/clock`
nothing later removes. `date` and every `OnCalendar=` stay correct through it —
libc reads the tzfile whether it is a link or a copy — so the only thing that
shows it is `timedatectl`, which resolves the zone through the symlink and has no
answer without one. That is what `verify.yml` asserts. It reads `/etc/localtime`
once and does not watch it, so on a live host it can also report a zone the file
no longer has.

Held rather than observed because every schedule in the repo is an `OnCalendar=`
in the host's local time. One zone puts every host in one frame, so the stagger
between them holds its spacing year-round instead of opening and closing with
the seasons. The NAS, which owns the mirror windows those runs must clear, keeps
`Europe/London` too, so that clearance holds the same way. `docs/backups.md`
works the chain through.

systemd re-arms every calendar timer on the change itself, so the role notifies
nothing — but a `Persistent=` timer whose slot the shift moves into the past
fires its catch-up run at that moment, which on a host running `podman_backup`
means stopping the containers it backs up mid-play. Only a host whose zone actually changes
is exposed, and only for the hour before each such slot — but `arbites` reaches
`main` within 15 minutes, so it is the **merge** that picks the moment, not a
hand-apply. Land a zone change clear of those windows, or pause the reconciler
and apply it deliberately.

Debian's legacy `/etc/timezone` is not held: `systemd-timedated` neither reads
nor writes it, so auspex's cloud-init copy is right only by coincidence.

`common_ntp_sources` writes authenticated NTS servers (`server <host> iburst
nts`) and `ntsdumpdir /var/lib/chrony` to
`{{ common_chrony_conf_dir }}/common-ntp.conf`, defaulting to
`time.cloudflare.com`, `nts.netnod.se`, and `ptbtime1.ptb.de` (three independent
operators for falseticker quorum).

Unsigned distro pools are disabled on both distributions. On openSUSE,
`/etc/chrony.d/pool.conf` is replaced with a comment-only file
(`common_chrony_masked_dropins`): under `confdir /etc/chrony.d
/usr/etc/chrony.d` it shadows `/usr/etc/chrony.d/pool.conf` without touching
read-only `/usr` on MicroOS, and under `include /etc/chrony.d/*.conf` it
replaces the packaged file in place. On Debian, `pool` lines in
`/etc/chrony/chrony.conf` are commented out when the file exists
(`common_chrony_strip_pool_files`).

`common_packages` carries `chrony`: its package owns the drop-in directory.
`common_chrony_service` (`chrony` on Debian, `chronyd` on openSUSE — systemd
refuses to enable by alias) is enabled and started outside containers, and the
handler restarts it on change only when already active, since containers lack
`CAP_SYS_TIME`. Molecule proves the rendered config and absence of the distro
pool through `chronyd -p`.

`common_online_requires_ipv4` makes network-online mean "the IPv4 address is
configured": `ipv4.may-fail` is turned off on the NetworkManager connection that
carries the default route, through `community.general.nmcli`. Without it NM marks
a DHCP connection activated as soon as either family is up, IPv6 link-local wins
by a second, and `network-online.target` — which every quadlet waits on — is
reached before the DHCPv4 lease lands, so `node_exporter`, `cadvisor`,
`prometheus` and `uptime_kuma` each lose their bind to the LAN address once per
boot and lean on `Restart=` to recover.

It cannot stall a boot. The target only *wants* `NetworkManager-wait-online`,
which times out and is marked failed while the target is reached regardless,
and sshd is ordered on `network.target`, not network-online. With no cable there
is no carrier, the profile is never attempted, and the boot is unchanged. With a
cable but no DHCP answer the activation fails after the DHCP timeout and NM keeps
retrying it, where before it would have come up IPv6-only — which neither the
tunnel nor any scrape uses. On rogue-trader that is the Hetzner uplink; console
recovery there does not depend on network state.

The connection is looked up rather than assumed (`enp1s0` on the Beelinks,
`Wired connection 1` on auspex and the VPS), along with its `ipv4.method` (the
module requires it alongside `may_fail4`, so reading it preserves static hosts)
and `ipv4.may-fail` (the module defaults `may_fail4` to `true`, so reading it
preserves the existing value when `common_online_requires_ipv4` is false and
only `common_hetzner_ipv6` runs). A default route on anything but ethernet
skips. The module only modifies the saved profile: the live connection is left
alone and the settings take effect at the next boot. Gated on NetworkManager
*running*, so the incus containers skip the `nmcli` tasks, and the fleet's
weekly autoupdate reboots exercise them.

`common_hetzner_ipv6` (default `false`) fetches `common_hetzner_metadata_url`
(`http://169.254.169.254/hetzner/v1/metadata`), parses `network-config` (mapping
or stringified YAML), matches the single `physical` entry by the default IPv4
NIC's MAC address, strips any `%<iface>` gateway zone suffix, and canonicalises
address and gateway to RFC 5952 lowercase. It fails closed unless it finds
exactly one matching NIC, one static global unicast `/64` host address, and one
link-local unicast gateway. The IMDS fetch, parse, and fact tasks carry
`no_log: true` because live IMDS includes cloud-init `vendor_data` alongside
the host's public IPv6 and MAC; only sanitised generic validation errors surface
on failure. Static IPv6 is merged into the same single `community.general.nmcli`
task above so a second task cannot default `may_fail4` back to `true`, setting
`no_log` there only when `common_hetzner_ipv6` is enabled so non-Hetzner hosts
keep `--diff`. `ipv6.may-fail` stays at NM's default so IPv6 errors never block
IPv4 or `wg0`, and `dns6` is left unset. IMDS fetch, parse, and validation run
outside the NetworkManager-running gate so Molecule's openSUSE platform
exercises them against a local HTTP fixture server.

NetworkManager's connectivity check is off fleet-wide
(`/etc/NetworkManager/conf.d/common-connectivity.conf`). On openSUSE the
branding package aims it at `conncheck.opensuse.org` every 300 s, and a fault at
that end flips the global state to `CONNECTED_SITE` with every link healthy —
and adds 20000 to the device's default-route metric until the check recovers.
Nothing else on the fleet reads the state: `NetworkManager-wait-online` runs
`nm-online -s`, which waits for startup, and the one dispatcher script taking
`connectivity-change`, chrony's `20-chrony-onoffline`, decides from routes.
Disabled, NetworkManager reports full connectivity for any activated device with
a default route. `/etc`'s `conf.d` is parsed after `/usr/lib`'s, so the drop-in
wins whatever the vendor file is called; auspex sets no URI, so there it only
keeps the check off. Skipped where `/etc/NetworkManager/conf.d` is absent, as
podman's drop-in is.

The handler is `nmcli general reload conf`, not a restart: it re-reads the
configuration files alone, re-activating no connection and leaving
`resolv.conf` untouched, which `systemctl reload` would rewrite. Molecule asserts
the merged result with `NetworkManager --print-config` against the branding
package; the reload needs a running daemon, which no container has.

`common_blacklisted_modules` bars kernel modules via
`/etc/modprobe.d/common-blacklist.conf` — `blacklist` plus `install
<module> /bin/false` — and unloads any already live rather than leaving
them until the next boot. The drop-in renders unconditionally, so
emptying the list reclaims the modules instead of leaving a stale file
barring them. The list unloads in order: a holder must precede what it
holds, `iwlmvm` before `iwlwifi`. The role creates `/etc/modprobe.d` first:
kmod owns it and every fleet host has it, but a minimal Debian image can ship
without kmod, and `template` does not create a parent.

The unload is the untested, unpreviewed half: it is skipped under
`--check`, no molecule tier can exercise it (a container unloads
nothing), and it does not reach a module baked into the initramfs, which
the role does not regenerate.

Renders `/etc/sysctl.d/90-hardening.conf` across both distributions (kernel and
network hardening, including loose `rp_filter = 2` so asymmetric/WireGuard
routing continues to work), creating `/etc/sysctl.d` first for minimal Debian
images, and leaves `user.max_user_namespaces` untouched so Incus, libvirt and
rootless containers continue to work. `common_ptrace_scope` (default `2`) sets
`kernel.yama.ptrace_scope`, and `common_excluded_sysctls` (default `[]`) omits
keys absent from a host's kernel — `auspex`'s Raspberry Pi Foundation kernel
lacks `CONFIG_SECURITY_YAMA`, `CONFIG_KEXEC` and `CONFIG_USERFAULTFD`. The
template validates and applies the drop-in via
`/usr/lib/systemd/systemd-sysctl --strict %s` before replacing the file on disk:
any missing or unwriteable key fails the task and leaves the previous file
intact, rather than landing a drop-in that logs `ENOENT` warnings at boot.
Validation is omitted inside containers, where `/proc/sys/kernel` is read-only.

Disables core dumps via `/etc/systemd/coredump.conf.d/10-disable.conf`
(`Storage=none`, `ProcessSizeMax=0`) and
`/etc/security/limits.d/10-disable-coredump.conf` (`* hard core 0`), creating
both parent directories if absent.

`common_apparmor_cmdline` (default `false`) appends `apparmor=1` and
`security=apparmor` to `/boot/firmware/cmdline.txt` when present, validated to
remain a single line carrying `root=`. Takes effect on the next reboot.

`common_disabled_services` (default `[]`) probes each unit's `LoadState` on
systemd hosts and stops and disables every unit where `LoadState != not-found`.
