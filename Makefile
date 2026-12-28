UV ?= uv
# foundryup installs to ~/.foundry/bin, which a non-login shell may not have on PATH.
FORGE ?= $(shell command -v forge 2>/dev/null || echo $(HOME)/.foundry/bin/forge)
NPM ?= npm
RUFF := $(UV)x ruff@0.15.16

.PHONY: help install lock lint format test build clean forge-build forge-test abi fixtures fixtures-rpc verifier-install verifier-test deploy check ipfs ipfs-down serve serve-up schema cli-docs env-example

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install:  ## Sync the venv to uv.lock with all extras (editable) + fetch submodules
	git submodule update --init  # not --recursive: OZ's own test submodules aren't needed
	$(UV) sync --locked --all-extras

lock:  ## Re-resolve uv.lock after a dependency change in pyproject.toml
	$(UV) lock

lint:  ## Ruff check + format check (+ forge fmt --check when forge is installed)
	$(RUFF) check src/ tests/ scripts/
	$(RUFF) format --check src/ tests/ scripts/
	@if [ -x "$(FORGE)" ]; then cd contracts && $(FORGE) fmt --check; fi

format:  ## Ruff autoformat + autofix, forge fmt
	$(RUFF) format src/ tests/ scripts/
	$(RUFF) check --fix src/ tests/ scripts/
	@if [ -x "$(FORGE)" ]; then cd contracts && $(FORGE) fmt; fi

# pytest processes; TEST_WORKERS=0 runs one, for a debugger
TEST_WORKERS ?= 4
test:  ## Run the Python test suite (no network)
	$(UV) run --no-sync pytest --tb=short -q -n $(TEST_WORKERS)

build:  ## Build sdist + wheel
	$(UV) build

forge-build:  ## Compile the contracts
	cd contracts && $(FORGE) build

# Deploy.s.sol reads these from the environment: a shell that exports them would change what its test sees.
DEPLOY_ENV := ADMIN SIGNER METADATA_OPERATOR MINTER COMMITTER CARD_NAME CARD_SYMBOL CARD_BASE_URI \
	DEED_NAME DEED_SYMBOL ROYALTY_RECEIVER ROYALTY_BPS
forge-test:  ## Run the forge tests (incl. fuzz)
	cd contracts && env $(addprefix -u ,$(DEPLOY_ENV)) $(FORGE) test

abi: forge-build  ## Copy contract ABIs into src/argus_mint/abi (committed)
	$(UV) run --no-sync python scripts/export_abi.py

fixtures:  ## Regenerate committed fixtures: OZ merkle-tree (JS reference) + Python-built ones for forge
	cd scripts/fixtures && $(NPM) ci --silent && node merkle.mjs ../../tests/fixtures/merkle.json
	$(UV) run --no-sync python scripts/py_fixtures.py

fixtures-rpc: forge-build  ## Record Ledger JSON-RPC responses from anvil for the JS verifier tests
	$(UV) run --no-sync python scripts/record_ledger_rpc.py

verifier-install:  ## Install the JS verifier's dependencies
	cd verifier && $(NPM) ci --silent

verifier-test:  ## Run the JS verifier tests
	cd verifier && $(NPM) test --silent

# Deploy Card, Deed and Ledger to Base: `make deploy` (Base Sepolia) or `make deploy NETWORK=base`.
# Verification is free by default: Sourcify (Blockscout shows Sourcify-verified sources).
# VERIFIER=blockscout verifies on Blockscout directly; VERIFIER=etherscan uses Basescan (needs ETHERSCAN_API_KEY).
NETWORK ?= base_sepolia
VERIFIER ?= sourcify
BLOCKSCOUT_base := https://base.blockscout.com/api/
BLOCKSCOUT_base_sepolia := https://base-sepolia.blockscout.com/api/
VERIFY_ARGS_sourcify := --verify --verifier sourcify
VERIFY_ARGS_blockscout := --verify --verifier blockscout --verifier-url $(BLOCKSCOUT_$(NETWORK))
VERIFY_ARGS_etherscan := --verify
VERIFY_ARGS_none :=
deploy: forge-build  ## Deploy + verify (NETWORK=base_sepolia|base, VERIFIER=sourcify|blockscout|etherscan|none)
	@test -f .env || { echo "add deploy.env.example to .env first (cat deploy.env.example >> .env)"; exit 1; }
	set -a; . ./.env; set +a; cd contracts && $(FORGE) script script/Deploy.s.sol \
		--rpc-url $(NETWORK) --account "$${DEPLOYER_ACCOUNT:-deployer}" --broadcast $(VERIFY_ARGS_$(VERIFIER))

ipfs:  ## Start the local Kubo IPFS node (compose.yaml; RPC on 127.0.0.1:5001)
	docker compose up -d kubo

ipfs-down:  ## Stop the Kubo node (its data volume is kept)
	docker compose stop kubo

serve:  ## Run the HTTP service locally (argus-mint serve on 127.0.0.1:8108; ARGUS_MINT_* from .env)
	set -a; [ -f .env ] && . ./.env; set +a; $(UV) run argus-mint serve

serve-up:  ## Build and start the service + Kubo in docker (compose profile `server`)
	docker compose --profile server up -d --build

schema:  ## Write the HTTP wire schema (schema/mint-wire.schema.json); commit it
	$(UV) run argus-mint schema

cli-docs:  ## Write docs/cli.md from the CLI (generated; a test fails if stale); commit it
	$(UV) run --no-sync python scripts/cli_docs.py

env-example:  ## Write .env.example from the declared settings (generated; CI fails if stale); commit it
	$(UV) run --no-sync python -m argus_cortex.settings --env-example argus_mint.declared:SETTINGS

check: lint test forge-test verifier-test  ## Everything a milestone needs green

clean:  ## Remove build + cache artifacts
	rm -rf dist build .venv *.egg-info .pytest_cache .ruff_cache src/argus_mint/_version.py contracts/out contracts/cache
