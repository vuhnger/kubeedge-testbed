.PHONY: generate check lint lint-python lint-shell lint-ansible lint-terraform lint-go fmt openwrt-publish provision

GO_MODULES := workloads/service-probe

generate:
	uv run testbed generate

check:
	uv run testbed check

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

openwrt-publish:
	@test -n "$(QCOW2)" || (echo "usage: make openwrt-publish QCOW2=path/to/image.qcow2" >&2; exit 1)
	scripts/publish-openwrt-image.sh "$(QCOW2)"

provision:
	@test -n "$(ENV)" || (echo "usage: make provision ENV=exp" >&2; exit 1)
	cd infra/ansible && ANSIBLE_CONFIG=ansible.cfg GITHUB_TOKEN=$$(gh auth token) \
		uv run ansible-playbook site.yaml \
		-i inventory/$(ENV).static.yaml \
		-i inventory/$(ENV).addresses.yaml \
		-e flux_github_owner=vuhnger \
		-e flux_github_repository=kubeedge-testbed
