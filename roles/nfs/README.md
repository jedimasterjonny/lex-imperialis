# nfs

NFS client: each entry in `nfs_shares` (`name`, `server`, `export`;
per-host, empty by default) mounts `server:export` at `/nfs/<name>` with an
fstab entry. Options are pinned for the NAS link — v4.1 (the NAS rejects 4.2),
1 MiB rsize/wsize, `hard` so a stalled server retries instead of returning I/O
errors, `noatime`, `nosuid`, `nodev`, `noexec` so a compromised NAS cannot
supply executable, setuid, or device files, `_netdev`, `nconnect=4` so one bulk
reader cannot queue the rest of the host's I/O behind it on a single transport.

The role also drops a no-op `/etc/NetworkManager/dispatcher.d/nfs`, shadowing the
stock script of that name — NM resolves `/etc` ahead of `/usr/lib`. The stock one
unmounts the fstab NFS entries on any interface-down event, gating each on a 2s
ICMP probe to the server from another interface; the NAS drops ICMP while serving
NFS, so that gate never holds and every down event unmounts every share. Its
remount branch is gated on `nfs-client.target`, disabled on every host here, so
the unmount is one-way. `hard` already covers an outage: I/O blocks and resumes.
Skipped where NetworkManager is absent. Debian's NetworkManager ships no such
script, so on `auspex` the no-op shadows nothing.

Two distributions: `auspex` mounts the backup share on Debian, where the client
package is `nfs-common` — the role's one branch, in `nfs_package`.

CI coverage: the billable full-VM tier (`hetzner`) launches one platform, on
openSUSE Leap 16, but the fleet runs this on Tumbleweed, MicroOS and Debian;
validate both arms locally with `make test-vm` (the libvirt tier boots a
Tumbleweed and a Debian VM).
