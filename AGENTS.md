# Agent instructions — Munbon backend

Read [CLAUDE.md](CLAUDE.md) for canonical repository-wide development policy and the nearest service `CLAUDE.md` for service-specific rules. This is a standalone-service monorepo: there is no root package workspace or Turborepo gate.

Current status and remaining work: [Development completion register](docs/development/DEVELOPMENT_COMPLETION_REGISTER.md). Historical plan precedence: [Plan supersession index](docs/development/PLAN_SUPERSESSION_INDEX.md). Architecture and Smart Farm/Irrigation Canal boundaries: [CONTEXT.md](CONTEXT.md).

## Repo safety invariants

- Preserve pre-existing dirty/staged/untracked/ignored work, settings, and unrelated worktrees. Never reset a dirty checkout or infer ownership from age.
- No direct-`main` push or implicit admin bypass.
- Never expose credentials, operator environment, raw credential-bearing errors, or reusable credential hashes. Do not authenticate with discovered literals. Source cleanup does not prove rotation or history closure.
- Missing integration/lab/hosted/protection evidence is `BLOCKED`, not a passing skip or permission to weaken assertions. A local static pass cannot certify runtime, production, or activation.
- Credential/history/policy/billing operations, DB mutation, notifications, field commands, guest changes, deployment, activation, and PR metadata require their own named authority. A plan or source merge grants none of these.

## Workflow skills

For planning, implementation, and review workflows, use `g2-planning`, `g2-coding` (the current session model owns implementation end-to-end; worktree isolation, Coding Log preservation, failure inspection, and verification gates live in the skill), `g2-check`, and `g2-qcheck` (independent review and secondary model routing live in the skill).
