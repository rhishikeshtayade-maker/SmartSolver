# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in CCBP SmartSolver (for example, credential leakage, DPAPI bypass, authentication/authorization flaws, or secret exposure in release artifacts):

1. **Do not** open a public GitHub issue with exploit details or real credentials.
2. Report the issue privately to the repository maintainers with reproduction steps and affected file paths.
3. Allow reasonable time for triage and a patch before public disclosure.

## Security Boundaries

- **Student Client:** Stores Gemini API keys (`AIza...`) and session tokens encrypted via Windows DPAPI (`src/smartsolver/config.py`) and redacts sensitive tokens in logs (`src/smartsolver/diagnostics.py`).
- **Control Plane:** The production backend is maintained separately and is not distributed in this public desktop repository.
- **Secrets:** Never commit `.env`, `user_config.json`, API keys, or session tokens.
