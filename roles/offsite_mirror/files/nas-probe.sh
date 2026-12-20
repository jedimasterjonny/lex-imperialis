#!/bin/sh
# Forced-command probe installed manually on the Synology DSM NAS at
# /usr/local/bin/nas-probe.sh (root:root, 0755, in a root-owned directory
# outside the login user's home and preserved across DSM 7 updates) and bound to
# the auspex probe key in ~jonny/.ssh/authorized_keys with:
#   restrict,command="/usr/local/bin/nas-probe.sh" <pubkey>
#
# Security contract: SSH_ORIGINAL_COMMAND is the only client-supplied input and
# is matched strictly against an allowlist of two fixed tokens (`offsite` and
# `raid`). Any other value — empty, shell metacharacters, `sh -s`, etc. — exits
# non-zero without emitting anything.
#
# DSM's default paths are optional positional parameters only so local Molecule
# tests can supply fixture files directly. Under authorized_keys
# `command="/usr/local/bin/nas-probe.sh"`, OpenSSH passes zero positional
# arguments and delivers client input solely in SSH_ORIGINAL_COMMAND, so a
# remote caller can never influence these paths.
set -eu

hb_config="${1:-/usr/syno/etc/packages/HyperBackup/synobackup.conf}"
hb_last="${2:-/volume1/@appdata/HyperBackup/last_result/backup.last}"
mdstat_path="${3:-/proc/mdstat}"

# <file>|<section>|<key>|<value>, one line per wanted key of a [task_N] section.
# synobackup.conf also holds every target's credentials under [repo_N], so awk
# filters strictly on [task_N] and only the listed keys ever leave the NAS.
pick() {
    awk -v tag="$1" -v keys="$2" '
        /^\[/ { sec = substr($0, 2, index($0, "]") - 2); next }
        sec ~ /^task_[0-9]+$/ {
            i = index($0, "=")
            if (i > 1 && substr($0, 1, i - 1) ~ keys)
                print tag "|" sec "|" substr($0, 1, i - 1) "|" substr($0, i + 1)
        }' "$3" 2>/dev/null || true
}

case "${SSH_ORIGINAL_COMMAND:-}" in
    offsite)
        pick conf '^(name|backup_folders)$' "$hb_config"
        pick last '^(result|error_code|last_backup_success_time|start_time|end_time)$' "$hb_last"
        # Always zero. Absent or unreadable Hyper Backup files produce empty
        # output, which auspex publishes as an unverified task set; reserving
        # non-zero exits for SSH failures keeps "the probe cannot reach the NAS"
        # distinct from "DSM moved or tightened Hyper Backup's files".
        exit 0
        ;;
    raid)
        exec cat "$mdstat_path"
        ;;
    *)
        exit 1
        ;;
esac
