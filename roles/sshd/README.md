# sshd

Key-only SSH via `/etc/ssh/sshd_config.d/00-hardening.conf`. sshd keeps the
first value it reads for each keyword and the shipped config includes
`sshd_config.d` ahead of its own settings, so `00-` sorts first and overrides
later drop-ins and vendor defaults without touching the vendor file. Any legacy
`/etc/ssh/sshd_config.d/40-hardening.conf` or bootstrap
`/etc/ssh/sshd_config.d/00-bootstrap.conf` (which would otherwise sort ahead of
`00-hardening.conf`) is removed.

- `AuthenticationMethods publickey`; password, keyboard-interactive, GSSAPI,
  and host-based auth, empty passwords, and user environments off.
- `sshd_permit_root_login` (default `"no"`) controls `PermitRootLogin`.
  `sshd_remove_root_authorized_keys` (default `true`) removes
  `/root/.ssh/authorized_keys`, leaving any `.pre-hardening` backup untouched.
- `sshd_allow_users` (default `[]`) emits `AllowUsers` when non-empty.
- `sshd_max_auth_tries` (`3`), `sshd_login_grace_time` (`30`),
  `sshd_client_alive_interval` (`300`), and `sshd_client_alive_count_max` (`2`)
  bound authentication attempts and idle sessions.
- X11, agent, tunnel, and Unix-socket stream-local forwarding off.
- TCP forwarding controlled by `sshd_allow_tcp_forwarding` (default `"no"`;
  accepts `"no"`, `"local"`, or `"yes"`, validated by `sshd -t`).
  `sshd_permit_open` (default `""`) emits `PermitOpen` when non-empty and
  `sshd_allow_tcp_forwarding` is `"local"` or `"yes"`.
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
