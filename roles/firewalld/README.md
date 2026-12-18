# firewalld

Enables firewalld and manages openings in the default zone (`public`), optional
custom zones, and cross-zone/host policies. Untouched zone defaults and
interfaces are preserved rather than wiping the zone.

Installs through `ansible.builtin.package`, so it serves `auspex` on Raspberry Pi
OS as well as the openSUSE hosts. `firewalld_packages` needs no distro arm:
`firewalld` and `python3-firewall` are already the Debian names, and firewalld's
vocabulary is the same under both. On `zypper` hosts, `python3-firewall`
resolves through a virtual `Provides`, so an `rpm --query --whatprovides --`
probe guards the install rather than `package_facts` (`roles/CLAUDE.md`); Debian
skips the probe and runs apt directly.

## Variables

- `firewalld_log_denied` (`"unicast"`): sets firewalld's `LogDenied` value via
  `firewall-cmd --set-log-denied` (runtime and permanent) when it differs from
  `--get-log-denied`. Empty string leaves it untouched.
- `firewalld_services` and `firewalld_ports`: openings in the default zone
  (`ssh` is the baseline; override the list when opening more).
- `firewalld_rich_rules`: full rich-rule strings in the default zone, chiefly
  for source-scoped ports.
- `firewalld_purge_rich_rules` (`true`): authoritatively prunes rich rules in
  the default zone and every zone declared in `firewalld_zones` that are absent
  from the declared lists, using firewalld's own `Rich_Rule` parser for
  canonical comparison so DHCP lease changes or retired rules leave no stale
  openings behind. Set `false` during recovery converges riding an ad-hoc WAN
  rich rule.
- `firewalld_disabled_services` and `firewalld_disabled_ports`: services and
  ports removed from the default zone. Removals run after openings, rich rules
  and zone bindings so disabling stock `ssh` cannot drop a session before a
  source-scoped `ssh` rule is in place.
- `firewalld_zones`: dict keyed by zone name, each accepting optional `target`,
  `interfaces`, `sources`, `services`, `ports` and `rich_rules`. Zone creation
  and target changes flush a reload before immediate rules apply; openings apply
  before interface/source bindings so moving a live interface into its own zone
  cannot drop an active session.
- `firewalld_disabled_zones`: custom zones deleted permanently after policy
  updates drop references to them.
- `firewalld_policies`: dict keyed by policy name, each accepting
  `ingress_zones`, `egress_zones`, optional `target` (`CONTINUE` default),
  `priority`, `services`, `ports` and `rich_rules`. Policies reconcile
  permanently and trigger a single reload only when something changed.

Rules are written `permanent` and `immediate` (or reloaded into runtime), so
they apply at once and survive a reload or reboot.

incus needs firewalld up for its bridge-trust task, so the plays apply this role
before incus.
