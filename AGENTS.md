# AGENTS.md — steamer-card-engine contributor protocol

This file is for coding agents and automation assistants working in this repo.

## 1) Mission and current boundary

- This project combines strategy cards, deterministic replay and a local strategy workbench.
- Start with `README.md` and `CONTRIBUTING.md`. Keep supported behavior separate from design proposals.
- Report offline behavior, SDK compatibility and broker-confirmed outcomes separately. Do not publish local settings or credentials.

Do not overclaim runtime completeness.

## 2) First 5 minutes checklist

From repo root:

```bash
uv sync --dev
uv run steamer-card-engine --help
uv run pytest
```

If you touched CLI or manifest behavior, also run:

```bash
uv run ruff check .
```

## 3) Contract-first source of truth

Before changing behavior, read the relevant docs contract:

- architecture/boundaries: `docs/ARCHITECTURE.md`
- CLI behavior: `docs/CLI_SPEC.md`
- card/deck semantics: `docs/CARD_SPEC.md`
- sim/replay identity: `docs/SIM_ARTIFACT_SPEC.md`, `docs/SCENARIO_SPEC.md`
- migration sequencing: `docs/MIGRATION_PLAN.md`
- historical repo map: `docs/TOPOLOGY.md`
- install/dev workflow: `docs/SETUP.md`

If code and docs diverge, either:

1. update code + tests to satisfy contract, or
2. update contract docs intentionally with a clear rationale.

Do not silently drift.

## 4) Safe changes agents can make

- Improve manifest validation and inspect summaries
- Add tests for manifest/CLI behavior
- Improve docs/examples for authoring and governance posture
- Refactor internals without changing safety boundaries

## 5) Changes that need explicit caution

- Anything implying live-trading authority
- Auth/session capability semantics that affect trade enablement
- Risk/flatten semantics
- Replay artifact schema or scenario identity changes

When touching these, include a plain-language note of behavior change and risk impact.

## 6) Claims policy (important)

You may claim:

- the repository contains source, verification fixtures and design documentation
- manifest validate/inspect commands exist and are tested

You may **not** claim (yet):

- production-ready live trading engine
- fully implemented replay/live-sim artifact emission
- complete operator control plane

## 7) Handoff receipt format

In your final note, include:

- what files changed
- what commands you ran
- what is now true
- what remains placeholder

Keep receipts factual, short, and verifiable.

## Working on card content in an open Steamer studio

When authoring card configurations or a deck for a running workspace, use its local author CLI and the data directory of that engine. Open one `work-begin --title "short user-facing task"` before drafting. Pass its returned ID as `--work-id` to `compile`, `dry-run`, and `propose`. During longer drafting, send `work-pulse --id ID` within five minutes. Publishing records completion automatically. For unpublished work use `work-close --id ID --outcome finished|cancelled|failed`. The title is visible to local operators. Only publish into the workspace the user authorized. An ended or interrupted job stays ended; read the activity and catalogue before deciding on another attempt. For source-only or unrelated maintenance no activity report is needed. See `docs/designs/workbench-v3-operations.md` for invocation examples.
