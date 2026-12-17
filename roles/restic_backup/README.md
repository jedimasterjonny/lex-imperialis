# restic_backup

The fleet's restic backup engine. Installs restic, renders a per-host backup
script and its node_exporter outcome metric, and drives them from a systemd timer
(persistent), pruning to `restic_backup_keep_weekly` / `_keep_monthly` and ending
each run in a `restic check` that verifies repository integrity — a failed check
fails the service, so a `*BackupFailed` alert catches silent structural
corruption the snapshot and prune steps leave unverified, instead of it surfacing
only at restore. The check runs last (after the container restart in
podman-volumes mode), so it adds no downtime. By default it also re-hashes the
data packs, catching bit-rot the metadata check cannot: each run reads one
deterministic `1/N` slice (restic's `n/t` subset), rotating by ISO week so the
whole repo is re-read roughly every `restic_backup_check_read_data_weeks` runs
(default 10). The `n/t` slice is stable across the retry below, so a real fault
fails every attempt and pages rather than being dodged by a re-drawn random
subset. Set the var empty (or 0) to revert to a metadata-only check. Each restic
call is retried: the astropath NFS mount intermittently serves a spurious ENOENT
mid-run that would otherwise fail an isolated operation.

Each run clears stale locks before it starts. restic does not skip a lock whose
owning process is dead when it takes its own, so an interrupted ad-hoc `restic` —
a killed `restic ls` is enough — leaves one that refuses the exclusive
`forget --prune` and fails every scheduled run until it is removed by hand, with
the snapshot itself already saved. `restic unlock` drops only stale locks, so a
genuinely concurrent run keeps its own; `--retry-lock` is no use, since it
re-checks the same lock and refuses just the same.

Retention groups snapshots by `host,tags`, not restic's default `host,paths`: in
podman-volumes mode the paths are the volume mountpoints, so adding or removing a
container would otherwise open a fresh retention group and freeze the old one,
its snapshots pinned as that group's newest weeklies and never ageing out.
`restic_backup_tag` is fixed per consumer where the source set is not, so one
repository keeps one retention lineage.

The repo lives at `<restic_backup_root>/<hostname>-<restic_backup_name>-backup`,
unlocked by a password rendered to `restic_backup_password_file` (0600 root) from
a host-scoped vault var. One key per host, not one per fleet: the export carries
every host's repos and is mirrored to a third party, so a host that is
compromised must not be able to open another host's backups. An empty
`restic_backup_password` is rejected at converge. Assumes the `nfs` role has
mounted the target; podman-volumes mode also assumes `podman`.

The unit's `RequiresMountsFor=` makes the share's fstab mount unit a hard
requirement on every fleet host. A share that is mounted but dead — the NAS down
under a `hard` mount — starts the service, which the start timeout kills, so
`*BackupFailed` fires as usual. A share merely unmounted is mounted by the
timer's start job and the run proceeds; one that cannot be mounted — the NAS
down, the export refused — fails that job instead: the service never starts,
its `ExecStopPost` never writes `<name>_backup_success 0`, and `*BackupFailed`
cannot fire — `NfsShareUnmounted` pages within ten minutes, and
`*BackupOverdue` eight days after the last run, success or failure, since the
timestamp advances on every run. The guard below is the second line, for a
share that goes away after the mount job succeeded.

`restic_backup_root` must be a live mountpoint, asserted before explicit
initialisation, before opening the repository, and again before the snapshot is
written — not once at the top, because in podman-volumes mode the quiesce runs
in between and stopping the last podman bridge is itself what fires the
NetworkManager event that unmounts the `_netdev` share (see `roles/podman`).
Unmounted, the mountpoint directory remains on the root filesystem, so an
unguarded run could land a shadow repo there instead of on the share.

Scheduled runs never auto-initialise a missing repository: `restic snapshots`
must succeed before the backup proceeds, so a wiped or missing repository fails
loudly and trips `*BackupFailed` rather than silently creating a brand-new empty
repo and reporting `*_backup_success 1`. Bootstrap a new host's repository
explicitly once with `/usr/local/sbin/<name>-backup.sh --init` (which checks
`mountpoint`, refuses if `config` already exists, and runs `restic init`).

Consumers `include_role` this engine and set the vars — `podman_backup` and
`home_backup` are the two. The on-NAS repos are mirrored off-site out of band by
five NAS-side Synology Hyper Backup tasks — three to the Hetzner storage box, two
to Cloudflare R2 — each covering a named list of repos, so a new repo under
`astropath` inherits none of them. See [`docs/backups.md`](../../docs/backups.md)
for the full backup architecture and
[`docs/disaster-recovery.md`](../../docs/disaster-recovery.md) for recovery.

## Variables

Every var carries a default except the three a consumer must set. The repo path,
script and unit basenames, and the metric names all derive from
`restic_backup_name`, so a consumer that sets `name: home` gets a
`home-backup.service`/`.timer`, a `home-backup.sh` script, a `<hostname>-home-backup`
repo, and the `home_backup_*` metrics below.

Consumer-set (no default):

- `restic_backup_name` — short identity; everything above derives from it.
- `restic_backup_description` — human phrase for the unit descriptions.
- `restic_backup_oncalendar` — systemd `OnCalendar` for the timer.

Tunable (defaulted): `restic_backup_root`, `restic_backup_tag`,
`restic_backup_paths`, `restic_backup_excludes`, `restic_backup_podman_volumes`,
`restic_backup_podman_volume_excludes`,
`restic_backup_script_dir`, `restic_backup_textfile_dir`,
`restic_backup_keep_weekly`, `restic_backup_keep_monthly`,
`restic_backup_check_read_data_weeks`, `restic_backup_timeout_start_sec`,
`restic_backup_package`.

`restic_backup_timeout_start_sec` (default `1h`) caps a run. `Type=oneshot`
disables the start timeout altogether rather than inheriting
`DefaultTimeoutStartSec`, so unset means *infinity*: with `hard` NFS a wedged call
holds the unit in `activating` indefinitely, and in podman-volumes mode it does so
with the quiesced containers stopped. Nothing else covers that — `SystemdUnitFailed`
excludes these units by regex, and a unit stuck in `activating` never reaches
`failed`. On expiry the script takes SIGTERM, its EXIT trap restarts the
containers, and the failed unit trips the usual `*BackupFailed` alert.

## Modes

- **Path backup** (default) — snapshots the absolute paths in
  `restic_backup_paths`. No quiescing: the snapshot is crash-consistent.
- **Podman-volumes** (`restic_backup_podman_volumes: true`) — the sources are the
  host's podman volume mountpoints, enumerated at run time; the containers
  mounting them are quiesced for a consistent snapshot and always restarted (a
  trap, so they return even if the backup fails). Which running container
  mounts which volume comes from `podman inspect` — quadlet labels each
  container with its unit, and the mounts are whatever the unit wrote, in any
  form — not from a parse of the quadlet files.
  The service is additionally ordered `After=multi-user.target` in this mode. The
  timer is `Persistent=true`, so a host that was off over its window fires a
  catch-up run at boot, and unordered that run races the quadlet units' start —
  the quiesce finds none of them running yet, stops nothing, and the containers
  then start into a snapshot in progress. Every quadlet unit is `Type=notify`
  with `Before=multi-user.target`, so the target is reached only once each
  container has signalled ready. Ordering only, so a container that fails to
  start delays nothing, and a no-op for the normal scheduled run. Path mode does
  not take this ordering — it has nothing to quiesce. Deliberately not an "the
  quiesce stopped at least one unit" assertion instead: a fleet stopped for
  maintenance quiesces nothing and is genuinely consistent, so that would fail
  correct runs.
  This mode also installs `<name>-restore.sh`, the inverse of the backup for
  disaster recovery: run it on a host **after its play has converged**. It takes
  an optional snapshot ID (default `latest`; IDs starting with `-` are rejected),
  so a recovery can skip past a bad
  snapshot instead of being stuck with whichever is newest, `--yes` to confirm
  unattended (required when stdin is not a terminal), and repeatable
  `--exclude-volume <name>` flags to skip specific host volumes without
  extracting them to scratch or touching the live volumes; an unknown volume
  name is refused before anything is read so a typo cannot silently restore an
  excluded volume. A path backup restores by hand with `restic restore`.

  The quiesce stops only a container with something in the snapshot to keep
  consistent: one mounting no named volume (cadvisor, node_exporter, the
  exporters) rides through the run, and so does one whose named volumes are all
  in `restic_backup_podman_volume_excludes`, the volumes left out of the
  snapshot. One that also mounts an included volume is stopped like any other,
  so a volume added later to a container that stays up is never snapshotted
  live. A container no unit owns — an ad-hoc `podman run`, as rogue-trader's
  wp wrapper and database dump are for seconds at a time — has nothing to
  stop: one holding a volume in the snapshot is logged and snapshotted live,
  as it always was. The restore takes its stop set differently, from the
  `.container` files in the quadlet directory, refusing when that glob matches
  nothing: an ad-hoc container is stopped by neither, and a `.kube` or
  subdirectory quadlet — none deployed — would be quiesced by the backup only
  (a pod's members are `.container` files, so the glob sees them). One refusal
  guards the exclusion itself: a name matching no volume on the host — renamed
  under it, or a typo — would otherwise return that volume to the snapshot and
  its container to the quiesce while reporting success. A volume not created
  yet, because its container has never started, trips the same refusal; the
  message names the missing volume, the page the host. The restore already leaves a host
  volume the snapshot lacks untouched, so an excluded volume is never restored.

  The restore reads the **whole snapshot into a scratch target first** with
  `--sparse` (preserving file holes so sparse files cannot trigger ENOSPC
  expansion on restore) and swaps it into the live volumes only once that has
  succeeded, so a repository that is unreachable, truncated or bit-rotted costs
  nothing: the volumes are untouched and the containers never stop. That ordering
  is the point. A `restic restore --dry-run` precheck resolves snapshot *metadata*
  only — it passes a repository whose data packs are missing or corrupt — so
  anything that wipes before the real read can destroy live data on a repo that
  looked sound. The units are quiesced only for the swap, which is a local rename
  (restic has already restored ownership, mode and SELinux label), and are
  restarted only if the swap completed: one that fails part-way deliberately
  leaves them down and keeps the scratch copy rather than serving half-restored
  data. Peak disk use is roughly double the restored set for the duration.

  The volume sets are compared both ways, once the scratch copy is in hand and
  before anything live is touched. A volume the host has and the snapshot does
  not is left alone rather than emptied; one the snapshot has and the host does
  not is the direction that loses data — nothing here creates a volume, so it
  would be restored nowhere — and it is named, in a block above the confirmation,
  and skipped. The confirmation sits at that point rather than before the read,
  so it can report what will actually be swapped, `n` of this host's `m`, plus
  the skip count: from a terminal it wipes nothing without a `y`, and without a
  terminal it refuses unless `--yes` is passed. Even with `--yes`, it stops when
  the snapshot holds a volume absent on the host instead of swapping the rest
  and exiting 0 — re-run from a terminal without `--yes` to confirm skipping it.
  A `y` is then never spent on a repository that turns out to
  be unreadable, at the cost of a session dropped at the prompt discarding the
  scratch copy — run it under `tmux`.

## Alerting and metrics

An `ExecStopPost` hook writes the run's outcome to
`restic_backup_textfile_dir/<name>-backup.prom` — `<name>_backup_success` (1/0,
from systemd's `$SERVICE_RESULT`) and `<name>_backup_last_run_timestamp_seconds`.
node_exporter scrapes that file (its `node_exporter_textfile_directory` must
match), and the `prometheus` role turns a failed or missed run into an
Alertmanager notification (`PodmanBackupFailed`/`Overdue`,
`HomeBackupFailed`/`Overdue`). A failed `restic check` trips the same metric, so a
`*BackupFailed` that persists while fresh snapshots still land points at
repository corruption rather than a failed run — inspect
`journalctl -u <name>-backup` and recover per
[`docs/disaster-recovery.md`](../../docs/disaster-recovery.md).

The backup script writes size and churn stats atomically to a separate file,
`restic_backup_textfile_dir/<name>-backup-stats.prom`, after `restic backup`,
`restic forget --prune`, and any quiesced container restarts succeed (before
`restic check`): a failure before that point leaves the previous stats untouched
while `<name>-backup.prom` records the failure.

- `<name>_backup_added_stored_bytes` — packed bytes added to the repository by
  `restic backup` (`data_added_packed`).
- `<name>_backup_repacked_bytes` — kept bytes rewritten into new packs by
  `restic forget --prune` (`repack - repack_remove`, `0` when nothing was
  pruned or repacked). Read from restic's JSON prune summary on restic >= 0.20
  and parsed from text prune output on Debian 13's restic 0.18.
- `<name>_backup_snapshot_bytes` — total logical bytes processed by the latest
  snapshot (`total_bytes_processed`).
- `<name>_backup_volume_bytes{volume="<volume>"}` — podman-volumes mode only:
  apparent size (`du -sb`) of each included volume, measured while containers
  are quiesced.
