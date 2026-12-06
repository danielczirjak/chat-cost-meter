---
name: setup
description: Sets up the Chat Cost Meter status line, which shows the chat's size, its estimated cost, and a warning when it is big or its cache has gone cold. Use when the user asks to install, set up or turn on the status line or the meter.
---

# Status line setup

Show the value first, change settings last.

1. Run the headline report. It reads the user's own logs and changes nothing:

```
python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/meter.py" report --summary
```

If `python3` is not found (common on Windows), run the same command with `python` instead. The meter needs Python 3.9 or later and nothing else.

Show its lines as they are. They include the titles of the user's three costliest chats, which now become part of this conversation; if the user would rather keep them out, run it with `--redact` instead. If it found no chats yet, say that is normal on a new setup and the status line will still work from the next message.

A plugin cannot add a status line by itself, so it goes into the user's own settings.

2. Run:

```
python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/meter.py" setup
```

This copies the meter to `~/.claude/chat-cost-meter/` (a path that does not change when the plugin updates) and prints the setting to add. Running it again later is safe: it refreshes that copy and its price table, and never touches the user's own `prices.json`.

3. Show the user the printed setting and ask whether to add it to their settings now. Only on their clear yes, run:

```
python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/meter.py" setup --apply
```

It keeps a backup of `settings.json`, keeps every other setting, and refuses to replace a status line they already have. If it refuses, tell them, and do not add `--force` unless they ask to replace their current status line.

4. Tell them the line appears from the next message on, and that `config.json` in `~/.claude/chat-cost-meter/` can change the warning size (`big_chat_tokens`, default 200000).
