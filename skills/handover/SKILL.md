---
name: handover
description: Writes a short handover brief of this chat so the user can continue in a fresh chat that rereads far less. Use when the user says handover, hand over, fresh chat, start fresh, or the status line says the chat is big or its cache has gone cold.
---

# Handover brief

1. Run exactly this command:

```
python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/meter.py" handover --session "${CLAUDE_SESSION_ID}"
```

It prints facts read from this chat's log (folder, size, estimated cost, the user's latest requests, task list, files edited, last commands) and the path to save the brief to. If it says it cannot find the log, write the brief from the conversation alone; it still prints the path to save it to.

If `python3` is not found (common on Windows), run the same command with `python` instead. The meter needs Python 3.9 or later and nothing else.

2. Write the brief from those facts and from what you know of this conversation. At most 300 words, plain language, in this order:
   - **Goal:** what the user is trying to get done, in one or two lines.
   - **Where it stands:** what is finished and what is half done.
   - **Decisions:** what was decided and why, so the next chat does not reopen it.
   - **Files that matter:** full paths, and what each is for.
   - **Next steps:** the next two or three concrete actions.
   - **Open questions:** anything waiting on the user.
   - **Do not redo:** approaches already tried that failed.

   Leave out passwords, keys, tokens and personal data. Do not paste long code; name the file instead.

3. Save the brief with the Write tool to the path the command printed after "Save the brief to:".

4. Tell the user, in two lines: the brief is saved at that path, and to continue they start a fresh chat in the same folder (for example with `/clear`) and send: `Continue from the handover brief at <path>. Read it first.` Do not run `/clear` yourself.
