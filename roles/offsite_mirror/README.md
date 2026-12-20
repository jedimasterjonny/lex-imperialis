# offsite_mirror

What the off-site mirror actually covers, when each task last ran, and the NAS's
mdraid state as node_exporter textfile metrics — the signals DSM's Hyper Backup
notifications and client-side NFS probes cannot give. A Hyper Backup task that
stops copying a folder still finishes, still reports success and still mails
nothing: `rogue-trader-home-backup` was out of the `home-backup` task for five
weeks and every run in that window was green.

Both probes share the role's unprivileged SSH identity, pre-seeded
`known_hosts` and NAS-side forced-command probe (`files/nas-probe.sh`) against
`administratum`, so `/proc/mdstat` monitoring needs no second key or DSM setup.

## Hyper Backup probe

Daily (`offsite-mirror.timer` → `offsite-mirror.sh`), one SSH connection reads
Hyper Backup's own two files, both world-readable INI rewritten by the package:
the task configuration (`/usr/syno/etc/packages/HyperBackup/synobackup.conf`) and
each task's last result (`/volume1/@appdata/HyperBackup/last_result/backup.last`).
It publishes:

- `offsite_mirror_task_expected{task,folder}` — the declared coverage, from
  `offsite_mirror_tasks`. Published whatever the NAS says, so the coverage rule
  has a left-hand side even for a task the NAS knows nothing about.
- `offsite_mirror_task_covered{task,folder}` — one series per entry in the
  task's configured `backup_folders`. The comparison against the family above is
  `OffsiteMirrorCoverageMissing`.
- `offsite_mirror_task_status{task}` — 1 iff the last result reads `done` with
  `error_code` 0. Published for every task the configuration names that has run,
  declared or not — the R2 tasks included: what is failing is a property of the
  NAS, and gating it on the declaration would let a task dropped from the play
  stop being watched. Coverage is the other way round.
- `offsite_mirror_task_last_success_timestamp_seconds{task}` —
  `last_backup_success_time`, written only for a successful run, so the gauge
  cannot advance on a failure.
- `offsite_mirror_task_duration_seconds{task}` — `end_time` − `start_time`.

An `ExecStopPost` hook writes `offsite_mirror_success` /
`offsite_mirror_last_run_timestamp_seconds` to a separate
`offsite-mirror-run.prom`. A probe that cannot reach the NAS dies before it
writes anything, so the previous payload stands untouched and the outcome file
alone carries the failure — the rules keep evaluating known-old data while
`OffsiteMirrorProbeFailed` says how old it is.

## NAS RAID probe

Hourly (`nas-raid.timer` → `nas-raid.sh`, non-persistent at `:23`), one SSH
connection invokes the forced command with the `raid` token (reading
`/proc/mdstat`) and publishes to `nas-raid.prom`:

- `nas_raid_array_expected{array}` — declared expected arrays, from
  `offsite_mirror_raid_arrays`, so `NasRaidDegraded` catches a vanished array.
- `nas_raid_expected_active_disks{array}` — optional partial-bay overrides, from
  `offsite_mirror_raid_expected_active`. On a 4-bay Synology with 3 populated
  bays, DSM's chassis-wide root and swap mirrors (`md0`, `md1`) read
  `[4/3] [UUU_]` when healthy; scoping the override to those lets `/proc/mdstat`'s
  own `active < total` stay authoritative for full-width data arrays (`md2`,
  `md3`) across bay expansions and for any undeclared array DSM creates.
- `nas_raid_active_disks{array}` and `nas_raid_total_disks{array}` — parsed from
  each array's `[total/active] [U_]+` status line (`inactive` arrays publish
  `active_disks` `0` and no `total_disks`).
- `nas_raid_resync_active{array}` — `1` while `/proc/mdstat` reports an active
  `check`, `repair`, `resync`, `recovery` or `reshape` progress percentage, else
  `0` (`resync=DELAYED`/`PENDING` stay `0`). Covers the mdraid parity-scrub and
  rebuild phases, not DSM's preceding Btrfs filesystem scrub phase (reading
  Btrfs scrub status needs root on the NAS).

The probe fails closed on SSH errors or output missing the `Personalities :`
header, leaving `nas-raid.prom` untouched while `ExecStopPost` writes
`nas_raid_success` and `nas_raid_last_run_timestamp_seconds` to
`nas-raid-run.prom`.

`offsite_mirror_textfile_dir` must match the `node_exporter` role's
`node_exporter_textfile_directory`, or every file falls outside the collector's
glob and every rule matches an empty vector; `ScheduledJobMetricMissing` is what
catches that. `offsite_mirror_oncalendar` and `offsite_mirror_raid_oncalendar`
set the cadences the alert windows are sized against.

## The operator step this role cannot do

The NAS is not in the inventory and nothing in this repo may configure it, so
installing the forced-command script and public key, and seeding `known_hosts`,
are manual steps. Until they are done every run fails, and the only signals are
`ScheduledJobMetricMissing` (from the first hour, until a run writes the
outcome metric) and then `NasRaidProbeFailed` / `OffsiteMirrorProbeFailed`.

On `auspex`, after the first apply, print the probe's public key and pre-seed
`known_hosts` (verify the scanned fingerprint against DSM before trusting it):

```console
sudo cat /etc/offsite-mirror/id_ed25519.pub
sudo sh -c 'ssh-keyscan -H administratum > /etc/offsite-mirror/known_hosts'
```

On `administratum` (DSM):

1. Install `roles/offsite_mirror/files/nas-probe.sh` at
   `/usr/local/bin/nas-probe.sh`, owned by `root:root` with mode `0755`. Placing
   it in a `root`-owned directory outside the login account's home prevents the
   account from replacing the script and survives DSM 7 updates.
2. Add the public key from `auspex` to the `jonny` account's
   `~/.ssh/authorized_keys` (matching `offsite_mirror_nas_user`), with `~/.ssh`
   at `0700`, `authorized_keys` at `0600`, and home-directory permissions/ACLs
   tightened for DSM's `StrictModes` — DSM's sshd refuses looser modes silently.
   Prefix the key with the forced-command restriction:

   ```text
   restrict,command="/usr/local/bin/nas-probe.sh" ssh-ed25519 AAAA... offsite-mirror@auspex
   ```

DSM's `sshd` permits SSH only for `administrators` and sets non-admin login
shells to `/sbin/nologin` (which aborts OpenSSH's `command="..."` dispatch), so
reusing `jonny` avoids adding a second `administrators` account while the
forced command confines this key. `nas-probe.sh` dispatches strictly on
`SSH_ORIGINAL_COMMAND` (`offsite` or `raid`) and exits non-zero with no output
for any other command, so a compromised `auspex` key cannot open a shell or
read `[repo_N]` credentials from `synobackup.conf`.

Verify from `auspex`:

```console
sudo systemctl start offsite-mirror.service && sudo systemctl start nas-raid.service
sudo grep -E '^(offsite_mirror|nas_raid)_success' \
    /var/lib/node_exporter/textfile_collector/offsite-mirror-run.prom \
    /var/lib/node_exporter/textfile_collector/nas-raid-run.prom
```

`1` on both means the reads worked; the payload files beside them then name
every task, folder and mdraid array.

`StrictHostKeyChecking=yes` (controlled by
`offsite_mirror_strict_host_key_checking`) verifies the NAS against the
pre-seeded `/etc/offsite-mirror/known_hosts` on every connection — unpinned or
changed host keys are refused rather than trusted on first use. Re-pin after a
legitimate DSM host-key rotation by re-running the `ssh-keyscan` command above.

## Why not the manifest cache

The probe used to read the run manifest DSM caches under
`/volume1/@tmp/synobackup_cache` — what the last run copied rather than what the
task is configured to copy. DSM refreshes that cache only when something asks it
for the target's details, and on this NAS that was Active Insight's agent, a few
minutes after every run. Once Active Insight was uninstalled the cache stopped
moving while every run still succeeded, and `OffsiteMirrorTaskOverdue` fired on
backups that were current.

The configured folder set loses little: the five-week gap this role exists for
was a folder missing from the task's configuration, which this still sees, and a
configured folder that fails to copy fails the run, which the last result reports.

The configuration also holds every target's credentials. `files/nas-probe.sh`
runs `awk` on the NAS under the forced command and passes on only `name` and
`backup_folders` from `[task_N]` sections, so nothing from a target's section
reaches `auspex`; the role's molecule scenario asserts both that target secrets
do not reach the payload and that `nas-probe.sh` rejects any command other than
`offsite` or `raid`.

## Variables

`defaults/main.yml`: `offsite_mirror_nas_user`, `offsite_mirror_nas_host`,
`offsite_mirror_tasks`, `offsite_mirror_raid_arrays`,
`offsite_mirror_raid_expected_active`, `offsite_mirror_ssh_key`,
`offsite_mirror_known_hosts`, `offsite_mirror_strict_host_key_checking`,
`offsite_mirror_textfile_dir`, `offsite_mirror_oncalendar`,
`offsite_mirror_raid_oncalendar`, `offsite_mirror_script`,
`offsite_mirror_metric_script`, `offsite_mirror_raid_script`,
`offsite_mirror_raid_metric_script`. DSM's own paths (the two Hyper Backup
files and `/proc/mdstat`) live inside `files/nas-probe.sh` on the NAS rather
than being passed over SSH.

`offsite_mirror_tasks` and `offsite_mirror_raid_arrays` are empty by default and
rejected at converge: both are declarations the alert rules measure the NAS
against, so they belong in the play — keep `offsite_mirror_tasks` in step with
the DSM tasks and `docs/backups.md`, and drop `offsite_mirror_raid_expected_active`
if Bay 4 is populated.

## Alerts

- `prometheus` `backups` group: `OffsiteMirrorCoverageMissing` (a declared repo
  absent from a task that has run), `OffsiteMirrorTaskUnverified` (no result for
  a declared task — its `absent()` companion),
  `OffsiteMirrorTaskFailed`, `OffsiteMirrorTaskOverdue`, and the
  `OffsiteMirrorProbeFailed` / `OffsiteMirrorProbeOverdue` pair for the probe
  itself.
- `prometheus` `hardware` group: `NasRaidDegraded` (any array with
  `active < expected_active` where overridden or `active < total`, `active == 0`,
  or a declared array absent from `/proc/mdstat`), plus `NasRaidProbeFailed`
  (two consecutive hourly failures) and `NasRaidProbeOverdue`.

Wired onto `auspex` alone: it is where Prometheus and node_exporter already are,
and the NAS runs no exporter of its own, so every series above carries auspex's
instance label alongside the NAS task or array name.
