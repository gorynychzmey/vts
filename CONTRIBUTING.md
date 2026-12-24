# Contributing to vts

Thanks for your interest. vts is primarily a personal project, but
contributions — bug reports, fixes, ideas — are welcome.

## Quick links

- [LICENSE](LICENSE) — AGPL-3.0-only (the delivery contract is MIT; see the
  README's License section).
- [CLA.md](CLA.md) — the Contributor License Agreement you sign once with
  your first pull request.
- [SECURITY.md](SECURITY.md) — how to report security issues (please don't
  open public issues for those).
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — how the system fits together.
- [docs/PROCESSING_CONTRACT.md](docs/PROCESSING_CONTRACT.md) — pipeline contract.
- [docs/LLM_BACKENDS.md](docs/LLM_BACKENDS.md) — supported LLM backends.

## Development setup

You need Python 3.14+, Docker (or Podman), and `ffmpeg` if you want to test
the worker locally without a container.

```bash
git clone https://github.com/<owner>/vts.git
cd vts
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

### Changing a dependency

`requirements.txt` holds the exact version of every library, indirect ones
included. The local environment, CI and the image all install it, so a new
version arrives only as a commit. It is compiled from `requirements.in`, which
lists what VTS uses directly and the versions it accepts. Do not edit
`requirements.txt` by hand. It is for Linux; on Windows use WSL or a container.

Compile with Python 3.14 on Linux, the platform of CI and of the image, with
[pip-tools](https://github.com/jazzband/pip-tools) in an environment of its own:

```bash
python3.14 -m venv /tmp/pip-tools && /tmp/pip-tools/bin/pip install pip-tools

# After a change to requirements.in; everything else keeps its version:
/tmp/pip-tools/bin/pip-compile --strip-extras requirements.in

# A newer version of one library within its range:
/tmp/pip-tools/bin/pip-compile --strip-extras --upgrade-package fastmcp requirements.in

pip install -r requirements-dev.txt
python -m pytest -q
```

Commit `requirements.in` and `requirements.txt` together. The test tools are
pinned by hand in `requirements-dev.txt`. `tests/test_requirements_match_venv.py`
fails when these files disagree with each other or with the environment.

To run the full stack locally:

```bash
cp .env.example .env
docker compose --profile asr-whisper --profile llm-llamacpp up -d
```

See the [README](README.md) Quick Start for the model-download step.

### Database roles (why your app role is not a superuser)

The compose Postgres bootstraps as superuser `postgres` and creates the
application role (`vts`) **without** superuser via
`scripts/pg-init-app-role.sh`, which also installs the `vector` extension.
This mirrors production, where `vts` is unprivileged.

Keep it that way. When the app role was a superuser locally, migration 0014's
`CREATE EXTENSION vector` passed on every dev machine and in CI while being
impossible in production — which took prod down with a crash loop and a 502.
Superuser-only DDL belongs in the init script, never in a migration.

That provisioning runs only on **first** cluster init. If you have a volume
from before this change, `vts` is still a superuser there and will not catch
this class of bug. To re-provision (destroys local DB data):

```bash
docker compose down -v && docker compose up -d postgres
```

## Running tests

```bash
python -m pytest -q
```

Tests need a Postgres with `vector` installed and expect to connect as a
non-superuser; `docker compose up -d postgres` provides both. Override the
target with `VTS_TEST_DATABASE_URL`.

There is no separate lint config yet; the codebase generally follows
`ruff format` defaults.

## Submitting changes

1. **Open an issue first** for non-trivial changes so we can agree on
   direction before you spend time on a PR.
2. **One logical change per PR.** Mixed-concern PRs are hard to review.
3. **Tests.** Add or update tests when fixing a bug or adding behavior.
4. **Version bump.** This project bumps the patch version on every commit
   (`python scripts/bump_version.py patch`). Bots that bump versions on
   merge are not in place — please bump in your PR.
5. **Commit message.** Follow the [conventional-commit](https://www.conventionalcommits.org/)
   style: `feat:`, `fix:`, `perf:`, `refactor:`, `docs:`, `ci:`, `build:`,
   `chore:`, `test:`. The first line is a short summary; the body explains
   *why*. Release notes are auto-generated from these prefixes by
   `git-cliff` on every `build-X.Y.Z` tag — non-conventional commits are
   silently dropped from the changelog.

## Code style

- Type hints on all new code.
- `from __future__ import annotations` at the top of new modules.
- Async I/O — vts is built around `asyncio` and `httpx.AsyncClient`. Avoid
  blocking calls in the event loop.
- Comments explain *why*, not *what*. Function names should make *what*
  obvious.

## Reviewing your own PR

Before requesting review, run through this:

- [ ] Tests pass: `python -m pytest -q`.
- [ ] Patch version bumped.
- [ ] No new hardcoded paths, secrets, or personal URLs.
- [ ] If you added a new config key: documented in [README](README.md) or
      [config.yaml](config.yaml).
- [ ] If you added a new pipeline stage: emit metrics for it (see
      [docs/PROCESSING_CONTRACT.md](docs/PROCESSING_CONTRACT.md)).

## Internal automation conventions

This repo uses several layered conventions for AI-assisted development:

- [PROJECT_RULES.md](PROJECT_RULES.md) — workflow contract.
- [CLAUDE.md](CLAUDE.md), [CODEX.md](CODEX.md), [AGENTS.md](AGENTS.md) — agent
  entry points (managed by an internal-standards toolchain).
- `.beads/` — local issue tracker (gitignored).

These are kept in the repo so you can see how the project is actually
maintained. They are not requirements for outside contributors.
