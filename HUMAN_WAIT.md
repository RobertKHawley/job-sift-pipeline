# Human wait protocol

Every agent and every stage uses the same pause/resume protocol whenever a
human action or decision is needed (login, captcha, approval, review, setup
step, missing fact, final Submit).

## Subagent side

A subagent never waits by polling, retrying around the block, timing out, or
proceeding on an assumption. It ends its turn with:

```text
status: waiting
reason: login | challenge | approval | review | setup | question
step: short step identifier
human_action: what the human must do (or the question to answer)
steps:
  - short manual step
done_when: how to tell it worked
question: only when an answer is needed instead of an action
```

- Keep browser tabs and on-disk state in place (the scraper saves its checkpoint
  and leaves the relevant tab open and activated).
- Deterministic scripts record `runs/<run-id>/waiting.json` via
  `python3 scripts/human_wait.py request ...` and emit the same JSON shape.
- After being resumed with `HUMAN_DONE: <step>` (or the human's answer),
  re-verify the condition (e.g. the page is no longer a login wall, the browser
  is visible, the form is ready). If the condition still fails, return
  `status: waiting` again with updated instructions.

## Orchestrator (`job-seeker`) side

When a subagent returns `status: waiting`:

1. Show the human `human_action`, `steps` and `done_when` (and `question` if
   present).
2. Pause with the `question` tool when available, offering **Done — continue**
   and **Cancel**, with free-form text accepted. If the question tool is not
   available, end the turn asking the human to reply **done** when finished.
3. Do not start any other subagent or step that conflicts with the wait. With
   bounded concurrent applications, human-facing handoffs (login/captcha/final
   review/questions) are serialized one at a time; label each handoff with the
   application number, company/role and worker slot, and never close or touch
   another slot’s tabs while waiting. Other workers’ non-human work may
   continue only if it does not use the shared human/browser handoff.
4. Wait for an explicit answer:
   - Confirmation (`done`, `finished`, `ready`, `yes`, `I'm logged in`,
     `submitted`, etc.) → resume the **same child session** with
     `HUMAN_DONE: <step>` (or the confirmation).
   - Another answer to a question → relay it to the same child session.
   - “Not yet” / no answer → keep waiting; do nothing.
   - “Cancel” / “stop” / “skip” → tell the child to stop that step/application
     and follow the user's instruction. Destructive skip/discard choices are
     never the default option in routine question prompts; if there is any
     ambiguity, ask the human to confirm the skip explicitly before relaying
     it to the child.
5. Only treat the wait as over when the human says they are done (or clearly
   confirms completion). Never infer it from elapsed time.

## Primary-agent direct use

If a human works directly with `job-setup` (or another agent as primary), the
agent ends its turn with the same `status: waiting` report and waits for the
human's next message before continuing.

## Tab hygiene (all browser-using agents)

Use `scripts/tab_utils.py` inside browser-use (`mark_handoff(globals(),
label="Company — Role", kind="review"|"action")`, `cleanup_all(globals())`,
`finish(globals())`):

- Only close tabs owned by this agent (`owner == "you"` in `list_tabs()`); never
  close the user's tabs or another agent's tabs. Concurrent apply workers use
  distinct owners (`scripts/bu.sh job-administrator-<slot>`) so cleanup in one
  slot cannot close another slot's handoff tab.
- **Automatic cleanup runs immediately before opening a new tab.** Call
  `tab_utils.cleanup_before_new_tab(helpers)` first; it closes every old own tab
  and waits/polls until `list_tabs()` confirms none remain. Only then call
  `new_tab()`. If cleanup reports remaining tabs, do not open the new tab.
- **Never close the active/current tab** while processing, waiting for the
  human, on fallback/error, or immediately after opening it. It stays open until
  the next new-tab cleanup, terminal cleanup, or an explicit cleanup request.
- **Action-needed indicator:** while waiting for a human in a browser tab, call
  `tab_utils.mark_handoff(helpers, keep=<tab>, label="Company — Role",
  kind="review"|"action")`. It closes extra own tabs, keeps/marks one handoff tab
  (`✋` in the title prefix), sets a short session name, and injects an amber
  in-page banner + favicon + outline so the human can see which tab needs them.
- **Terminal cleanup:** when the task/application is finished (submitted,
  skipped, discarded, duplicate, dead, cancelled, blocked or errored), call
  `tab_utils.finish(helpers)` before the agent deactivates so all of its own
  tabs are closed. Never leave completed job tabs behind.
- If a click opens a new tab owned by this agent, wait briefly for it to
  register, switch to it, then close only the previous own tab.
- Never run cleanup with a brand-new tab id immediately after `new_tab()`;
  browser-use may not have registered/owned it yet.
