#!/usr/bin/env python3
"""Chat Cost Meter (working name): why did my Claude Code usage drain?

One file, Python 3.9+ standard library only, no network calls.

  meter.py statusline          read the status line JSON on stdin, print one line
  meter.py report [options]    read your local Claude Code logs, show where usage went
      --html FILE|auto  also write one offline HTML page (auto: ~/.claude/chat-cost-meter/report.html)
      --days N          only the last N days      --threshold 200k   what counts as a big chat
      --top N           how many chats to list    --redact           hide chat titles and folder names
      --dir PATH        another projects folder   --json             machine readable output
      --summary         just the headline: a few lines, the first thing to run
  meter.py handover            print the facts of the current chat for a handover brief
  meter.py setup [--apply]     copy this tool to a stable folder and show (or add) the status line setting
  meter.py prices              show the price table in use and where it came from
  meter.py uninstall [--apply] [--remove-my-files]
                               take out the status line and the files the meter made (a dry run without --apply)

Every dollar figure is an estimate: the tokens in your own logs times Anthropic's API list
prices (prices.json). On a subscription you are not billed per token, so read them as
"what the same work would cost at API prices", which ranks where your usage went.
"""
import calendar
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time

VERSION = "0.3.3"
HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CONFIG = {
    "big_chat_tokens": 200000,  # status line warning and report threshold
    "cold_min_write_tokens": 50000,  # a cache write this big, and over half the chat, counts as a cold reread
    "cache_ttl_minutes": None,  # None: read it from Claude Code (status line) or the logs
    "color": True,
    "handover_hint": "/chat-cost-meter:handover",
}


# ---------------------------------------------------------------- paths and settings

def config_dir():
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return os.path.expanduser(d) if d else os.path.join(os.path.expanduser("~"), ".claude")


def projects_dir():
    return os.path.join(config_dir(), "projects")


def state_dir():
    d = os.environ.get("CHAT_COST_METER_HOME")
    return os.path.expanduser(d) if d else os.path.join(config_dir(), "chat-cost-meter")


def _read_json(path, fallback=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    user = _read_json(os.path.join(state_dir(), "config.json"), {})
    if isinstance(user, dict):
        for k, v in user.items():
            if k in cfg:
                cfg[k] = v
    for k in ("big_chat_tokens", "cold_min_write_tokens"):
        try:
            cfg[k] = int(parse_count(cfg[k]))
            if not 1000 <= cfg[k] <= MAX_TOKENS:
                raise ValueError(k)
        except (TypeError, ValueError, OverflowError):
            cfg[k] = DEFAULT_CONFIG[k]
    try:
        cfg["cache_ttl_minutes"] = float(cfg["cache_ttl_minutes"]) if cfg["cache_ttl_minutes"] else None
        if cfg["cache_ttl_minutes"] is not None and not 0 < cfg["cache_ttl_minutes"] <= 24 * 60:
            raise ValueError("cache_ttl_minutes")
    except (TypeError, ValueError, OverflowError):
        cfg["cache_ttl_minutes"] = None
    return cfg


def parse_count(v):
    """200000, "200000", "200k" or "1.5m" as a number."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    t = str(v).strip().lower().replace(",", "").replace("_", "")
    mult = 1000 if t.endswith("k") else 1000000 if t.endswith("m") else 1
    return float(t.rstrip("km")) * mult


PRICE_FIELDS = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")


def user_prices_path():
    return os.path.join(state_dir(), "prices.json")


def tilde(path):
    """A path with the home folder shown as ~, so a shared report does not carry the user name."""
    home = os.path.expanduser("~")
    p = str(path)
    return "~" + p[len(home):] if home and home != "~" and (p == home or p.startswith(home + os.sep)) else p


def prices_path():
    """The shipped table: beside this script (an installed copy keeps it as prices.default.json), or the repo root."""
    user = os.path.abspath(user_prices_path())
    for p in (os.path.join(HERE, "prices.default.json"), os.path.join(os.path.dirname(HERE), "prices.json"),
              os.path.join(HERE, "prices.json")):
        if os.path.isfile(p) and os.path.abspath(p) != user:
            return p
    return None


def _price_row(v):
    """A row as [input, output, write 5 min, write 1 hour, read], from a list or a dict with named fields."""
    if isinstance(v, dict):
        v = [v.get(k) for k in PRICE_FIELDS]
    if not isinstance(v, (list, tuple)) or len(v) != 5:
        return None
    try:
        row = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return row if all(x >= 0 for x in row) else None


def load_prices(path=None):
    """The shipped price table, with the user's own ~/.claude/chat-cost-meter/prices.json laid over it.
    The user's file can hold just the rows that changed or were added; it never has to be a full copy.
    A broken user file is skipped with a note, so the meter keeps working on the shipped prices."""
    base_path = path or prices_path()
    data = _read_json(base_path, None) if base_path else None
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        raise SystemExit("chat-cost-meter: the price table is missing or not valid JSON (looked for %s)" % (
            base_path or os.path.join(HERE, "prices.json")))
    data = dict(data)
    data["files"] = [base_path]
    data["notes_out"] = []
    data["models"] = {model_key(k): r for k, r in ((k, _price_row(v)) for k, v in data["models"].items()) if r}
    up = user_prices_path()
    if path is None and os.path.isfile(up):
        user = _read_json(up, None)
        if not isinstance(user, dict):
            data["notes_out"].append("Your %s is not valid JSON, so the shipped prices are used." % tilde(up))
        else:
            bad = []
            for k, v in (user.get("models") or {}).items() if isinstance(user.get("models"), dict) else []:
                r = _price_row(v)
                if r:
                    data["models"][model_key(k)] = r
                else:
                    bad.append(k)
            for sect in ("aliases", "long_prompt", "fast"):
                if isinstance(user.get(sect), dict):
                    merged = dict(data.get(sect) or {})
                    merged.update(user[sect])
                    data[sect] = merged
            if user.get("read"):
                data["user_read"] = str(user["read"])
            if user.get("source"):
                data["source"] = str(user["source"])
            data["files"].append(up)
            if bad:
                data["notes_out"].append("Skipped rows in %s that are not five prices: %s." % (tilde(up), ", ".join(bad[:5])))
    _clean_price_sections(data)
    return data


def _clean_price_sections(data):
    """Keep only well formed aliases, long prompt rules and fast rows; note what was dropped."""
    dropped = []
    al = data.get("aliases")
    data["aliases"] = {model_key(k): model_key(v) for k, v in al.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(al, dict) else {}
    lp, good = data.get("long_prompt"), {}
    for k, v in (lp.items() if isinstance(lp, dict) else []):
        try:
            good[model_key(k)] = {"over_tokens": float(v["over_tokens"]), "use": model_key(str(v["use"]))}
        except (TypeError, ValueError, KeyError, OverflowError):
            dropped.append("long_prompt %s" % k)
    data["long_prompt"] = good
    fa, good = data.get("fast"), {}
    for k, v in (fa.items() if isinstance(fa, dict) else []):
        try:
            row = [float(v[0]), float(v[1])]
            if min(row) < 0:
                raise ValueError(k)
            good[model_key(k)] = row
        except (TypeError, ValueError, KeyError, IndexError, OverflowError):
            dropped.append("fast %s" % k)
    data["fast"] = good
    if dropped:
        data["notes_out"].append("Skipped price entries that are not in the expected form: %s." % ", ".join(dropped[:5]))


def prices_age_days(prices, now=None):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(prices.get("read") or ""))
    if not m:
        return None
    t = calendar.timegm((int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, 0, 0, 0, 0, 0))
    return int(((now or time.time()) - t) // 86400)


# ---------------------------------------------------------------- reading the logs

_TS_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?")


def parse_ts(s):
    """ISO 8601 to epoch seconds; 0 when it cannot be read. No timezone means UTC."""
    if not isinstance(s, str):
        return 0.0
    m = _TS_RE.match(s)
    if not m:
        return 0.0
    y, mo, d, h, mi, se, frac, tz = m.groups()
    try:
        t = calendar.timegm((int(y), int(mo), int(d), int(h), int(mi), int(se), 0, 0, 0))
    except (ValueError, OverflowError):
        return 0.0
    if frac:
        t += float("0." + frac)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        t -= sign * (int(digits[:2]) * 3600 + int(digits[2:4]) * 60)
    return t


MAX_TOKENS = 10 ** 9  # no request is this big: a count above it is a broken line, not usage


def _i(x):
    """A token count: whole, not negative, not absurd. Anything else counts as 0."""
    try:
        v = int(x or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return v if 0 <= v <= MAX_TOKENS else 0


def _id(x):
    """An id from a log line as text, or None when it is missing or not a plain value."""
    if isinstance(x, bool) or not isinstance(x, (str, int)):
        return None
    return str(x) or None


def records_from_line(o):
    """Billed requests in one assistant log line. Each record:
    dict(id, t, model, inp, out, read, write, w1h, fast, size, adv)
    size is how big the conversation was (everything sent: new input, cache read, cache write).
    A reply that called the advisor arrives in parts ("iterations"). The totals add up the reply's own
    parts, so the chat's size is its largest single part, and each advisor part is a request of its own,
    priced by the model it names."""
    m = o.get("message")
    if not isinstance(m, dict):
        return []
    u = m.get("usage")
    model = m.get("model")
    if not isinstance(u, dict) or not model or model == "<synthetic>":
        return []
    rid = _id(m.get("id")) or _id(o.get("requestId")) or _id(o.get("uuid"))
    if not rid:
        return []
    t = parse_ts(o.get("timestamp"))
    its = u.get("iterations") if isinstance(u.get("iterations"), list) else []
    its = [x for x in its if isinstance(x, dict)]

    def size(x):
        return _i(x.get("input_tokens")) + _i(x.get("cache_read_input_tokens")) + _i(x.get("cache_creation_input_tokens"))

    def w1h(x):
        cc = x.get("cache_creation")
        return _i(cc.get("ephemeral_1h_input_tokens")) if isinstance(cc, dict) else 0

    own = [x for x in its if x.get("type") != "advisor_message"]
    out = [{
        "id": rid, "t": t, "model": model,
        "inp": _i(u.get("input_tokens")), "out": _i(u.get("output_tokens")),
        "read": _i(u.get("cache_read_input_tokens")), "write": _i(u.get("cache_creation_input_tokens")),
        "w1h": w1h(u), "fast": u.get("speed") == "fast",
        "size": max(size(x) for x in own) if own else size(u), "adv": False,
    }]
    for k, x in enumerate(its):
        if x.get("type") == "advisor_message":
            out.append({
                "id": "%s:advisor%d" % (rid, k), "t": t, "model": x.get("model") or model,
                "inp": _i(x.get("input_tokens")), "out": _i(x.get("output_tokens")),
                "read": _i(x.get("cache_read_input_tokens")), "write": _i(x.get("cache_creation_input_tokens")),
                "w1h": w1h(x), "fast": False, "size": size(x), "adv": True,
            })
    return out


def _first_prompt_text(o):
    m = o.get("message")
    if not isinstance(m, dict) or o.get("isMeta") or o.get("isSidechain"):
        return ""
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(b["text"] for b in c if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    if not isinstance(c, str):
        return ""
    c = c.strip()
    if not c or c.startswith("<") or c.startswith("Caveat:"):
        return ""
    return " ".join(c.split())


_META_KEYS = (b'"custom-title"', b'"agent-name"', b'"summary"', b'"cost-state"')
# Title and cost lines are short (under 2 KB in about 1,500 real logs); most log bytes sit in long tool output
# lines. Looking for title keys only in lines under this size saves four scans of every long line.
META_MAX_LINE = 65536


def parse_file(path, start=0, want_facts=False, limit=None, want_loops=False):
    """Read one jsonl log from byte offset `start`. Unknown line types are skipped, broken lines too.
    With `limit`, stop at the first line boundary after that many bytes (the caller reads on from "end").
    With `want_loops`, also list the events the loop finder needs: tool calls, tool errors and the user's turns.
    Returns dict(recs, cwd, title, prompt, end, cc_usd, facts, more, events)."""
    res = {"recs": [], "cwd": "", "title": "", "prompt": "", "end": start, "cc_usd": None, "lines": 0, "bad": 0,
           "odd": 0, "more": False, "events": []}
    calls_seen = set()
    facts = {"files": [], "commands": [], "prompts": [], "todos": None} if want_facts else None
    seen_local = {}
    try:
        f = open(path, "rb")
    except OSError:
        return res
    with f:
        if start:
            f.seek(start)
        pos = start
        stop_at = start + limit if limit else None
        for raw in f:
            if stop_at and pos >= stop_at:
                res["more"] = True
                break
            if not raw.endswith(b"\n"):
                break  # a line still being written: read it next time
            pos += len(raw)
            res["end"] = pos
            res["lines"] += 1
            # cheap byte checks first, so the many lines that matter to nobody are never decoded or parsed
            interesting = (b'"assistant"' in raw and (want_facts or b'"usage"' in raw)) or \
                (not res["cwd"] and b'"cwd"' in raw) or \
                (b'"user"' in raw and (want_facts or not res["prompt"] or
                                       (want_loops and (b'"tool_result"' not in raw or _ERR_MARK in raw)))) or \
                (len(raw) < META_MAX_LINE and any(k in raw for k in _META_KEYS))
            if not interesting:
                continue
            line = raw.decode("utf-8", "replace")
            try:
                o = json.loads(line)
            except ValueError:
                res["bad"] += 1
                continue
            if not isinstance(o, dict):
                continue
            try:
                typ = o.get("type")
                if not res["cwd"] and isinstance(o.get("cwd"), str):
                    res["cwd"] = o["cwd"]
                if typ == "custom-title" and isinstance(o.get("customTitle"), str):
                    res["title"] = o["customTitle"]
                    res["named"] = True
                elif typ in ("agent-name", "summary") and not res.get("named"):
                    v = o.get("agentName") if typ == "agent-name" else o.get("summary")
                    if isinstance(v, str) and v.strip():
                        res["title"] = v
                elif typ == "cost-state":
                    try:
                        res["cc_usd"] = float(o.get("totalCostUSD") or 0)
                    except (TypeError, ValueError):
                        pass
                elif typ == "user":
                    p = _first_prompt_text(o)
                    if p and not res["prompt"]:
                        res["prompt"] = p
                    if facts is not None and p:
                        facts["prompts"].append(mask_secrets(p))
                    if want_loops:
                        _user_events(o, res["events"])
                elif typ == "assistant":
                    for r in records_from_line(o):
                        # a streamed reply repeats the same message id on several lines: keep the last copy
                        if r["id"] in seen_local:
                            res["recs"][seen_local[r["id"]]] = r
                        else:
                            seen_local[r["id"]] = len(res["recs"])
                            res["recs"].append(r)
                    if facts is not None:
                        _collect_facts(o, facts)
                    if want_loops:
                        _call_events(o, res["events"], calls_seen)
            except Exception:  # one odd line never stops the report: it is counted and skipped
                res["odd"] += 1
        res["end"] = pos
    if facts is not None:
        res["facts"] = facts
    return res


_ERR_MARK = b'"is_error":true'  # Claude Code writes compact JSON; one scan of each long tool output line


def _call_label(name, inp):
    """A short description of one tool call. Not masked yet: that is done for the few that end up in a loop."""
    for k in ("command", "file_path", "notebook_path", "pattern", "url", "query", "path", "description", "prompt"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return "%s %s" % (name, v[:300])
    return str(name)


def _shown(label, n=70):
    """A call label as the report shows it: one line, secrets masked, clipped."""
    return _clip(mask_secrets(" ".join(str(label).split())), n)


def _call_events(o, events, calls_seen):
    m = o.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if not isinstance(c, list):
        return
    rid = _id(m.get("id")) or _id(o.get("requestId")) or _id(o.get("uuid"))
    t = parse_ts(o.get("timestamp"))
    for b in c:
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        tuid = _id(b.get("id")) or "%s:%d" % (rid, len(events))
        if tuid in calls_seen:
            continue  # a streamed reply can repeat a block
        calls_seen.add(tuid)
        name = str(b.get("name") or "tool")
        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
        try:
            body = json.dumps(inp, sort_keys=True, default=str)
        except (TypeError, ValueError):
            body = str(inp)
        sig = hashlib.sha1((name + "\0" + body).encode("utf-8", "replace")).hexdigest()[:16]
        events.append(("call", t, rid, tuid, sig, _call_label(name, inp)))


_NUM_RE = re.compile(r"\d+")


def _error_text(block):
    c = block.get("content")
    if isinstance(c, list):
        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and isinstance(x.get("text"), str))
    return c if isinstance(c, str) else ""


# Errors that are not the agent going round in circles: the person said no, the permission system stopped a
# call, or Claude Code asks for a file to be read first. Taken from the most common error texts in real logs.
_NOT_A_LOOP_ERROR = re.compile(
    r"(?i)doesn't want to proceed|tool use was rejected|user rejected|requires approval|requires permission|"
    r"permission for this (action|command) was denied|denied by your permission|auto mode classifier|"
    r"not been read yet|modified since read|read it first")


def _user_events(o, events):
    """A tool error, or a turn by the person (which ends an agent's run of tool calls)."""
    m = o.get("message")
    if not isinstance(m, dict) or o.get("isMeta"):
        return
    c = m.get("content")
    t = parse_ts(o.get("timestamp"))
    blocks = [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []
    results = [b for b in blocks if b.get("type") == "tool_result"]
    if results:
        for b in results:
            if b.get("is_error") is True:
                text = " ".join(_error_text(b).split())
                # numbers stay: "3 tests failed" then "2 tests failed" is progress, not the same error
                key = text.lower()[:300]
                skip = bool(_NOT_A_LOOP_ERROR.search(text[:400])) or o.get("toolUseResult") == "User rejected tool use"
                events.append(("err", t, _id(b.get("tool_use_id")), hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16],
                               _clip(hide_secrets(text[:400]), 90), skip))
        return
    if o.get("isSidechain"):
        return
    text = c if isinstance(c, str) else " ".join(b.get("text", "") for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str))
    text = text.strip()
    if text and (not text.startswith("<") or text.startswith("<command-")):
        events.append(("user", t))


def _collect_facts(o, facts):
    m = o.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if not isinstance(c, list):
        return
    for b in c:
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        name, inp = b.get("name"), b.get("input") if isinstance(b.get("input"), dict) else {}
        if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            fp = inp.get("file_path") or inp.get("notebook_path")
            if isinstance(fp, str):
                if fp in facts["files"]:
                    facts["files"].remove(fp)
                facts["files"].append(fp)
        elif name == "Bash" and isinstance(inp.get("command"), str):
            facts["commands"].append(mask_secrets(" ".join(inp["command"].split())))
        elif name == "TodoWrite" and isinstance(inp.get("todos"), list):
            facts["todos"] = inp["todos"]


_SECRET_RES = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*-----.*?(?:-----END [A-Z0-9 ]*-----|\Z)", re.S), "[hidden]"),  # PEM keys
    (re.compile(r"(?i)(authorization|x-api-key|api-key|cookie)(\s*:\s*)([^'\"]+)"), r"\1\2[hidden]"),
    (re.compile(r"(?i)\b(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [hidden]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASS|PWD)[A-Z0-9_]*)=(\S+)"), r"\1=[hidden]"),
    (re.compile(r"(?i)(--?(?:password|pass|token|secret|api-key|key))([ =])(\S+)"), r"\1\2[hidden]"),
    # a password or passphrase after "is", ":" or "=": a quoted value whole, else the rest of the clause
    (re.compile(r"(?i)\b(password|passwd|passphrase|pwd)(\s+is\s+|\s*[:=]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\n;|&,]+)"),
     r"\1\2[hidden]"),
    # quoted keys in JSON, YAML or Python: "api_key": "value", 'client_secret': 'value'
    (re.compile(r"(?i)([\"'][A-Za-z0-9_.-]*(?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|password|passwd|"
                r"passphrase|credentials?)[\"']\s*[:=]\s*)([\"'])[^\"'\n]+\2"), r"\1\2[hidden]\2"),
    # a password given as -p to the tools that take one there, and user:password after -u or --user
    (re.compile(r"(?i)\b((?:docker|podman|nerdctl|buildah|helm)\s+(?:registry\s+)?login\b[^\n;|&]*?\s-p)(\s+|=)(\S+)"),
     r"\1\2[hidden]"),
    (re.compile(r"\b(sshpass\s+-p)(\s*)(\S+)"), r"\1\2[hidden]"),
    (re.compile(r"\b((?:mysql|mysqldump|mysqladmin|mariadb|mariadb-dump)\b[^\n;|&]*?\s-p)(?=\S)(\S+)"), r"\1[hidden]"),
    (re.compile(r"\b((?:curl|wget|http|https|xh|httpie)\b[^\n;|&]*?\s(?:-u|--user)(?:\s+|=))([^\s:]+):(\S+)"), r"\1\2:[hidden]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|"
                r"AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]+)"), "[hidden]"),
    (re.compile(r"(://[^/\s:@]+:)([^@\s]+)@"), r"\1[hidden]@"),
]

_TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_.:~-]{20,}")
_PIECE_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def _looks_random(tok):
    """True for a token that reads like a key rather than words: split at / _ - . and the like, the parts
    break into many one or two character runs of capitals, small letters and digits (wJalrXUtnFEMI,
    3f9a1c0b, Zr+Tm4). Names, paths, branches and dates break into words and stay."""
    pieces = []
    for seg in re.split(r"[^A-Za-z0-9]+", tok):
        p = _PIECE_RE.findall(seg)
        if len(p) >= 3:
            pieces += p
    return len(pieces) >= 8 and sum(1 for x in pieces if len(x) <= 2) >= 0.4 * len(pieces)


def hide_secrets(text):
    """The one function every quoted prompt, chat name, command and error goes through before it is shown."""
    for rx, sub in _SECRET_RES:
        text = rx.sub(sub, text)
    return _TOKEN_RE.sub(lambda m: "[hidden]" if _looks_random(m.group(0)) else m.group(0), text)


mask_secrets = hide_secrets


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_OWN_COLOUR_RE = re.compile(r"\x1b\[[0-9;]*m")


def no_control(text):
    """Text with terminal control characters removed (a chat title could hold one that clears the screen or
    retitles the window). Only plain colour codes, the kind the meter itself prints, are kept."""
    keep = _OWN_COLOUR_RE.findall(text)
    parts = _OWN_COLOUR_RE.split(text)
    out = [_CONTROL_RE.sub("", x) for x in parts]
    return "".join(x + (keep[i] if i < len(keep) else "") for i, x in enumerate(out))


def _screen_safe(fn):
    def wrapped(*a, **kw):
        r = fn(*a, **kw)
        if isinstance(r, str):
            return no_control(r)
        if isinstance(r, tuple) and r and isinstance(r[0], str):
            return (no_control(r[0]),) + r[1:]
        return r
    wrapped.__name__, wrapped.__doc__ = fn.__name__, fn.__doc__
    return wrapped


def chat_name(title, prompt, n=70):
    """A chat's name for the report: its title, or else its first request, with anything key like hidden."""
    return _clip(hide_secrets(_CONTROL_RE.sub("", str(title or prompt or "untitled chat"))), n)


# ---------------------------------------------------------------- cost maths

def model_key(model):
    k = str(model).lower()
    k = re.sub(r"^(?:[a-z0-9-]+\.)?anthropic\.", "", k)  # Bedrock: anthropic., us., eu., apac., global. and others
    k = re.sub(r"^claude-", "", k)
    k = re.sub(r"\[1m\]$", "", k)
    k = re.sub(r"-v\d+(:\d+)?$", "", k)  # Bedrock version suffix, before the date it follows
    k = re.sub(r"[-@]\d{8}$", "", k)
    return k


def price_row(prices, model, size):
    """[input, output, write 5 min, write 1 hour, read] in dollars per million tokens, or None."""
    key = model_key(model)
    models = prices["models"]
    row = models.get(key) or models.get(prices.get("aliases", {}).get(key, ""))
    if not row:
        return None
    long_rule = prices.get("long_prompt", {}).get(key)
    if long_rule and size > long_rule.get("over_tokens", 1e18):
        row = models.get(long_rule["use"], row)
    return [float(x) for x in row]


def cost_of(rec, prices):
    """Dollars split by token kind, or None for a model the price table does not know."""
    p = price_row(prices, rec["model"], rec["size"])
    if p is None:
        return None
    fast_unknown = False
    if rec.get("fast"):
        key = model_key(rec["model"])
        fast = prices.get("fast") if isinstance(prices.get("fast"), dict) else {}
        f = fast.get(key) or fast.get((prices.get("aliases") or {}).get(key, ""))
        try:
            f = [float(f[0]), float(f[1])] if f else None
        except (TypeError, ValueError, IndexError, KeyError):
            f = None
        if f:
            k = f[0] / p[0] if p[0] else 1.0
            p = [f[0], f[1], p[2] * k, p[3] * k, p[4] * k]
        else:
            fast_unknown = True  # priced at the standard rate, and the report says so
    w1 = min(rec["w1h"], rec["write"])
    w5 = rec["write"] - w1
    c = {"in": rec["inp"] * p[0] / 1e6, "out": rec["out"] * p[1] / 1e6,
         "write": (w5 * p[2] + w1 * p[3]) / 1e6, "read": rec["read"] * p[4] / 1e6}
    c["usd"] = c["in"] + c["out"] + c["write"] + c["read"]
    if fast_unknown:
        c["fast_unknown"] = True
    return c


def ttl_of(rec, default_min=5):
    """Cache lifetime in minutes, read from which bucket this request's cache writes went into."""
    if rec["write"]:
        return 60 if rec["w1h"] >= rec["write"] / 2 else 5
    return default_min


def is_cold(rec, index, cfg):
    """A request that wrote most of a big conversation to the cache again: the cache had expired."""
    return (not rec["adv"] and index > 0 and rec["write"] > cfg["cold_min_write_tokens"]
            and rec["write"] > 0.5 * rec["size"])


def cold_cause(rec, prev_model, prev_t, ttl_min):
    if prev_model and model_key(prev_model) != model_key(rec["model"]):
        return "model switched"
    if prev_t and rec["t"] and rec["t"] - prev_t > ttl_min * 60:
        return "break longer than the cache lifetime"
    if prev_t and rec["t"] and rec["t"] - prev_t > 300:
        return "break of 5 minutes or more"
    return "no break or switch seen (compaction, edited history or other)"


# ---------------------------------------------------------------- the report

def find_logs(root):
    """Main chats and helper agent runs. Returns list of (path, chat_key, is_helper, project_dir)."""
    out = []
    if not os.path.isdir(root):
        return out
    try:
        projects = sorted(os.listdir(root))
    except OSError:
        return out
    for pd in projects:
        pdir = os.path.join(root, pd)
        if not os.path.isdir(pdir):
            continue
        for dirpath, dirnames, filenames in os.walk(pdir):
            depth = dirpath[len(pdir):].count(os.sep)
            if depth >= 4:
                dirnames[:] = []
            for fn in filenames:
                if not fn.endswith(".jsonl"):
                    continue
                p = os.path.join(dirpath, fn)
                rel = os.path.relpath(p, pdir).split(os.sep)
                if len(rel) == 1:
                    out.append((p, os.path.join(pd, fn[:-6]), False, pd))
                elif "subagents" in rel:
                    out.append((p, os.path.join(pd, rel[0]), True, pd))
    return out


def _zero():
    return {"usd": 0.0, "in": 0.0, "out": 0.0, "write": 0.0, "read": 0.0, "calls": 0}


def _add(a, c):
    for k in ("usd", "in", "out", "write", "read"):
        a[k] += c[k]
    a["calls"] += 1


def build_report(root=None, prices=None, cfg=None, since=None, now=None):
    root = root or projects_dir()
    prices = prices or load_prices()
    cfg = cfg or load_config()
    now = now or time.time()
    big = int(cfg["big_chat_tokens"])
    files = find_logs(root)

    def mtime(p):
        try:
            return os.path.getmtime(p)
        except OSError:
            return 0
    # Read every file first, then credit them oldest first, so a resumed chat's copied history is counted
    # once, for the original. "Oldest" is the time of a file's last request, read from its contents; a
    # resumed chat always ends later than the chat it copied, even when a plain copy gave both the same mtime.
    parsed = []
    for x in files:
        r = parse_file(x[0], want_loops=True)
        last_t = max([q["t"] for q in r["recs"] if q["t"]] or [0])
        parsed.append((last_t or float("inf"), mtime(x[0]), x[0], x, r))
    parsed.sort(key=lambda y: y[:3])
    seen = set()
    chats = {}
    loops = []
    tot = {"all": _zero(), "main": _zero(), "helpers": _zero(), "advisor": _zero(), "cold": _zero(),
           "above": _zero(), "by_model": {}, "cold_by": {}, "days": {}, "unpriced": {}, "fast_unknown": {}, "bad_lines": 0, "odd_lines": 0,
           "files": len(files), "first": 0, "last": 0, "ttl_seen": {}, "saved": 0.0}
    for _a, _b, _c, (path, key, helper, pd), r in parsed:
        tot["bad_lines"] += r["bad"]
        tot["odd_lines"] += r.get("odd", 0)
        ch = chats.get(key)
        if ch is None:
            ch = chats[key] = {"key": key, "id": os.path.basename(key), "project_dir": pd, "cwd": "", "title": "",
                               "prompt": "", "own": _zero(), "helpers": _zero(), "runs": 0, "peak": 0, "first": 0,
                               "last": 0, "cold": _zero(), "above": _zero(), "models": {}, "cc_usd": None,
                               "base": 0, "warn_at": 0, "saved": 0.0}
        if helper:
            ch["runs"] += 1
        else:
            ch["cwd"] = r["cwd"] or ch["cwd"]
            ch["title"] = r["title"] or ch["title"]
            ch["prompt"] = r["prompt"] or ch["prompt"]
            ch["cc_usd"] = r["cc_usd"]
        prev_model, prev_t, ttl, idx = "", 0.0, cfg["cache_ttl_minutes"] or 5, 0
        credited = {}  # request id: dollars, for the requests counted for this file, to price its loops
        for rec in r["recs"]:
            if rec["id"] in seen:
                # copied history (a resumed chat) is not counted again, but it still sets the scene
                # for the next request: its model, its time and its position in the chat
                if not rec["adv"]:
                    prev_model, prev_t, idx = rec["model"], rec["t"] or prev_t, idx + 1
                    if not helper:
                        handover_saving(ch, rec, NO_COST, big)
                    if rec["write"] and not cfg["cache_ttl_minutes"]:
                        ttl = ttl_of(rec, ttl)
                continue
            seen.add(rec["id"])
            if since and (not rec["t"] or rec["t"] < since):
                if not rec["adv"]:
                    prev_model, prev_t, idx = rec["model"], rec["t"], idx + 1
                    if not helper:
                        handover_saving(ch, rec, NO_COST, big)
                continue
            c = cost_of(rec, prices)
            if c is None:
                u = tot["unpriced"].setdefault(model_key(rec["model"]), {"tokens": 0, "calls": 0})
                u["tokens"] += rec["inp"] + rec["out"] + rec["read"] + rec["write"]
                u["calls"] += 1
                if not rec["adv"]:
                    prev_model, prev_t, idx = rec["model"], rec["t"] or prev_t, idx + 1
                continue
            if rec["write"] and not cfg["cache_ttl_minutes"]:
                ttl = ttl_of(rec, ttl)
                tot["ttl_seen"][ttl] = tot["ttl_seen"].get(ttl, 0) + 1
            _add(tot["all"], c)
            if c.get("fast_unknown"):
                mk = model_key(rec["model"])
                tot["fast_unknown"][mk] = tot["fast_unknown"].get(mk, 0) + 1
            if not rec["adv"]:
                credited[rec["id"]] = c["usd"]
            _add(tot["helpers"] if helper else tot["main"], c)
            _add(tot["by_model"].setdefault(model_key(rec["model"]), _zero()), c)
            _add(ch["helpers"] if helper else ch["own"], c)
            if rec["adv"]:
                _add(tot["advisor"], c)
            if rec["t"]:
                tot["first"] = min(tot["first"] or rec["t"], rec["t"])
                tot["last"] = max(tot["last"], rec["t"])
                ch["first"] = min(ch["first"] or rec["t"], rec["t"])
                ch["last"] = max(ch["last"], rec["t"])
                day = time.strftime("%Y-%m-%d", time.localtime(rec["t"]))
                tot["days"][day] = tot["days"].get(day, 0.0) + c["usd"]
            ch["models"][model_key(rec["model"])] = ch["models"].get(model_key(rec["model"]), 0) + c["usd"]
            if not helper and not rec["adv"]:
                ch["peak"] = max(ch["peak"], rec["size"])
                row = price_row(prices, rec["model"], rec["size"])
                extra = ((row[3] if ttl >= 60 else row[2]) - row[4]) / 1e6 if row else 0.0
                sv = handover_saving(ch, rec, c, big, extra)
                ch["saved"] += sv
                tot["saved"] += sv
            if rec["size"] > big and not rec["adv"]:
                _add(tot["above"], c)
                _add(ch["above"], c)
            if is_cold(rec, idx, cfg):
                cause = cold_cause(rec, prev_model, prev_t, ttl)
                cc = {"usd": c["write"], "in": 0.0, "out": 0.0, "write": c["write"], "read": 0.0}
                _add(tot["cold"], cc)
                _add(tot["cold_by"].setdefault(cause, _zero()), cc)
                _add(ch["cold"], cc)
            if not rec["adv"]:
                prev_model, prev_t, idx = rec["model"], rec["t"] or prev_t, idx + 1
        for lp in find_loops(r["events"], credited, helper):
            lp["chat_key"] = key
            loops.append(lp)
    lst = [c for c in chats.values() if c["own"]["calls"] or c["helpers"]["calls"]]
    for c in lst:
        c["usd"] = c["own"]["usd"] + c["helpers"]["usd"]
        c["project"] = project_name(c["cwd"], c["project_dir"])
        c["name"] = chat_name(c["title"], c["prompt"])
        c["title"], c["prompt"] = hide_secrets(c["title"] or ""), hide_secrets(c["prompt"] or "")
    lst.sort(key=lambda c: -c["usd"])
    bigs = [c for c in lst if c["peak"] > big]
    projects = {}
    for c in lst:
        p = projects.setdefault(c["project"], {"name": c["project"], "usd": 0.0, "chats": 0, "peak": 0})
        p["usd"] += c["usd"]
        p["chats"] += 1
        p["peak"] = max(p["peak"], c["peak"])
    rep = {
        "version": VERSION, "generated": now, "root": root, "big": big, "totals": tot, "chats": lst,
        "big_chats": {"count": len(bigs), "usd": sum(c["usd"] for c in bigs)},
        "projects": sorted(projects.values(), key=lambda p: -p["usd"]),
        "prices": {"source": prices.get("source", ""), "read": prices.get("read", ""), "user_read": prices.get("user_read", ""),
                   "age_days": prices_age_days(prices, now), "notes": list(prices.get("notes_out") or [])},
        "since": since, "actions": [], "stale_copy": stale_copy(),
        "loops": summarise_loops(loops, chats, tot["all"]["usd"]),
    }
    rep["actions"] = pick_actions(rep)
    return rep


# ---------------------------------------------------------------- loops
# Thresholds chosen on about 2,200 stretches of real work in one person's logs. Cautious on purpose.
LOOP_SAME_ERROR = 5       # the same error returned this many times between two turns of the person
LOOP_SAME_IN_A_ROW = 5    # the identical tool call (same input) this many times back to back
LOOP_SAME_FAILING = 4     # the identical tool call failing this many times between two turns of the person
LONG_RUN_CALLS = 300      # this many tool calls with no turn by the person (main chats only)


def find_loops(events, credited, helper=False):
    """Stretches inside one log where the agent repeated itself. Conservative on purpose: a false alarm is
    worse than a miss. A stretch runs from one turn of the person to the next, and gives at most one loop
    (the strongest sign). Repeats only count when they come from separate replies, so one reply that fires
    several calls at once is not a loop. The loop is priced as the replies that made the repeated calls."""
    out = []
    stretch = []
    for e in list(events) + [("user", None)]:
        if e[0] != "user":
            stretch.append(e)
            continue
        if stretch:
            lp = _loop_in_stretch(stretch, credited, helper)
            if lp:
                out.append(lp)
        stretch = []
    return out


# Calls that wait or look again by design: polling a job, sleeping, watching CI. Repeating them is not a loop.
# Beyond these words, the rules below treat any call repeated with the same input and no error as looking again.
_WAIT_TOOL = re.compile(r"(?i)(sleep|wait|monitor|poll|output|status|watch|tasklist|taskget|schedule)")
_WAIT_COMMAND = re.compile(r"(?i)(^|[;&|(]\s*)(sleep|wait|watch|until|while|timeout)\b|\b(gh (run|pr) (watch|view|checks|status)|"
                           r"tail -f|kubectl (get|rollout status)|docker (ps|logs)|ps aux|pgrep|jobs)\b")
_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_LOOK_TOOLS = ("Read", "Grep", "Glob", "LS", "NotebookRead")  # can only look, never change anything


def _is_waiting(label):
    name, _, arg = str(label).partition(" ")
    return bool(_WAIT_TOOL.search(name) or (name == "Bash" and _WAIT_COMMAND.search(arg)))


def _loop_in_stretch(stretch, credited, helper):
    """The strongest loop in one stretch, or a long run, or None. Rules:
    - repeats must come from separate replies;
    - waiting and polling calls never count, nor errors that are a refusal or a read-first reminder;
    - a call repeated with the same input and no error is looking again (a status check), not a loop;
      only the same change made again and again counts as "the same call in a row";
    - the same failing call counts only while nothing but looking happens between the repeats, and the
      error stays word for word the same (numbers included); any other call, or a changed error, starts again;
    - the same error must come from the same tool, word for word, and a call that went through without error
      (other than looking) starts the count again, since the agent changed something."""
    calls = [e for e in stretch if e[0] == "call"]
    errs = {}
    for e in stretch:
        if e[0] == "err":
            errs.setdefault(e[2], e)
    found = []  # (kind, replies, what, the calls involved)
    err_runs, run, fail = {}, [], []

    def close_run():
        if len(run) >= LOOP_SAME_IN_A_ROW:
            found.append(("same call in a row", len(run), "the same change in a row: %s" % _shown(run[0][5]), list(run)))

    def close_fail():
        if len({c[2] for _e, c in fail}) >= LOOP_SAME_FAILING:
            found.append(("same failing call", len({c[2] for _e, c in fail}), "the same failing call: %s" % _shown(fail[0][1][5]),
                          [c for _e, c in fail]))

    def flush_errors():
        for pairs in err_runs.values():
            rids = {c[2] for _e, c in pairs}
            if len(rids) >= LOOP_SAME_ERROR:
                found.append(("same error", len(rids), 'the same error: "%s"' % pairs[0][0][4], [c for _e, c in pairs]))
        err_runs.clear()

    for c in calls:
        if _is_waiting(c[5]):
            close_run()
            run = []
            continue
        name = str(c[5]).split(" ")[0]
        e = errs.get(c[3])
        refused = bool(e and len(e) > 5 and e[5])
        failed = bool(e) and not refused
        # the same change in a row: an edit that went through, made again with the same input
        if name in _EDIT_TOOLS and not e:
            if run and c[4] == run[-1][4]:
                if c[2] != run[-1][2]:
                    run.append(c)
            else:
                close_run()
                run = [c]
        elif not (name in _LOOK_TOOLS and not e):
            close_run()
            run = []
        # the same failing call, with only looking between
        if failed:
            if fail and c[4] == fail[-1][1][4] and e[3] == fail[-1][0][3]:
                if c[2] != fail[-1][1][2]:
                    fail.append((e, c))
            else:
                close_fail()
                fail = [(e, c)]
            err_runs.setdefault((name, e[3]), []).append((e, c))
        elif not (name in _LOOK_TOOLS and not refused):
            close_fail()
            fail = []
        # a call that went through and is not just looking: the agent changed something
        if not e and name not in _LOOK_TOOLS:
            flush_errors()
    flush_errors()
    close_fail()
    close_run()
    if found:
        kind, n, what, cs = max(found, key=lambda f: f[1])
        rids = {c[2] for c in cs}
    elif not helper and len(calls) >= LONG_RUN_CALLS:
        kind, n, what, cs = "long run", len(calls), "%s tool calls with no turn from you" % format(len(calls), ","), calls
        rids = {c[2] for c in calls}
    else:
        return None
    priced = [credited[r] for r in rids if r in credited]
    if not priced:
        return None  # copied history, or outside --days: counted elsewhere or not at all
    ts = [c[1] for c in cs if c[1]]
    if not ts:
        return None
    return {"kind": kind, "count": n, "what": what, "t": min(ts), "t_end": max(ts), "requests": len(priced),
            "usd": sum(priced), "helper": helper}


def week_of(t):
    """The Monday (local time) of the week a time falls in, as YYYY-MM-DD."""
    lt = time.localtime(t)
    return time.strftime("%Y-%m-%d", time.localtime(t - lt.tm_wday * 86400 - lt.tm_hour * 3600 - lt.tm_min * 60 - lt.tm_sec + 43200))


def week_label(week):
    """"2026-11-02" as "02 Nov 2026", read as a calendar date, so no time zone can move it to another day."""
    try:
        return time.strftime("%d %b %Y", time.strptime(week, "%Y-%m-%d"))
    except ValueError:
        return week


def summarise_loops(loops, chats, total_usd):
    for lp in loops:
        ch = chats.get(lp.pop("chat_key"), {})
        lp["chat"] = chat_name(ch.get("title"), ch.get("prompt"))
        lp["project"] = project_name(ch.get("cwd", ""), ch.get("project_dir", ""))
        lp["week"] = week_of(lp["t"])
    rep = [x for x in loops if x["kind"] != "long run"]
    longs = [x for x in loops if x["kind"] == "long run"]
    weeks = {}
    for lp in loops:
        weeks.setdefault(lp["week"], []).append(lp)
    return {
        "count": len(rep), "usd": sum(x["usd"] for x in rep), "share": (sum(x["usd"] for x in rep) / total_usd) if total_usd else 0.0,
        "long_count": len(longs), "long_usd": sum(x["usd"] for x in longs),
        "weeks": [{"week": w, "loops": sorted(v, key=lambda x: -x["usd"])} for w, v in sorted(weeks.items(), reverse=True)],
        "thresholds": {"same_error": LOOP_SAME_ERROR, "same_in_a_row": LOOP_SAME_IN_A_ROW, "same_failing": LOOP_SAME_FAILING,
                       "long_run_calls": LONG_RUN_CALLS},
    }


NO_COST = {"usd": 0.0, "in": 0.0, "out": 0.0, "write": 0.0, "read": 0.0}
BRIEF_TOKENS = 5000  # a handover brief, read by the fresh chat on top of its usual start


def handover_saving(ch, rec, c, big, fresh_rate=0.0):
    """Rough saving on one main chat request, had the chat been handed over when it first passed `big`.

    The model: the same work goes on, but in a fresh chat that starts at this chat's own first size plus a
    brief, instead of carrying everything said before the warning. So from the warning on, each request
    sends (size at warning - fresh start) fewer tokens, and its cache reads and writes shrink by that share.
    Output and fresh input stay the same. The fresh chat's first request pays for writing its start (first
    size plus brief) to the cache, where the old chat only read it: `fresh_rate` is that write price minus the
    read price, per token. If the chat drops back under `big` (compaction), the next crossing counts as a new
    warning. A chat's saving can come out below zero."""
    size = rec["size"]
    if not ch["base"]:
        ch["base"] = size
    if size <= big:
        ch["warn_at"] = 0
        return 0.0
    if not ch["warn_at"]:
        ch["warn_at"] = size  # the warning shows; the handover would start the next request fresh
        ch["fresh_paid"] = False
        return 0.0
    start = ch["base"] + BRIEF_TOKENS
    drop = max(0, min(ch["warn_at"], size) - start)
    saved = (c["read"] + c["write"]) * drop / float(size) if size else 0.0
    if not ch.get("fresh_paid"):
        ch["fresh_paid"] = True
        saved -= start * fresh_rate
    return saved


def project_name(cwd, project_dir):
    """The last folder of the chat's working folder, for macOS, Linux and Windows paths alike."""
    if cwd:
        parts = [x for x in re.split(r"[\\/]+", cwd) if x]
        return parts[-1] if parts else cwd
    return project_dir.strip("-").split("-")[-1] or project_dir


def money(x):
    if x >= 1000:
        return "$%s" % format(int(round(x)), ",")
    if x >= 100:
        return "$%d" % round(x)
    return "$%.2f" % x


def tokens(n):
    n = int(n)
    if n >= 1000000:
        return "%.1fM" % (n / 1e6)
    if n >= 1000:
        return "%dk" % round(n / 1000.0)
    return str(n)


def plural(n, word, many=None):
    return "%s %s" % (format(n, ","), word if n == 1 else (many or word + "s"))


def pct(a, b):
    try:
        return "%d%%" % round(100.0 * a / b) if b else "0%"
    except (ValueError, OverflowError, ZeroDivisionError):
        return "?%"


def day_str(t):
    return time.strftime("%d %b %Y", time.localtime(t)) if t else "unknown"


def redact(rep):
    """Replace chat titles and project names with neutral labels, for a report you want to share."""
    names = {}
    chat_names = {}
    for i, c in enumerate(rep["chats"]):
        chat_names[(c["name"], c["project"])] = "Chat %d" % (i + 1)
    for i, p in enumerate(rep["projects"]):
        names[p["name"]] = "Project %s" % _letters(i)
        p["name"] = names[p["name"]]
    for i, c in enumerate(rep["chats"]):
        c["name"] = "Chat %d" % (i + 1)
        c["project"] = names.get(c["project"], "Project")
        c["cwd"] = c["title"] = c["prompt"] = ""
        c["key"] = c["id"] = "chat-%d" % (i + 1)
        c["project_dir"] = c["project"]
    for wk in (rep.get("loops") or {}).get("weeks", []):
        for lp in wk["loops"]:
            lp["chat"] = chat_names.get((lp["chat"][:70], lp["project"]), "a chat")
            lp["project"] = names.get(lp["project"], "Project")
            if lp["kind"] != "long run":
                lp["what"] = "%s (details hidden)" % lp["what"].split(":")[0]
    t = rep["totals"]
    for k in ("unpriced", "fast_unknown"):
        if t.get(k):
            t[k] = {"model %d" % (i + 1): v for i, (_m, v) in enumerate(sorted(t[k].items()))}
    rep["root"] = "(hidden)"
    rep["redacted"] = True
    rep["prices"]["notes"] = [re.sub(r"(?:[A-Za-z]:)?[~\\/][^ ]*prices\.json", "your prices.json", n) for n in rep["prices"].get("notes") or []]
    return rep


def _letters(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


NOTE = ("Estimates, not a bill: the tokens in your local logs times Anthropic's API list prices. "
        "On a subscription you are not billed per token; these figures rank where your usage went.")

CAUSE_BREAK = "break longer than the cache lifetime"
CAUSE_SWITCH = "model switched"
CAUSE_SHORT = {CAUSE_BREAK: "after breaks", CAUSE_SWITCH: "after model switches",
               "break of 5 minutes or more": "after short breaks"}


def _ttl_words(rep):
    """How long the cache lasted in these logs, in words."""
    seen = rep["totals"].get("ttl_seen") or {}
    hour = sum(v for k, v in seen.items() if float(k) >= 60)
    return "an hour" if hour >= sum(seen.values()) / 2.0 and seen else "5 minutes"


def pick_actions(rep, n=2):
    """One or two concrete things to do, picked from where this person's usage actually went.
    Each candidate carries the dollars behind it, and the biggest win. Returns a list of plain sentences."""
    t = rep["totals"]
    a = t["all"]["usd"]
    big = tokens(rep["big"])
    cands = []
    brk = t["cold_by"].get(CAUSE_BREAK, {}).get("usd", 0.0)
    sw = t["cold_by"].get(CAUSE_SWITCH, {}).get("usd", 0.0)
    if brk >= 0.01:
        cands.append((brk, "Do not come back to a big chat after a break of more than %s: hand it over first "
                           "(/chat-cost-meter:handover) or start fresh. Rereads after breaks cost %s (%s)." % (
                               _ttl_words(rep), money(brk), pct(brk, a))))
    if sw >= 0.01:
        cands.append((sw, "Pick the model when you start a chat. Switching model inside a big chat rereads all of it: "
                          "%s (%s) here." % (money(sw), pct(sw, a))))
    if t.get("saved", 0) >= 0.01:
        cands.append((t["saved"], "Hand a chat over when the status line says it passed %s tokens. That is where "
                                  "%s of your usage went, but handing over saves far less than that: roughly %s (%s), "
                                  "because the work still has to be done." % (
                                      big, pct(t["above"]["usd"], a), money(t["saved"]), pct(t["saved"], a))))
    lo = rep.get("loops") or {}
    if lo.get("count") and lo.get("usd", 0) >= 0.01:
        cands.append((lo["usd"], "When the agent repeats the same error or step, stop it and tell it what is wrong, or start "
                                 "fresh. Loops like that cost %s (%s) here; see Loops below." % (money(lo["usd"]), pct(lo["usd"], a))))
    if t["helpers"]["usd"] > 0.3 * a:
        cands.append((t["helpers"]["usd"] * 0.1, "Helper agents (subagents) were %s of the total. Each one reads its own "
                                                 "context, so ask for fewer, smaller ones where you can." % pct(t["helpers"]["usd"], a)))
    cands.sort(key=lambda x: -x[0])
    out = [c[1] for c in cands[:n]]
    if not out:
        out = ["Nothing stands out: your chats stay small and you rarely return to them cold. Keep it that way."]
    return out


def _notes(rep):
    """Short lines about how far to trust the numbers: price date, unknown models, log retention, an old copy."""
    t = rep["totals"]
    L = []
    pr = rep["prices"]
    line = "Prices: Anthropic API list prices read %s." % (pr["read"] or "on an unknown date")
    if pr.get("user_read"):
        line += " Your own rows: %s." % pr["user_read"]
    if pr.get("age_days") is not None and pr["age_days"] > 120:
        line += " That table is %d days old; prices may have changed (see: meter.py prices)." % pr["age_days"]
    L.append(line)
    for n in pr.get("notes") or []:
        L.append(n)
    if t["unpriced"]:
        L.append("Not priced, so left out of every dollar figure: %s. Add a row for it to %s (run: meter.py prices)." % (
            "; ".join("%s (%s, %s tokens)" % (k, plural(v["calls"], "request"), tokens(v["tokens"]))
                      for k, v in sorted(t["unpriced"].items(), key=lambda kv: -kv[1]["tokens"])[:5]),
            "your prices.json" if rep.get("redacted") else tilde(user_prices_path())))
    if t.get("fast_unknown"):
        L.append("Fast mode with no fast price in the table, so priced at the standard rate (too low): %s." % "; ".join(
            "%s (%s)" % (k, plural(v, "request")) for k, v in sorted(t["fast_unknown"].items())))
    if t.get("odd_lines"):
        L.append("Skipped %s with fields the meter could not read." % plural(t["odd_lines"], "log line"))
    if t["bad_lines"]:
        L.append("Skipped %s that %s not valid JSON." % (plural(t["bad_lines"], "log line"), "was" if t["bad_lines"] == 1 else "were"))
    if rep.get("stale_copy"):
        L.append("Your status line runs an older copy of the meter (%s). Run /chat-cost-meter:setup again to update it." % rep["stale_copy"])
    return L


def loops_line(rep):
    """One line for the first screen."""
    lo = rep["loops"]
    a = rep["totals"]["all"]["usd"]
    if lo["count"]:
        line = "Loops (experimental): %s the agent repeated the same error or step, %s (%s). See Loops below." % (
            plural(lo["count"], "time"), money(lo["usd"]), pct(lo["usd"], a))
    else:
        line = "Loops (experimental): none found where the agent repeated the same error or step."
    if lo["long_count"]:
        line += " Also %s (%s+ tool calls, no turn from you), %s." % (
            plural(lo["long_count"], "long run"), format(lo["thresholds"]["long_run_calls"], ","), money(lo["long_usd"]))
    return line


def loops_detail(rep, weeks=4, per_week=3):
    lo = rep["loops"]
    th = lo["thresholds"]
    L = ["Loops, experimental (the top %d a week, latest %s)" % (per_week, plural(min(weeks, len(lo["weeks"])), "week")),
         "  (A loop: the same error %d or more times, the same failing call %d or more times, or the same call %d or more "
         "times in consecutive replies, all between two of your turns and from separate replies. Priced as the replies that made the repeated calls.)" % (
             th["same_error"], th["same_failing"], th["same_in_a_row"])]
    for wk in lo["weeks"][:weeks]:
        L.append("  Week of %s" % week_label(wk["week"]))
        loops = [x for x in wk["loops"] if x["kind"] != "long run"]
        longs = [x for x in wk["loops"] if x["kind"] == "long run"]
        for lp in loops[:per_week]:
            L.append("    %s  %s, %s  %s: %s, %s" % (
                money(lp["usd"]), time.strftime("%a %H:%M", time.localtime(lp["t"])), _clip(lp["chat"], 40) + (" (helper agent)" if lp["helper"] else ""),
                _clip(lp["what"], 90), plural(lp["count"], "time"), plural(lp["requests"], "request")))
        if len(loops) > per_week:
            L.append("    and %d more loops that week" % (len(loops) - per_week))
        if longs:
            big = max(longs, key=lambda x: x["count"])
            L.append("    %s  %s of %s or more tool calls with no turn from you; the longest %s calls, %s, in %s" % (
                money(sum(x["usd"] for x in longs)), plural(len(longs), "long run"), format(th["long_run_calls"], ","),
                format(big["count"], ","), time.strftime("%a %H:%M", time.localtime(big["t"])), _clip(big["chat"], 40)))
    return L


def _span_days(t, now=None):
    """Days from the oldest log counted back from now, so logs that are all five days old read "last 5 days"."""
    end = max(now or 0, t["last"] or 0)
    return max(1, int(round((end - (t["first"] or end)) / 86400.0)))


@_screen_safe
def report_text(rep, top=10):
    t = rep["totals"]
    a = t["all"]["usd"]
    L = []
    if not t["all"]["calls"]:
        if t["unpriced"]:
            L.append("Found usage only on models the price table does not know, so there is nothing to price yet.")
        else:
            L.append("No chats with usage found yet in %s." % rep["root"])
            L.append("That is normal on a new setup: Claude Code writes a log for every chat, and the report reads those. "
                     "If you use another config folder, set CLAUDE_CONFIG_DIR or pass --dir.")
        L.append("")
        L += _notes(rep)
        return "\n".join(L) + "\n"
    chats = rep["chats"]
    top5 = sum(c["usd"] for c in chats[:5])
    L.append("Where your Claude Code usage went: %s, %s, about %s at API list prices." % (
        "last %s" % plural(_span_days(t, rep.get("generated")), "day") if t["first"] else "all logs", plural(len(chats), "chat"), money(a)))
    L.append("(%s)" % NOTE)
    L.append("")
    L.append("Costliest chats (the top %d were %s of all)" % (min(5, len(chats)), pct(top5, a)))
    for i, c in enumerate(chats[:5], 1):
        extra = ["peak %s tokens" % tokens(c["peak"])]
        if c["cold"]["calls"]:
            extra.append("%s %s" % (plural(c["cold"]["calls"], "cold reread"), money(c["cold"]["usd"])))
        if c["helpers"]["usd"] >= 0.01:
            extra.append("helpers %s" % money(c["helpers"]["usd"]))
        L.append("  %d. %s  %s  (%s; %s)" % (i, money(c["usd"]), _clip(c["name"], 50), c["project"], ", ".join(extra)))
    L.append("")
    L.append("Cold rereads: %s, %s of all, %s." % (money(t["cold"]["usd"]), pct(t["cold"]["usd"], a), plural(t["cold"]["calls"], "time")))
    L.append("  (A big chat read in again in full because its cache had expired. The cause is read from the logs.)")
    if not t["cold_by"]:
        L.append("  None found.")
    for cause, v in sorted(t["cold_by"].items(), key=lambda kv: -kv[1]["usd"]):
        L.append("  %s: %s, %s" % (money(v["usd"]), cause, plural(v["calls"], "time")))
    lo = rep.get("loops")
    if lo is not None:
        L.append(loops_line(rep))
    L.append("")
    L.append("What to do")
    for i, s in enumerate(rep.get("actions") or pick_actions(rep), 1):
        L.append("  %d. %s" % (i, s))
    if t.get("saved", 0) >= 0.01:
        L.append("")
        L.append("Handing each chat over when it first passed %s tokens would have saved roughly %s (%s). %s" % (
            tokens(rep["big"]), money(t["saved"]), pct(t["saved"], a),
            "That is a modest, rough estimate: most of the cost is the work itself, which a fresh chat still does."
            if t["saved"] < 0.15 * a else
            "That is a rough estimate, and an upper one: it assumes the fresh chat needs no extra back and forth to catch up."))
    L.append("")
    L += _notes(rep)
    L.append("")
    L.append("More detail")
    L.append("  Chats that ever grew past %s tokens: %s, %s (%s of all, counting each from its start)." % (
        tokens(rep["big"]), plural(rep["big_chats"]["count"], "chat"), money(rep["big_chats"]["usd"]), pct(rep["big_chats"]["usd"], a)))
    L.append("  Requests sent while a chat was over %s tokens: %s (%s)." % (tokens(rep["big"]), money(t["above"]["usd"]), pct(t["above"]["usd"], a)))
    L.append("  Helper agents: %s (%s)." % (money(t["helpers"]["usd"]), pct(t["helpers"]["usd"], a)))
    L.append("  By token kind: cache writes %s, cache reads %s, output %s, fresh input %s." % (
        pct(t["all"]["write"], a), pct(t["all"]["read"], a), pct(t["all"]["out"], a), pct(t["all"]["in"], a)))
    L.append("  By model: " + ", ".join("%s %s" % (k, money(v["usd"])) for k, v in sorted(t["by_model"].items(), key=lambda kv: -kv[1]["usd"])) + ".")
    if t["advisor"]["calls"]:
        L.append("  Advisor requests: %s, %s." % (plural(t["advisor"]["calls"], "request"), money(t["advisor"]["usd"])))
    L.append("  Logs: %s, %s, %s to %s." % (tilde(rep["root"]), plural(t["files"], "file"), day_str(t["first"]), day_str(t["last"])))
    if lo and (lo["count"] or lo["long_count"]):
        L.append("")
        L += loops_detail(rep)
    if top > 5:
        L.append("")
        L.append("All costliest chats")
        for i, c in enumerate(chats[:top], 1):
            L.append("  %2d. %s  %s  (%s, peak %s tokens, last %s)" % (
                i, money(c["usd"]), _clip(c["name"], 60), c["project"], tokens(c["peak"]), day_str(c["last"])))
        L.append("")
        L.append("By project")
        for p in rep["projects"][:top]:
            L.append("  %s  %s  (%s, largest %s tokens)" % (money(p["usd"]), p["name"], plural(p["chats"], "chat"), tokens(p["peak"])))
    return "\n".join(L) + "\n"


@_screen_safe
def report_summary(rep, top=3):
    """The first thing a new user sees: a few lines, before any setting is changed."""
    t = rep["totals"]
    a = t["all"]["usd"]
    if not t["all"]["calls"]:
        if t["unpriced"]:
            return "\n".join(["Found usage only on models the price table does not know, so there is nothing to price yet."] + _notes(rep)) + "\n"
        return ("No chats with usage found yet in %s.\n"
                "That is normal on a new setup: Claude Code writes a log for every chat, and the report reads those.\n"
                "Use Claude Code for a day, then run this again. If your logs live elsewhere, pass --dir.\n" % rep["root"])
    chats = rep["chats"]
    L = ["Your Claude Code usage over the last %s: about %s across %s at API list prices (an estimate, not a bill)." % (
        plural(_span_days(t, rep.get("generated")), "day"), money(a), plural(len(chats), "chat"))]
    L.append("  Costliest: " + "; ".join("%s %s" % (money(c["usd"]), _clip(c["name"], 40)) for c in chats[:top]) + ".")
    causes = sorted(t["cold_by"].items(), key=lambda kv: -kv[1]["usd"])
    L.append("  Cold rereads: %s (%s)%s." % (money(t["cold"]["usd"]), pct(t["cold"]["usd"], a),
                                             ", mostly " + CAUSE_SHORT.get(causes[0][0], causes[0][0]) if causes else ""))
    for s in (rep.get("actions") or pick_actions(rep))[:1]:
        L.append("  Try: " + s)
    if t.get("saved", 0) >= 0.01:
        L.append("  Handing over at %s tokens would have saved roughly %s (%s): %s." % (
            tokens(rep["big"]), money(t["saved"]), pct(t["saved"], a),
            "modest, and an estimate" if t["saved"] < 0.15 * a else "a rough, upper estimate"))
    pr = rep["prices"]
    L.append("  Prices read %s%s.%s" % (pr["read"] or "on an unknown date", " (your own rows %s)" % pr["user_read"] if pr.get("user_read") else "",
                                       " Some models are not priced; run the full report." if t["unpriced"] else ""))
    return "\n".join(L) + "\n"


def report_html(rep, top=25):
    e = lambda s: html.escape(str(s), quote=True)
    t = rep["totals"]
    a = t["all"]["usd"] or 1e-9
    rows = []
    for i, c in enumerate(rep["chats"][:top], 1):
        w = max(1, round(100 * c["usd"] / rep["chats"][0]["usd"])) if rep["chats"] and rep["chats"][0]["usd"] > 0 else 1
        flag = ' <span class="tag">past %s</span>' % e(tokens(rep["big"])) if c["peak"] > rep["big"] else ""
        rows.append('<tr><td class="n">%d</td><td><div class="name">%s%s</div><div class="sub">%s, peak %s tokens, last %s%s</div>'
                    '<div class="bar"><i style="width:%d%%"></i></div></td><td class="num">%s</td><td class="num">%s</td></tr>' % (
                        i, e(c["name"]), flag, e(c["project"]), e(tokens(c["peak"])), e(day_str(c["last"])),
                        e(", " + plural(c["cold"]["calls"], "cold reread")) if c["cold"]["calls"] else "", w, e(money(c["usd"])),
                        e(money(c["cold"]["usd"])) if c["cold"]["calls"] else "&nbsp;"))
    causes = "".join('<li>%s: %s, %s</li>' % (e(k), e(plural(v["calls"], "time")), e(money(v["usd"])))
                     for k, v in sorted(t["cold_by"].items(), key=lambda kv: -kv[1]["usd"]))
    kinds = [("Cache writes", t["all"]["write"]), ("Cache reads", t["all"]["read"]), ("Output", t["all"]["out"]), ("Fresh input", t["all"]["in"])]
    kind_html = "".join('<div class="kind"><span>%s</span><div class="bar"><i style="width:%d%%"></i></div><b>%s</b></div>' % (
        e(k), round(100 * v / a), e(pct(v, a))) for k, v in kinds)
    proj = "".join('<tr><td>%s</td><td class="num">%d</td><td class="num">%s</td><td class="num">%s</td></tr>' % (
        e(p["name"]), p["chats"], e(tokens(p["peak"])), e(money(p["usd"]))) for p in rep["projects"][:top])
    empty = not t["all"]["calls"]
    top5 = sum(c["usd"] for c in rep["chats"][:5])
    cards = "" if empty else (
        '<div class="cards">'
        '<div class="card"><b>%s</b><span>estimated total at API list prices, %s in %s</span></div>'
        '<div class="card hot"><b>%s</b><span>of it came from your %s costliest chats</span></div>'
        '<div class="card"><b>%s</b><span>went on %s cold rereads: a whole chat read in again after its cache expired</span></div>'
        '<div class="card"><b>%s</b><span>roughly saved, had each chat been handed over when it first passed %s tokens. Modest, and an estimate.</span></div>'
        '</div>' % (e(money(t["all"]["usd"])), e(plural(t["all"]["calls"], "request")), e(plural(len(rep["chats"]), "chat")),
                    e(pct(top5, a)), e(min(5, len(rep["chats"]))),
                    e(money(t["cold"]["usd"])), e(format(t["cold"]["calls"], ",")), e(money(max(0.0, t.get("saved", 0.0)))), e(tokens(rep["big"])))
        + '<h2>What to do</h2><ol class="todo">%s</ol>' % "".join("<li>%s</li>" % e(x) for x in (rep.get("actions") or []))
    )
    notes = "".join('<p class="sub">%s</p>' % e(x) for x in _notes(rep))
    body = ('<p class="empty">No billed requests were found in %s. If Claude Code keeps its logs elsewhere, run the report with <code>--dir</code>.</p>' % e(rep["root"])) if empty else (
        cards +
        '<h2>Costliest chats</h2><table class="chats"><thead><tr><th></th><th>Chat</th><th class="num">Estimate</th><th class="num">Cold rereads</th></tr></thead><tbody>%s</tbody></table>'
        '<div class="two"><section><h2>Cold rereads by cause</h2><ul>%s</ul><p class="sub">Requests sent while a chat was over %s tokens: %s (%s).</p></section>'
        '<section><h2>By token kind</h2>%s</section></div>'
        '%s'
        '<h2>By project</h2><table><thead><tr><th>Project</th><th class="num">Chats</th><th class="num">Largest</th><th class="num">Estimate</th></tr></thead><tbody>%s</tbody></table>'
        % ("".join(rows), causes or "<li>None found.</li>", e(tokens(rep["big"])), e(money(t["above"]["usd"])), e(pct(t["above"]["usd"], a)), kind_html, loops_html(rep, e), proj))
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Where your Claude Code usage went</title>
<style>
:root{--bg:#f7f5f0;--ink:#1d1b18;--mute:#6b665d;--line:#e2ddd2;--hot:#b4441f;--bar:#d9cbb4}
@media (prefers-color-scheme:dark){:root{--bg:#171614;--ink:#ece8df;--mute:#a39d91;--line:#33302b;--hot:#e2784f;--bar:#5b5244}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:920px;margin:0 auto;padding:40px 20px 60px}h1{font-size:28px;margin:0 0 6px}h2{font-size:17px;margin:34px 0 10px}
.sub,.note{color:var(--mute);font-size:13px}.note{border-left:3px solid var(--line);padding:4px 0 4px 12px;margin:14px 0 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin-top:26px}
.card{border:1px solid var(--line);border-radius:10px;padding:16px}.card b{display:block;font-size:30px;line-height:1.1}.card.hot b{color:var(--hot)}.card span{color:var(--mute);font-size:13px}
table{width:100%%;border-collapse:collapse}td,th{padding:8px 6px;border-bottom:1px solid var(--line);vertical-align:top;text-align:left}th{font-size:12px;color:var(--mute);font-weight:600}
.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}.n{color:var(--mute);width:28px}.name{font-weight:600;overflow-wrap:anywhere}
.bar{height:6px;background:var(--line);border-radius:3px;margin-top:6px;overflow:hidden}.bar i{display:block;height:100%%;background:var(--bar)}
.tag{font-size:11px;font-weight:600;color:var(--hot);border:1px solid var(--hot);border-radius:4px;padding:0 5px;margin-left:6px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:24px}@media (max-width:640px){.two{grid-template-columns:1fr}}
.kind{display:grid;grid-template-columns:110px 1fr 44px;gap:8px;align-items:center;font-size:13px}.kind .bar{margin:0}.kind b{text-align:right}
ul,ol{padding-left:18px;margin:0}.todo li{margin:6px 0}code{font-size:13px}.empty{margin-top:30px}footer{margin-top:40px;color:var(--mute);font-size:12px}
</style></head><body><main>
<h1>Where your Claude Code usage went</h1>
<div class="sub">%s. Logs from %s to %s, %s. Made on your computer; nothing was sent anywhere.</div>
<p class="note">%s</p>
%s
%s
<footer>Chat Cost Meter %s (working name). Prices: %s, read %s. A cold reread is a request that wrote over half of a big chat (over %s tokens) to the cache again; its cost is that cache write.</footer>
</main></body></html>
""" % (e(time.strftime("%d %b %Y %H:%M", time.localtime(rep["generated"]))), e(day_str(t["first"])), e(day_str(t["last"])), e(plural(t["files"], "file")),
       e(NOTE), body, notes, e(VERSION), e(rep["prices"]["source"]), e(rep["prices"]["read"]), e(tokens(load_config_safe()["cold_min_write_tokens"])))


def loops_html(rep, e):
    lo = rep.get("loops")
    if not lo:
        return ""
    rows = []
    for wk in lo["weeks"][:4]:
        ordered = [x for x in wk["loops"] if x["kind"] != "long run"][:3] + [x for x in wk["loops"] if x["kind"] == "long run"][:1]
        for lp in ordered:
            rows.append('<tr><td>%s</td><td><div class="name">%s</div><div class="sub">%s; %s</div></td><td class="num">%s</td></tr>' % (
                e(time.strftime("%d %b %H:%M", time.localtime(lp["t"]))), e(lp["chat"] + (" (helper agent)" if lp["helper"] else "")),
                e(lp["what"]), e((plural(lp["count"], "time") + ", " if lp["kind"] != "long run" else "") + plural(lp["requests"], "request")),
                e(money(lp["usd"]))))
    table = ('<table><thead><tr><th>When</th><th>Chat and what repeated</th><th class="num">Estimate</th></tr></thead><tbody>%s</tbody></table>'
             % "".join(rows)) if rows else ""
    return '<h2>Loops (experimental)</h2><p class="sub">%s</p>%s' % (e(loops_line(rep).replace(" See Loops below.", "")), table)


def load_config_safe():
    try:
        return load_config()
    except Exception:
        return dict(DEFAULT_CONFIG)


# ---------------------------------------------------------------- status line

def _cache_file(transcript):
    h = hashlib.sha1(transcript.encode("utf-8", "replace")).hexdigest()[:16]
    return os.path.join(state_dir(), "cache", h + ".json")


def chat_totals(transcript, prices, cfg, helpers=True):
    """Running totals for one chat, read incrementally: only the bytes added since last time.
    A reply streamed over several lines can be split across two reads, so each recent request's
    cost is kept and replaced when a fuller copy of it arrives."""
    cf = _cache_file(transcript)
    st = _read_json(cf, None)
    try:
        size_now = os.path.getsize(transcript)
    except OSError:
        return None
    fresh = {"v": 4, "offset": 0, "usd": 0.0, "calls": 0, "last": None, "cold_usd": 0.0, "cold_n": 0,
             "last_cold": None, "recent": [], "unpriced": 0}
    if not _cache_ok(st, fresh) or st.get("path") != transcript or st["offset"] > size_now:
        st = fresh  # new chat, changed format, a damaged cache, or the file was cut short: start over
    try:
        _read_on(st, transcript, cf, prices, cfg)
    except (TypeError, ValueError, KeyError, AttributeError, IndexError):
        st = dict(fresh, recent=[])  # a cache that passed the check but still does not add up
        _read_on(st, transcript, cf, prices, cfg)
    st["helpers_usd"] = 0.0
    if helpers:
        sub = os.path.join(transcript[:-6] if transcript.endswith(".jsonl") else transcript, "subagents")
        if os.path.isdir(sub):
            for dirpath, dirnames, filenames in os.walk(sub):
                for fn in filenames:
                    if fn.endswith(".jsonl"):
                        h = chat_totals(os.path.join(dirpath, fn), prices, cfg, helpers=False)
                        if h:
                            st["helpers_usd"] += h["usd"]
                            st["unpriced"] += h.get("unpriced", 0)
                            if h.get("unpriced") and not st.get("unpriced_model"):
                                st["unpriced_model"] = h.get("unpriced_model")
    return st


CHUNK_BYTES = 64 * 1024 * 1024


def _num(x, whole=False):
    return not isinstance(x, bool) and isinstance(x, int if whole else (int, float))


def _cache_ok(st, fresh):
    """True when a saved cache has the shape this version writes. A damaged one, even if it is valid JSON,
    is read as no cache, so the status line never breaks on it."""
    if not isinstance(st, dict) or st.get("v") != fresh["v"]:
        return False
    if not (_num(st.get("offset"), True) and st["offset"] >= 0):
        return False
    for k in ("usd", "cold_usd"):
        if not _num(st.get(k, 0)):
            return False
    for k in ("calls", "cold_n", "unpriced"):
        if not _num(st.get(k, 0), True):
            return False
    if st.get("last") is not None and not (isinstance(st["last"], dict) and _num(st["last"].get("t", 0))
                                           and _num(st["last"].get("size", 0)) and _num(st["last"].get("ttl", 5))):
        return False
    lc = st.get("last_cold")
    if lc is not None and not (isinstance(lc, dict) and _num(lc.get("t", 0)) and _num(lc.get("usd", 0))):
        return False
    recent = st.get("recent") or []
    return isinstance(recent, list) and all(
        isinstance(x, list) and len(x) == 4 and isinstance(x[0], str) and _num(x[1]) and _num(x[2]) and _num(x[3], True)
        for x in recent)


def _read_on(st, transcript, cf, prices, cfg):
    """Fold the bytes added since the saved offset into the running totals `st`."""
    st["path"] = transcript
    recent = list(st.get("recent") or [])
    index = {x[0]: x for x in recent}  # id: [id, dollars, cold write dollars, position or -1 for the advisor]
    # Claude Code cancels a status line that is still running when the next refresh comes. So a first read of
    # a very large log goes in chunks and saves after each one: a cancelled run still moves the offset on.
    while True:
        r = parse_file(transcript, start=st["offset"], limit=CHUNK_BYTES)
        _fold(st, r["recs"], recent, index, prices, cfg)
        changed = r["end"] != st["offset"] or not os.path.exists(cf)
        st["recent"] = recent[-200:]
        st["offset"] = r["end"]
        if changed:
            _save_state(cf, st)
        if not r["more"]:
            break


def _save_state(cf, st):
    try:
        os.makedirs(os.path.dirname(cf), exist_ok=True)
        tmp = cf + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in st.items() if k != "helpers_usd"}, f)
        os.replace(tmp, cf)
    except OSError:
        pass  # a read only home still gets a status line, just without the speed up


def _fold(st, recs, recent, index, prices, cfg):
    """Add newly read requests to the running totals of one chat."""
    for rec in recs:
        c = cost_of(rec, prices)
        if c is None:
            if rec["id"] not in index:
                index[rec["id"]] = None
                st["unpriced"] += 1
                st["unpriced_model"] = rec["model"]
            if not rec["adv"]:
                prev_ttl = (st["last"] or {}).get("ttl", 5)
                st["last"] = {"id": rec["id"], "t": rec["t"], "model": rec["model"], "size": rec["size"], "usd": 0.0,
                              "ttl": ttl_of(rec, prev_ttl), "unpriced": True}
            continue
        old = index.get(rec["id"])
        pos = (old[3] if old else st["calls"]) if not rec["adv"] else -1
        cold = c["write"] if (pos >= 0 and is_cold(rec, pos, cfg)) else 0.0
        if old:
            st["usd"] += c["usd"] - old[1]
            st["cold_usd"] += cold - old[2]
            st["cold_n"] += (1 if cold else 0) - (1 if old[2] else 0)
            old[1], old[2] = c["usd"], cold
        else:
            st["usd"] += c["usd"]
            st["cold_usd"] += cold
            st["cold_n"] += 1 if cold else 0
            entry = [rec["id"], c["usd"], cold, pos]
            recent.append(entry)
            index[rec["id"]] = entry
        if rec["adv"]:
            continue
        if cold:
            st["last_cold"] = {"t": rec["t"], "usd": cold}
        prev_ttl = (st["last"] or {}).get("ttl", 5)
        if not old:
            st["calls"] += 1
        if not old or (st["last"] or {}).get("id") == rec["id"]:
            st["last"] = {"id": rec["id"], "t": rec["t"], "model": rec["model"], "size": rec["size"], "usd": c["usd"], "ttl": ttl_of(rec, prev_ttl),
                          "cached": bool(rec["read"] or rec["write"])}


def _dur(sec):
    sec = int(sec)
    if sec >= 172800:
        return "%dd" % (sec // 86400)
    if sec >= 3600:
        return "%dh%02dm" % (sec // 3600, (sec % 3600) // 60)
    return "%dm" % max(1, sec // 60)


@_screen_safe
def statusline(inp, prices, cfg, now=None):
    """One status line from Claude Code's status line JSON. Never raises."""
    now = now or time.time()
    color = cfg.get("color") and not os.environ.get("NO_COLOR")
    warn = (lambda s: "\033[33m%s\033[0m" % s) if color else (lambda s: s)
    hot = (lambda s: "\033[31m%s\033[0m" % s) if color else (lambda s: s)
    if not isinstance(inp, dict):
        inp = {}
    model_obj = inp.get("model") if isinstance(inp.get("model"), dict) else {}
    model = model_obj.get("id") or ""
    tp = inp.get("transcript_path")
    st = chat_totals(tp, prices, cfg) if isinstance(tp, str) and tp else None
    cw = inp.get("context_window") if isinstance(inp.get("context_window"), dict) else {}
    pc = inp.get("prompt_cache") if isinstance(inp.get("prompt_cache"), dict) else {}
    last = (st or {}).get("last") or {}
    size = _i(cw.get("total_input_tokens")) or _i(last.get("size"))
    model = model or last.get("model") or ""
    usd = st["usd"] + st.get("helpers_usd", 0.0) if st else None
    if usd is None:
        cost = inp.get("cost") if isinstance(inp.get("cost"), dict) else {}
        usd = cost.get("total_cost_usd")
    parts = ["chat %s tokens" % tokens(size) if size else "new chat"]
    if isinstance(usd, (int, float)) and usd > 0:
        parts.append("about %s so far at API prices" % money(float(usd)))
    unknown = (model and price_row(prices, model, size) is None and model_key(model) or
               (st or {}).get("unpriced") and model_key((st or {}).get("unpriced_model") or "?"))
    if unknown:
        parts.append("no price for %s (add it to prices.json)" % _clip(unknown, 30))
    if prices.get("notes_out"):
        parts.append("your prices.json could not be read: shipped prices used")
    # cache lifetime: Claude Code says it (prompt_cache.ttl), else the logs, else the setting, else 5 minutes
    ttl = cfg.get("cache_ttl_minutes")
    if not ttl:
        t = str(pc.get("ttl") or "")
        ttl = 60 if t == "1h" else 5 if t == "5m" else last.get("ttl") or 5
    row = price_row(prices, model, size) if model else None
    warns = []
    if size and size >= int(cfg["big_chat_tokens"]):
        warns.append(warn("past %s: hand over with %s" % (tokens(cfg["big_chat_tokens"]), cfg["handover_hint"])))
    idle = now - last["t"] if last.get("t") else 0
    # Warn only where caching is in use: Claude Code says so (caching_observed), or else the last request in the
    # log read or wrote the cache. With caching off there is nothing to go cold.
    caching = pc.get("caching_observed") is True if "caching_observed" in pc else bool(last.get("cached"))
    cold_now = caching and (pc.get("warm") is False if "warm" in pc else (idle > ttl * 60))
    if size and cold_now and (idle > 0 or "warm" in pc):
        n = _i(pc.get("recache_tokens_if_cold")) or size
        w = row[3] if (row and ttl >= 60) else (row[2] if row else None)
        cost_txt = " (about %s)" % money(n * w / 1e6) if w else ""
        away = "idle %s, " % _dur(idle) if idle > 0 else ""
        warns.append(hot("%scache gone cold: next message rereads %s tokens%s" % (away, tokens(n), cost_txt)))
    lc = (st or {}).get("last_cold")
    if lc and last.get("t") and lc.get("t") == last.get("t") and not cold_now:
        warns.append(warn("last message reread the chat cold: %s" % money(lc["usd"])))
    return " | ".join(parts + warns)


def run_statusline():
    try:
        raw = sys.stdin.read()
        try:
            inp = json.loads(raw) if raw.strip() else {}
        except ValueError:
            inp = {}
        line = statusline(inp, load_prices(), load_config())
    except BaseException as ex:  # the status line must never show a traceback
        if isinstance(ex, KeyboardInterrupt):
            raise
        line = "chat cost meter: %s" % (str(ex).splitlines()[0][:80] if str(ex) else "could not read this chat")
    sys.stdout.write(line + "\n")
    return 0


# ---------------------------------------------------------------- handover

def encode_cwd(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def find_transcript(session=None, cwd=None, root=None):
    """The chat's log: by session id when given, else the newest main log for this folder.
    The second way can pick the wrong chat when two chats run in the same folder at once."""
    root = root or projects_dir()
    if not os.path.isdir(root):
        return None
    if session and re.match(r"^[A-Za-z0-9_-]+$", session):
        for pd in os.listdir(root):
            p = os.path.join(root, pd, session + ".jsonl")
            if os.path.isfile(p):
                return p
    cwd = cwd or os.getcwd()
    cands = []
    d = os.path.join(root, encode_cwd(cwd))
    dirs = [d] if os.path.isdir(d) else [os.path.join(root, x) for x in os.listdir(root)]
    for pd in dirs:
        if not os.path.isdir(pd):
            continue
        for fn in os.listdir(pd):
            if fn.endswith(".jsonl"):
                p = os.path.join(pd, fn)
                cands.append((os.path.getmtime(p), p))
    cands.sort(reverse=True)
    for _, p in cands[:50]:
        if d in dirs or parse_file(p)["cwd"] == cwd:
            return p
    return None


def _clip(s, n):
    s = " ".join(_CONTROL_RE.sub("", str(s)).split())
    return s if len(s) <= n else s[: n - 3].rstrip() + "..."


@_screen_safe
def handover_facts(transcript, prices, cfg, now=None):
    now = now or time.time()
    r = parse_file(transcript, want_facts=True)
    f = r["facts"]
    usd, last, first_t = 0.0, None, 0
    seen = set()
    for rec in r["recs"]:
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        c = cost_of(rec, prices)
        usd += c["usd"] if c else 0
        if not rec["adv"]:
            last = rec
            first_t = first_t or rec["t"]
    sid = os.path.splitext(os.path.basename(transcript))[0]
    stamp = time.strftime("%Y-%m-%d-%H%M", time.localtime(now))
    named = hide_secrets(r["title"] or os.path.basename(r["cwd"] or "") or "chat")  # a key in a title never names a file
    slug = re.sub(r"[^a-z0-9]+", "-", named.lower()).strip("-")[:40] or "chat"
    out_path = os.path.join(state_dir(), "handovers", "%s-%s.md" % (stamp, slug))
    L = ["# Handover facts (read from this chat's log)", ""]
    L.append("- Folder: %s" % (r["cwd"] or "unknown"))
    L.append("- Chat: %s (session %s)" % (chat_name(r["title"], r["prompt"], 80), sid))
    if last:
        L.append("- Size now: %s tokens; estimated cost so far %s at API list prices (helper agents not included); started %s" % (
            tokens(last["size"]), money(usd), time.strftime("%d %b %H:%M", time.localtime(first_t)) if first_t else "unknown"))
    if r["prompt"]:
        L.append("- First request in this chat: \"%s\"" % _clip(" ".join(hide_secrets(r["prompt"]).split()), 400))
    if f["prompts"][1:]:
        L += ["", "## The user's latest requests (newest last)"]
        L += ["- \"%s\"" % _clip(" ".join(hide_secrets(p).split()), 300) for p in f["prompts"][-5:]]
    if f["todos"]:
        L += ["", "## Task list at the last update"]
        for t in f["todos"][:20]:
            if isinstance(t, dict):
                L.append("- [%s] %s" % ("x" if t.get("status") == "completed" else ">" if t.get("status") == "in_progress" else " ",
                                        _clip(mask_secrets(str(t.get("content") or t.get("activeForm") or "")), 160)))
    if f["files"]:
        L += ["", "## Files written or edited (latest last)"]
        L += ["- %s" % p for p in f["files"][-25:]]
    if f["commands"]:
        L += ["", "## Last shell commands"]
        L += ["- `%s`" % _clip(c, 160).replace("`", "'") for c in f["commands"][-8:]]
    L += ["", "Save the brief to: %s" % out_path]
    return "\n".join(L) + "\n", out_path


# ---------------------------------------------------------------- setup

def stale_copy():
    """The version of the copy setup made, when it is older than this one; else None."""
    target = os.path.join(state_dir(), "meter.py")
    if os.path.abspath(target) == os.path.abspath(__file__) or not os.path.isfile(target):
        return None
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            m = re.search(r'^VERSION = "([^"]+)"', f.read(20000), re.M)
    except OSError:
        return None
    if not m:
        return "unknown version"
    return m.group(1) if _vtuple(m.group(1)) < _vtuple(VERSION) else None


def _vtuple(v):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.-]", v))


def status_command(target, windows=None):
    """The status line command for a copy of the meter at `target`, quoted so any path works.
    On Windows Claude Code runs it in Git Bash, or in PowerShell without Git for Windows: double quotes and
    forward slashes read the same in both (a Windows path cannot hold a double quote), and python.org
    installs `python`, not `python3`."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return 'python -I "%s" statusline' % target.replace("\\", "/")
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", target):
        return "python3 -I %s statusline" % target
    return "python3 -I '%s' statusline" % target.replace("'", "'\"'\"'")  # as shlex.quote does, without the import


RECORD = "setup-record.json"  # what setup --apply changed, so uninstall undoes exactly that


def _read_only(path):
    real = os.path.realpath(path)
    return os.path.exists(real) and not os.access(real, os.W_OK)


def _write_settings(settings, cur, exact=None):
    """Write settings.json in the layout it already had (its indent, its characters as they were), or, given
    `exact`, those bytes as they are. Through a symlink, never over a read only file."""
    real = os.path.realpath(settings)  # write through a symlink (dotfiles) instead of replacing it
    if _read_only(real):
        raise PermissionError(13, "the file is read only")
    os.makedirs(os.path.dirname(real), exist_ok=True)
    indent, end = 2, "\n"
    try:
        with open(real, "r", encoding="utf-8-sig") as f:
            old = f.read()
        m = re.search(r'^\{\s*?\n([ \t]+)\S', old)
        indent = m.group(1) if m else indent
        end = "\n" if old.endswith("\n") or not old else ""
    except (OSError, UnicodeDecodeError):
        pass
    tmp = real + ".tmp-chat-cost-meter"
    if exact is not None:
        with open(tmp, "wb") as f:
            f.write(exact)
    else:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, indent=indent, ensure_ascii=False)
            f.write(end)
    if os.path.exists(real):
        shutil.copymode(real, tmp)
    os.replace(tmp, real)


def setup(apply=False, force=False):
    dest = state_dir()
    created_dir = not os.path.isdir(dest)
    os.makedirs(dest, exist_ok=True)
    me = os.path.abspath(__file__)
    target = os.path.join(dest, "meter.py")
    if os.path.abspath(target) != me:
        shutil.copyfile(me, target)
    src_prices = prices_path()
    dst_prices = os.path.join(dest, "prices.default.json")  # your own prices.json beside it always wins
    if src_prices and os.path.abspath(src_prices) != os.path.abspath(dst_prices):
        shutil.copyfile(src_prices, dst_prices)
    cmd = status_command(target)
    snippet = {"statusLine": {"type": "command", "command": cmd, "padding": 0}}
    print("Copied the meter to %s. Run setup again after you update the plugin, so this copy and its prices stay current." % dest)
    settings = os.path.join(config_dir(), "settings.json")
    if not apply:
        print("To show it under every chat, add this to %s (or run setup again with --apply):" % settings)
        print(json.dumps(snippet, indent=2))
        return 0
    record_path = os.path.join(dest, RECORD)
    record = _read_json(record_path, None)
    record = record if isinstance(record, dict) else {}
    record["created_dir"] = bool(record.get("created_dir")) or created_dir  # so uninstall removes only a folder it made
    existed = os.path.exists(settings)
    cur = {}
    if existed:
        cur = _read_json(settings, None)
        if not isinstance(cur, dict):
            print("Not changed: %s is not valid JSON. Add the snippet by hand." % settings)
            print(json.dumps(snippet, indent=2))
            return 1
        if cur.get("statusLine") == snippet["statusLine"]:
            print("Already set up: the status line in %s runs this meter, and its copy is now up to date." % settings)
            return 0
        if _read_only(settings):
            print("Not changed: %s is read only, so setup leaves it as it is. Add the snippet by hand, or make the file "
                  "writable and run setup again:" % settings)
            print(json.dumps(snippet, indent=2))
            return 1
        old = cur.get("statusLine")
        if old and (_is_ours(old) or (isinstance(old, dict) and old.get("command") == record.get("command"))):
            pass  # the meter's own line from an older setup or another path: just bring it up to date
        elif old and not force:
            print("Not changed: you already have a status line:")
            print(json.dumps(old, indent=2))
            print("Run setup --apply --force to replace it (a backup is kept, and uninstall puts it back), or keep yours.")
            return 1
        elif old:
            record["replaced"] = old
        backup = settings + ".bak-chat-cost-meter"
        if os.path.exists(backup):
            backup += "-" + time.strftime("%Y%m%d-%H%M%S")
        try:
            shutil.copy2(settings, backup)
            record["backups"] = [b for b in record.get("backups") or [] if isinstance(b, str)] + [backup]
            print("Backup: %s" % backup)
        except OSError as ex:
            print("Not changed: could not write the backup %s (%s). Add the snippet by hand:" % (backup, ex))
            print(json.dumps(snippet, indent=2))
            return 1
    else:
        record["created_settings"] = True
    cur["statusLine"] = snippet["statusLine"]
    try:
        _write_settings(settings, cur)
    except OSError as ex:
        print("Not changed: could not write %s (%s). Add the snippet by hand:" % (settings, ex))
        print(json.dumps(snippet, indent=2))
        return 1
    record["command"] = cmd
    try:
        with open(record_path, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=1)
    except OSError:
        pass
    print("Added the status line to %s. It shows from the next message on." % settings)
    return 0


def _is_ours(sl):
    """True only when the whole command is the one setup writes (status_command), pointing at a copy of the
    meter, wherever its folder was, or at one that is gone. A command that also runs something else, or runs
    the meter with other arguments, is the user's own: setup needs --force for it and uninstall puts it back."""
    cmd = sl.get("command") if isinstance(sl, dict) else None
    if not isinstance(cmd, str):
        return False
    m = re.fullmatch(r'python3? -I (\S+|"[^"]+"|\'(?:[^\']|\'"\'"\')*\') statusline', cmd.strip())
    if not m:
        return False
    path = m.group(1)
    if path[0] in "'\"":
        path = path[1:-1].replace("'\"'\"'", "'")
    path = os.path.expanduser(path)
    return os.path.basename(path) == "meter.py" and (not os.path.exists(path) or _made_by_meter(path))


MADE_FILES = ("meter.py", "prices.default.json", "report.html", RECORD)
MADE_DIRS = {"cache": re.compile(r"^[0-9a-f]{16}\.json(\.\d+\.tmp)?$"),
             "handovers": re.compile(r"^\d{4}-\d{2}-\d{2}-\d{4}-[a-z0-9-]+\.md$")}
USER_FILES = ("prices.json", "config.json")


def _made_by_meter(path):
    """True only for a file the meter itself wrote, judged by its content, so a same named file of someone else's
    in a shared folder is never deleted."""
    name = os.path.basename(path)
    try:
        if name in ("meter.py", "report.html"):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                head = f.read(4000)
            return ('"""Chat Cost Meter' in head and 'VERSION = "' in head) if name == "meter.py" else \
                "<title>Where your Claude Code usage went</title>" in head
        data = _read_json(path, None)
        if name == "prices.default.json":
            return isinstance(data, dict) and isinstance(data.get("models"), dict) and "pricing" in str(data.get("source", ""))
        if name == RECORD:
            return isinstance(data, dict) and "statusline" in str(data.get("command", ""))
    except OSError:
        return False
    return False


def _same_as_before(backups, cur):
    """The bytes of the backup from before setup, when the settings are about to hold the same values again,
    so uninstall gives back the file exactly as it was (its numbers, spacing and comments in strings)."""
    for b in backups[:1]:
        try:
            with open(b, "rb") as f:
                raw = f.read()
            if json.loads(raw.decode("utf-8-sig")) == cur:
                return raw
        except (OSError, ValueError, UnicodeDecodeError):
            return None
    return None


def unsafe_state_dir(d):
    """True for a folder uninstall must never empty: a filesystem root, the home folder or one above it,
    or Claude Code's own config folder."""
    def norm(p):  # real path (on Windows this also expands short 8.3 names), in the case the system compares
        return os.path.normcase(os.path.realpath(p))
    real = norm(d)
    if os.path.dirname(real) == real:  # a root: "/", "C:\\" or a network share
        return True
    # Every name the home folder goes by: Python's own, and HOME and USERPROFILE as set (Windows uses the second,
    # Git Bash and some tools the first).
    keep = {norm(os.path.expanduser("~")), norm(config_dir())}
    keep |= {norm(os.environ[k]) for k in ("HOME", "USERPROFILE") if os.environ.get(k)}
    inside = real.rstrip(os.sep) + os.sep
    return any(real == k or k.startswith(inside) for k in keep)


def uninstall(apply=False, remove_mine=False):
    """Undo what setup and the report did, and nothing else. Without --apply it only lists the steps.
    - The status line: removed only if it is the meter's; the one setup --force replaced is put back.
    - Files: only those the meter made in its folder; the folder goes only if it ends up empty.
      Your own prices.json and config.json stay unless --remove-my-files is given.
    - Settings backups the meter made go, except one that holds a status line it cannot place."""
    settings = os.path.join(config_dir(), "settings.json")
    d = state_dir()
    cur = _read_json(settings, None) if os.path.exists(settings) else {}
    if os.path.isdir(d) and unsafe_state_dir(d):
        print("Not changed: the meter's folder is set to %s, which is a home, config or root folder. "
              "Remove the meter's files there by hand: %s." % (d, ", ".join(MADE_FILES + tuple(MADE_DIRS))))
        if isinstance(cur, dict) and _is_ours(cur.get("statusLine")):
            print("The meter's status line is still in %s: remove its statusLine entry by hand, or point "
                  "CHAT_COST_METER_HOME at the meter's own folder and run uninstall again." % settings)
        return 1
    if not isinstance(cur, dict):
        print("Not changed: %s is not valid JSON. Fix it first, or remove the statusLine entry by hand." % settings)
        return 1
    record = _read_json(os.path.join(d, RECORD), None)
    record = record if isinstance(record, dict) else {}
    if isinstance(record.get("backups"), list):  # only the backups setup says it made
        backups = [b for b in record["backups"] if isinstance(b, str) and os.path.isfile(b)]
    else:  # a record from before 0.3.3: the names setup gives, and no other
        backups = sorted(os.path.join(config_dir(), f) for f in (os.listdir(config_dir()) if os.path.isdir(config_dir()) else [])
                         if re.fullmatch(r"settings\.json\.bak-chat-cost-meter(-\d{8}-\d{6})?", f))
    steps, keep_backups = [], []
    ours = _is_ours(cur.get("statusLine"))
    restore = record.get("replaced") if ours and isinstance(record.get("replaced"), dict) else None
    if not record:
        # set up by an older version, with no record: never guess from backups, but keep the ones that may matter
        for b in backups:
            old = _read_json(b, None)
            if isinstance(old, dict) and old.get("statusLine") and not _is_ours(old.get("statusLine")):
                keep_backups.append(b)
    rest = dict(cur)
    rest.pop("statusLine", None)
    drop_file = ours and not restore and record.get("created_settings") and not rest
    if ours:
        steps.append(("settings", "put back the status line you had before setup replaced it, in %s" % settings if restore else
                      "delete %s, which setup created and which holds nothing else" % settings if drop_file else
                      "remove the meter's status line from %s" % settings))
    elif cur.get("statusLine"):
        print("The status line in %s is not the meter's, so it stays." % settings)
    for b in backups:
        if b not in keep_backups:
            steps.append(("rm", b, "delete the settings backup %s" % b))
    files, dirs = [], []
    if os.path.isdir(d):
        mine = [os.path.join(d, f) for f in USER_FILES if os.path.isfile(os.path.join(d, f))]
        keep_note = bool(record.get("created_dir") and mine and not remove_mine)  # so a later run can still remove the folder
        for f in MADE_FILES:
            if f == RECORD and keep_note:
                continue
            if os.path.isfile(os.path.join(d, f)) and _made_by_meter(os.path.join(d, f)):
                files.append(os.path.join(d, f))
        for sub, pattern in MADE_DIRS.items():
            p = os.path.join(d, sub)
            if os.path.isdir(p):
                files += [os.path.join(p, f) for f in sorted(os.listdir(p)) if pattern.match(f) and os.path.isfile(os.path.join(p, f))]
                dirs.append(p)
        if remove_mine:
            files += mine
        n_briefs = len([f for f in files if os.sep + "handovers" + os.sep in f])
        if files:
            steps.append(("files", "delete %s the meter made in %s%s" % (
                plural(len(files) - n_briefs - (len(mine) if remove_mine else 0), "file"), d,
                ", %s you saved there" % plural(n_briefs, "handover brief") if n_briefs else "")
                + (", and your own %s" % " and ".join(os.path.basename(m) for m in mine) if remove_mine and mine else "")))
        if mine and not remove_mine:
            steps.append(("note", "keep your own %s in %s (add --remove-my-files to delete it too)%s" % (
                " and ".join(os.path.basename(m) for m in mine), d,
                ", and the setup note %s, so that run can remove the folder setup made" % RECORD if keep_note else "")))
    if not [s for s in steps if s[0] != "note"]:
        print("Nothing of the meter's is left on this computer outside the plugin.")
        for s in steps:
            print("  - " + s[-1])
    elif not apply:
        print("Uninstall would:\n" + "\n".join("  - " + s[-1] for s in steps))
        for b in keep_backups:
            print("  - keep %s: it holds an earlier status line of yours, from before this version kept records" % b)
        print("Run it again with --apply to do this.")
    else:
        failed = []
        for s in steps:
            try:
                if s[0] == "settings":
                    if drop_file:
                        os.remove(os.path.realpath(settings))
                    else:
                        if restore:
                            cur["statusLine"] = restore
                        else:
                            cur.pop("statusLine", None)
                        _write_settings(settings, cur, exact=_same_as_before(backups, cur))
                elif s[0] == "rm":
                    os.remove(s[1])
                elif s[0] == "files":
                    for f in files:
                        os.remove(f)
                    for p in dirs + ([d] if record.get("created_dir") or os.path.basename(d) == "chat-cost-meter" else []):
                        if os.path.isdir(p) and not os.listdir(p):
                            os.rmdir(p)  # a folder of your own that you pointed the meter at stays
            except OSError as ex:
                failed.append("could not %s (%s)" % (s[-1], ex.strerror or ex))
        done = [s[-1] for s in steps if not any(s[-1] in x for x in failed)]
        if done:
            print("Done:\n" + "\n".join("  - " + x for x in done))
        for b in keep_backups:
            print("  - kept %s: it holds an earlier status line of yours, from before this version kept records" % b)
        if failed:
            print("Not done:\n" + "\n".join("  - " + x for x in failed))
            print("Then remove the plugin itself: claude plugin uninstall chat-cost-meter@chat-cost-meter")
            return 1
    print("Then remove the plugin itself: claude plugin uninstall chat-cost-meter@chat-cost-meter")
    print("and its marketplace: claude plugin marketplace remove chat-cost-meter")
    return 0



# ---------------------------------------------------------------- command line

USAGE = __doc__


def _arg(args, name, default=None):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            v = args[i + 1]
            del args[i:i + 2]
            return v
        raise SystemExit("chat-cost-meter: %s needs a value" % name)
    return default


def _flag(args, name):
    if name in args:
        args.remove(name)
        return True
    return False


def _say_size(root):
    """On a big history the report takes a while; say so on stderr, so nobody thinks it hung."""
    total = 0
    files = find_logs(root)
    for x in files:
        try:
            total += os.path.getsize(x[0])
        except OSError:
            pass
    if total > 300 * 1024 * 1024:
        sys.stderr.write("Reading %s (%.1f GB); about %d seconds on a recent laptop.\n" % (
            plural(len(files), "log file"), total / 1e9, max(5, round(total / 5e8 * 1.1))))
        sys.stderr.flush()


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        sys.stdout.write(USAGE)
        return 0
    cmd = args.pop(0)
    if cmd == "statusline":
        return run_statusline()
    if cmd == "--version":
        print(VERSION)
        return 0
    if cmd == "prices":
        data = load_prices()
        print("Prices read %s from %s%s" % (data.get("read") or "on an unknown date", data.get("source") or "an unknown source",
                                            "; your own rows %s" % data["user_read"] if data.get("user_read") else ""))
        print("Files: %s" % " + ".join(data["files"]))
        for n in data["notes_out"]:
            print(n)
        print("Dollars per million tokens. model: input, output, cache write 5 min, cache write 1 hour, cache read")
        for k, v in sorted(data["models"].items()):
            print("  %s: %s" % (k, ", ".join("%g" % x for x in v)))
        print("To add or change a model, put just that row in %s, for example:" % user_prices_path())
        print('  {"read": "%s", "models": {"opus-9": [5, 25, 6.25, 10, 0.5]}}' % time.strftime("%Y-%m-%d"))
        print("Setup and plugin updates never overwrite that file.")
        return 0
    if cmd == "report":
        root = _arg(args, "--dir")
        html_out = _arg(args, "--html")
        try:
            top = max(1, int(_arg(args, "--top", "10")))
            days = _arg(args, "--days")
            days = float(days) if days else None
            threshold = _arg(args, "--threshold")
            threshold = int(parse_count(threshold)) if threshold else None
        except ValueError:
            raise SystemExit("chat-cost-meter: --top and --days take a number, --threshold a size like 200000, 200k or 1.5m")
        as_json = _flag(args, "--json")
        do_redact = _flag(args, "--redact")
        summary = _flag(args, "--summary")
        if args:
            raise SystemExit("chat-cost-meter: unknown option %s" % args[0])
        cfg = load_config()
        if threshold:
            cfg["big_chat_tokens"] = threshold
        since = time.time() - days * 86400 if days else None
        _say_size(os.path.expanduser(root) if root else projects_dir())
        rep = build_report(root=os.path.expanduser(root) if root else None, cfg=cfg, since=since)
        if do_redact:
            redact(rep)
        if as_json:
            print(json.dumps(rep, indent=1, default=str))
        elif summary:
            sys.stdout.write(report_summary(rep))
        else:
            sys.stdout.write(report_text(rep, top=top))
        if html_out:
            html_out = os.path.join(state_dir(), "report.html") if html_out == "auto" else os.path.expanduser(html_out)
            d = os.path.dirname(os.path.abspath(html_out))
            os.makedirs(d, exist_ok=True)
            with open(html_out, "w", encoding="utf-8") as f:
                f.write(report_html(rep, top=max(top, 25)))
            print("HTML report: %s" % os.path.abspath(html_out))
        return 0
    if cmd == "handover":
        tp = _arg(args, "--transcript")
        sess = _arg(args, "--session")
        cwd = _arg(args, "--cwd")
        if sess and (sess.startswith("${") or sess.startswith("$")):
            sess = None  # the session id was not filled in: fall back to the newest chat in this folder
        tp = tp or find_transcript(session=sess, cwd=cwd)
        if not tp or not os.path.isfile(tp):
            out = os.path.join(state_dir(), "handovers", "%s-chat.md" % time.strftime("%Y-%m-%d-%H%M"))
            try:
                os.makedirs(os.path.dirname(out), exist_ok=True)
            except OSError:
                pass
            print("Could not find this chat's log under %s, so there are no facts from the log." % projects_dir())
            print("Write the brief from the conversation itself.")
            print("")
            print("Save the brief to: %s" % out)
            return 0
        text, out = handover_facts(tp, load_prices(), load_config())
        os.makedirs(os.path.dirname(out), exist_ok=True)
        sys.stdout.write(text)
        return 0
    if cmd == "setup":
        return setup(apply=_flag(args, "--apply"), force=_flag(args, "--force"))
    if cmd == "uninstall":
        return uninstall(apply=_flag(args, "--apply"), remove_mine=_flag(args, "--remove-my-files"))
    raise SystemExit("chat-cost-meter: unknown command %r. Try: statusline, report, handover, setup, prices, uninstall" % cmd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
