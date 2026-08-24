.PHONY: generate check test lint fmt manifests openwrt-vm openwrt-router

generate:
	uv run testbed generate

check:
	uv run testbed check

test:
	uv run pytest -q
	cd workloads/edge-metrics-collector && go test ./...

lint:
	uv run ruff check .
	uv run ruff format --check .
	terraform fmt -check -recursive infra/terraform
	cd workloads/edge-metrics-collector && go vet ./...

fmt:
	uv run ruff format .
	terraform fmt -recursive infra/terraform
	cd workloads/edge-metrics-collector && gofmt -w .

manifests:
	@for overlay in clusters/*/ platform/overlays/*/ workloads/overlays/*/; do \
		echo "building $$overlay"; \
		kubectl kustomize "$$overlay" > /dev/null; \
	done

openwrt-vm:
	images/openwrt/build.sh --variant nrec-vm

openwrt-router:
	images/openwrt/build.sh --variant router
