PYTHON ?= python3
PYTHONPATH := src

.PHONY: test check-scripts diag-inspect diag-json check-tuple matrix ui-build admin-dev clean

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v

check-scripts:
	bash -n iso/packages.sh iso/embed.sh iso/configure.sh iso/post-install.sh iso/build-iso.sh iso/hooks/embed.sh iso/hooks/packages.sh iso/hooks/configure.sh iso/hooks/firstboot.sh packaging/build-backends.sh packaging/tuned/profiles/smoothllm-performance/script.sh scripts/verify-apt-closure.sh scripts/smoke-test-compute.sh scripts/setup-rocm-keyring.sh scripts/setup-smoothapt-keyring.sh scripts/refresh-kernel-snapshot.sh scripts/qualify-vllm-rocm.sh
	sh -n debian/smoothllm-apt-config.postinst debian/smoothllm-tools.postinst

diag-inspect:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m smoothllm.diag_cli inspect

diag-json:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m smoothllm.diag_cli inspect --json

check-tuple:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m smoothllm.diag_cli tuple verify tuples/0.1-gfx1100.json

matrix:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m smoothllm.diag_cli matrix --tuples-dir tuples -o docs/SUPPORT-MATRIX.md

ui-build:
	cd ui-smoothgui && npm ci --no-audit --no-fund || npm install --no-audit --no-fund
	cd ui-smoothgui && npm run build

admin-dev:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m smoothllm.admin_cli --tuples-dir tuples --profile-dir packaging/tuned/profiles --ui-dir $(if $(wildcard ui-smoothgui/dist/index.html),ui-smoothgui/dist,ui)

clean:
	find src tests -type d -name __pycache__ -exec rm -rf {} +
