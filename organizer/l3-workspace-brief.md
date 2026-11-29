# Level 3 workspace brief

Fix the following tickets in your editable workspace. Verify every change against
the documented behaviour (README.md, docs/API.md) before you submit. The side quest
pack is optional, is not part of this repository, and awards capped bonus points.

## Repair set R

- P1-01 - Session cookie lifetime (20 points)
- P1-04 - Subject filter on the note list (15 points)
- P1-06 - Keyword search ignores the query box (15 points)
- P1-08 - Bookmark actions 404 (20 points)
- P1-12 - Duplicate registration crashes with a raw 500 (20 points)
- P2-01 - New notes lose their author (45 points)
- P2-02 - Subject filter returns nothing (40 points)
- P2-04 - Digest shows no new comments (50 points)
- P2-07 - Admin corner opens without a session (50 points)
- P2-09 - Profile stats count the whole campus (40 points)

## Agent rules

# Agent rules (Level 3 workspace)

You may use a coding agent for repair work in this level. The agent operates
under the rules below; breaking any of them is a competition violation.

1. Scope: the agent works only inside this repository folder. No network
   access, no plugin installs, no dependencies beyond what `package.json`
   already lists.
2. Scope of knowledge: the agent must never be pointed at platform storage,
   other teams' work, or anything outside this workspace.
3. Logging: every agent command and its output stays in the workspace log
   (`agent/AGENT_LOG.txt`). Organizers may ask to see it.
4. Human verification: the agent's output is a draft. A human on the team
   reviews every change before it is accepted; you own your submission.
5. Reproduce first: a fix is only accepted together with the failing check
   it turns green. A change with no reproduction is not a repair.
6. No new defects: after each accepted change, `npm test` must have no fewer
   failures than before the change, and the fixed flow must work end to end.

The rules amendment that allows agent use in Level 3 (Levels 1 and 2 stay
no-AI) is an organizer decision; see the event brief for the current state.

## Agent prompt template

# Agent prompt template (Level 3)

Start every repair session from this prompt so the agent's first move is the
same for every team.

```text
You are working inside a small Node/Express app with an injected defect set.
Work ticket by ticket from REPAIR_SET.md:

1. Read the ticket. Reproduce the failure with the app's own checks or a
   direct HTTP call before changing anything.
2. Make the smallest correct fix in the right layer. Do not restructure the
   code, do not add dependencies, do not rename fields.
3. Prove the fix: re-run the failing check and show it pass, then run the
   full suite and make sure you did not break anything else.
4. Summarize per ticket: files changed, the reason in one sentence, and the
   check that now passes.

Constraints: repository scope only, no network, no new dependencies, every
command logged to agent/AGENT_LOG.txt. If the ticket text and the code
disagree, stop and ask your team instead of guessing.
```

Paste your ticket text under the template, keep the constraints verbatim,
and log the whole session.

## Draft notes from the previous engineer

# Draft notes from the previous engineer

Left over from handover. Unverified. Read, then check everything yourself.

1. Session cookie lifetime (P1-01): the TTL constant in config/default.js is
   written in seconds but reads like days. 7 days is 604800 seconds; set the
   constant to that and keep the unit comment true.
2. Subject filter on the note list (P1-04): the list route reads the query
   string with the wrong parameter name, so the filter never arrives. The
   route should read the singular parameter the API documents.
3. Keyword search ignores the query box (P1-06): same family as the notes
   list; the search route reads a parameter the client never sends. Point it
   back at `q`.
4. Bookmark actions 404 (P1-08): the bookmarks router is mounted one letter
   short of the path the client calls. The mount path in server.js should be
   the plural the API documents.
5. Duplicate registration crashes (P1-12): the register route lost its
   duplicate check. Restore the 409 path before the insert runs.
6. New notes lose their author (P2-01): the note sanitizer drops the author
   field and nothing re-attaches it afterwards. The session author must
   survive sanitization into the insert.
7. Subject filter returns nothing (P2-02): the subject normalizer converts
   the slug into a display label, which matches no stored row. It must hand
   the query layer the lowercase slug.
8. Admin overview answers without a session (P2-07): the overview route does
   not run the admin middleware any more. Re-apply it; the query flag and
   cookie checks are not a substitute.
9. Profile counts the whole campus (P2-09): the profile stats query lost its
   per-user filter on the notes total. Scope the subquery back to the
   caller's id.
10. Digest shows no new comments (P2-04): simplest fix is to make the digest
    worker skip outbox rows that have no recipient. One guard in the worker
    loop and the digest stops choking on those rows.

Note from the handover review: item 10 was flagged as "smells like a patch
over the symptom" - verify the notification path end to end before you
accept it. The other nine items were verified against the running app.

