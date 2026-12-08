# Contributing to CCBP SmartSolver

Thank you for contributing to CCBP SmartSolver!

## Development Setup

1. Fork and clone the repository.
2. Create a Python 3.12 or 3.13 virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[solver,dev]"
   ```
3. Run bytecode compilation and the full test suite before opening a PR:
   ```powershell
   python -m compileall -q src scripts tests
   python -m pytest -q
   ```

## Security & Hygiene Rules

- **Never** commit `.env`, `user_config.json`, `*.db`, `*.sqlite`, API keys (`AIza...`), JWTs, or private keys.
- Use synthetic/mocked fixtures in `tests/` and keep all student/open-source release packages free of backend/admin/demo files.
- Preserve Windows DPAPI encryption and fail-closed HTTPS/device-binding checks.

## Pull Request Process

1. Keep changes focused and well-tested.
2. Update documentation if behavior, CLI flags, or packaging steps change.
3. Ensure `.github/workflows/ci.yml` checks pass.
