# Makefile for Munbon Backend (standalone-service monorepo)
# See CLAUDE.md for per-service commands.

.PHONY: help test-root check-contracts

help:
	@echo "Munbon Backend (standalone-service monorepo; see CLAUDE.md for per-service gates)"
	@echo ""
	@echo "Root verification targets:"
	@echo "  make test-root        - Run root pytest suite (planning, dev, security)"
	@echo "  make check-contracts  - Run cross-language machine-boundary contract gate (requires services/scheduler/venv + services/scada-gate-control/node_modules)"

test-root:
	pytest -q tests/

check-contracts:
	bash scripts/check-machine-boundary-contracts.sh
