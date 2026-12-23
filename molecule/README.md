# molecule

Shared, role-agnostic create/destroy playbooks for the three test tiers, driven
by `molecule_yml.platforms` so every role reuses them; converge and verify stay
with the role.

Each tier also owns a `base.yml`: the provisioner config its scenarios would
otherwise all repeat — the create/destroy paths above, `roles_path`, and
whatever else the tier decides (the incus connection, hetzner's SSH transfer
method). Molecule deep-merges it under a scenario's
`molecule.yml`, which is therefore just that scenario's `platforms` plus any
override it layers on top.

A tier's config reaches molecule only through `-c`, so scenarios run through the
Makefile, which derives the tier from `SCENARIO` (`default` is incus):
`make converge|verify|destroy|test ROLE=<role> [SCENARIO=<scenario>]`, and
`make test-vm|test-hetzner ROLE=<role>`.

Bare molecule in a role directory gets no tier config, so `create` and
`converge` would fail obscurely on an unreachable host and `destroy` would skip,
exit 0 and reset the state file having destroyed nothing — on the hetzner tier,
leaving a VM billing. `.config/molecule/config.yml` closes that off: molecule
auto-loads it as the default base config, and `-c` replaces it, so the make
targets never see it and a bare run gets `bare-run.yml`, which fails naming the
target to use. It is a tripwire, not config — it supplies nothing to a real run.
Molecule finds it by walking to the git root, so it does not load in a linked
worktree, where `.git` is a file; the make targets still pass `-c` there.

Prepare stays a scenario file, like converge and verify: a scenario that needs
one ships a `prepare.yml` in its directory — its own (`arr`, `incus`, `sshd`,
`storagebox_gateway`) or a symlink to the tier's (`dev`, `motd`). `common` is the
one hybrid: it needs fixtures `dev` and `motd` must not get, so it imports the
tier's play and layers them on top. No `base.yml` names `playbooks.prepare`: a
base config sets a floor, so it would mask the scenario's own.

## incus

Container tier — the free default (`make test`). `create.yml` launches each
platform with `incus launch`, applying a platform's optional `config` map as
`-c key=value`, waits for `network-online.target`, rewrites Tumbleweed's zypper
repos from `download.opensuse.org` to `cdn.opensuse.org`, then primes the
package manager's metadata cache (retried). `prepare.yml`
removes the image's `opensuse` cloud user so `common` can claim uid 1000 for the
owner; `motd` symlinks it too — not for the uid, but so this shared file has a
CI consumer, since every shared-infra change runs `motd`.

## libvirt

Full-boot VM tier (`make test-vm`), for roles a container can't exercise. Runs
under the system Python (the libvirt binding isn't in the venv), boots a UEFI VM
from the warm qcow2 the `libvirt` role's refresh timer keeps in the image store,
downloading on a miss — and retrying a failed launch once with its image
re-pulled, which is what a cache gone stale against upstream's rolling checksum
needs and the role's weekly refresh covers only for the Tumbleweed image. It
waits for a DHCP lease, writes the instance config
molecule reads, waits for SSH, then primes apt's lists where the VM has apt
(zypper refreshes on its own). Each platform sets `image`, `name`, and an
`image_checksum`, plus an `osinfo` name where it is not Tumbleweed.
`destroy.yml` also clears the UEFI nvram and the disk.

## hetzner

The libvirt tier's CI form on a real VM (`make test-hetzner`), since Hetzner
can't nest KVM — it bills, so reserve it. A platform pins the first attempt with
its `server_type` and `location`; `create.yml` then walks every region ×
server-type pair (pinned first, then fallbacks) until one has capacity — the
default type sells out fleet-wide — and fails only when all are exhausted. After
launch it waits for SSH and for `cloud-init` to finish, which holds the zypper
lock a converge would otherwise race. Both create and destroy read the hcloud
token from `HCLOUD_TOKEN` — CI injects the `MOLECULE_HCLOUD_TOKEN` repo secret,
locally the make target sources it from the vault — so teardown needs it set too;
given that, `--destroy=always` plus CI's cancellation teardown keep a billed VM
from leaking.
