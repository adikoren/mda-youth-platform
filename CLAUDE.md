# Claude Code handoff — MDA youth platform

> **2026-10-12:** Implementation has started. `CLAUDE_START.md` and the revised `DESIGN_REVIEW.md` supersede conflicting statements below. Implementation decisions: `docs/DECISIONS.md`. Setup: `README.md`.

## Goal

Help Adi Koren design and then build a volunteer scheduling and mentoring product. The current request is architecture and system design. Start with a review and concrete design, then implement one agreed vertical slice at a time. No application code or deployed infrastructure is included in this handoff.

## Read first

1. PRODUCT_REQUIREMENTS.md — product source and latest clarifications.
2. ARCHITECTURE.md — proposed components, boundaries and key flows.
3. DATA_MODEL.md — proposed relational model and integrity rules.
4. OPEN_QUESTIONS.md — unresolved decisions and safe prototype assumptions.
5. DEVELOPMENT_PLAN.md — implementation sequence and acceptance checks.

## Decision authority

Explicit user decisions outrank proposals. Technical choices in these files are recommendations, not approved commitments. Do not silently invent business rules. Ask only when a decision blocks the relevant work; proceed with clearly recorded reversible demo assumptions elsewhere. Explain tradeoffs simply because this is also a portfolio and learning project.

## Product constraints

- Hebrew UI only, RTL, mobile first. Internal code identifiers and documentation may be English.
- Python backend, real persistent database, synthetic data initially.
- Manual scheduling and publication; no automatic recommendations.
- A user may have multiple roles. Home-day membership is separate from roles.
- Enforce authorization in the backend, including guest and mentor time windows.
- Never show drafts to volunteers. Never expose private summaries or even their existence to unauthorized users.
- Invitation UI exists only for active invitations.
- Never claim a phone notification was delivered if only a database row was created.
- Do not introduce real volunteer or patient data during the prototype.

## Working conventions

Inspect the repository before editing and preserve existing conventions. Propose a modular monolith rather than microservices. Use migrations, database constraints and transactions. Keep secrets out of source control. Define meaningful tests for permissions, concurrency and important state transitions. Avoid mock-only flows presented as persistent functionality.

Before implementing a feature, identify its entities, access policy, transaction boundary and failure behavior. Report what works, what was tested and what remains provisional. Do not deploy, contact volunteers or import real data solely because these files describe a future pilot.

## Suggested first message to Claude Code

Read CLAUDE.md and all referenced Markdown files. We are starting with architecture and system design. Summarize confirmed requirements versus proposals, flag contradictions and blockers, and propose the entity model, authorization approach and first end-to-end development slice. Explain the main tradeoffs before implementing the application.

## Git workflow (permanent rules)

Verified on 2026-12-03 from the remote and the deploy records. GitHub: `adikoren/mda-youth-platform`, default branch `main`.

- **Integration branch:** `develop`. It holds the work that production runs, and it is the base for every task branch.
- **Stable branch:** `main`. The App Platform spec in `.do/app.yaml` targets it, but that spec is not deployed. `main` does not contain the Mailjet email sender that production uses, so it is behind `develop`. Do not merge `develop` into `main` unless Adi asks.
- **Production:** the DigitalOcean Droplet, deployed by hand with `deploy/droplet/deploy-auto-open.sh` (see `docs/DEPLOYMENT.md`). The Droplet is not a git checkout and is not connected to GitHub, so the release branch named in the deploy record is what defines production code.

Permanent rules:

1. Every new feature, bug fix, or independent maintenance task uses its own dedicated branch named `feature/<name>`, `fix/<name>`, `chore/<name>`, or `release/<name>`.
2. Before editing, run `git status` and `git branch --show-current`, and check `git worktree list`. Switch to or create the task branch only when the working tree has no unrelated uncommitted changes.
3. Never implement changes directly on `main` or `develop`.
4. Create task branches from `origin/develop` after `git fetch origin`, and update local `develop` only with fast-forward merges.
5. Do not reuse a branch for an unrelated task, and do not mix unrelated tasks in one branch.
6. Concurrent sessions use separate branches and separate worktrees, for example `git worktree add ../mda-handoff-<name> -b chore/<name> origin/develop`.
7. Make focused commits with clear messages. Run the relevant checks (`cd backend && pytest` against a `_test` database, and `cd frontend && npm test` when the frontend changes) and review `git diff origin/develop...HEAD` before pushing.
8. Merge through pull requests into `develop`. Deployment is a separate action governed by the deployment policy in `docs/DEPLOYMENT.md`. A task never deploys, SSHes to the Droplet, or changes production.
9. Never discard, overwrite, or stash another session's changes without coordination. Do not use bare `git stash` in this repository, because the stash list is shared by all worktrees.

Do not delete a release branch that production was deployed from until its code is merged into `develop`.
