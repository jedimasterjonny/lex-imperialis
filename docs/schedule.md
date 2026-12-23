# Schedule

Everything scheduled across the estate, in `Europe/London`. Out of scope:
distro-stock timers (snapper, logrotate, fstrim, `e2scrub_all`,
`dpkg-db-backup`), which arrive with the package and are left at its defaults,
and in-process poll loops (unpoller, cadvisor housekeeping, Prometheus's scrape
and evaluation), which hold no wall-clock slot to collide with anything. The
code is authoritative and nothing checks this page against it, so a changed
timer drifts from it silently: edit the owner first, then this.

One clock. The fleet hosts, the NAS, the UniFi controller and Cloud Scheduler
for `exactis-backup` all keep `Europe/London`, so every row moves with BST
together and the spacing between any two of them holds all year. The time below
is what an operator types into DSM, the UniFi console, Terraform or an
`*_oncalendar`. Two external schedulers are UTC — GitHub Actions cron
(`terraform drift plan`, landing 06:41 local in winter and 07:41 in summer) and
Hetzner Console (`port-wander` automated snapshots, Friday 05:00 UTC, landing
05:00 in winter and 06:00 in summer); GCP picks the hour within Sunday for
Firestore weekly scheduled backups.

Both UK transitions land at 01:00 on a Sunday, so 01:00–02:00 is skipped in
spring and runs twice in autumn. The two weekly rows in that hour —
`podman_backup` on rogue-trader (Wed 01:00) and `home_backup` on solar (Thu
01:00) — never meet it. Four interval timers do, daily: `arbites`,
`beets-pipeline`, `nas-raid` and `inquisition` lose their ticks in that hour
each spring and repeat them each autumn, which for a reconcile, a poll and two
health checks is nothing. Keep new daily and Sunday jobs out of that hour.

The **Owner** column names what to edit: a var in the host's play or the role's
defaults, or a static timer file. Rows owned by DSM, UniFi, Hetzner or macOS are
set on the device or provider — no gate, no review, no diff. The DSM backup and
mirror tasks and the `exactis` R2 export are at least watched from outside by
`offsite_mirror` and `r2_mirror`, `scholam`'s `r2_pull` mirror publishes its own
run metrics (`R2PullFailed` / `R2PullOverdue`), and the UniFi device update is
watched by `UnifiFirmwareUpdatePending`, which reads the outcome rather than the
schedule:
any 8-day span contains a window, so an update still pending across one has sat
through it. `nas-raid` records the mdraid parity-scrub phase in `/proc/mdstat`
while it runs (unalerted), not the Btrfs scrub (which needs root on the NAS);
nothing watches the monthly scrub's schedule or outcome, the DSM immutable
snapshots, the Hetzner `port-wander` snapshots, the `exactis` Firestore weekly
backups, the two R2 integrity checks, the controller auto-backup, the WAN speed
test or Time Machine.

`autoupdate` carries `RandomizedDelaySec=2h`, so its rows open a two-hour window
rather than name a fire time. An apply in progress on the host defers the update,
then its reboot, by up to 15 minutes each.

UniFi updates on two rows, not one: managed devices first, the console's own OS
and Application two hours later, so a bad device batch surfaces while the
controller that has to fix it is still up. Do not take the day or hour from the
Network API: `setting/mgmt` still reports the older combined scheme's
`auto_upgrade_hour`, which is vestigial and disagrees with the console.

## Weekly

| Time (Europe/London) | Job | Owner |
| --- | --- | --- |
| Mon 00:00 | `btrfs-balance` — solar, scholam, rogue-trader | `btrfsmaintenance_balance_period` |
| Mon 03:00 | `autoupdate` — solar | `autoupdate_oncalendar`, role default |
| Mon 06:41 winter, 07:41 summer | terraform drift plan | `.github/workflows/terraform.yml` |
| Tue 03:00 | `autoupdate` — auspex | `autoupdate_oncalendar`, `auspex.yml` |
| Tue 03:00 | `photos-backup` → port-wander | DSM task config |
| Wed 00:00 | `podman_backup` — solar | `podman_backup_oncalendar`, `solar.yml` |
| Wed 00:30 | `podman_backup` — auspex | `podman_backup_oncalendar`, `auspex.yml` |
| Wed 01:00 | `podman_backup` — rogue-trader | `podman_backup_oncalendar`, role default |
| Wed 02:00 | `podman-backup` → port-wander | DSM task config |
| Wed 06:00 | `podman-backup-r2` → reclusiam | DSM task config |
| Wed 07:00 | `autoupdate` — rogue-trader | `autoupdate_oncalendar`, `rogue-trader.yml` |
| Wed 22:00 | `exactis-backup` Cloud Run Job → R2 `librarium` | `terraform/gcp-exactis.tf` |
| Wed 23:00 | `r2_pull` — scholam (`librarium` → `/home/jonny/backups/exactis/`) | `r2_pull_oncalendar`, role default |
| Thu 01:00 | `home_backup` — solar | `home_backup_oncalendar`, role default |
| Thu 02:00 | `home_backup` — scholam | `home_backup_oncalendar`, `scholam.yml` |
| Thu 03:00 | `home_backup` — rogue-trader | `home_backup_oncalendar`, `rogue-trader.yml` |
| Thu 04:00 | `home-backup` → port-wander | DSM task config |
| Thu 06:00 | `home-backup-r2` → reclusiam | DSM task config |
| Fri 03:00 | `autoupdate` — scholam | `autoupdate_oncalendar`, `scholam.yml` |
| Fri 05:00 winter, 06:00 summer | `port-wander` automated read-only snapshot (keep 8) | Hetzner Console (UTC) |
| Fri 08:00 | `home-backup-r2` integrity check | DSM task config |
| Sat 03:00 | UniFi update — managed devices | UniFi console |
| Sat 05:00 | UniFi update — OS and Application | UniFi console |
| Sat 06:10 | `podman-image-prune` — auspex, rogue-trader, scholam, solar | `roles/podman/files/podman-image-prune.timer` |
| Sun 03:30 | `tumbleweed-image-refresh` — scholam | `libvirt_image_refresh_oncalendar` |
| Sun 06:17 | `smartmon` short self-test — auspex, scholam, solar | `smartmon_short_test_weekday` |
| Sun 08:00 | `podman-backup-r2` integrity check | DSM task config |
| Sun (GCP window) | `exactis` Firestore weekly backups (`(default)` + `scenarios`, 14w retention) | `terraform/gcp-exactis.tf` |

## Daily and monthly

| Time (Europe/London) | Job | Owner |
| --- | --- | --- |
| 00:00 | UniFi WAN speed test | UniFi console |
| 00:30 | `wordpress-db-dump` — rogue-trader | `roles/wordpress/files/wordpress-db-dump.timer` |
| 04:00 | `beets-library` — solar | `arr_beets_library_oncalendar` |
| 05:00 | immutable WORM btrfs snapshots — `scriptorum` (30d lock), `astropath` & `xenos` (14d lock) | DSM Snapshot Replication |
| 06:17 | `smartmon` — auspex, scholam, solar | `smartmon_oncalendar` |
| 06:53 | recyclarr sync — solar, by the server's own scheduler in its `TZ` | `arr_recyclarr_cron_schedule` |
| 11:17 | `offsite_mirror` probe — auspex | `offsite_mirror_oncalendar` |
| 11:47 | `r2_mirror` probe — auspex | `r2_mirror_oncalendar` |
| 1st 00:00 | `btrfs-scrub` — solar, scholam, rogue-trader | `btrfsmaintenance_scrub_period` |
| 1st 00:30 | UniFi controller auto-backup | UniFi console |
| 15th 06:17 | `smartmon` long self-test — auspex, scholam, solar | `smartmon_long_test_day` |
| — | monthly btrfs scrub — both NAS arrays | DSM Storage Manager |

## Intervals

No wall-clock time to shift; a fixed anchor is local where one exists.

- 30 s — `arr-wireguard-refresh`, solar (`arr_wireguard_refresh_interval`)
- 1 min — `wireguard-refresh`, rogue-trader (`wireguard_client_interval`)
- 5 min — `wordpress-cron`, rogue-trader (`roles/wordpress/files/wordpress-cron.timer`)
- 10 min — `beets-pipeline`, solar (`arr_beets_pipeline_oncalendar`)
- 15 min, +2 min jitter — `arbites` fleet reconcile, scholam (`arbites_oncalendar`, `arbites_randomized_delay`)
- hourly at :23 — `nas-raid` probe, auspex (`offsite_mirror_raid_oncalendar`)
- hourly at :37 — `inquisition`, auspex, rogue-trader, solar (`inquisition_oncalendar`)
- hourly, best-effort while the laptop is on the network — Time Machine (macOS)
- 6 h from 00:00 local — `wordpress-update-check`, rogue-trader (`roles/wordpress/files/wordpress-update-check.timer`)
- 6 h from 00:20 local — `wordpress-boost`, rogue-trader (`roles/wordpress/files/wordpress-boost.timer`)

Renovate fires on its own cadence, not a schedule of ours, but `renovate.json`
sets one `Europe/London` window: PRs for `wordpress`, `claude-code-action` and
`renovatebot/pre-commit-hooks` are created before 05:00 on Mondays. Plex image
bumps are held off automerge for review.
