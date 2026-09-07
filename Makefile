.PHONY: generate check diagram test lint lint-python lint-shell lint-ansible lint-terraform lint-go fmt manifests openwrt-vm openwrt-router openwrt-publish provision schema ingest

GO_MODULES := workloads/edge-metrics-collector workloads/service-probe

generate:
	uv run testbed generate

check:
	uv run testbed check

diagram:
	@test -n "$(INTO)" || (echo "usage: make diagram INTO=~/Downloads/thesis-figures [ENV=staging]" >&2; exit 1)
	uv run testbed diagram $(if $(ENV),--environment $(ENV),) --into $(INTO)

test:
	uv run pytest -q
	@for module in $(GO_MODULES); do (cd "$$module" && go test ./...) || exit 1; done

lint: lint-python lint-shell lint-ansible lint-terraform lint-go

lint-python:
	uv run ruff check .
	uv run ruff format --check .

lint-shell:
	shellcheck $$(scripts/list-shell-scripts.sh)

lint-ansible:
	cd infra/ansible && uv run ansible-lint --offline

lint-terraform:
	terraform fmt -check -recursive infra/terraform

lint-go:
	@command -v golangci-lint > /dev/null || (echo "golangci-lint is missing: brew install golangci-lint" >&2; exit 1)
	@for module in $(GO_MODULES); do \
		(cd "$$module" && gofmt -l . | tee /dev/stderr | (! read -r)) || exit 1; \
		(cd "$$module" && go vet ./...) || exit 1; \
		(cd "$$module" && golangci-lint run ./...) || exit 1; \
	done

fmt:
	uv run ruff format .
	terraform fmt -recursive infra/terraform
	@for module in $(GO_MODULES); do (cd "$$module" && gofmt -w .) || exit 1; done

manifests:
	@find clusters platform workloads -name kustomization.yaml -not -path '*/base/*' -print0 \
		| xargs -0 -n1 dirname \
		| sort \
		| while read -r root; do \
			echo "building $$root"; \
			kubectl kustomize "$$root" > /dev/null; \
		done

openwrt-vm:
	images/openwrt/build.sh --variant nrec-vm

openwrt-router:
	images/openwrt/build.sh --variant router

openwrt-publish:
	@test -n "$(QCOW2)" || (echo "usage: make openwrt-publish QCOW2=path/to/image.qcow2" >&2; exit 1)
	scripts/publish-openwrt-image.sh "$(QCOW2)"

provision:
	@test -n "$(ENV)" || (echo "usage: make provision ENV=staging" >&2; exit 1)
	cd infra/ansible && ANSIBLE_CONFIG=ansible.cfg GITHUB_TOKEN=$$(gh auth token) \
		uv run ansible-playbook site.yaml \
		-i inventory/$(ENV).static.yaml \
		-i inventory/$(ENV).addresses.yaml \
		-e flux_github_owner=vuhnger \
		-e flux_github_repository=kubeedge-testbed

schema:
	@test -n "$(ENV)" || (echo "usage: make schema ENV=staging" >&2; exit 1)
	TESTBED_ENVIRONMENT=$(ENV) scripts/with-database.sh uv run orchestrator schema

ingest:
	@test -n "$(ENV)" || (echo "usage: make ingest ENV=staging RUN=results/<run-id>" >&2; exit 1)
	@test -n "$(RUN)" || (echo "usage: make ingest ENV=staging RUN=results/<run-id>" >&2; exit 1)
	TESTBED_ENVIRONMENT=$(ENV) scripts/with-database.sh uv run orchestrator ingest "$(RUN)"
