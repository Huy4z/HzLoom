# HzLoom

## Development

Start each independent change on a dedicated branch from freshly fetched `origin/main`. Commit there and open a separate PR into `main`.

For setup, checks, subagent delegation and PR delivery, see [the development guide](docs/agents/development.md). Check GitHub CI on the latest PR head before reporting completion.

For rendering, template or dependency changes, read [the GPU verification requirements](docs/development/legacy-baseline.md#合并与发布检查) before planning tests.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues (`Huy4z/HzLoom`) via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the five default canonical triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at the repo root). See `docs/agents/domain.md`.
