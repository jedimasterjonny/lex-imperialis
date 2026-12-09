# firewalld

Enables firewalld and manages the openings each host serves in the system
default zone (`public`). Untouched zone defaults and interfaces are preserved
rather than wiping the zone.

Installs through `ansible.builtin.package`, so it serves `auspex` on Raspberry Pi
OS as well as the openSUSE hosts. `firewalld_packages` needs no distro arm:
`firewalld` and `python3-firewall` are already the Debian names, and firewalld's
own service, port and rich-rule vocabulary is the same under both. On `zypper`
hosts, `python3-firewall` resolves through a virtual `Provides`, so an
`rpm --query --whatprovides --` probe guards the install rather than
`package_facts` (`roles/CLAUDE.md`); Debian skips the probe and runs apt
directly.

`firewalld_services` and `firewalld_ports` are the openings; a host needing more
than the `ssh` baseline sets its own list in the play (`playbooks/solar.yml` opens caddy's
80/443 plus QUIC and the Plex port set). `firewalld_rich_rules` takes full
rich-rule strings for what a plain service/port can't express — chiefly scoping a
port to a source subnet so a public host opens it only to its private network
(`playbooks/rogue-trader.yml` opens node_exporter's 9100 to the LAN subnet — the
scrape rides the tunnel but arrives with a LAN source).
`firewalld_disabled_services` and `firewalld_disabled_ports` explicitly remove
services and ports from the default zone. Removals run after openings and rich
rules so disabling stock `ssh` cannot drop a session before a source-scoped
`ssh` rich rule is already in place.
Rules are written `permanent` and `immediate`, so they apply at once and survive a
reload or reboot.

incus needs firewalld up for its bridge-trust task, so the plays apply this role
before incus.
