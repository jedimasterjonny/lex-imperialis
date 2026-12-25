# autoupdate

Unattended weekly updates. A oneshot service runs `autoupdate_update_command` on
a per-host schedule (`autoupdate_oncalendar`, default `Mon *-*-* 03:00:00` plus a
0–2 h jitter) and reboots after a successful run so a new kernel takes effect —
`zypper dup` on Tumbleweed, `transactional-update cleanup dup` on MicroOS, whose
root is read-only and whose old snapshots snapper prunes only once `cleanup` has
marked them, and `apt-get update` then `apt-get dist-upgrade` on Debian. The fleet
sets the schedule per host to different days so one bad update cannot brick every
host in a single night. `zypper`'s 102/103 "reboot/restart recommended" codes
count as success; a real failure skips the reboot, leaving the system up for
inspection.

`autoupdate_update_command` is a list, one `ExecStart=` per element, because
`zypper dup` refreshes its own metadata and `apt-get dist-upgrade` does not.
`Type=oneshot` runs them in order and aborts on the first failure, so the
refresh gates the upgrade. The Debian arm carries `--force-confold` and
`--force-confdef`, and the unit sets `DEBIAN_FRONTEND=noninteractive`
unconditionally — inert under zypper, and without it a changed conffile prompts
and hangs the unit until `TimeoutStartSec` on a host with nobody at the console.

A failed run retries hourly, three times (`Restart=on-failure`, `RestartSec=1h`,
bounded by `StartLimitBurst=4` over a `StartLimitIntervalSec=1d` window that
resets before the next weekly run). This exists for the one failure mode a
retry actually fixes: a mirror serving repo metadata ahead of the RPMs it
indexes, which aborts the whole commit with "Some packages could not be
provided" and would otherwise leave the host unpatched for seven days over a lag
that clears in hours. `AutoupdateFailed`'s `for:` is set longer than the 3 h the
burst spans, so a run still healing itself does not page — change one and change
the other.

The update, and again its reboot, defer to an Ansible apply in progress on the
host — the mirror of `arbites`'s hold. Fired mid-apply, the update would take the
package lock the apply's tasks need and reboot under its SSH session.
`autoupdate-defer.sh` waits while `ansible`, the account every play connects
as, holds an SSH connection — sshd's per-connection process running as it — or
while `arbites.service` runs, which covers scholam while the reconcile is still
driving the other hosts. Not any process the account owns: a rootless podman
pause process left behind by `podman`'s image prune keeps its user manager
running for days, and would hold every update to both bounds. The script runs
as an `ExecStartPre` and as the last hook before the reboot, each under
`timeout 15m` and `-`-prefixed, so a signal that never clears delays the week's
update and never skips it; the unit reads `activating` throughout, so `arbites`
keeps holding. Both bounds stack on the timer's jitter under `MicroOSBuildStale`'s
`for:`, and on the retry burst, which a signal held through every bound carries
just past `AutoupdateFailed`'s — change a bound and
recheck both. Two gaps: scholam's own update does not wait for an apply from
scholam other than `arbites` while it drives the other hosts; and an apply that
changes the unit's `ExecStartPost` lines while the host waits ahead of its reboot
can leave systemd unable to resume that list, so that week's reboot is silently
skipped.

`autoupdate_transactional` and `autoupdate_debian`, derived from
`ansible_facts`, select the command. `autoupdate_masked_timers` names the
distribution's own update timers, which are stopped and masked so exactly one
thing updates a host — `transactional-update.timer` on MicroOS,
`apt-daily.timer` and `apt-daily-upgrade.timer` on Debian, nothing on
Tumbleweed. Left armed they would update and reboot daily, writing none of the
metrics below. Both Debian timers are masked rather than only the upgrade one:
the metadata prefetch that costs is what `common`'s `apt: update_cache` already
does on every converge.

**On a Raspberry Pi the weekly `dist-upgrade` can flash the boot EEPROM.**
`rpi-eeprom-update.service` is enabled by the image and runs `-a` at every boot,
so a staged `rpi-eeprom` plus this role's own `ExecStartPost` reboot writes
firmware unattended on a headless board — and a failed flash is not a failed
service, it is a board that does not boot. Accepted rather than held: `auspex` is
stateless by design and its documented recovery is a card reflash, so the
recovery cost is bounded and the alternative is a host whose firmware silently
never moves. `apt-mark hold rpi-eeprom` is the lever if that trade stops looking
right.

An `ExecStopPost` hook writes each run's outcome to
`autoupdate_textfile_dir/autoupdate.prom` — `autoupdate_success` (1/0 from
`$SERVICE_RESULT`) and `autoupdate_last_run_timestamp_seconds`. node_exporter
scrapes that file (its `node_exporter_textfile_directory` must match), and the
`prometheus` role's `AutoupdateFailed` / `AutoupdateOverdue` rules surface a
failed or overdue update.

The first `ExecStartPost` hook, ahead of the reboot, uninstalls what the update
leaves behind and writes `autoupdate-cleanup.prom`:
`autoupdate_uncleaned_packages{class}`, one sample for each of the two classes of
package nothing needs. `unneeded` — auto-installed and now required by nothing —
is the class it removes, with `apt-get --yes --purge autoremove` on Debian and
`zypper remove --clean-deps` over `zypper packages --unneeded` on openSUSE, which
has no autoremove of its own. `orphaned` — installed, and offered by no
repository — is removed only where it is also unneeded, never for being an orphan
alone: a repository that fails to load turns every package it carries into an
orphan, where nothing a mirror does can make an installed package unrequired, so
keying the removal on the other class is what stops a mirror outage stripping a
host. The two overlap, and a package in both goes with the unneeded set — dead
twice over, though only a snapshot can put it back, since no repository offers
it. What the orphaned count publishes is therefore the orphans that are *not*
unneeded — subtracted, so that holds on a host where the removal failed or never
runs as much as on one where it worked: something installed requires them, or
they were asked for by hand — or by a role, in which case the decision belongs in
the role, since removing them only invites the next converge to put them back.
`AutoupdatePackagesUncleaned` alerts on either count above zero.

Both counts are recomputed after the removal rather than assumed, so a healthy
host publishes `unneeded` 0 and the alert reads exactly what the pass could not
clear: a removal that failed, or an orphan awaiting a decision.

MicroOS removes too, but in a transaction of its own: the hook runs
`transactional-update --continue --drop-if-no-change run` over the same removal,
which builds on the snapshot the dup just closed, so the update's one reboot
lands on a root already clear of what it stranded. It is not folded into the dup
as `dup run ...`, because `transactional-update` takes the run command's exit
status as the whole transaction's — a removal that succeeded would close, and
the host would boot, a snapshot whose dup or initrd build had failed. Kept
apart, a removal that fails is discarded and leaves the dup's snapshot the
default, and a week with nothing to remove drops its empty snapshot. A bare
second `transactional-update`, without `--continue`, would instead base itself
on the running system and silently discard the update. What a failed removal
leaves is still cleared by hand, with
`transactional-update run zypper remove --clean-deps <names>` over what
`zypper packages --unneeded` lists and then a reboot, because that removal lands
in a new snapshot while the running system's RPM database is unchanged. For the
same reason the MicroOS count is not taken ahead of the reboot: the running
snapshot still carries everything the dup removed, which counted there reads as
orphaned for a week. `autoupdate-cleanup.service` runs the script at boot
instead, so the count describes the snapshot the host is running — after the
update's reboot and after a hand removal's alike. A count that fails there
leaves the unit failed, which `SystemdUnitFailed` reports.

The same MicroOS boot run publishes two snapshot hygiene gauges into
`autoupdate-cleanup.prom`: `autoupdate_snapshots` (numbered root snapshots) and
`autoupdate_snapshots_untagged` (numbered snapshots older than the
previous-booted snapshot with an empty snapper `cleanup` column). It queries
`snapper --csvout --no-headers list --disable-used-space --columns
number,active,cleanup` so btrfs never starts a quota rescan, and reads the
newest `LAST_WORKING_SNAPSHOTS` entry below the active snapshot from
`/var/lib/misc/transactional-update.state` (defaulting to the active snapshot
when none exists, so a missing state file fails loud). That cutoff spares the
previous-booted snapshot and the update's 1–2 new snapshots — legitimately
untagged under `transactional-update >= 6.2.0` until the next `cleanup dup` —
while catching broken pruning across both normal and `--continue` weeks.
`AutoupdateSnapshotsUntagged` alerts once `autoupdate_snapshots_untagged > 0`
has held for 9 d (a weekly cycle plus grace, riding out mid-week out-of-band
reboots), or after 1 h with no prior `0` in TSDB. Non-transactional hosts
neither call snapper nor emit either gauge.

The hook is `-`-prefixed for more than the metric's sake: a solver problem in the
removal must not cost the host its reboot onto the new kernel. A failed removal
still publishes on openSUSE, where the recount is a separate read; on Debian it
is the same `autoremove` in dry-run, so a dpkg left mid-transaction fails both
and the script dies before the rename — but that state fails `dist-upgrade`
first, which is `AutoupdateFailed`'s case rather than this one's. A failed
*query* likewise leaves the last publication standing, as with the holds hook
below. zypper's exit 106 is not one: a repository it could not refresh is
tolerated, since aborting over a flaky mirror would freeze the counts with
nothing to mark them stale. That can inflate the orphaned count for a run — a
repository that did not load offers nothing — which is a false alert that clears
itself, and it cannot reach the removal. Two interactions worth knowing. A lock
beats the cleanup rather than fighting it: `zypper remove --clean-deps` skips a
locked package, removes the rest and still exits 0, and apt drops a held package
— and anything only it requires — from `autoremove` outright, so neither is
counted afterwards and this alert stays quiet. `autoupdate_package_hold` below
records that package, as it does for the update itself. And `--clean-deps` takes
the dependencies the listed packages leave unneeded in turn, so the transaction
is routinely larger than the count that triggered it.

The next `ExecStartPost` hook writes `autoupdate-holds.prom` beside it:
`autoupdate_package_hold{package}` per package this host holds back, from
`zypper --xmlout --non-interactive ll` on openSUSE and `apt-mark showhold`
on Debian — both local reads, with no repository load and nothing to fail on a
lagging mirror. A hold is the one deliberate skip the outcome metric cannot see: a
`dup` or `dist-upgrade` that leaves a locked package alone still exits 0, so the
run reads as a success while that package silently stops being patched. No
Prometheus alert fires on it — deliberate holds sit for weeks while waiting on
upstream fixes — and `lexmechanic` inspects both this gauge and live locks on
every sweep to check whether each hold can be released. Blind spots: a lock
stanza `addlock` never writes — one naming no package, or two names in one entry
— is read wrong or not at all, and apt's resolver can keep a package back with
no hold set.

It runs from the update rather than a timer of its own, so it cannot report a skip
before an update has skipped anything — and the gauge then moves only when a run's
hook succeeds, which cuts both ways. A cleared lock keeps the gauge populated and
a newly set one goes unreported in Prometheus for up to a week (re-running
`autoupdate-holds.sh` republishes at once, and `lexmechanic` cross-checks live
locks directly). The hook is `-`-prefixed, so the reboot never hinges on a metric
writer, but strict within: a failed query dies before the rename, leaving the
last publication standing rather than a hold-free lie until a run whose hook
succeeds — and nothing alerts on that freeze. Accepted rather than fixed:
watching the hook properly would want a `*_success` metric, a
`ScheduledJobMetricMissing` roster entry and the paired rules behind it — more
machinery than an unalerted gauge over two local reads is worth.

rogue-trader is where the transactional arm runs, and the only place it is
proven against a real snapshot tree: no molecule tier boots MicroOS, so the
scenario pins the selector and the update unit's `remove` hook against shadowed
facts, and drives the rendered MicroOS `autoupdate-cleanup.sh` through stubs —
`transactional-update` for the `remove` subcommand, and `snapper` plus fixture
state files for the boot-time snapshot parser. The boot unit itself is asserted
absent elsewhere, never installed or booted under test. The removal on the other
two arms is proven for real: the scenario strands a dependency on each platform
and asserts the hook uninstalls it. The stop-before-mask ordering is no longer
unproven either — the Debian platform ships both apt timers active, so it
exercises the two tasks for real.
