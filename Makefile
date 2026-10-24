# ROLE selects which role's molecule scenarios to drive; override per role,
# e.g. make test ROLE=foo. MOLECULE_RUN_ID is interpolated into instance names
# so concurrent runs never collide; CI overrides it with a per-run value.
ROLE ?= motd
MOLECULE_RUN_ID ?= local
export MOLECULE_RUN_ID

# SCENARIO picks the scenario the molecule targets drive; the test-* targets pin
# their own, e.g. make converge ROLE=nfs SCENARIO=libvirt.
SCENARIO ?= default

# A scenario's tier owns its provisioner config: the default scenario takes the
# incus tier's. Recursive (=), not simple (:=) — the test-* targets set SCENARIO
# per target, which is only in scope once the recipe expands; := would pin every
# tier to incus.
TIER = $(if $(filter default,$(SCENARIO)),incus,$(SCENARIO))

BASE_CONFIG = molecule/$(TIER)/base.yml

# The hetzner tier's create/destroy read the CI test-project token from
# HCLOUD_TOKEN, not the vault, so a PR-triggered CI run never decrypts the vault.
# CI injects MOLECULE_HCLOUD_TOKEN; locally, source it from the vault. The `:-`
# default only runs bin/vault-var.sh when HCLOUD_TOKEN is unset, so CI (which has
# no .vault_pass) never calls it. Runs before the cd, so bin/vault-var.sh resolves
# from the repo root.
HCLOUD_TOKEN_PREP = $(if $(filter hetzner,$(SCENARIO)),export HCLOUD_TOKEN="$${HCLOUD_TOKEN:-$$(bin/vault-var.sh hcloud_token)}" &&,)

# -c is a global option, so it precedes the subcommand. molecule silently ignores
# a -c path that does not exist and then skips create/destroy with only a
# warning, so assert the file is there: a typo'd SCENARIO, or a scenario whose
# tier has no base.yml, must fail loudly rather than run a no-op.
define molecule
	test -f $(BASE_CONFIG) || \
		{ echo "no such tier: $(BASE_CONFIG) (SCENARIO=$(SCENARIO))" >&2; exit 1; }
	. .venv/bin/activate && $(HCLOUD_TOKEN_PREP) cd roles/$(ROLE) && \
		molecule -c $(CURDIR)/$(BASE_CONFIG) $(1) -s $(SCENARIO)
endef

# PLAY selects which playbook in playbooks/ to run, e.g. make check PLAY=solar.
PLAY ?= scholam

# site is the whole fleet, and a plain run of site.yml costs the sum of its four
# single-host plays. bin/fleet-apply.sh shards that same playbook by host so the
# remote ones converge concurrently; any other PLAY is one host, run directly.
FLEET_RUN = $(if $(filter site,$(PLAY)),bin/fleet-apply.sh,ansible-playbook playbooks/$(PLAY).yml)

.PHONY: lint ansible-lint yamllint codespell ruff setup hooks pre-commit converge verify destroy test test-vm test-hetzner destroy-hetzner check apply tofu-fmt tofu-validate tofu-lint tofu-init tofu-plan tofu-apply packer-fmt packer-validate image hugo-serve hugo-build

# ansible-lint last: it is ~107s against yamllint's 3.5s and codespell's 0.4s,
# so running the cheap gates first surfaces their failures in seconds rather
# than behind it.
lint: yamllint codespell ruff ansible-lint

yamllint:
	. .venv/bin/activate && yamllint --strict .

# Through the wrapper for its collection-noise filter; with no arguments it
# lints the whole repo, as this target always should. --strict lives inside it.
ansible-lint:
	. .venv/bin/activate && bin/ansible-lint-scoped.sh

codespell:
	. .venv/bin/activate && git ls-files -z | xargs -0 codespell

ruff:
	. .venv/bin/activate && ruff check && ruff format --diff

# --no-managed-python: the system interpreter, not a uv download nothing updates.
setup:
	if command -v uv >/dev/null 2>&1; then \
		uv venv .venv --clear --no-managed-python && uv pip install --python .venv/bin/python -r requirements-dev.txt; \
	else \
		python3 -m venv --clear .venv && . .venv/bin/activate && pip install -r requirements-dev.txt; \
	fi
	$(MAKE) hooks

hooks:
	. .venv/bin/activate && pre-commit install

pre-commit:
	. .venv/bin/activate && pre-commit run --all-files

# Iterate on one role without the full create->destroy lifecycle.
converge:
	$(call molecule,converge)

verify:
	$(call molecule,verify)

destroy:
	$(call molecule,destroy)

test:
	$(call molecule,test)

test-vm: override SCENARIO := libvirt
test-vm:
	$(call molecule,test)

# --destroy=always: this tier bills a real VM, so tear it down even on failure.
test-hetzner: override SCENARIO := hetzner
test-hetzner:
	$(call molecule,test --destroy=always)

# Tear down a leaked VM after an interrupted run; the CI teardown backstop calls it.
destroy-hetzner: override SCENARIO := hetzner
destroy-hetzner:
	$(call molecule,destroy)

# Dry run against the live fleet: --check --diff (check mode is best-effort —
# unguarded command/shell tasks are skipped, so it under-reports). .vault_pass
# decrypts vault vars; roles that render secrets set no_log so --diff stays clean.
check:
	. .venv/bin/activate && $(FLEET_RUN) --vault-password-file .vault_pass --check --diff

# Real apply to the live fleet — the operator's call, not part of any automated flow.
apply:
	. .venv/bin/activate && $(FLEET_RUN) --vault-password-file .vault_pass

# OpenTofu (terraform/); tofu and tflint are on PATH, no venv. fmt/validate/lint
# are the local forms of the pre-commit gates (fmt writes, unlike the -check hook).
tofu-fmt:
	tofu fmt -recursive terraform

tofu-validate:
	bin/tofu-validate.sh

tofu-lint:
	tflint --chdir=terraform

# plan/apply store state in a GCS bucket (backend in main.tf), reached via your
# gcloud ADC — no state token. The provider tokens come from the vault via
# bin/vault-var.sh. See terraform/README.md.
TOFU_VAULT_TOKENS = TF_VAR_cloudflare_api_token="$$(bin/vault-var.sh terraform_cloudflare_api_token)" TF_VAR_hcloud_token="$$(bin/vault-var.sh hcloud_token_emmas_edit)" TF_VAR_vercel_api_token="$$(bin/vault-var.sh terraform_vercel_api_token)" TF_VAR_github_token="$$(bin/vault-var.sh terraform_github_token)"

# OpenTofu builds with tlsmlkem=0, so tofu core — the state backend, the ADC
# token exchange, the registry — offers no X25519MLKEM768 key share unless told
# to. The provider plugins are separate binaries and already do.
TOFU = GODEBUG=tlsmlkem=1 tofu -chdir=terraform

tofu-init:
	$(TOFU) init

tofu-plan:
	$(TOFU_VAULT_TOKENS) $(TOFU) plan

tofu-apply:
	$(TOFU_VAULT_TOKENS) $(TOFU) apply

# Packer (packer/); the local forms of the gates, as the tofu targets are —
# packer-fmt writes where the hook checks. image builds rogue-trader's MicroOS
# snapshot: it bills real servers and needs .vault_pass for the Hetzner token.
# Override the guarded binary with `make image PACKER=/path/to/packer`; see
# bin/packer.sh.
packer-fmt:
	bin/packer.sh fmt

packer-validate:
	bin/packer.sh validate

image:
	bin/packer.sh build

# Hugo (jonnyoc-site); needs hugo and go on PATH (module theme fetch), no venv.
# serve for local preview; build mirrors the live deploy (honours buildFuture=false).
hugo-serve:
	cd jonnyoc-site && hugo server

hugo-build:
	cd jonnyoc-site && hugo --minify -d public
