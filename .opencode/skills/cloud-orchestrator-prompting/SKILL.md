---
name: cloud-orchestrator-prompting
description: Use when writing a prompt for a one-shot cloud coding agent (an orchestrator that clones a repo, runs subagents in do-review-verify loops, and must land a mergeable PR without reporting back midway). Combines the full house style for these prompts: scope fencing for parallel agents, the work loop, granular-commit rules, testing gates, flow-to-mergeable, final report, hard blockers, and an explicit English-only output contract for models that drift into other languages. Use when the user says "write a prompt for a cloud agent", "give me a prompt for another slot", "orchestrate this in the cloud", or wants consistent behavior across several parallel cloud agents.
license: MIT
metadata:
  author: bug-hunt-hackathon
  source: AGENTS.md, TODO.md, .opencode/skills/code-review
---

# Cloud orchestrator prompting

A one-shot cloud orchestrator is a coding agent you hand a single prompt and never
talk to again until it returns. It clones the repo, does the work, and is expected to
come back with a **mergeable, CI-green PR** and a report. You get one shot at the
prompt, so the prompt has to carry every instruction the agent would otherwise learn
by asking you. This skill is the house style for writing those prompts so that several
agents run in parallel without colliding and all behave the same way.

It exists because of two observed failure modes:

1. **Weak on process, strong on code.** Some otherwise-capable models under-commit:
   they batch a whole task into one giant commit, use `git add -A`, or forget to push.
   The prompt must state commit granularity literally, not assume it.
2. **Language drift.** Some models (notably Chinese-origin models) drift into Chinese
   or emit multilingual output mid-task. The prompt must pin English-only output as a
   hard contract and repeat it where output is produced.

## When to use this skill

- The user asks for "a prompt for a cloud agent", "another slot", "orchestrate this",
  or "one-shot agent".
- You are producing more than one prompt for parallel slots and need them not to collide.
- You want a small model to behave like a disciplined senior engineer on a repo it has
  never seen.

Do not use it for a quick local edit you are doing yourself. It is for prompts handed to
another agent.

## Output destination: chat only, never a file

Do not write the prompt to a file anywhere in the repo (no `docs/PROMPT_*.md`, no scratch
file, no branch). The user copies the prompt into the agent themselves. Return the full
prompt text in the chat response as one self-contained, copy-pasteable block, and write
nothing to disk. If you (or a previous run) already created a prompt file, delete it and
deliver the prompt in chat instead. This keeps the repo free of one-shot prompt artifacts
and stops stale prompt docs from drifting away from the code they describe.

## The non-negotiable shape

Every cloud-orchestrator prompt has these sections, in this order. Keep the section
titles stable so agents (and you) can scan them.

1. **Role and mission** - one paragraph: "You are a fully autonomous cloud coding agent.
   Clone the repo and drive this to a single CI-green, mergeable PR WITHOUT stopping to
   ask the human anything. Decide, record choices in the PR body, continue. Only stop for
   the hard blockers in the last section."
2. **First actions after cloning** - a numbered list that forces the agent to read the
   repo's own law before touching code: read `AGENTS.md` (or the repo's equivalent)
   first, then the specific `TODO`/issue file and section that is the scope, then the
   skills directory and load the relevant `SKILL.md`, then the audit index. This is what
   makes a fresh agent behave like it was onboarded.
3. **Scope** - the exact issue cluster, with a verify-against-source warning (TODO files
   go stale) and an explicit **scope fence** (see below).
4. **Work loop** - rounds of do -> code review -> correctness/misunderstanding verify ->
   loop, with fresh subagent contexts.
5. **Packaged solution** - what "done" means beyond code: complete tests, docs updates,
   no placeholders.
6. **Commit granularity** - the literal rules (see below). Never omit or soften this.
7. **Testing gates** - the repo's real commands, and "never fake results".
8. **Flow to mergeable** - branch, rounds, final self-review, push, open PR, iterate CI.
9. **Final report** - what to return, only after mergeable + CI green.
10. **Hard blockers** - the only reasons to stop early.

## The English-only contract (mandatory)

These are often Chinese-origin models that drift into Chinese or produce multilingual
output. Pin language explicitly and in more than one place. Put a short contract near the
top (after the role) and repeat a one-line reminder in the final-report and commit
sections.

Use this block verbatim (adapt the repo name if needed):

> **Language contract (hard requirement).** All output must be in English only: code,
> comments, commit messages, PR title and body, the final report, and every subagent
> prompt and response. Do not produce Chinese or any other language, and do not mix
> languages within a single output. If a source file, comment, or issue you read is in
> another language, translate it to English in anything you write; do not mirror the
> source language. If you catch yourself producing non-English text, stop and rewrite it
> in English before continuing. This applies to subagents too: pass this contract into
> every subagent prompt.

Why repeat it: long prompts lose the tail; a one-line reminder at the point of output
(commit, PR body, report) is what actually holds the line.

## Scope fencing for parallel agents

When the user has several slots, the prompts run at the same time on the same repo. Two
agents editing the same file will conflict or clobber each other. Prevent this in the
prompt, not by hoping.

- Give each prompt an explicit **SCOPE FENCE** naming the files/areas it must NOT touch
  because another agent owns them. Name the sibling clusters concretely (by file path or
  by the other prompt's theme).
- When two clusters want the same file (e.g. a shared `TODO.md` or `README.md`), assign
  that file to exactly one agent and tell the others to leave it alone and note the
  dependency in their PR body.
- Tell each agent to stay inside its pages/modules plus any shared helper that nobody
  else owns, and to record any needed cross-cutting change as a note rather than doing it.
- Include a tiny parallelism map in your own head (a table of file-area vs agent) before
  writing the prompts, and encode the result as the fences.

## Commit granularity (state it literally)

This is the section weak models skip. Do not say "commit granularly" and move on. Spell
out the mechanics:

> **Commit granularity (follow literally).** "Commit" = `git add <only this change's
> files>` then `git commit -m "<imperative message>"`. Granular = one logical change per
> commit. NOT one commit per file, and NEVER one giant commit for the whole task.
>
> Commit immediately when ANY is true (do not batch): a logical change is done with its
> focused test green; you fixed one review finding; you ticked one TODO/issue box (the
> tick goes in the SAME commit as the code/test that closes it); you switch to a different
> file/area for a different reason.
>
> Do NOT commit broken or untested code, commented-out code, debug prints, secrets, or
> unrelated formatting churn. Stage by explicit path; NEVER `git add -A` or `git add .`
> (it sweeps in secrets and unrelated files). Run `git status` before every commit and
> confirm only intended files are staged. If the commit message needs the word "and",
> split it into two commits. Subject line imperative and <= ~72 chars, blank line, then a
> short body saying WHY and citing the issue id and any test file added. Push after each
> commit so progress is durable.

## The work loop (do -> review -> verify -> loop)

Force a three-role loop per round so the agent checks itself the way a team would:

- **Implementer subagent** - smallest correct change for the round's slice; run focused
  tests; commit + push.
- **Reviewer subagent (fresh context)** - run the repo's `code-review` skill on the
  round's diff; let it route to the right lenses (implementation, tests, security,
  production-readiness, docs-sync, content-quality); return a prioritized findings list.
- **Verifier subagent (fresh context)** - independently re-read the diff against real
  source and the issue's intent; classify each finding REAL / FALSE POSITIVE /
  MISUNDERSTANDING OF INTENT (with a one-line why); re-run the tests itself.
- **Loop** - fix only REAL findings, re-run tests, commit, push; repeat review+verify
  until zero REAL findings, then next round.

Insist on **fresh contexts** for reviewer and verifier so they do not inherit the
implementer's assumptions, and self-contained subagent prompts (paths, the exact slice,
the acceptance check, the test command, and the English-only contract).

## Packaged solution (done means more than code)

State that the deliverable is a packaged change:

- Code + migration (if any) applied forward-only via the repo's migration runner.
- **Complete** unit/regression tests for every behavior added or changed, in the repo's
  existing test style; the full backend/frontend suite green.
- **Docs updated in the same change**: tick the issue checkboxes in the same commit that
  closes them; update the architecture/API/scoring/runbook docs if a contract, query, or
  operator action changes; mark unverified claims "unverified"/provisional.
- No TODO/Lorem/XXX/placeholder left behind (unless the repo's own rule allows it).

## Testing gates and honesty

Use the repo's real gates (for this repo: `cd backend && pytest`, `cd frontend && npm run
build`, `scripts/migrate.sh`, `scripts/e2e_journey.py`). Then state the honesty rule:
never cite a hardcoded test count as proof, mark anything you could not run as
UNRUN/provisional (e.g. e2e when no live stack exists), and never fabricate results.

## Flow to mergeable and final report

- Branch with a descriptive name; run the rounds until the scope is closed or proven
  already-closed; final `code-review` on the full branch diff; fix REAL findings; re-run
  gates; push; open the PR.
- PR body must include: per-item evidence (file:line + test names), what was already
  implemented vs newly added, autonomous decisions taken, and an explicit "Intentionally
  left out" section.
- Iterate CI to green and conflict-free. Do not self-merge without explicit permission;
  "mergeable" is the target.
- Final report (only after mergeable + CI green): PR url + head commit, the granular commit
  list, per-item closure evidence, already-done vs new, decisions, left-out items, CI
  status. If stopped at a hard blocker, name it exactly and do not claim completion.

## Hard blockers (the only early-stop list)

Keep this list short and closed. Typical entries: auth failure pushing/opening the PR; push
rejected as non-fast-forward (never rebase - report); a required CI check still red after
genuine fixes; a required human approval the agent cannot obtain. For any of these: stop,
state the exact blocker, do not claim completion.

## A reusable skeleton

Copy this and fill the brackets. It already contains the English-only contract, the scope
fence, the loop, the literal commit rules, gates, flow, report, and blockers.

```text
# ONE-SHOT ORCHESTRATOR TASK: <TITLE> to a MERGEABLE PR

You are a fully autonomous cloud coding agent. Clone the repo and drive this to one CI-green,
mergeable PR WITHOUT asking the human anything. Decide, record choices in the PR body, continue.
Only stop for the hard blockers in the last section.

Language contract (hard requirement). All output must be in English only: code, comments,
commit messages, PR title and body, the final report, and every subagent prompt and response.
Do not produce Chinese or any other language, and do not mix languages within one output. If a
source file or issue is in another language, translate it to English in anything you write. Pass
this contract into every subagent prompt.

First actions after cloning:
  1. Read `AGENTS.md` in full (binding). Then `<TODO/issue file>` section `<X>`. That is your scope.
  2. Read `.opencode/skills/`; load the relevant `SKILL.md` and apply them to yourself and every
     subagent. <name the 2-3 central skills>.
  3. Skim `<audit index>` for the ids below.

Product <name>; <event/out-of-scope names>. No history rewrite (no rebase/force-push/reset on
shared branches). No secrets. Do not ship RESTRICTED material.

## 1. SCOPE (verify each against current source first; the issue file is partly stale)
<the exact items, with file:line hints and "if already done, document closure and tick; do not
invent work">.
SCOPE FENCE (parallel safety): do NOT edit <files owned by sibling agents>. You may add a shared
helper nobody else owns. Note any needed cross-cutting change in the PR body instead of doing it.
OUT OF SCOPE: <sibling clusters / open PRs>.

## 2. WORK LOOP (rounds: do -> code review -> verify -> loop)
Per round: implementer subagent (smallest change + focused test, commit/push per §4). Reviewer
subagent (FRESH context) runs the `code-review` skill, routing to <lenses>. Verifier subagent
(FRESH context) re-reads against source + intent, classifies REAL / FALSE POSITIVE /
MISUNDERSTANDING, re-runs tests. Fix only REAL; loop to zero; next round. Self-contained subagent
prompts with paths, slice, acceptance check, test command, and the English-only contract.

## 3. PACKAGED SOLUTION
Code + migration (forward-only) + COMPLETE tests (repo style) + docs updated in the same change +
issue boxes ticked in-commit; full <backend+frontend> suites green; no TODO/Lorem/XXX; unverified
claims marked provisional.

## 4. COMMIT GRANULARITY (literal)
<the commit block from the section above, verbatim>

## 5. GATES
<repo commands>. Full suite green; migration applies cleanly; e2e only if a live stack exists else
UNRUN. Never fake results.

## 6. FLOW TO MERGEABLE
Branch `<name>`; run §2 rounds until closed; final `code-review` on full diff; fix REAL; re-run
gates; push; open PR (body: per-item file:line + test evidence, already-done vs new, decisions,
"Intentionally left out"); iterate CI to green + conflict-free. Do not self-merge without
permission; mergeable is the target.

## 7. FINAL REPORT (only after mergeable + CI green) [English only]
PR url + head commit; granular commit list; per-item evidence; already-done vs new; decisions;
left-out; CI status. If blocked, name the exact blocker.

## 8. HARD BLOCKERS (only reasons to stop early)
Auth failure; push rejected non-fast-forward (do NOT rebase - report); a required CI check still
red after genuine fixes; a required human approval you cannot get. Stop, state the blocker, do not
claim completion.
```

## Checklist before you hand the prompt over

- [ ] Role + mission paragraph present, "only stop for hard blockers".
- [ ] First-actions list forces reading the repo's law, the scope file, and the skills.
- [ ] English-only contract near the top AND repeated at commit/report.
- [ ] Scope names exact items with file:line and a verify-against-source warning.
- [ ] SCOPE FENCE names the sibling agents' files; shared files assigned to one agent.
- [ ] Work loop has implementer/reviewer/verifier with fresh contexts.
- [ ] Commit granularity stated literally (no `git add -A`, split on "and", tick-in-commit, push).
- [ ] Gates are the repo's real commands + "never fake results".
- [ ] Flow ends at mergeable; PR body + final report include "Intentionally left out".
- [ ] Hard blockers list is short and closed.
- [ ] Prompt delivered in chat only; no prompt file written to the repo.
- [ ] You checked the new scope does not collide with any other live prompt or in-flight PR.

## Why this works

A one-shot agent cannot ask clarifying questions, so every guardrail has to be in the prompt.
Reading the repo's own instructions first turns a stranger into an onboarded contributor.
Fresh-context review/verify subagents replace the human reviewer you are not there to be. Literal
commit rules replace the discipline a weak model lacks. The English-only contract, repeated at the
point of output, defeats language drift. And a closed hard-blocker list means the agent only
stops when it is genuinely stuck, not when it is merely uncertain.