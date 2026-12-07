# Chat Cost Meter

*Working name.*

**If your Claude plan runs out midweek, this shows you which chats used it up, and warns you before the next one does.**

Chat Cost Meter is a free add-on (a plugin) for Claude Code. It reads the logs Claude Code already keeps on your computer, and it sends nothing anywhere. Three words first:

- A **token** is the unit Claude counts text in, about three quarters of a word. Every message you send makes Claude read the whole chat again, so a long chat costs more with every message.
- A **cold reread** happens when you come back to a big chat after a break (one hour on a plan, five minutes on the API) or switch model in it. Claude's short term memory of the chat (the cache) has expired, so the whole chat is read in again at full price.
- The **status line** is one line of text under the box where you type in Claude Code.

What it gives you:

1. **A report** of where your usage went: your most expensive chats, what cold rereads cost and why they happened, how much went into chats past a size you choose, and roughly how much handing over earlier would have saved. Run it first; it changes no settings. `/chat-cost-meter:report`
2. **A status line** under every chat with its size and rough cost so far. It warns when the chat passes a set size, and when the cache has gone cold, with the price of the reread, before you type.
3. **A handover**: `/chat-cost-meter:handover` writes a short brief of the chat, so you can carry on in a fresh chat that reads a few hundred words instead of the whole history.

## Why chats drain

Every message sends the whole conversation again. A cache makes the repeat cheap, but it expires: after 5 minutes on the API, or after 1 hour on a subscription. If you come back to a big chat after a break, or switch model inside it, the whole conversation is written to the cache again. For a 400k token chat on Opus 5.5 that single write is about $3.20 at list price, before you have asked anything.

So most usage tends to sit in a few long chats and in the rereads after breaks. The report shows whether that is true for you.

## What it looks like

Status line (real output on an invented history; the second line is the same chat after a break):

<!-- example: statusline -->
```
chat 410k tokens | about $11.58 so far at API prices | past 200k: hand over with /chat-cost-meter:handover
chat 410k tokens | about $11.58 so far at API prices | past 200k: hand over with /chat-cost-meter:handover | idle 1h40m, cache gone cold: next message rereads 410k tokens (about $3.28)
```

Report, first screen (real output on an invented history of 17 chats; `tests/readme_examples.py` makes it):

<!-- example: report -->
```
Where your Claude Code usage went: last 4 days, 17 chats, about $71.18 at API list prices.
(Estimates, not a bill: the tokens in your local logs times Anthropic's API list prices. On a subscription you are not billed per token; these figures rank where your usage went.)

Costliest chats (the top 5 were 45% of all)
  1. $11.58  Fix the checkout flow  (webshop; peak 410k tokens, 2 cold rereads $4.88)
  2. $10.31  Refactor the importer  (data-tools; peak 260k tokens, 2 cold rereads $4.86)
  3. $3.29  Write the release notes  (data-tools; peak 170k tokens)
  4. $3.29  Add search to the admin page  (webshop; peak 170k tokens)
  5. $3.29  Clean up the test suite  (data-tools; peak 170k tokens)

Cold rereads: $9.74, 14% of all, 4 times.
  (A big chat read in again in full because its cache had expired. The cause is read from the logs.)
  $4.88: break longer than the cache lifetime, 2 times
  $4.86: model switched, 2 times
Loops (experimental): 1 time the agent repeated the same error or step, $0.25 (0%). See Loops below.

What to do
  1. Hand a chat over when the status line says it passed 200k tokens. That is where 20% of your usage went, but handing over saves far less than that: roughly $7.78 (11%), because the work still has to be done.
  2. Do not come back to a big chat after a break of more than an hour: hand it over first (/chat-cost-meter:handover) or start fresh. Rereads after breaks cost $4.88 (7%).

Handing each chat over when it first passed 200k tokens would have saved roughly $7.78 (11%). That is a modest, rough estimate: most of the cost is the work itself, which a fresh chat still does.

Prices: Anthropic API list prices read 2026-12-06.
```

The first thing setup shows is the short form, `report --summary`:

<!-- example: summary -->
```
Your Claude Code usage over the last 4 days: about $71.18 across 17 chats at API list prices (an estimate, not a bill).
  Costliest: $11.58 Fix the checkout flow; $10.31 Refactor the importer; $3.29 Write the release notes.
  Cold rereads: $9.74 (14%), mostly after breaks.
  Try: Hand a chat over when the status line says it passed 200k tokens. That is where 20% of your usage went, but handing over saves far less than that: roughly $7.78 (11%), because the work still has to be done.
  Handing over at 200k tokens would have saved roughly $7.78 (11%): modest, and an estimate.
  Prices read 2026-12-06.
```

The two suggestions are picked from your own numbers: the causes that cost you most come first.

Further down, a **Loops** section lists, week by week, the stretches where the agent repeated itself: the same error five or more times, the same failing call four or more times in a row, or the same change (an edit or a file write with the same input) made in five consecutive replies, all between two of your own turns. It names the chat, the time, what repeated, how many times, and what those replies cost. It is cautious on purpose: several calls fired at once in one reply never count, a reply of yours ends the stretch, and a call repeated with no error (checking a job, a health check, a status command) counts as looking again, not as a loop. Between two failing calls, any other command, a change that went through, or a different error message starts the count again; only reading or searching files does not. It also lists long runs of 300 or more tool calls with no turn from you, which are not loops but are worth a look.

## Install

You need Claude Code and Python 3.9 or later (`python3`; on Windows, see below). It uses the Python standard library only. The Python 3.9 that macOS ships at `/usr/bin/python3` runs the full test suite.

In your terminal:

```
claude plugin marketplace add danielczirjak/chat-cost-meter
claude plugin install chat-cost-meter@chat-cost-meter
```

Or inside Claude Code: `/plugin marketplace add danielczirjak/chat-cost-meter`, then `/plugin install chat-cost-meter@chat-cost-meter`.

A plugin installed from the terminal loads the next time you start Claude Code. In a chat that is already open, type `/reload-plugins` instead.

Then, inside Claude Code:

1. Run `/chat-cost-meter:report` first. It needs no setup and changes no settings. You see your costliest chats, what cold rereads cost you and why, and one or two things to do, plus an HTML page with the detail. On a big history (several GB of logs) it takes about 20 seconds and says so before it starts.
2. If the numbers are worth acting on, run `/chat-cost-meter:setup` to turn on the status line. It shows a short summary, then asks before changing anything.

About the status line: a plugin cannot add a status line by itself, so setup copies the meter to `~/.claude/chat-cost-meter/` and shows you the one setting to add. Setup adds it only after you say yes and keeps a backup of your settings. If you already have a status line of your own, setup leaves it and stops, unless you add `--force`; then it replaces it, notes the old one, and uninstall puts it back. A line that runs the meter together with something else (for example `mine.sh; python3 ... meter.py statusline`) counts as your own. A read only `settings.json` is never changed. After you update the plugin, the report reminds you to run setup again, so the copied meter stays current; running it again is safe.

Without the plugin system, clone the repository and run:

```
python3 scripts/meter.py report --summary  # the headline, changes nothing
python3 scripts/meter.py setup            # copies the meter and prints the setting
python3 scripts/meter.py setup --apply    # or adds it to ~/.claude/settings.json for you
python3 scripts/meter.py report --html auto
```

## What it reads, and what it never does

- It reads the chat logs Claude Code writes to `~/.claude/projects/` (or `$CLAUDE_CONFIG_DIR/projects/`), and the status line JSON that Claude Code passes to it.
- It writes inside `~/.claude/chat-cost-meter/`: a small cache per chat so the status line stays fast, your handover briefs, the HTML report, and a note of what setup changed. With `setup --apply` it also edits `~/.claude/settings.json`, after saving a backup beside it as `settings.json.bak-chat-cost-meter` (an earlier backup is never overwritten). It writes through a symlinked settings file and keeps its permissions, its indentation and its characters as they were; the values stay the same, but a number written as `1.10` or `1e3` comes back as `1.1` or `1000.0`. Uninstall gives back the file exactly as it was, byte for byte, when you have changed nothing else in it since. Nothing else is written anywhere.
- When `/chat-cost-meter:report` runs inside a chat, its text output (chat titles and folder names included) becomes part of that conversation, like anything else you show the model. Use `--redact`, or run the report in your own terminal, to keep them out.
- It makes no network calls, collects no data, and has no account. Prices come from `prices.json` in the repository, not from the internet.
- The report shows your chat titles and folder names, because it is for you. Add `--redact` before you share a screenshot: titles become "Chat 1" and folders become "Project A".

## How the estimates are computed

Every dollar figure is an estimate. Claude Code logs the tokens of every request in four kinds: fresh input, output, cache writes (kept 5 minutes or 1 hour), and cache reads. The meter multiplies each kind by Anthropic's API list price for the model the log names, and adds them up. The prices are in `prices.json`, taken from https://platform.claude.com/docs/en/about-claude/pricing (read again 6 Dec 2026). Every report says which price date it uses, and flags a table more than 120 days old.

When a price changes or a new model comes out, you do not need to wait for an update. Put just the rows that changed in `~/.claude/chat-cost-meter/prices.json`; they are laid over the shipped table, and setup and updates never overwrite that file. Either form works:

```json
{"read": "2027-01-10", "models": {
  "opus-9": [5, 25, 6.25, 10, 0.5],
  "sonnet-9": {"input": 3, "output": 15, "cache_write_5m": 3.75, "cache_write_1h": 6, "cache_read": 0.3}
}}
```

The five numbers are dollars per million tokens: input, output, cache write kept 5 minutes, cache write kept 1 hour, cache read. Model names are matched without the `claude-` prefix and the date suffix. Your file's `read` date is shown beside the shipped one. `python3 scripts/meter.py prices` prints the table in use and the files it came from. If your file has a mistake, the meter keeps using the shipped prices and says so.

On a subscription you are not billed per token, and Anthropic does not publish how plan limits weigh each kind. So read the dollars as "what the same work would cost at API prices". They rank where your usage went; they are not a bill.

Details:

- **Chat size** is the size of the latest request: everything sent, meaning fresh input plus cache read plus cache write.
- **A cold reread** is a request that wrote more than 50,000 tokens to the cache, more than half the chat, and was not the chat's first request. Its cost is that cache write. Its cause is "model switched" if the model changed, or "break longer than the cache lifetime" if the time since the previous request was longer than the cache lasts. The meter reads the cache lifetime from the logs, where 1 hour writes and 5 minute writes are logged apart. A gap of 5 minutes or more that is shorter than that lifetime is listed as "break of 5 minutes or more" (the cache may have been the 5 minute kind after all). Anything else is listed as "no break or switch seen", which is often compaction.
- **The handover saving** is rough. It assumes the same work goes on, but from the request after the warning it runs in a fresh chat that starts at the old chat's own first size plus a 5,000 token brief. Each later request then carries the history before the warning less, and its cache reads and writes shrink by that share. Output stays the same. The fresh chat's first request pays for writing its start to the cache. It cannot count any extra back and forth a fresh chat needs to catch up. If the chat shrinks back under the size (compaction), the next crossing counts as a new warning.
- **Helper agents** (subagents) count toward the chat that started them, in the report and in the status line.
- **The advisor**: a request to the advisor is priced on its own model.
- **Copied history**: a request that appears in several log files, as when a chat is resumed, is counted once.
- **Loops** (experimental) are priced as the replies that made the repeated calls, nothing else in the stretch, so the figure is a floor. Long runs are priced as the whole run. The thresholds (5 of the same error, 4 of the same failing call, 5 of the same change in a row, 300 calls for a long run) were set on one heavy user's logs, where they found no loops at all in 54 days (1,654 log files, 7 Dec 2026), so a loop the meter shows is worth a look. They are constants at the top of the loop section in `scripts/meter.py`, and `report --json` prints them.
- **Unknown models**: a model missing from the price table is never guessed and never counted as zero in silence. The report lists it with its requests and tokens and says they are left out of every dollar figure; the status line says "no price for" that model.
- **How far back**: Claude Code deletes chat logs after 30 days unless you change `cleanupPeriodDays` in its settings, so the report usually covers about a month.
- **Not modelled**: the 1.1x US-only data residency surcharge and server-side web search fees.
- **The status line** prefers Claude Code's own `prompt_cache` and `context_window` fields when they are present, and falls back to the log otherwise.

## Settings

Optional `~/.claude/chat-cost-meter/config.json`:

```json
{"big_chat_tokens": 200000, "cold_min_write_tokens": 50000, "cache_ttl_minutes": null, "color": true}
```

- `big_chat_tokens`: the size where the status line warns, and the default threshold for the report.
- `cache_ttl_minutes`: leave it `null` to read the lifetime from Claude Code, or set 5 or 60.
- `color`: set to `false` for no color. The `NO_COLOR` environment variable also works.

Report options: `--summary` (the headline only), `--days 7`, `--threshold 400k`, `--top 20`, `--redact`, `--json`, `--dir PATH`, `--html FILE` (or `auto`).

## How it differs from what Claude Code already has

Claude Code is moving fast here, and part of this overlaps with it:

- `/usage` (also `/cost` and `/stats`) shows plan limits and a breakdown by skill, subagent, plugin and MCP server. It also shows a prompt cache line.
- The status line input already carries `prompt_cache` (warm or cold, the lifetime, and the tokens a cold request would re-cache) and `context_window`.

What this adds:

- The status line puts a dollar figure on the cold reread before you send the message, and points to the handover.
- The handover brief.
- A report across all your history, chat by chat, that splits out cold rereads by cause and the share of usage in big chats.

For a general usage dashboard, [ccusage](https://github.com/ryoppippi/ccusage) is excellent. For a status line with many widgets, see [ccstatusline](https://github.com/sirmalloc/ccstatusline).

## What was tested

On 5 and 6 Dec 2026, on macOS, with Claude Code 2.1.331, Python 3.15 and Python 3.9:

- 155 unit tests (`python3 -I -m unittest discover -s tests`), all passing on both Python versions, on invented logs only. They cover:
  - the cost of each token kind, the 1 hour and 5 minute cache split, Haiku's long prompt price, fast mode and unknown models
  - streamed replies logged twice, history copied into another file, advisor requests, helper agents, broken lines, and lines with missing, empty or wrongly typed fields
  - cold rereads and their causes, the handover saving, and the suggestions picked from the cause mix
  - the first screen of the report, the HTML page, redaction and the first run summary
  - the status line: its warnings, its cache, a log that shrinks, a first read of a large log that is cancelled half way and resumed, and a refresh under a second
  - a price table you extend with one row, a broken price file, an old price table, and models with no price, also in a helper agent
  - `--redact` output with no folder of yours in it, the price notes included
  - Windows style folder paths, the status line command on each platform (Git Bash and PowerShell on Windows), a home folder named by `HOME` or `USERPROFILE`, folder names Claude Code shortens, time zones, time stamps with offsets and a clock that runs ahead
  - setup against a temporary settings file, running setup again after an update, and the handover when no log is found
  - the loop finder: each kind of loop, and ordinary work that must not count (four errors, several calls in one reply, the same call with other work between, polling a job, status and health checks with no wait word, waiting on CI, edits you rejected, the same edit rejected again and again, read first reminders, a test, edit, test cycle, also with the change made by a shell command, and an error that changes every time), a reply of yours ending a stretch, helper agents, resumed chats and `--days`
  - 120 files of randomly broken log lines, none of which may stop the report, the status line or the handover
  - cloud model names (Bedrock and Vertex), fast mode prices, chat names and first requests that hold a key, a secret with slashes, a PEM key or a password (in the report, the HTML page, the JSON and the handover), ordinary names and paths that must stay readable, and week labels in far time zones
  - every sample output in this README, which `tests/readme_examples.py` makes from an invented history
  - the repository itself: no placeholder, no home folder path and no notes file in anything it ships, a ban list of private words when the maker supplies one, and install commands that match the plugin's own name
  - the audit of 7 Dec 2026: a status line that runs the meter with something else, more password shapes (`docker login -p`, `sshpass -p`, `mysql -p`, `curl -u user:password`, quoted keys in JSON, passphrases of several words) and the ordinary commands that must stay readable, a key in a chat title kept out of the handover's file name, settings that keep their layout and come back byte for byte, a read only settings file, backups of your own with a similar name, terminal control characters in titles and model names, a damaged cache, and the home folder shown as `~`
  - uninstall: a dry run that changes nothing, then nothing of the meter's left, a replaced status line put back (also one added after the first setup), someone else's status line, your own files, unrelated and same named files in a shared folder, an old backup and a broken settings file left alone, and a refusal when the folder is a home, config or root folder
- `claude plugin validate --strict`.
- A clean machine walk through: a throwaway home folder, the plugin added and installed with `claude plugin marketplace add` and `claude plugin install`, every command in the three skills run as written, an update from 0.1.0 to 0.2.0, the status line run exactly as the setting runs it, and the uninstall path, after which nothing of the meter's was left.
- Live, in round 2: Claude Code reran the status line when a 5 minute cache expired, and the line showed the cold warning with its price. `/chat-cost-meter:handover` was run once by a real model.
- Speed on one Mac with about 1,650 log files (9.1 GB), loop finder included: the report takes about 20 seconds (19 to 26 seconds on 7 Dec 2026, depending on what else the Mac was doing). The status line refreshes in 33 to 40 ms on the ten largest chats; the very first read of a 776 MB chat took 1.5 seconds, saved as it goes.
- Live: Claude Code with a status line refreshed every second on that 776 MB chat stopped the first two runs part way, and the third finished in half a second from where they had saved.
- On that Mac, the report agreed with Claude Code's own recorded session cost within 5% on about three quarters of the chats where Claude Code keeps one. Most of the rest are resumed chats, where Claude Code counts only the part since the last resume.

On GitHub Actions (`.github/workflows/test.yml`), every push runs the unit tests and a clean install walk (setup, the report, the status line command exactly as setup wrote it, uninstall) on Linux, macOS and Windows, with Python 3.9 and 3.13 (Python 3.9 on Linux runs on Ubuntu 24.04, because Ubuntu 26.04 has no 3.9 build).

- **macOS:** supported, and in daily use on one Mac. Every automated check passes with both Pythons.
- **Linux: passes the automated checks, not yet tried on a real machine.** Since 6 Dec 2026 every check passes on GitHub's Ubuntu machines with Python 3.9 and 3.13, the clean install walk included. No one has used the meter on a Linux computer yet.
- **Windows: passes the automated checks, not yet tried on a real machine.** In the run of 6 Dec 2026 on GitHub's Windows machines, with Python 3.9 and 3.13, 137 of the 143 unit tests then in the suite passed and 6 were skipped because they cannot run there (time zone switching, a large sparse file, a double quote in a folder name, a folder a normal user cannot write, and the maker's private word list). The clean install walk passed too: setup, the status line command as setup wrote it in Git Bash and in PowerShell, and uninstall. No one has used the meter on a real Windows machine yet, so treat it as untested in daily use and please report what you see. On Windows, setup writes `python -I "C:/.../meter.py" statusline`, which reads the same in Git Bash and in PowerShell. A Windows folder name holding `$` or a backtick would break it, so pick another folder for `CHAT_COST_METER_HOME`.

## What it does not do

- It does not know your plan's limits or how much is left. `/usage` does that.
- It does not change how Claude Code behaves or stop a message. It shows, and you decide.
- The handover brief is written by the model from the chat and a few facts from the log. Read it before you rely on it. Obvious secrets (API keys, tokens, PEM keys, passwords in URLs or after the word password, and long strings that read like random keys) are masked in chat names, quoted requests and shell commands, everywhere the meter shows them, but the mask is not complete.
- If two chats run in the same folder and Claude Code does not pass the session id to the skill, the handover may read the newer chat's log.
- The log format is not a public interface. If Claude Code changes it, lines the meter does not understand are skipped, and the figures may drop until it is updated.

## Uninstall

If you turned on the status line, first run the meter's own uninstall. If you set up the status line with version 0.2.0 or earlier, run `/chat-cost-meter:setup` once first, so the copy you run is this careful one. Without `--apply` it only lists what it would do:

```
python3 ~/.claude/chat-cost-meter/meter.py uninstall
python3 ~/.claude/chat-cost-meter/meter.py uninstall --apply
```

It undoes what setup did and nothing more:

- It takes out the status line setup added. If setup replaced one of yours with `--force`, it puts yours back. If setup created `settings.json` and nothing else is in it, it deletes the file. A status line that is not the meter's is never touched.
- It deletes the settings backups setup made, by the list setup kept, so a file of yours with a similar name stays. A backup from an older version that holds an earlier status line of yours is kept and named, because the meter cannot tell when you removed that line.
- In `~/.claude/chat-cost-meter/` it deletes only what the meter made: its copy, `prices.default.json`, the cache, the HTML report, the setup note, and the handover briefs (the dry run counts them first). Your own `prices.json` and `config.json` stay unless you add `--remove-my-files` (the setup note stays beside them, so that later run can still remove the folder). The folder goes only once it is empty, and only if setup made it: a folder of your own that you pointed the meter at stays.
- It finds the status line setup added even if you later moved the meter's folder, and leaves any other command that runs a `meter.py`.
- It refuses to run at all if the meter's folder has been pointed at a home folder, Claude Code's own config folder or a filesystem root, and then tells you to take the status line out of `settings.json` by hand.

Then remove the plugin and its marketplace:

```
claude plugin uninstall chat-cost-meter@chat-cost-meter
claude plugin marketplace remove chat-cost-meter
```

Claude Code keeps its own cached copy of the plugin for a while, marked as orphaned, and clears it later. To remove it at once: `rm -rf ~/.claude/plugins/cache/chat-cost-meter`. If you never ran setup, the plugin commands and that last line are all there is; `~/.claude/chat-cost-meter/` exists only if you ran the report or the handover, and you can delete it.

Made by Daniel Czirjak. Questions, bugs and ideas: open an issue at [github.com/danielczirjak/chat-cost-meter/issues](https://github.com/danielczirjak/chat-cost-meter/issues).

An independent project. Not affiliated with or endorsed by Anthropic. Claude and Claude Code are trademarks of Anthropic.

MIT licence. See `LICENSE`.
