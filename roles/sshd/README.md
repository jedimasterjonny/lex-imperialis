# sshd

Key-only SSH via a hardening drop-in. sshd keeps the first value it reads
for each keyword and the shipped config includes `sshd_config.d` ahead of
its own settings, so the drop-in overrides the defaults without touching
the vendor file.

- Password and keyboard-interactive auth off; root stays
  `prohibit-password` because provisioning and the molecule full-VM tiers
  reach fresh hosts as root with keys.
- X11, agent, tunnel, and Unix-socket stream-local forwarding off.
- TCP forwarding controlled by `sshd_allow_tcp_forwarding` (default `"no"`;
  accepts `"no"`, `"local"`, or `"yes"`, validated by `sshd -t`). Set `"local"`
  on hosts where the operator uses `ssh -L` to reach loopback-bound services.
- No algorithm pinning: every peer's OpenSSH defaults already exclude weak
  crypto. The one exception is opt-in: `sshd_pq_kex_only: true` narrows key
  exchange to the post-quantum hybrids. A client offering none is refused
  before it authenticates, so check who logs in to a host before setting it.
  The pin names its algorithms, and sshd will not start on a name it does not
  know: `sshd -t` covers that at apply time, not an OpenSSH update that later
  drops one.
- `LogLevel VERBOSE` records the key fingerprint used for each login.
- `sshd -t` validates the drop-in before it lands; changes reload the
  daemon rather than restart it.
