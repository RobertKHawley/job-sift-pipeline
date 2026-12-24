# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use the repository's
**Security** tab → **Report a vulnerability** (GitHub private vulnerability
reporting) so the report can be handled privately before disclosure.

Include the affected file/command, steps to reproduce, and the potential
impact. Do not include real credentials, browser cookies, CVs or other personal
data in the report; use synthetic examples where possible.

## Scope

In scope:

- credential or personal-data leaks in code, scripts, logs or Docker/E2E
  artifacts
- flaws in the URL Sifter release installer/verifier (`scripts/sifter_release.py`),
  Docker/E2E harness isolation, or tracker/email/status handling (`scripts/`)

Out of scope:

- vulnerabilities in third-party tools or services (OpenCode, browser-use,
  URL Sifter, career-ops, job boards, email providers) — report those upstream
- issues that require you to commit your own secrets or personal data into the
  repository

## Handling secrets and personal data

Runtime state lives only in gitignored local directories (`.sift/`, `.apply/`,
`runs/`, `.e2e/`, `career-ops/` and `.opencode/opencode.json`). The project
does not store passwords or API keys in `.apply`; API keys are entered by the
user in the browser or supplied via runtime environment files. Never paste
secrets into issues, pull requests, transcripts or logs.

## Supported versions

Only the latest commit on `main` is supported with security fixes.
