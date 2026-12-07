"""Tests for the reader, the cost maths, the warning rules, the handover and setup.

Run from the repo folder: python3 -I -m unittest discover -s tests -v
Every test works in a temporary folder: CLAUDE_CONFIG_DIR and CHAT_COST_METER_HOME point there,
so nothing touches your real Claude Code settings or logs.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, HERE)
import meter  # noqa: E402
import make_fixtures  # noqa: E402

def _load(path, **kw):
    """json.load that closes the file (a bare open() leaves it to the garbage collector and warns)."""
    with open(path, **kw) as f:
        return json.load(f)


def _dump(obj, path):
    with open(path, "w") as f:
        json.dump(obj, f)


def _text(path, **kw):
    with open(path, **kw) as f:
        return f.read()


SCRIPT = os.path.join(REPO, "scripts", "meter.py")
PRICES = meter.load_prices(os.path.join(REPO, "prices.json"))

# Expected dollars, worked out by hand from prices.json (dollars per million tokens)
A1 = 5 * 4e-6 + 1000 * 20e-6 + 40000 * 8e-6                        # opus 5.5, 1 hour write
A2 = 3 * 4e-6 + 500 * 20e-6 + 40000 * 0.2e-6 + 2000 * 8e-6          # the last copy of a streamed reply
A3 = 5 * 4e-6 + 800 * 20e-6 + 250000 * 8e-6                        # cold after a 2 hour break
A4 = 5 * 8e-6 + 100 * 40e-6 + 252000 * 16e-6                       # cold after switching to fable 5.2
A5 = 2 * 4e-6 + 300 * 20e-6 + 252000 * 0.2e-6 + 1000 * 8e-6         # reply that called the advisor
ADV = 253000 * 8e-6 + 300 * 40e-6                                    # the advisor's own request, fable 5.2
S1 = 10 * 2e-6 + 2000 * 10e-6 + 20000 * 2.5e-6                      # helper, sonnet 5.5, 5 minute write
B2 = 150000 * 0.5e-6 + 1000 * 2.5e-6                                 # haiku 5.5, prompt over 100k
B3 = 1000 * 8e-6 + 1000 * 40e-6                                      # opus 5.5 fast mode
C1 = 10 * 2e-6 + 100 * 10e-6 + 10000 * 2.5e-6
TOTAL = A1 + A2 + A3 + A4 + A5 + ADV + S1 + B2 + B3 + C1


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ccm-test-")
        self.cfgdir = os.path.join(self.tmp, "claude")
        self.root = os.path.join(self.cfgdir, "projects")
        make_fixtures.main(self.root)
        self.env_old = {k: os.environ.get(k) for k in ("CLAUDE_CONFIG_DIR", "CHAT_COST_METER_HOME", "NO_COLOR")}
        os.environ["CLAUDE_CONFIG_DIR"] = self.cfgdir
        os.environ["CHAT_COST_METER_HOME"] = os.path.join(self.tmp, "state")
        os.environ["NO_COLOR"] = "1"
        self.cfg = dict(meter.DEFAULT_CONFIG)
        self.a = os.path.join(self.root, "-home-sample-webshop", "aaaa-1111.jsonl")

    def tearDown(self):
        for k, v in self.env_old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self):
        e = dict(os.environ)
        return e


class TestCostMaths(Sandbox):
    def rec(self, **kw):
        r = {"id": "x", "t": 0, "model": "claude-opus-5-5", "inp": 0, "out": 0, "read": 0, "write": 0, "w1h": 0, "fast": False, "size": 0, "adv": False}
        r.update(kw)
        return r

    def test_each_token_kind(self):
        c = meter.cost_of(self.rec(inp=1e6, out=1e6, read=1e6, write=2e6, w1h=1e6), PRICES)
        self.assertAlmostEqual(c["in"], 4)
        self.assertAlmostEqual(c["out"], 20)
        self.assertAlmostEqual(c["read"], 0.2)
        self.assertAlmostEqual(c["write"], 5 + 8)  # one million kept 5 minutes, one million kept 1 hour
        self.assertAlmostEqual(c["usd"], 4 + 20 + 0.2 + 13)

    def test_model_names(self):
        for m in ("claude-opus-5-5", "claude-opus-5-5[1m]", "claude-opus-5-5-20261101", "us.anthropic.claude-opus-5-5-v1:0", "opus-5-5"):
            self.assertEqual(meter.model_key(m), "opus-5-5", m)
        self.assertIsNotNone(meter.price_row(PRICES, "claude-mythos-5-2", 10))  # alias

    def test_haiku_long_prompt(self):
        short = meter.cost_of(self.rec(model="claude-haiku-5-5", inp=100000, size=100000), PRICES)
        long_ = meter.cost_of(self.rec(model="claude-haiku-5-5", inp=100001, size=100001), PRICES)
        self.assertAlmostEqual(short["usd"], 0.01)
        self.assertAlmostEqual(long_["usd"], 100001 * 0.5e-6)

    def test_fast_mode(self):
        c = meter.cost_of(self.rec(inp=1e6, out=1e6, write=1e6, w1h=1e6, fast=True), PRICES)
        self.assertAlmostEqual(c["usd"], 8 + 40 + 16)  # cache write scales with input: 8 x 2

    def test_unknown_model(self):
        self.assertIsNone(meter.cost_of(self.rec(model="claude-nova-9", inp=5), PRICES))

    def test_w1h_never_exceeds_write(self):
        c = meter.cost_of(self.rec(write=1000, w1h=5000), PRICES)
        self.assertAlmostEqual(c["write"], 1000 * 8e-6)

    def test_timestamps(self):
        self.assertEqual(meter.parse_ts("2026-11-02T09:00:00Z"), meter.parse_ts("2026-11-02T10:00:00+01:00"))
        self.assertAlmostEqual(meter.parse_ts("2026-11-02T09:00:00.500Z") % 1, 0.5)
        self.assertEqual(meter.parse_ts("not a date"), 0)
        self.assertEqual(meter.parse_ts(None), 0)


class TestReader(Sandbox):
    def test_streamed_reply_counted_once_last_copy(self):
        r = meter.parse_file(self.a)
        ids = [x["id"] for x in r["recs"]]
        self.assertEqual(ids.count("msg_a2"), 1)
        a2 = [x for x in r["recs"] if x["id"] == "msg_a2"][0]
        self.assertEqual(a2["out"], 500)
        self.assertEqual(r["bad"], 1)
        self.assertEqual(r["title"], "Sample: checkout <b>bug</b>")
        self.assertEqual(r["cwd"], "/home/sample/webshop")
        self.assertEqual(r["cc_usd"], 6.5)

    def test_advisor_split(self):
        r = meter.parse_file(self.a)
        a5 = [x for x in r["recs"] if x["id"] == "msg_a5"][0]
        adv = [x for x in r["recs"] if x["adv"]]
        self.assertEqual(a5["size"], 1 + 126000 + 500)  # the largest own part, not the sum
        self.assertEqual(len(adv), 1)
        self.assertEqual(adv[0]["model"], "claude-fable-5-2")
        self.assertAlmostEqual(meter.cost_of(adv[0], PRICES)["usd"], ADV)

    def test_odd_lines_do_not_crash(self):
        p = os.path.join(self.tmp, "odd.jsonl")
        with open(p, "w") as f:
            f.write('[]\n"text"\n{"type":"assistant","message":"not a dict","usage":1}\n')
            f.write('{"type":"assistant","message":{"id":"m","model":"claude-opus-5-5","usage":{"input_tokens":"7","output_tokens":null}}}\n')
            f.write('{"type":"assistant","message":{"id":"s","model":"<synthetic>","usage":{"input_tokens":9}}}\n')
            f.write('\xff\xfe not utf8 \n')
            f.write('{"type":"assistant","message":{"id":"half","model":"claude-opus-5-5","usage":{}}}')  # no newline yet
        r = meter.parse_file(p)
        self.assertEqual([x["id"] for x in r["recs"]], ["m"])
        self.assertEqual(r["recs"][0]["inp"], 7)
        self.assertEqual(r["recs"][0]["t"], 0)

    def test_missing_file(self):
        self.assertEqual(meter.parse_file(os.path.join(self.tmp, "nope.jsonl"))["recs"], [])


class TestReport(Sandbox):
    def build(self, **cfg):
        c = dict(self.cfg)
        c.update(cfg)
        return meter.build_report(root=self.root, prices=PRICES, cfg=c, now=1790000000)

    def test_total_and_dedup_across_files(self):
        rep = self.build()
        self.assertAlmostEqual(rep["totals"]["all"]["usd"], TOTAL, places=9)
        self.assertEqual(rep["totals"]["all"]["calls"], 10)  # the copied request in chat C is not counted again
        self.assertAlmostEqual(rep["totals"]["helpers"]["usd"], S1)
        self.assertAlmostEqual(rep["totals"]["advisor"]["usd"], ADV)
        self.assertEqual(rep["totals"]["unpriced"], {"nova-9": {"tokens": 2000, "calls": 1}})
        self.assertEqual(rep["totals"]["bad_lines"], 1)

    def test_chats_ranked_with_helpers(self):
        rep = self.build()
        top = rep["chats"][0]
        self.assertEqual(top["id"], "aaaa-1111")
        self.assertAlmostEqual(top["usd"], A1 + A2 + A3 + A4 + A5 + ADV + S1)
        self.assertEqual(top["runs"], 1)
        self.assertEqual(top["peak"], 252005)
        self.assertEqual(top["project"], "webshop")
        self.assertEqual([c["id"] for c in rep["chats"]], ["aaaa-1111", "bbbb-2222", "cccc-3333"])

    def test_cold_rereads_and_causes(self):
        rep = self.build()
        t = rep["totals"]
        self.assertEqual(t["cold"]["calls"], 2)
        self.assertAlmostEqual(t["cold"]["usd"], 250000 * 8e-6 + 252000 * 16e-6)
        self.assertEqual(set(t["cold_by"]), {"break longer than the cache lifetime", "model switched"})
        self.assertEqual(t["ttl_seen"].get(60, 0) > 0, True)

    def test_short_break_within_5_minute_cache(self):
        # with a 5 minute cache a 2 hour break is still "longer than the cache lifetime"; a 10 minute one too
        rec = {"model": "claude-opus-5-5", "t": 1000 + 600}
        self.assertEqual(meter.cold_cause(rec, "claude-opus-5-5", 1000, 5), "break longer than the cache lifetime")
        self.assertEqual(meter.cold_cause(rec, "claude-opus-5-5", 1000, 60), "break of 5 minutes or more")
        self.assertEqual(meter.cold_cause(rec, "claude-opus-5-5[1m]", 1500, 60), "no break or switch seen (compaction, edited history or other)")

    def test_threshold(self):
        rep = self.build()
        self.assertEqual(rep["big_chats"]["count"], 1)
        self.assertAlmostEqual(rep["totals"]["above"]["usd"], A3 + A4)
        rep = self.build(big_chat_tokens=300000)
        self.assertEqual(rep["big_chats"]["count"], 0)
        self.assertEqual(rep["totals"]["above"]["calls"], 0)

    def test_since_window(self):
        since = meter.parse_ts("2026-11-02T11:00:00Z")  # after a1 and a2, before a3
        rep = meter.build_report(root=self.root, prices=PRICES, cfg=self.cfg, since=since)
        self.assertAlmostEqual(rep["totals"]["all"]["usd"], A3 + A4 + A5 + ADV + C1, places=9)
        self.assertEqual(rep["totals"]["cold"]["calls"], 2)  # the earlier requests still set the scene

    def test_empty_and_missing_folders(self):
        for root in (os.path.join(self.root, "-home-sample-empty"), os.path.join(self.tmp, "does-not-exist")):
            rep = meter.build_report(root=root, prices=PRICES, cfg=self.cfg)
            self.assertEqual(rep["chats"], [])
            self.assertIn("No chats with usage found yet", meter.report_text(rep))
            self.assertIn("No billed requests were found", meter.report_html(rep))

    def test_text_report(self):
        txt = meter.report_text(self.build())
        self.assertIn("Estimates, not a bill", txt)
        self.assertIn("Chats that ever grew past 200k tokens: 1 chat,", txt)
        self.assertIn("Cold rereads", txt)
        self.assertIn("Not priced", txt)
        # the first screen leads with where it went: costliest chats, then rereads by cause, then what to do
        first = txt.split("More detail")[0]
        self.assertLess(first.index("Costliest chats"), first.index("Cold rereads:"))
        self.assertLess(first.index("Cold rereads:"), first.index("What to do"))
        self.assertIn("model switched, 1 time", first)
        self.assertIn("break longer than the cache lifetime, 1 time", first)
        # the sample saves 29%: too much to call modest, so the report says it is an upper estimate instead
        self.assertIn("That is a rough estimate, and an upper one", first)
        self.assertNotIn("modest", first)
        self.assertIn("read 2026-12-06", first)
        self.assertLess(len(first.splitlines()), 40)

    def test_html_escapes_and_is_offline(self):
        html_ = meter.report_html(self.build())
        self.assertNotIn("<b>bug</b>", html_)
        self.assertIn("&lt;b&gt;bug&lt;/b&gt;", html_)
        for bad in ("http://", "<script", "<link", "@import", "src="):
            if bad == "http://":
                continue
            self.assertNotIn(bad, html_.lower())
        self.assertNotIn("https://", html_.replace(PRICES["source"], ""))  # the only link is the price source, as text

    def test_redact(self):
        rep = meter.redact(self.build())
        html_ = meter.report_html(rep)
        txt = meter.report_text(rep)
        for secret in ("checkout", "webshop", "coupon", "/home/sample"):
            self.assertNotIn(secret, html_)
            self.assertNotIn(secret, txt)
        self.assertIn("Chat 1", txt)

    def test_untitled_chat_uses_first_prompt(self):
        rep = self.build()
        b = [c for c in rep["chats"] if c["id"] == "bbbb-2222"][0]
        self.assertEqual(b["name"], "Sample: summarise the logs")

    def test_large_log_is_fast(self):
        p = os.path.join(self.root, "-home-sample-big", "big.jsonl")
        os.makedirs(os.path.dirname(p))
        filler = json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x" * 2000}]}})
        with open(p, "w") as f:
            for i in range(20000):
                f.write(filler + "\n")
                f.write(json.dumps(make_fixtures.asst("big%d" % i, i % 50, "claude-opus-5-5", inp=1, out=10, read=100000, write=100)) + "\n")
        t0 = time.time()
        rep = meter.build_report(root=self.root, prices=PRICES, cfg=self.cfg)
        self.assertLess(time.time() - t0, 20)
        big = [c for c in rep["chats"] if c["id"] == "big"][0]
        self.assertEqual(big["own"]["calls"], 20000)


class TestStatusLine(Sandbox):
    def line(self, inp, now=None, **cfg):
        c = dict(self.cfg)
        c.update(cfg)
        return meter.statusline(inp, PRICES, c, now=now)

    def test_size_cost_and_big_warning(self):
        now = meter.parse_ts("2026-11-02T11:05:00Z")  # one minute after the last reply
        out = self.line({"transcript_path": self.a, "model": {"id": "claude-opus-5-5"}}, now=now)
        self.assertIn("chat 127k tokens", out)  # the last reply's size (126,501)
        self.assertIn("about $%.2f" % (A1 + A2 + A3 + A4 + A5 + ADV + S1), out)  # helper agents included
        self.assertNotIn("past 200k", out)
        self.assertNotIn("cold", out)
        out = self.line({"transcript_path": self.a, "model": {"id": "claude-opus-5-5"}, "context_window": {"total_input_tokens": 230000}}, now=now)
        self.assertIn("chat 230k tokens", out)
        self.assertIn("past 200k: hand over with /chat-cost-meter:handover", out)

    def test_cold_after_break_from_logs(self):
        now = meter.parse_ts("2026-11-02T12:30:00Z")  # 86 minutes after the last reply, 1 hour cache
        out = self.line({"transcript_path": self.a, "model": {"id": "claude-opus-5-5"}}, now=now)
        self.assertIn("idle 1h26m, cache gone cold: next message rereads 127k tokens (about $1.01)", out)
        now = meter.parse_ts("2026-11-02T11:50:00Z")  # 46 minutes: still warm
        self.assertNotIn("cold", self.line({"transcript_path": self.a}, now=now))

    def test_cold_from_claude_code_prompt_cache(self):
        now = meter.parse_ts("2026-11-02T11:10:00Z")
        inp = {"transcript_path": self.a, "model": {"id": "claude-opus-5-5"},
               "prompt_cache": {"warm": False, "ttl": "5m", "recache_tokens_if_cold": 400000}}
        out = self.line(inp, now=now)
        self.assertIn("next message rereads 400k tokens (about $2.00)", out)  # 400k x $5 per million, 5 minute write
        inp["prompt_cache"]["warm"] = True
        self.assertNotIn("gone cold", self.line(inp, now=now + 7200))  # Claude Code says warm: trust it

    def test_last_message_was_cold(self):
        p = os.path.join(self.tmp, "cold.jsonl")
        with open(self.a) as f:
            lines = [ln for ln in f if '"msg_a5"' not in ln]  # end the chat on the cold model switch
        with open(p, "w") as f:
            f.writelines(lines)
        out = self.line({"transcript_path": p}, now=meter.parse_ts("2026-11-02T11:04:00Z"))
        self.assertIn("last message reread the chat cold: $4.03", out)

    def test_incremental_matches_full_read(self):
        p = os.path.join(self.tmp, "grow.jsonl")
        with open(self.a) as f:
            lines = f.readlines()
        with open(p, "w") as f:
            f.writelines(lines[:5])
        meter.chat_totals(p, PRICES, self.cfg)
        with open(p, "a") as f:
            f.writelines(lines[5:])
        st = meter.chat_totals(p, PRICES, self.cfg)
        self.assertAlmostEqual(st["usd"], A1 + A2 + A3 + A4 + A5 + ADV)
        self.assertEqual(st["cold_n"], 2)
        # the file is cut short (rewritten): start over instead of reading past the end
        with open(p, "w") as f:
            f.writelines(lines[:3])
        st = meter.chat_totals(p, PRICES, self.cfg)
        self.assertAlmostEqual(st["usd"], A1)

    def test_bad_input_never_raises(self):
        for inp in (None, [], {"transcript_path": 5}, {"transcript_path": "/no/such/file.jsonl"}, {"model": "x"},
                    {"context_window": "x", "prompt_cache": 3, "cost": {"total_cost_usd": "a"}}):
            self.assertIsInstance(self.line(inp), str)
        for stdin in ("", "not json", "[1,2]", '{"transcript_path": "%s"}' % self.a.replace("\\", "\\\\")):
            p = subprocess.run([sys.executable, "-I", SCRIPT, "statusline"], input=stdin, capture_output=True, text=True, env=self.env(), timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stderr, "")
            self.assertEqual(len(p.stdout.strip().splitlines()), 1)

    def test_broken_prices_gives_short_message(self):
        os.makedirs(os.environ["CHAT_COST_METER_HOME"])
        with open(os.path.join(os.environ["CHAT_COST_METER_HOME"], "prices.json"), "w") as f:
            f.write("{not json")
        p = subprocess.run([sys.executable, "-I", SCRIPT, "statusline"], input="{}", capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(p.returncode, 0)
        # a broken file of the user's own falls back to the shipped table and says so
        self.assertIn("prices.json could not be read", p.stdout)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        # a missing shipped table still gives one short line, never a traceback
        lone = os.path.join(self.tmp, "lone")
        os.makedirs(lone)
        shutil.copy(SCRIPT, lone)
        p = subprocess.run([sys.executable, "-I", os.path.join(lone, "meter.py"), "statusline"], input="{}", capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertTrue(p.stdout.startswith("chat cost meter: "), p.stdout)
        self.assertNotIn("Traceback", p.stdout + p.stderr)

    def test_no_color_and_color(self):
        now = meter.parse_ts("2026-11-02T12:30:00Z")
        self.assertNotIn("\033[", self.line({"transcript_path": self.a}, now=now))
        os.environ.pop("NO_COLOR")
        self.assertIn("\033[31m", self.line({"transcript_path": self.a}, now=now))


class TestHandover(Sandbox):
    def test_facts(self):
        text, out = meter.handover_facts(self.a, PRICES, self.cfg, now=1790000000)
        self.assertIn("- Folder: /home/sample/webshop", text)
        self.assertIn("Sample: checkout <b>bug</b>", text)
        self.assertIn("/home/sample/webshop/cart.js", text)
        self.assertIn("`npm test -- cart`", text)
        self.assertIn("[x] Fix the cart total", text)
        self.assertIn("[>] Add a test for coupons", text)
        self.assertIn("Sample follow up: also check the coupon test", text)
        self.assertIn("Size now: 127k tokens", text)
        self.assertTrue(out.startswith(os.path.join(os.environ["CHAT_COST_METER_HOME"], "handovers")))
        self.assertTrue(out.endswith("-sample-checkout-b-bug-b.md"))
        self.assertIn("Save the brief to: " + out, text)

    def test_find_by_session_and_by_folder(self):
        self.assertEqual(meter.find_transcript(session="aaaa-1111", root=self.root), self.a)
        notes = meter.find_transcript(cwd="/home/sample/notes", root=self.root)
        self.assertTrue(notes.endswith("cccc-3333.jsonl"))
        self.assertIsNone(meter.find_transcript(session="../../etc", cwd="/nowhere/else", root=os.path.join(self.root, "-home-sample-empty")))

    def test_cli_with_unfilled_session_falls_back(self):
        p = subprocess.run([sys.executable, "-I", SCRIPT, "handover", "--session", "${CLAUDE_SESSION_ID}", "--cwd", "/home/sample/webshop"],
                           capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Handover facts", p.stdout)
        self.assertTrue(os.path.isdir(os.path.join(os.environ["CHAT_COST_METER_HOME"], "handovers")))

    def test_cli_no_logs(self):
        env = self.env()
        env["CLAUDE_CONFIG_DIR"] = os.path.join(self.tmp, "empty-config")
        p = subprocess.run([sys.executable, "-I", SCRIPT, "handover"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 0)  # round 3: still gives the skill a path to save the brief to
        self.assertIn("Write the brief from the conversation itself", p.stdout)


class TestSetupAndCli(Sandbox):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(args), capture_output=True, text=True, env=self.env(), timeout=60)

    def test_setup_prints_without_apply(self):
        p = self.run_cli("setup")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"statusLine"', p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "settings.json")))
        st = os.environ["CHAT_COST_METER_HOME"]
        self.assertTrue(os.path.isfile(os.path.join(st, "meter.py")))
        self.assertTrue(os.path.isfile(os.path.join(st, "prices.default.json")))
        self.assertFalse(os.path.exists(os.path.join(st, "prices.json")))

    def test_setup_apply_keeps_other_settings_and_refuses_to_replace(self):
        settings = os.path.join(self.cfgdir, "settings.json")
        with open(settings, "w") as f:
            json.dump({"model": "sonnet", "permissions": {"allow": ["Read"]}}, f)
        p = self.run_cli("setup", "--apply")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        s = _load(settings)
        self.assertEqual(s["model"], "sonnet")
        self.assertIn("meter.py", s["statusLine"]["command"])
        self.assertTrue(os.path.isfile(settings + ".bak-chat-cost-meter"))
        s["statusLine"]["command"] = "my-own-line"
        _dump(s, settings)
        p = self.run_cli("setup", "--apply")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(_load(settings)["statusLine"]["command"], "my-own-line")
        p = self.run_cli("setup", "--apply", "--force")
        self.assertEqual(p.returncode, 0)
        self.assertIn("meter.py", _load(settings)["statusLine"]["command"])

    def test_setup_apply_refuses_broken_settings(self):
        settings = os.path.join(self.cfgdir, "settings.json")
        with open(settings, "w") as f:
            f.write("{broken")
        p = self.run_cli("setup", "--apply")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(_text(settings), "{broken")

    def test_installed_copy_runs_statusline(self):
        self.run_cli("setup")
        copy = os.path.join(os.environ["CHAT_COST_METER_HOME"], "meter.py")
        p = subprocess.run([sys.executable, "-I", copy, "statusline"], input=json.dumps({"transcript_path": self.a}),
                           capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertIn("chat 127k tokens", p.stdout)

    def test_report_cli_text_html_json(self):
        out = os.path.join(self.tmp, "r", "report.html")
        p = self.run_cli("report", "--html", out, "--top", "3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Costliest chats", p.stdout)
        self.assertTrue(os.path.isfile(out))
        p = self.run_cli("report", "--json", "--threshold", "300k")
        rep = json.loads(p.stdout)
        self.assertEqual(rep["big"], 300000)
        p = self.run_cli("report", "--bogus")
        self.assertNotEqual(p.returncode, 0)

    def test_prices_command(self):
        p = self.run_cli("prices")
        self.assertIn("opus-5-5: 4, 20, 5, 8, 0.2", p.stdout)


class TestAuditFixes(Sandbox):
    """One test per finding of the independent audit on 5 Dec 2026."""

    def test_cold_reread_after_resume_is_found(self):
        # the original chat, then a resumed copy of its history followed by a cold request 4 hours later
        top = os.path.join(self.tmp, "resume-root")
        d = os.path.join(top, "-home-sample-resume")
        hist = [make_fixtures.asst("r%d" % i, i, "claude-opus-5-5", read=290000 + i, write=1000) for i in range(3)]
        make_fixtures.write(os.path.join(d, "old.jsonl"), hist)
        make_fixtures.write(os.path.join(d, "new.jsonl"), hist + [make_fixtures.asst("r9", 240, "claude-opus-5-5", write=301000)])
        os.utime(os.path.join(d, "old.jsonl"), (1790000000, 1790000000))
        os.utime(os.path.join(d, "new.jsonl"), (1790000500, 1790000500))
        rep = meter.build_report(root=top, prices=PRICES, cfg=self.cfg)
        self.assertEqual(rep["totals"]["all"]["calls"], 4)
        self.assertEqual(rep["totals"]["cold"]["calls"], 1)
        self.assertEqual(list(rep["totals"]["cold_by"]), ["break longer than the cache lifetime"])

    def test_streamed_reply_split_across_two_reads(self):
        p = os.path.join(self.tmp, "split.jsonl")
        part = make_fixtures.asst("m1", 0, "claude-opus-5-5", out=10, write=1000)
        full = make_fixtures.asst("m1", 0, "claude-opus-5-5", out=20000, write=1000)
        make_fixtures.write(p, [part])
        first = meter.chat_totals(p, PRICES, self.cfg)["usd"]
        with open(p, "a") as f:
            f.write(json.dumps(full) + "\n")
        st = meter.chat_totals(p, PRICES, self.cfg)
        self.assertLess(first, st["usd"])
        self.assertAlmostEqual(st["usd"], 20000 * 20e-6 + 1000 * 8e-6)
        self.assertEqual(st["calls"], 1)

    def test_setup_keeps_own_prices(self):
        st = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(st)
        own = _load(os.path.join(REPO, "prices.json"))
        own["models"]["opus-5-5"] = [1, 1, 1, 1, 1]
        _dump(own, os.path.join(st, "prices.json"))
        subprocess.run([sys.executable, "-I", SCRIPT, "setup"], capture_output=True, env=self.env(), timeout=30)
        self.assertEqual(_load(os.path.join(st, "prices.json"))["models"]["opus-5-5"], [1, 1, 1, 1, 1])
        self.assertEqual(meter.load_prices()["models"]["opus-5-5"], [1, 1, 1, 1, 1])

    def test_apply_keeps_symlink_mode_text_and_first_backup(self):
        real = os.path.join(self.tmp, "dotfiles", "settings.json")
        os.makedirs(os.path.dirname(real))
        with open(real, "w", encoding="utf-8") as f:
            f.write('{"note": "caf\u00e9 \u00e9t\u00e9"}')
        os.chmod(real, 0o600)
        link = os.path.join(self.cfgdir, "settings.json")
        os.symlink(real, link)
        run = lambda *a: subprocess.run([sys.executable, "-I", SCRIPT, "setup"] + list(a), capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(run("--apply").returncode, 0)
        self.assertTrue(os.path.islink(link))
        if os.name == "nt":  # Windows keeps only a read only flag, and the file stays writable
            self.assertTrue(os.access(real, os.W_OK))
        else:
            self.assertEqual(os.stat(real).st_mode & 0o777, 0o600)
        text =_text(real, encoding="utf-8")
        self.assertIn("caf\u00e9", text)
        self.assertIn("statusLine", text)
        cur = _load(real, encoding="utf-8")
        cur["statusLine"] = {"type": "command", "command": "my-own-line"}  # someone else's line, replaced on --force
        with open(real, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
        self.assertEqual(run("--apply").returncode, 1)
        run("--apply", "--force")
        backups = sorted(f for f in os.listdir(self.cfgdir) if ".bak-chat-cost-meter" in f)
        self.assertEqual(len(backups), 2)
        self.assertNotIn("statusLine",_text(os.path.join(self.cfgdir, "settings.json.bak-chat-cost-meter")))

    def test_redacted_json_has_no_paths_or_ids(self):
        p = subprocess.run([sys.executable, "-I", SCRIPT, "report", "--json", "--redact"], capture_output=True, text=True, env=self.env(), timeout=30)
        for secret in ("webshop", "aaaa-1111", "home-sample", "checkout", self.root):
            self.assertNotIn(secret, p.stdout)

    def test_bad_config_and_options(self):
        st = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(st)
        _dump({"cold_min_write_tokens": "50k", "big_chat_tokens": "lots", "cache_ttl_minutes": "x"}, os.path.join(st, "config.json"))
        cfg = meter.load_config()
        self.assertEqual(cfg["cold_min_write_tokens"], 50000)
        self.assertEqual(cfg["big_chat_tokens"], 200000)
        self.assertIsNone(cfg["cache_ttl_minutes"])
        for opt in (["--days", "x"], ["--top", "x"], ["--threshold", "big"]):
            p = subprocess.run([sys.executable, "-I", SCRIPT, "report"] + opt, capture_output=True, text=True, env=self.env(), timeout=30)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "report", "--threshold", "1.5m", "--json"], capture_output=True, text=True, env=self.env(), timeout=30)
        self.assertEqual(json.loads(p.stdout)["big"], 1500000)

    def test_non_ascii_on_a_narrow_console(self):
        d = os.path.join(self.root, "-home-sample-intl")
        make_fixtures.write(os.path.join(d, "x.jsonl"), [{"type": "custom-title", "customTitle": "Caf\u00e9 \u2014 \U0001F600"},
                                                         make_fixtures.asst("i1", 0, "claude-opus-5-5", out=10)])
        env = self.env()
        env["PYTHONIOENCODING"] = "cp1252"
        p = subprocess.run([sys.executable, SCRIPT, "report"], capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Caf\u00e9".encode("utf-8"), p.stdout)

    def test_handover_masks_secrets(self):
        cmds = ['curl -H "Authorization: Bearer abcdefghijklmnop123" https://api.example.com',
                "API_KEY=supersecretvalue123 node run.js", "mysql --password=hunter2hunter2 db",
                "git clone https://user:pa55word@example.com/r.git", "echo sk-ant-abcdefghijklmnopqrstuv"]
        for c in cmds:
            m = meter.mask_secrets(c)
            for secret in ("abcdefghijklmnop123", "supersecretvalue123", "hunter2hunter2", "pa55word", "sk-ant-abcdefghijklmnopqrstuv"):
                self.assertNotIn(secret, m, m)
        self.assertEqual(meter.mask_secrets("npm test -- cart"), "npm test -- cart")



class TestRound2(Sandbox):
    """Added 6 Dec 2026: the handover saving, file order by content, and the first run summary."""

    def test_handover_saving(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        a = [c for c in rep["chats"] if c["id"] == "aaaa-1111"][0]
        # base is the first request (40,005 tokens). Request 3 passes 200k at 250,005 tokens: the warning shows.
        # Request 4 (252,005 tokens, a fable 1 hour write) would have run in a fresh chat carrying
        # 250,005 - 40,005 - 5,000 = 205,000 fewer tokens. Request 5 is back under 200k.
        # The fresh chat would first write its start (40,005 + 5,000 tokens) to a 1 hour cache instead of reading it.
        want = 252000 * 16e-6 * 205000 / 252005 - 45005 * (16 - 0.2) * 1e-6
        self.assertAlmostEqual(a["saved"], want, places=6)
        self.assertAlmostEqual(rep["totals"]["saved"], want, places=6)
        self.assertIn("over when it first passed 200k", meter.report_text(rep))

    def test_saving_is_zero_for_small_chats_and_never_above_context_cost(self):
        rep = meter.build_report(self.root, PRICES, dict(self.cfg, big_chat_tokens=10 ** 9))
        self.assertEqual(rep["totals"]["saved"], 0.0)
        rep = meter.build_report(self.root, PRICES, dict(self.cfg, big_chat_tokens=1000))
        t = rep["totals"]
        self.assertLessEqual(t["saved"], t["all"]["read"] + t["all"]["write"])
        self.assertTrue(all("saved" in c for c in rep["chats"]))

    def test_plain_copy_with_same_mtime_credited_to_original(self):
        shop = os.path.dirname(self.a)
        copy = os.path.join(shop, "0000-resumed.jsonl")  # sorts before the original by name
        with open(self.a, encoding="utf-8") as f:
            body = f.read()
        extra = make_fixtures.asst("msg_new", 300, "claude-opus-5-5", inp=5, out=100, read=1000, write=0)
        with open(copy, "w", encoding="utf-8") as f:
            f.write(body + json.dumps(extra) + "\n")
        st = os.stat(self.a)
        os.utime(copy, (st.st_atime, st.st_mtime))
        rep = meter.build_report(self.root, PRICES, self.cfg)
        by = {c["id"]: c for c in rep["chats"]}
        self.assertAlmostEqual(by["0000-resumed"]["own"]["usd"], 5 * 4e-6 + 100 * 20e-6 + 1000 * 0.2e-6, places=9)
        self.assertGreater(by["aaaa-1111"]["own"]["usd"], A1 + A2 + A3)

    def test_summary_first_run(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        out = meter.report_summary(rep)
        self.assertIn("Cold rereads:", out)
        self.assertIn("would have saved roughly", out)
        self.assertIn("Costliest:", out)
        self.assertIn("Try: ", out)
        self.assertIn("Prices read 2026-12-06", out)
        empty = os.path.join(self.tmp, "none")
        os.makedirs(empty)
        out = meter.report_summary(meter.build_report(empty, PRICES, self.cfg))
        self.assertIn("No chats with usage found yet", out)
        r = subprocess.run([sys.executable, "-I", SCRIPT, "report", "--summary"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Costliest:", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state")))  # the summary writes nothing


def _line(**kw):
    """One invented assistant log line."""
    from make_fixtures import asst
    return json.dumps(asst(**kw))


class TestRound3(Sandbox):
    """Added 6 Dec 2026 (round 3): a stranger's machine. Chunked reads, unknown models, the price table,
    other systems' paths, odd log lines, time zones, the first screen of the report and the handover fallback."""

    def write_log(self, path, lines):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for x in lines:
                f.write((x if isinstance(x, str) else json.dumps(x)) + "\n")
        return path

    def big_log(self, n=3000):
        p = os.path.join(self.tmp, "big", "-home-sample-big", "big-1.jsonl")
        lines = []
        for i in range(n):
            lines.append(_line(mid="m%d" % i, minute=i, model="claude-opus-5-5", inp=3, out=200, read=1000 + i * 50, write=500))
            lines.append(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x" * 3000}]}}))
        return self.write_log(p, lines)

    # ---- the status line on a very large chat

    def test_chunked_read_matches_one_read(self):
        p = self.big_log()
        whole = meter.parse_file(p)
        recs, start, rounds = [], 0, 0
        while True:
            r = meter.parse_file(p, start=start, limit=50000)
            recs += r["recs"]
            start = r["end"]
            rounds += 1
            if not r["more"]:
                break
        self.assertGreater(rounds, 50)
        self.assertEqual([x["id"] for x in recs], [x["id"] for x in whole["recs"]])
        self.assertEqual(start, os.path.getsize(p))

    def test_cancelled_first_read_still_moves_on(self):
        """Claude Code cancels a status line still running when the next refresh comes. Each chunk is saved,
        so a run stopped half way leaves an offset, and the next run finishes with the right totals."""
        p = self.big_log()
        expected = meter.chat_totals(p, PRICES, self.cfg)["usd"]
        shutil.rmtree(os.environ["CHAT_COST_METER_HOME"])
        old_chunk, old_parse = meter.CHUNK_BYTES, meter.parse_file
        calls = []

        def stop_after_two(*a, **k):
            if len(calls) >= 2:
                raise KeyboardInterrupt("cancelled")
            calls.append(1)
            return old_parse(*a, **k)
        meter.CHUNK_BYTES = 200000
        meter.parse_file = stop_after_two
        try:
            with self.assertRaises(KeyboardInterrupt):
                meter.chat_totals(p, PRICES, self.cfg)
        finally:
            meter.parse_file = old_parse
        try:
            st = _load(meter._cache_file(p))
            self.assertGreater(st["offset"], 0)
            self.assertLess(st["offset"], os.path.getsize(p))
            done = meter.chat_totals(p, PRICES, self.cfg)
        finally:
            meter.CHUNK_BYTES = old_chunk
        self.assertAlmostEqual(done["usd"], expected, places=6)
        self.assertEqual(done["offset"], os.path.getsize(p))

    def test_status_line_fast_on_big_chat(self):
        p = self.big_log(6000)
        inp = json.dumps({"transcript_path": p, "model": {"id": "claude-opus-5-5"}})
        subprocess.run([sys.executable, "-I", SCRIPT, "statusline"], input=inp, capture_output=True, text=True, env=self.env(), timeout=60)
        t0 = time.time()
        r = subprocess.run([sys.executable, "-I", SCRIPT, "statusline"], input=inp, capture_output=True, text=True, env=self.env(), timeout=60)
        warm = time.time() - t0
        self.assertIn("tokens", r.stdout)
        self.assertLess(warm, 1.0)  # a refresh with nothing new reads only the cache file

    # ---- unknown models

    def test_unknown_model_status_line_says_so(self):
        p = self.write_log(os.path.join(self.root, "-home-sample-x", "unk-1.jsonl"),
                           [_line(mid="u1", minute=0, model="claude-nova-9", inp=10, out=10, write=30000)])
        out = meter.statusline({"transcript_path": p, "model": {"id": "claude-nova-9"}}, PRICES, self.cfg, now=meter.parse_ts("2026-11-02T09:01:00Z"))
        self.assertIn("no price for nova-9", out)
        self.assertIn("chat 30k tokens", out)
        # the model from Claude Code is known, but the log holds an unknown one: still said, never a silent zero
        out = meter.statusline({"transcript_path": p}, PRICES, self.cfg, now=meter.parse_ts("2026-11-02T09:01:00Z"))
        self.assertIn("no price for nova-9", out)

    def test_report_with_only_unknown_models(self):
        root = os.path.join(self.tmp, "only-unknown")
        self.write_log(os.path.join(root, "-home-sample-x", "unk-1.jsonl"),
                       [_line(mid="u1", minute=0, model="claude-nova-9", inp=10, out=10, write=30000)])
        rep = meter.build_report(root, PRICES, self.cfg)
        txt = meter.report_text(rep)
        self.assertIn("only on models the price table does not know", txt)
        self.assertIn("nova-9 (1 request, 30k tokens)", txt)
        self.assertNotIn("No chats with usage found", txt)
        self.assertIn("price table does not know", meter.report_summary(rep))
        self.assertIn("nova-9", meter.report_html(rep))

    # ---- the price table

    def test_user_prices_add_one_row(self):
        home = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "prices.json"), "w") as f:
            json.dump({"read": "2027-01-10", "models": {
                "nova-9": {"input": 1, "output": 2, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1},
                "claude-opus-5-5": [1, 1, 1, 1, 1],
                "broken-1": [1, 2]}}, f)
        p = meter.load_prices(None)
        self.assertEqual(p["models"]["nova-9"], [1, 2, 1.25, 2, 0.1])
        self.assertEqual(p["models"]["opus-5-5"], [1, 1, 1, 1, 1])  # the user's row wins, by model name
        self.assertIn("sonnet-5-5", p["models"])  # the shipped rows stay
        self.assertNotIn("broken-1", p["models"])
        self.assertEqual(p["read"], "2026-12-06")  # the shipped table keeps its own date, for the age check
        self.assertEqual(p["user_read"], "2027-01-10")
        self.assertTrue(any("broken-1" in n for n in p["notes_out"]))
        r = subprocess.run([sys.executable, "-I", SCRIPT, "prices"], capture_output=True, text=True, env=self.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Prices read 2026-12-06", r.stdout)
        self.assertIn("your own rows 2027-01-10", r.stdout)
        self.assertIn("nova-9: 1, 2, 1.25, 2, 0.1", r.stdout)

    def test_old_price_table_is_flagged(self):
        rep = meter.build_report(self.root, PRICES, self.cfg, now=meter.parse_ts("2027-12-01T00:00:00Z"))
        self.assertIn("days old", meter.report_text(rep))
        rep = meter.build_report(self.root, PRICES, self.cfg, now=meter.parse_ts("2026-12-10T00:00:00Z"))
        self.assertNotIn("days old", meter.report_text(rep))

    # ---- paths from other systems

    def test_project_names_from_any_system(self):
        self.assertEqual(meter.project_name("C:\\Users\\sam\\shop", "C--Users-sam-shop"), "shop")
        self.assertEqual(meter.project_name("C:\\Users\\sam\\shop\\", ""), "shop")
        self.assertEqual(meter.project_name("/home/sam/shop/", ""), "shop")
        self.assertEqual(meter.project_name("\\\\server\\share\\proj", ""), "proj")
        self.assertEqual(meter.project_name("", "-home-sam-shop"), "shop")

    def test_long_folder_name_found_by_cwd(self):
        """Claude Code cuts folder names over 200 characters and adds a hash, so the encoded name does not match;
        the handover then finds the chat by the folder written inside the log."""
        cwd = "/home/sample/" + "very-long-folder-name-" * 12
        d = os.path.join(self.root, meter.encode_cwd(cwd)[:200] + "-1a2b3c")
        p = self.write_log(os.path.join(d, "long-1.jsonl"), [_line(mid="l1", minute=0, model="claude-opus-5-5", inp=5, cwd=cwd)])
        self.assertEqual(meter.find_transcript(cwd=cwd, root=self.root), p)

    # ---- odd log lines

    def test_lines_with_missing_or_odd_fields(self):
        base = json.loads(_line(mid="ok1", minute=0, model="claude-opus-5-5", inp=10, out=10))
        no_ts = dict(base, timestamp=None)
        no_ts["message"] = dict(base["message"], id="nots")
        odd = json.loads(_line(mid="odd1", minute=1, model="claude-opus-5-5"))
        odd["message"]["usage"] = {"input_tokens": None, "output_tokens": "12", "cache_read_input_tokens": "x",
                                   "cache_creation_input_tokens": -5, "cache_creation": "nope", "iterations": "nope"}
        no_model = json.loads(_line(mid="nm1", minute=2, model="x"))
        del no_model["message"]["model"]
        no_usage = json.loads(_line(mid="nu1", minute=3, model="claude-opus-5-5"))
        del no_usage["message"]["usage"]
        no_id = json.loads(_line(mid="x", minute=4, model="claude-opus-5-5"))
        for k in ("uuid",):
            no_id.pop(k)
        no_id["message"].pop("id")
        msg_str = {"type": "assistant", "message": "just text", "usage": {}}
        p = self.write_log(os.path.join(self.root, "-home-sample-odd", "odd-1.jsonl"),
                           [base, no_ts, odd, no_model, no_usage, no_id, msg_str, [1, 2], "null", '{"type": "assistant"'])
        r = meter.parse_file(p)
        self.assertEqual(sorted(x["id"] for x in r["recs"]), ["nots", "odd1", "ok1"])
        odd_rec = [x for x in r["recs"] if x["id"] == "odd1"][0]
        self.assertEqual(odd_rec["out"], 12)
        rep = meter.build_report(self.root, PRICES, self.cfg)
        self.assertIsInstance(meter.report_text(rep), str)
        self.assertIsInstance(meter.report_html(rep), str)
        st = meter.statusline({"transcript_path": p}, PRICES, self.cfg)
        self.assertIsInstance(st, str)
        # --days leaves out requests with no time, instead of counting them as recent
        rep = meter.build_report(os.path.join(self.root), PRICES, self.cfg, since=meter.parse_ts("2026-11-01T00:00:00Z"))
        ids = [c["id"] for c in rep["chats"]]
        self.assertIn("odd-1", ids)
        odd_chat = [c for c in rep["chats"] if c["id"] == "odd-1"][0]
        self.assertEqual(odd_chat["own"]["calls"], 2)  # ok1 and odd1, not the request with no time

    # ---- clocks and time zones

    def test_time_zone_offsets_and_clock_skew(self):
        self.assertEqual(meter.parse_ts("2026-11-02T09:00:00+05:30"), meter.parse_ts("2026-11-02T03:30:00Z"))
        self.assertEqual(meter.parse_ts("2026-11-02T09:00:00-0800"), meter.parse_ts("2026-11-02T17:00:00Z"))
        self.assertEqual(meter.parse_ts("2026-11-02T09:00:00"), meter.parse_ts("2026-11-02T09:00:00Z"))
        self.assertEqual(meter.parse_ts("2026-13-45T99:00:00Z"), 0.0)
        # a reply logged in the future (a clock that ran ahead) must not show a negative idle time or a cold warning
        now = meter.parse_ts("2026-11-02T10:00:00Z")
        out = meter.statusline({"transcript_path": self.a, "model": {"id": "claude-opus-5-5"}}, PRICES, self.cfg, now=now)
        self.assertNotIn("idle", out)
        self.assertNotIn("cold:", out)

    @unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is not on Windows")
    def test_report_days_follow_local_time_zone(self):
        old = os.environ.get("TZ")
        try:
            days = {}
            for tz in ("UTC", "Pacific/Kiritimati", "America/Los_Angeles"):
                os.environ["TZ"] = tz
                time.tzset()
                rep = meter.build_report(self.root, PRICES, self.cfg)
                days[tz] = sorted(rep["totals"]["days"])
                self.assertAlmostEqual(sum(rep["totals"]["days"].values()), rep["totals"]["all"]["usd"], places=6)
            self.assertEqual(days["UTC"], ["2026-11-02"])
            self.assertEqual(days["Pacific/Kiritimati"][0], "2026-11-02")  # 09:00 UTC is 23:00 there
            self.assertIn("2026-11-03", days["Pacific/Kiritimati"])
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    # ---- the first screen and the actions

    def test_actions_follow_the_cause_mix(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        acts = rep["actions"]
        self.assertEqual(len(acts), 2)
        self.assertTrue(acts[0].startswith("Pick the model"))  # the switch cost most in the sample
        rep["totals"]["cold_by"]["break longer than the cache lifetime"]["usd"] = 100.0
        self.assertTrue(meter.pick_actions(rep)[0].startswith("Do not come back to a big chat"))
        small = meter.build_report(os.path.join(self.root, "-home-sample-notes", ".."), PRICES, dict(self.cfg, big_chat_tokens=10 ** 9))
        for k in ("cold_by",):
            small["totals"][k] = {}
        small["totals"]["saved"] = 0
        small["totals"]["helpers"]["usd"] = 0
        self.assertTrue(meter.pick_actions(small)[0].startswith("Nothing stands out"))

    def test_redacted_report_keeps_actions_and_hides_names(self):
        rep = meter.redact(meter.build_report(self.root, PRICES, self.cfg))
        txt = meter.report_text(rep)
        self.assertNotIn("Sample:", txt)
        self.assertNotIn("webshop", txt)
        self.assertIn("What to do", txt)

    # ---- setup copy and handover fallback

    def test_old_setup_copy_is_flagged(self):
        home = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "meter.py"), "w") as f:
            f.write('VERSION = "0.1.0"\n')
        rep = meter.build_report(self.root, PRICES, self.cfg)
        self.assertEqual(rep["stale_copy"], "0.1.0")
        self.assertIn("run /chat-cost-meter:setup again".lower(), meter.report_text(rep).lower())
        with open(os.path.join(home, "meter.py"), "w") as f:
            f.write('VERSION = "%s"\n' % meter.VERSION)
        self.assertIsNone(meter.stale_copy())

    def test_setup_again_after_an_update(self):
        settings = os.path.join(self.cfgdir, "settings.json")
        with open(settings, "w") as f:
            json.dump({"model": "opus"}, f)
        r1 = subprocess.run([sys.executable, "-I", SCRIPT, "setup", "--apply"], capture_output=True, text=True, env=self.env())
        self.assertEqual(r1.returncode, 0, r1.stdout)
        r2 = subprocess.run([sys.executable, "-I", SCRIPT, "setup", "--apply"], capture_output=True, text=True, env=self.env())
        self.assertEqual(r2.returncode, 0, r2.stdout)
        self.assertIn("Already set up", r2.stdout)
        self.assertEqual(_load(settings)["model"], "opus")

    def test_handover_without_a_log_still_names_a_path(self):
        r = subprocess.run([sys.executable, "-I", SCRIPT, "handover", "--session", "${CLAUDE_SESSION_ID}", "--cwd", "/no/such/folder"],
                           capture_output=True, text=True, env=dict(self.env(), CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "empty")))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Could not find this chat's log", r.stdout)
        self.assertIn("Save the brief to: ", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(os.environ["CHAT_COST_METER_HOME"], "handovers")))

    def test_redacted_output_has_no_home_paths(self):
        """--redact is for sharing: no folder of the user's may show, also in the price notes."""
        home = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "prices.json"), "w") as f:
            f.write("{broken")
        prices = meter.load_prices(None)
        self.assertTrue(prices["notes_out"])
        rep = meter.redact(meter.build_report(self.root, prices, self.cfg))
        for out in (meter.report_text(rep), meter.report_html(rep), json.dumps(rep, default=str), meter.report_summary(rep)):
            self.assertNotIn(self.tmp, out)
            self.assertNotIn(os.path.realpath(self.tmp), out)
        self.assertIn("model 1 (1 request", meter.report_text(rep))  # unpriced model names are hidden too
        self.assertIn("your prices.json", meter.report_text(rep))
        r = subprocess.run([sys.executable, "-I", SCRIPT, "report", "--redact", "--json"], capture_output=True, text=True, env=self.env())
        self.assertNotIn(self.tmp, r.stdout)

    def test_tilde_hides_the_home_folder(self):
        home = os.path.expanduser("~")
        self.assertEqual(meter.tilde(os.path.join(home, ".claude", "x.json")), os.path.join("~", ".claude", "x.json"))
        self.assertEqual(meter.tilde("/elsewhere/x.json"), "/elsewhere/x.json")

    def test_unknown_model_only_in_a_helper(self):
        main = self.write_log(os.path.join(self.root, "-home-sample-h", "hh-1.jsonl"),
                              [_line(mid="h1", minute=0, model="claude-opus-5-5", inp=10, out=10, write=1000)])
        self.write_log(os.path.join(self.root, "-home-sample-h", "hh-1", "subagents", "agent-1.jsonl"),
                       [_line(mid="h2", minute=1, model="claude-nova-9", inp=10, out=10, write=1000)])
        out = meter.statusline({"transcript_path": main, "model": {"id": "claude-opus-5-5"}}, PRICES, self.cfg,
                               now=meter.parse_ts("2026-11-02T09:02:00Z"))
        self.assertIn("no price for nova-9", out)
        self.assertNotIn("?", out)

    @unittest.skipIf(os.name == "nt", "a sparse 300 MB file is not cheap on Windows")
    def test_size_notice_only_for_big_histories(self):
        import io
        old_err = sys.stderr
        sys.stderr = io.StringIO()
        try:
            meter._say_size(self.root)
            self.assertEqual(sys.stderr.getvalue(), "")  # a few KB: no notice
            big = os.path.join(self.tmp, "bighist", "-home-sample-b")
            os.makedirs(big)
            with open(os.path.join(big, "b-1.jsonl"), "wb") as f:
                f.truncate(301 * 1024 * 1024)  # a sparse file: no real disk used
            meter._say_size(os.path.dirname(big))
            self.assertIn("Reading 1 log file (0.3 GB)", sys.stderr.getvalue())
        finally:
            sys.stderr = old_err

    def test_html_has_the_actions(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        page = meter.report_html(rep)
        self.assertIn("<h2>What to do</h2>", page)
        self.assertIn("Pick the model when you start a chat", page)
        self.assertLess(page.index("What to do"), page.index("Costliest chats"))
        self.assertIn("read 2026-12-06", page)

    def test_handover_action_does_not_read_as_the_saving(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        s = [a for a in rep["actions"] if a.startswith("Hand a chat over")][0]
        self.assertIn("saves far less than that: roughly %s" % meter.money(rep["totals"]["saved"]), s)


class _LoopHelpers:
    """Builders for invented logs with tool calls, results and turns by the person."""

    def setUp(self):
        super().setUp()
        self.n = 0

    def call(self, minute, name, inp, mid=None, extra_calls=()):
        """One reply that makes one tool call (or several at once with extra_calls)."""
        from make_fixtures import asst
        self.n += 1
        mid = mid or "r%d" % self.n
        blocks = [{"type": "tool_use", "id": "tu-%s-0" % mid, "name": name, "input": inp}]
        for k, (n2, i2) in enumerate(extra_calls, 1):
            blocks.append({"type": "tool_use", "id": "tu-%s-%d" % (mid, k), "name": n2, "input": i2})
        return asst(mid=mid, minute=minute, model="claude-opus-5-5", inp=5, out=100, read=50000, write=500, content=blocks), mid

    def result(self, minute, mid, error=None, k=0):
        return {"type": "user", "timestamp": "2026-11-02T%02d:%02d:30.000Z" % (9 + minute // 60, minute % 60),
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu-%s-%d" % (mid, k),
                                                         "content": error or "ok", "is_error": bool(error)}]}}

    def human(self, minute, text="Sample: please go on"):
        return {"type": "user", "timestamp": "2026-11-02T%02d:%02d:10.000Z" % (9 + minute // 60, minute % 60),
                "message": {"role": "user", "content": text}}

    def log(self, name, lines, helper_of=None):
        d = os.path.join(self.tmp, "lp", "-home-sample-loops")
        p = os.path.join(d, helper_of, "subagents", name) if helper_of else os.path.join(d, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            for x in lines:
                f.write(json.dumps(x, separators=(",", ":")) + "\n")  # compact, as Claude Code writes it
        return os.path.dirname(d)

    def error_loop(self, times, start=1, err="Error: Sample build failed at line 12"):
        lines = []
        for i in range(times):
            a, mid = self.call(start + i, "Bash", {"command": "make sample-%d" % i})
            lines += [a, self.result(start + i, mid, err)]
        return lines

    def build(self, root, **kw):
        return meter.build_report(root, PRICES, self.cfg, **kw)


class TestLoops(_LoopHelpers, Sandbox):
    """Added 6 Dec 2026 (round 4): the loop finder. Every log here is invented."""

    def test_same_error_from_separate_replies_is_a_loop(self):
        root = self.log("l1.jsonl", [self.human(0)] + self.error_loop(5))
        lo = self.build(root)["loops"]
        self.assertEqual(lo["count"], 1)
        lp = lo["weeks"][0]["loops"][0]
        self.assertEqual((lp["kind"], lp["count"], lp["requests"]), ("same error", 5, 5))
        self.assertIn("Sample build failed", lp["what"])
        one = 5 * 4e-6 + 100 * 20e-6 + 50000 * 0.2e-6 + 500 * 8e-6
        self.assertAlmostEqual(lp["usd"], 5 * one, places=6)  # priced as the five replies that failed
        self.assertEqual(lp["week"], "2026-11-02")

    def test_four_errors_are_not_a_loop(self):
        root = self.log("l2.jsonl", [self.human(0)] + self.error_loop(4))
        self.assertEqual(self.build(root)["loops"]["count"], 0)

    def test_parallel_calls_in_one_reply_are_not_a_loop(self):
        extra = [("Write", {"file_path": "/sample/f%d.txt" % k}) for k in range(1, 8)]
        a, mid = self.call(1, "Write", {"file_path": "/sample/f0.txt"}, extra_calls=extra)
        lines = [self.human(0), a] + [self.result(1, mid, "File has not been read yet.", k) for k in range(8)]
        self.assertEqual(self.build(self.log("l3.jsonl", lines))["loops"]["count"], 0)

    def test_a_turn_by_the_person_breaks_the_stretch(self):
        lines = [self.human(0)] + self.error_loop(3) + [self.human(10)] + self.error_loop(3, start=11)
        self.assertEqual(self.build(self.log("l4.jsonl", lines))["loops"]["count"], 0)

    def test_same_call_in_consecutive_replies(self):
        lines = [self.human(0)]
        for i in range(5):
            a, mid = self.call(1 + i, "Write", {"file_path": "/sample/config.txt", "content": "same"})
            lines += [a, self.result(1 + i, mid)]
        lo = self.build(self.log("l5.jsonl", lines))["loops"]
        self.assertEqual(lo["count"], 1)
        lp = lo["weeks"][0]["loops"][0]
        self.assertEqual((lp["kind"], lp["count"]), ("same call in a row", 5))
        self.assertIn("/sample/config.txt", lp["what"])  # round 6: only the same change counts, looking again does not
        # with something else in between, the same five calls are ordinary work
        lines = [self.human(0)]
        for i in range(5):
            a, mid = self.call(1 + 2 * i, "Write", {"file_path": "/sample/config.txt", "content": "same"})
            b, mid2 = self.call(2 + 2 * i, "Bash", {"command": "make sample-%d" % i})
            lines += [a, self.result(1 + 2 * i, mid), b, self.result(2 + 2 * i, mid2)]
        shutil.rmtree(os.path.join(self.tmp, "lp"))
        self.assertEqual(self.build(self.log("l5b.jsonl", lines))["loops"]["count"], 0)

    def test_same_failing_call(self):
        lines = [self.human(0)]
        for i in range(4):
            a, mid = self.call(1 + i, "WebFetch", {"url": "https://example.com/sample"})
            b, mid2 = self.call(1 + i, "Read", {"file_path": "/sample/notes-%d.md" % i})  # differs, keeps it from being "in a row"
            lines += [a, self.result(1 + i, mid, "fetch failed: timeout"), b, self.result(1 + i, mid2)]  # same error each time
        lo = self.build(self.log("l6.jsonl", lines))["loops"]
        self.assertEqual(lo["count"], 1)
        self.assertEqual(lo["weeks"][0]["loops"][0]["kind"], "same failing call")

    def test_long_run_in_main_chat_only(self):
        lines = [self.human(0)]
        for i in range(300):
            a, mid = self.call(1 + i // 10, "Read", {"file_path": "/sample/f%d.py" % i})
            lines += [a, self.result(1 + i // 10, mid)]
        root = self.log("l7.jsonl", lines)
        lo = self.build(root)["loops"]
        self.assertEqual((lo["count"], lo["long_count"]), (0, 1))
        self.assertIn("300 tool calls with no turn from you", lo["weeks"][0]["loops"][0]["what"])
        # the same run in a helper agent is how helpers work: not flagged
        shutil.rmtree(os.path.join(self.tmp, "lp"))
        root = self.log("agent-1.jsonl", lines, helper_of="l8")
        self.log("l8.jsonl", [self.human(0)])
        self.assertEqual(self.build(root)["loops"]["long_count"], 0)

    def test_loop_in_a_helper_agent(self):
        root = self.log("agent-1.jsonl", self.error_loop(5), helper_of="l9")
        self.log("l9.jsonl", [self.human(0)])
        lo = self.build(root)["loops"]
        self.assertEqual(lo["count"], 1)
        self.assertTrue(lo["weeks"][0]["loops"][0]["helper"])
        self.assertIn("(helper agent)", meter.report_text(self.build(root)))

    def test_copied_history_and_days_window(self):
        lines = [self.human(0)] + self.error_loop(5)
        root = self.log("l10.jsonl", lines)
        self.log("l11.jsonl", lines + [self.human(30, "Sample: resumed")])  # a resumed copy of the same chat
        self.assertEqual(self.build(root)["loops"]["count"], 1)
        rep = self.build(root, since=meter.parse_ts("2026-11-03T00:00:00Z"))
        self.assertEqual(rep["loops"]["count"], 0)

    def test_report_text_first_screen_and_detail(self):
        root = self.log("l12.jsonl", [self.human(0)] + self.error_loop(6, err="Error: Sample token sk-abcdefghijklmnopqrstu failed"))
        rep = self.build(root)
        txt = meter.report_text(rep, top=5)
        first = txt.split("More detail")[0]
        self.assertIn("Loops (experimental): 1 time the agent repeated the same error or step", first)
        self.assertLess(first.index("Cold rereads:"), first.index("Loops (experimental):"))
        self.assertLess(first.index("Loops (experimental):"), first.index("What to do"))
        self.assertIn("When the agent repeats the same error or step", first)
        self.assertIn("Loops, experimental (the top 3 a week", txt)
        self.assertIn("Week of 02 Nov 2026", txt)
        self.assertNotIn("sk-abcdefghijklmnopqrstu", txt)  # secrets in errors are masked
        self.assertIn("<h2>Loops (experimental)</h2>", meter.report_html(rep))
        # the fixtures of the other tests have no loops: one quiet line, no detail section
        txt = meter.report_text(meter.build_report(self.root, PRICES, self.cfg))
        self.assertIn("Loops (experimental): none found", txt)
        self.assertNotIn("Loops, experimental (the top", txt)

    def test_redacted_loops_hide_what_repeated(self):
        root = self.log("l13.jsonl", [self.human(0)] + self.error_loop(5, err="Error: /home/sample/secret-project failed"))
        rep = meter.redact(self.build(root))
        txt = meter.report_text(rep) + json.dumps(rep, default=str) + meter.report_html(rep)
        self.assertNotIn("secret-project", txt)
        self.assertNotIn("Sample: please go on", txt)
        self.assertIn("details hidden", txt)
        self.assertIn("Chat 1", txt)

    def test_detail_lists_loops_before_long_runs(self):
        lines = [self.human(0)]
        for i in range(300):
            a, mid = self.call(1 + i // 10, "Read", {"file_path": "/sample/f%d.py" % i})
            lines += [a, self.result(1 + i // 10, mid)]
        lines += [self.human(40)] + self.error_loop(5, start=41)
        txt = meter.report_text(self.build(self.log("l15.jsonl", lines)))
        detail = txt.split("Loops, experimental (the top")[1]
        self.assertIn("1 long run of 300 or more tool calls with no turn from you; the longest 300 calls", detail)
        self.assertLess(detail.index("the same error"), detail.index("1 long run"))
        red = meter.report_text(meter.redact(self.build(os.path.dirname(os.path.join(self.tmp, "lp", "x")))))
        self.assertIn("the same error (details hidden): 5 times", red)

    def test_first_screen_fits_one_screen(self):
        root = self.log("l14.jsonl", [self.human(0)] + self.error_loop(5))
        for r in (self.root, root):
            first = meter.report_text(meter.build_report(r, PRICES, self.cfg)).split("More detail")[0]
            self.assertLessEqual(len(first.splitlines()), 30)
            self.assertTrue(all(len(x) < 300 for x in first.splitlines()))


class TestUninstall(Sandbox):
    """Added 6 Dec 2026 (round 4): uninstall leaves nothing of the meter's behind."""

    def cli(self, *a):
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(a), capture_output=True, text=True, env=self.env(), timeout=60)

    def settings(self):
        return os.path.join(self.cfgdir, "settings.json")

    def test_dry_run_then_apply_leaves_nothing(self):
        with open(self.settings(), "w") as f:
            json.dump({"model": "opus", "theme": "dark"}, f)
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        self.cli("report", "--html", "auto")
        os.makedirs(os.path.join(os.environ["CHAT_COST_METER_HOME"], "handovers"), exist_ok=True)
        open(os.path.join(os.environ["CHAT_COST_METER_HOME"], "handovers", "2026-11-02-0900-sample.md"), "w").close()
        dry = self.cli("uninstall")
        self.assertEqual(dry.returncode, 0)
        self.assertIn("Uninstall would:", dry.stdout)
        self.assertIn("1 handover brief", dry.stdout)
        self.assertTrue(os.path.isdir(os.environ["CHAT_COST_METER_HOME"]))  # a dry run changes nothing
        self.assertIn("statusLine",_text(self.settings()))
        done = self.cli("uninstall", "--apply")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(_load(self.settings()), {"model": "opus", "theme": "dark"})
        self.assertFalse(os.path.exists(os.environ["CHAT_COST_METER_HOME"]))
        self.assertEqual([f for f in os.listdir(self.cfgdir) if "chat-cost-meter" in f], [])
        self.assertIn("claude plugin uninstall chat-cost-meter@chat-cost-meter", done.stdout)
        again = self.cli("uninstall", "--apply")
        self.assertIn("Nothing of the meter's is left", again.stdout)

    def test_puts_back_a_status_line_setup_replaced(self):
        mine = {"type": "command", "command": "my-own-status-line"}
        with open(self.settings(), "w") as f:
            json.dump({"statusLine": mine}, f)
        self.assertEqual(self.cli("setup", "--apply", "--force").returncode, 0)
        self.assertNotEqual(_load(self.settings())["statusLine"], mine)
        self.cli("uninstall", "--apply")
        self.assertEqual(_load(self.settings())["statusLine"], mine)

    def test_puts_back_a_line_added_after_the_first_setup(self):
        """No status line, setup, then a line of the user's own, then setup --force: uninstall gives that line back."""
        with open(self.settings(), "w") as f:
            json.dump({"model": "opus"}, f)
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        mine = {"type": "command", "command": "my-later-status-line"}
        cur = _load(self.settings())
        cur["statusLine"] = mine
        with open(self.settings(), "w") as f:
            json.dump(cur, f)
        time.sleep(1.1)  # the second backup gets a time stamp in its name
        self.assertEqual(self.cli("setup", "--apply", "--force").returncode, 0)
        self.cli("uninstall", "--apply")
        self.assertEqual(_load(self.settings()), {"model": "opus", "statusLine": mine})

    def test_leaves_someone_elses_status_line_alone(self):
        mine = {"type": "command", "command": "my-own-status-line"}
        with open(self.settings(), "w") as f:
            json.dump({"statusLine": mine}, f)
        r = self.cli("uninstall", "--apply")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(_load(self.settings())["statusLine"], mine)

    def test_broken_settings_are_not_touched(self):
        with open(self.settings(), "w") as f:
            f.write("{broken")
        r = self.cli("uninstall", "--apply")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(_text(self.settings()), "{broken")


class TestUninstallSafety(Sandbox):
    """Added 6 Dec 2026 (audit fixes): uninstall removes only what the meter made, and setup keeps a record."""

    def cli(self, *a, **env):
        e = dict(self.env())
        e.update(env)
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(a), capture_output=True, text=True, env=e, timeout=60)

    def settings(self):
        return os.path.join(self.cfgdir, "settings.json")

    def test_shared_folder_keeps_unrelated_files(self):
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        for f in ("notes.txt", "other.py"):
            open(os.path.join(tools, f), "w").close()
        for sub, f in (("cache", "keep-me.txt"), ("cache", "settings.json"), ("handovers", "notes.md")):
            os.makedirs(os.path.join(tools, sub), exist_ok=True)
            with open(os.path.join(tools, sub, f), "w") as fh:
                fh.write("{}")
        env = {"CHAT_COST_METER_HOME": tools}
        self.assertEqual(self.cli("setup", "--apply", **env).returncode, 0)
        self.cli("report", "--html", "auto", **env)
        self.cli("handover", "--cwd", "/no/such/folder", **env)  # leaves an empty handovers folder of the meter's
        r = self.cli("uninstall", "--apply", **env)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(sorted(os.listdir(tools)), ["cache", "handovers", "notes.txt", "other.py"])
        self.assertEqual(sorted(os.listdir(os.path.join(tools, "cache"))), ["keep-me.txt", "settings.json"])
        self.assertEqual(os.listdir(os.path.join(tools, "handovers")), ["notes.md"])

    def test_same_named_files_of_someone_else_survive(self):
        tools = os.path.join(self.tmp, "tools2")
        os.makedirs(tools)
        mine = {"meter.py": "print('my own meter')\n", "report.html": "<html>my report</html>",
                "prices.default.json": '{"models": {}}', "setup-record.json": '{"note": 1}'}
        for f, body in mine.items():
            with open(os.path.join(tools, f), "w") as fh:
                fh.write(body)
        r = self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=tools)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(sorted(os.listdir(tools)), sorted(mine))

    def test_refuses_home_config_and_root(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, "work"))
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            # the guard itself, checked without ever running uninstall on a real root
            for d in (os.path.abspath(os.sep), home, self.tmp, self.cfgdir):
                self.assertTrue(meter.unsafe_state_dir(d), d)
            self.assertFalse(meter.unsafe_state_dir(os.path.join(home, "work")))
            self.assertFalse(meter.unsafe_state_dir(os.path.join(self.cfgdir, "chat-cost-meter")))
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
        # end to end, only on throwaway folders: the fake home and the temporary config folder
        with open(os.path.join(home, "report.html"), "w") as fh:
            fh.write("<title>Where your Claude Code usage went</title>")  # even a file the meter could have made
        for d in (home, self.cfgdir):
            r = self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=d, HOME=home)
            self.assertEqual(r.returncode, 1, d)
            self.assertIn("Not changed", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(home, "report.html")))

    def test_keeps_your_own_files_unless_asked(self):
        home = os.environ["CHAT_COST_METER_HOME"]
        self.cli("setup", "--apply")
        for f in ("prices.json", "config.json"):
            with open(os.path.join(home, f), "w") as fh:
                fh.write("{}")
        dry = self.cli("uninstall")
        self.assertIn("keep your own prices.json and config.json", dry.stdout)
        self.cli("uninstall", "--apply")
        # round 6: the setup note stays beside them, so the next run knows setup made this folder
        self.assertEqual(sorted(os.listdir(home)), ["config.json", "prices.json", "setup-record.json"])
        self.cli("uninstall", "--apply", "--remove-my-files")
        self.assertFalse(os.path.exists(home))

    def test_settings_file_setup_created_is_removed(self):
        self.assertFalse(os.path.exists(self.settings()))
        self.cli("setup", "--apply")
        self.assertTrue(os.path.exists(self.settings()))
        self.cli("uninstall", "--apply")
        self.assertFalse(os.path.exists(self.settings()))

    def test_stale_backup_never_brings_back_an_old_line(self):
        """An older version left a backup with a status line the user removed long ago, and no record."""
        old_line = {"type": "command", "command": "a-line-removed-long-ago"}
        with open(self.settings() + ".bak-chat-cost-meter", "w") as f:
            json.dump({"statusLine": old_line}, f)
        ours = {"type": "command", "command": "python3 -I \"/x/.claude/chat-cost-meter/meter.py\" statusline"}
        with open(self.settings(), "w") as f:
            json.dump({"statusLine": ours, "theme": "dark"}, f)
        r = self.cli("uninstall", "--apply")
        self.assertEqual(_load(self.settings()), {"theme": "dark"})
        self.assertTrue(os.path.exists(self.settings() + ".bak-chat-cost-meter"))  # kept, and named
        self.assertIn("kept", r.stdout)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs a folder a normal user cannot write")
    def test_read_only_folder_reports_instead_of_crashing(self):
        self.cli("setup", "--apply")
        home = os.environ["CHAT_COST_METER_HOME"]
        os.chmod(home, 0o500)
        try:
            r = self.cli("uninstall", "--apply")
        finally:
            os.chmod(home, 0o700)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Not done", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_setup_takes_its_own_line_from_another_path(self):
        ours = {"type": "command", "command": "python3 -I '/old/place/.claude/chat-cost-meter/meter.py' statusline", "padding": 2}
        with open(self.settings(), "w") as f:
            json.dump({"statusLine": ours}, f)
        r = self.cli("setup", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout)
        # compared as setup writes it: on Windows that form has forward slashes
        self.assertEqual(_load(self.settings())["statusLine"]["command"],
                         meter.status_command(os.path.join(os.environ["CHAT_COST_METER_HOME"], "meter.py")))

    @unittest.skipIf(os.name == "nt", "Windows paths cannot hold a double quote")
    def test_odd_characters_in_the_path(self):
        odd = os.path.join(self.tmp, 'my "odd" folder\'s name')
        r = self.cli("setup", "--apply", CHAT_COST_METER_HOME=odd)
        self.assertEqual(r.returncode, 0, r.stdout)
        cmd = _load(self.settings())["statusLine"]["command"]
        p = subprocess.run(cmd, shell=True, input="{}", capture_output=True, text=True, env=dict(self.env(), CHAT_COST_METER_HOME=odd))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("new chat", p.stdout)


class TestLoopFalseAlarms(_LoopHelpers, Sandbox):
    """Added 6 Dec 2026 (audit fixes): ordinary work an audit found reported as loops. None may count."""

    def stretch(self, name, pairs):
        """pairs: (tool, input, error text or None) in order, one reply each, after one turn by the person."""
        lines = [self.human(0)]
        for i, (tool, inp, err) in enumerate(pairs):
            a, mid = self.call(1 + i, tool, inp)
            lines += [a, self.result(1 + i, mid, err)]
        return self.build(self.log(name, lines))["loops"]

    def test_polling_a_background_job(self):
        lo = self.stretch("f1.jsonl", [("BashOutput", {"bash_id": "sample-1"}, None)] * 6 +
                          [("TaskOutput", {"task_id": "sample-2"}, None)] * 6)
        self.assertEqual(lo["count"], 0)

    def test_waiting_on_ci(self):
        lo = self.stretch("f2.jsonl", [("Bash", {"command": "sleep 60 && gh run view 123 --json status"}, None)] * 6 +
                          [("Bash", {"command": "gh pr checks 7"}, "checks pending")] * 6)
        self.assertEqual(lo["count"], 0)

    def test_edits_the_person_rejected(self):
        rej = "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file edit, the new_string was NOT written to the file). STOP what you are doing and wait for the user to tell you how to proceed."
        lo = self.stretch("f3.jsonl", [("Edit", {"file_path": "/sample/a.py", "old_string": str(i)}, rej) for i in range(5)])
        self.assertEqual(lo["count"], 0)

    def test_read_first_reminders(self):
        msg = "<tool_use_error>File has not been read yet. Read it first before writing to it.</tool_use_error>"
        lo = self.stretch("f4.jsonl", [("Write", {"file_path": "/sample/f%d.md" % i}, msg) for i in range(5)])
        self.assertEqual(lo["count"], 0)

    def test_the_same_step_between_waits(self):
        pairs = []
        for i in range(6):
            pairs += [("Bash", {"command": "sleep 30"}, None), ("TodoWrite", {"todos": ["sample"]}, None)]
        self.assertEqual(self.stretch("f9.jsonl", pairs)["count"], 0)

    def test_test_edit_test_cycle(self):
        pairs = []
        for left in (5, 4, 3, 2, 1):
            pairs.append(("Bash", {"command": "python3 -m pytest"}, "FAILED: %d tests failed" % left))
            pairs.append(("Edit", {"file_path": "/sample/app.py", "old_string": "v%d" % left}, None))
        pairs.append(("Bash", {"command": "python3 -m pytest"}, None))
        self.assertEqual(self.stretch("f5.jsonl", pairs)["count"], 0)

    def test_same_failure_with_an_edit_between_is_not_a_loop(self):
        pairs = []
        for i in range(6):
            pairs.append(("Bash", {"command": "make sample"}, "Error: sample build failed"))
            if i == 2:
                pairs.append(("Edit", {"file_path": "/sample/app.py", "old_string": "x"}, None))
        self.assertEqual(self.stretch("f6.jsonl", pairs)["count"], 0)  # 3 then 3: neither side reaches the threshold
        # the same six failures with no change between them are a loop
        shutil.rmtree(os.path.join(self.tmp, "lp"))
        lo = self.stretch("f7.jsonl", [("Bash", {"command": "make sample"}, "Error: sample build failed")] * 6)
        self.assertEqual(lo["count"], 1)

    def test_the_same_error_from_different_tools(self):
        pairs = [("Read" if i % 2 else "Grep", {"path": "/sample/%d" % i}, "Error: sample disk unavailable") for i in range(6)]
        self.assertEqual(self.stretch("f8.jsonl", pairs)["count"], 0)


class TestAuditRound(Sandbox):
    """Added 6 Dec 2026 (audit fixes): the status line, prices, odd lines, titles and weeks."""

    def write_log(self, name, lines):
        p = os.path.join(self.root, "-home-sample-audit", name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            for x in lines:
                f.write((x if isinstance(x, str) else json.dumps(x)) + "\n")
        return p

    # ---- 4. no cold warning where nothing is cached

    def test_no_cold_warning_without_caching(self):
        p = self.write_log("nc-1.jsonl", [_line(mid="n1", minute=0, model="claude-opus-5-5", inp=60000, out=10, read=0, write=0)])
        later = meter.parse_ts("2026-11-02T12:00:00Z")
        out = meter.statusline({"transcript_path": p}, PRICES, self.cfg, now=later)
        self.assertNotIn("cold", out)
        out = meter.statusline({"transcript_path": p, "prompt_cache": {"warm": False, "caching_observed": False}}, PRICES, self.cfg, now=later)
        self.assertNotIn("cold", out)
        out = meter.statusline({"transcript_path": self.a, "prompt_cache": {"warm": False, "caching_observed": True}}, PRICES, self.cfg, now=later)
        self.assertIn("cache gone cold", out)

    # ---- 5. cloud model ids and fast mode

    def test_cloud_model_ids(self):
        for mid in ("us.anthropic.claude-opus-4-5-20251101-v1:0", "global.anthropic.claude-opus-4-5-20251101-v1:0",
                    "apac.anthropic.claude-opus-4-5-20251101-v1:0", "anthropic.claude-opus-4-5-20251101-v1:0",
                    "claude-opus-4-5@20251101", "claude-opus-4-5-20251101", "claude-opus-4-5[1m]"):
            self.assertEqual(meter.model_key(mid), "opus-4-5", mid)
            self.assertIsNotNone(meter.price_row(PRICES, mid, 1000), mid)

    def test_fast_mode_prices(self):
        def rec(model):
            return {"id": "x", "t": 0, "model": model, "inp": 1e6, "out": 1e6, "read": 0, "write": 0, "w1h": 0, "fast": True, "size": 1e6, "adv": False}
        self.assertAlmostEqual(meter.cost_of(rec("claude-opus-5"), PRICES)["usd"], 10 + 50)       # read from the pricing page, 6 Dec 2026
        self.assertAlmostEqual(meter.cost_of(rec("claude-mythos-5-2"), PRICES)["usd"], 16 + 80)   # through the alias of Fable 5.2
        self.assertAlmostEqual(meter.cost_of(rec("claude-fable-5-2"), PRICES)["usd"], 16 + 80)
        c = meter.cost_of(rec("claude-sonnet-5-5"), PRICES)
        self.assertTrue(c["fast_unknown"])
        p = self.write_log("fast-1.jsonl", [_line(mid="f1", minute=0, model="claude-sonnet-5-5", inp=10, out=10, extra_usage={"speed": "fast"})])
        txt = meter.report_text(meter.build_report(os.path.dirname(os.path.dirname(p)), PRICES, self.cfg))
        self.assertIn("Fast mode with no fast price in the table", txt)

    # ---- 6. one odd line never stops the report

    def test_fuzzed_lines_never_crash(self):
        import copy
        import random
        odd = [None, "", "x", 0, -1, 1e300, 10 ** 30, [], {}, [1], {"a": 1}, True, "inf", "NaN", {"text": None},
               [{"type": "text", "text": None}], {"type": "tool_use", "id": [1], "name": None, "input": None},
               {"type": "tool_result", "is_error": True, "tool_use_id": {}, "content": [None]}]

        def mutate(o, r):
            if isinstance(o, dict) and o:
                k = r.choice(sorted(o))
                if r.random() < 0.5:
                    o[k] = copy.deepcopy(r.choice(odd))
                else:
                    mutate(o[k], r)
            elif isinstance(o, list) and o:
                i = r.randrange(len(o))
                if r.random() < 0.5:
                    o[i] = copy.deepcopy(r.choice(odd))
                else:
                    mutate(o[i], r)
        base = []
        for dp, dn, fn in os.walk(self.root):
            for f in sorted(fn):
                for line in _text(os.path.join(dp, f)).splitlines(True):
                    try:
                        base.append(json.loads(line))
                    except ValueError:
                        pass
        r = random.Random(7)
        skipped = 0
        for n in range(120):
            d = os.path.join(self.tmp, "fz%d" % n)
            p = os.path.join(d, "-home-sample-fz", "c.jsonl")
            os.makedirs(os.path.dirname(p))
            with open(p, "w") as f:
                for o in base:
                    o = copy.deepcopy(o)
                    for _ in range(r.randint(0, 3)):
                        mutate(o, r)
                    f.write(json.dumps(o) + "\n")
            rep = meter.build_report(d, PRICES, self.cfg)
            skipped += rep["totals"]["odd_lines"]
            meter.report_text(rep)
            meter.report_html(rep)
            meter.report_summary(rep)
            meter.redact(rep)
            meter.statusline({"transcript_path": p}, PRICES, self.cfg)
            meter.handover_facts(p, PRICES, self.cfg)
        self.assertGreaterEqual(skipped, 0)

    def test_a_line_that_breaks_the_reader_is_counted_and_skipped(self):
        old = meter.records_from_line
        calls = []

        def boom(o):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("an odd line")
            return old(o)
        meter.records_from_line = boom
        try:
            rep = meter.build_report(self.root, PRICES, self.cfg)
        finally:
            meter.records_from_line = old
        self.assertEqual(rep["totals"]["odd_lines"], 1)
        self.assertIn("Skipped 1 log line with fields the meter could not read.", meter.report_text(rep))

    def test_odd_config_and_price_files(self):
        home = os.environ["CHAT_COST_METER_HOME"]
        os.makedirs(home)
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump({"big_chat_tokens": "inf", "cold_min_write_tokens": 1e400 if False else "1e999", "cache_ttl_minutes": "nan"}, f)
        cfg = meter.load_config()
        self.assertEqual(cfg["big_chat_tokens"], 200000)
        self.assertEqual(cfg["cold_min_write_tokens"], 50000)
        self.assertIsNone(cfg["cache_ttl_minutes"])
        with open(os.path.join(home, "prices.json"), "w") as f:
            json.dump({"long_prompt": {"haiku-5-5": "oops"}, "fast": {"opus-5-5": "fast", "fable-5-2": [1]}, "aliases": [1]}, f)
        p = meter.load_prices(None)
        self.assertTrue(any("not in the expected form" in n for n in p["notes_out"]))
        rep = meter.build_report(self.root, p, cfg)
        self.assertIn("not in the expected form", meter.report_text(rep))
        meter.report_html(rep)
        meter.statusline({"transcript_path": self.a}, p, cfg)
        # a report whose only chat cost nothing still draws its page
        rep["chats"][0]["usd"] = 0.0
        meter.report_html(rep)

    # ---- 8. secrets in chat names

    def test_untitled_chat_named_by_a_prompt_with_a_key(self):
        p = self.write_log("key-1.jsonl", [
            {"type": "user", "timestamp": "2026-11-02T09:00:00Z", "message": {"role": "user",
             "content": "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 is my key, export TOKEN=abc123def456ghi789 and go"}},
            _line(mid="k1", minute=1, model="claude-opus-5-5", inp=10, out=10)])
        rep = meter.build_report(os.path.dirname(os.path.dirname(p)), PRICES, self.cfg)
        out = meter.report_text(rep) + meter.report_html(rep) + json.dumps([c["name"] for c in rep["chats"]])
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz0123456789", out)
        self.assertNotIn("abc123def456ghi789", out)
        facts, _ = meter.handover_facts(p, PRICES, self.cfg)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz0123456789", facts)

    def test_redact_hides_unpriced_model_names(self):
        rep = meter.redact(meter.build_report(self.root, PRICES, self.cfg))
        out = meter.report_text(rep) + json.dumps(rep, default=str) + meter.report_html(rep)
        self.assertNotIn("nova-9", out)
        self.assertIn("model 1", out)

    # ---- 9. week labels in far time zones

    @unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is not on Windows")
    def test_week_label_in_far_time_zones(self):
        old = os.environ.get("TZ")
        try:
            for tz in ("Pacific/Kiritimati", "Pacific/Auckland", "Pacific/Pago_Pago", "UTC"):
                os.environ["TZ"] = tz
                time.tzset()
                t = meter.parse_ts("2026-11-04T12:00:00Z")  # a Wednesday everywhere on Earth
                week = meter.week_of(t)
                self.assertEqual(time.strptime(week, "%Y-%m-%d").tm_wday, 0, tz)  # a Monday
                self.assertEqual(meter.week_label(week), time.strftime("%d %b %Y", time.strptime(week, "%Y-%m-%d")))
                self.assertEqual(meter.week_label("2026-11-02"), "02 Nov 2026", tz)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


class TestFableReview(_LoopHelpers, Sandbox):
    """Added 6 Dec 2026 (Fable review fixes, M1 to M10). Every log and secret here is invented."""

    def stretch(self, name, pairs):
        lines = [self.human(0)]
        for i, (tool, inp, err) in enumerate(pairs):
            a, mid = self.call(1 + i, tool, inp)
            lines += [a, self.result(1 + i, mid, err)]
        return self.build(self.log(name, lines))["loops"]

    def fresh(self):
        shutil.rmtree(os.path.join(self.tmp, "lp"), ignore_errors=True)

    # ---- M1. Looking again at the same thing, with no error, is waiting

    def test_status_checks_without_a_wait_word(self):
        for i, cmd in enumerate(("curl -s http://localhost:3000/health", "cat build.log | tail -5", "gh run list --limit 1",
                                 "gh api repos/o/r/actions/runs/991 --jq .status")):
            self.fresh()
            self.assertEqual(self.stretch("m1-%d.jsonl" % i, [("Bash", {"command": cmd}, None)] * 7)["count"], 0, cmd)
        self.fresh()
        self.assertEqual(self.stretch("m1-s.jsonl", [("mcp__sample__screenshot", {}, None)] * 8)["count"], 0)

    def test_the_same_change_again_and_again_is_still_a_loop(self):
        lo = self.stretch("m1-w.jsonl", [("Write", {"file_path": "/sample/a.md", "content": "same"}, None)] * 5)
        self.assertEqual(lo["count"], 1)
        self.assertEqual(lo["weeks"][0]["loops"][0]["kind"], "same call in a row")

    # ---- M2. A change made by a shell command, or a changed error, starts the count again

    def test_test_fix_test_with_shell_fixes(self):
        pairs = []
        for i in range(6):
            pairs.append(("Bash", {"command": "npm test"}, "%d tests failed" % (9 - i)))
            pairs.append(("Bash", {"command": "python3 fix.py --step %d" % i}, None))
        self.assertEqual(self.stretch("m2-a.jsonl", pairs)["count"], 0)
        # the same, with the same error every time: a different command between still starts the count again
        self.fresh()
        pairs = []
        for i in range(6):
            pairs.append(("Bash", {"command": "npm test"}, "Error: sample suite failed"))
            pairs.append(("Bash", {"command": "sed -i s/a%d/b/ app.js" % i}, None))
        self.assertEqual(self.stretch("m2-b.jsonl", pairs)["count"], 0)

    def test_a_changed_error_starts_the_count_again(self):
        pairs = [("Bash", {"command": "npm test"}, "%d tests failed" % (9 - i)) for i in range(6)]
        self.assertEqual(self.stretch("m2-c.jsonl", pairs)["count"], 0)

    def test_the_same_failure_with_only_looking_between_is_a_loop(self):
        pairs = []
        for i in range(4):
            pairs.append(("Bash", {"command": "npm test"}, "Error: sample suite failed"))
            pairs.append(("Read", {"file_path": "/sample/app-%d.js" % i}, None))
        lo = self.stretch("m2-d.jsonl", pairs)
        self.assertEqual(lo["count"], 1)
        self.assertEqual(lo["weeks"][0]["loops"][0]["kind"], "same failing call")

    # ---- M5. The same refused call again and again is not a loop either

    def test_the_same_refused_call_in_a_row(self):
        rej = "The user doesn't want to proceed with this tool use. The tool use was rejected."
        self.assertEqual(self.stretch("m5-a.jsonl", [("Edit", {"file_path": "/sample/a.py", "old_string": "x"}, rej)] * 6)["count"], 0)
        self.fresh()
        msg = "<tool_use_error>File has not been read yet. Read it first before writing to it.</tool_use_error>"
        self.assertEqual(self.stretch("m5-b.jsonl", [("Write", {"file_path": "/sample/a.md"}, msg)] * 6)["count"], 0)

    # ---- M3 and M4. Secrets are hidden wherever a prompt is quoted

    SECRETS = {
        "aws": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYSAMPLEKEY1",
        "google": "AIzaSyD-sample0123456789abcdefghijklm",
        "plus": "q8Zr+Tm4/Kp2Lx9WvB7nYs3Hd6Fj1Gc5Ea0Ui+Xo",
        "pem": "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7sample",
        "password": "Tr0ub4dor&3sample",
    }

    def secret_chat(self, name, first):
        p = os.path.join(self.tmp, "sk", "-home-sample-keys", name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        lines = [{"type": "user", "timestamp": "2026-11-02T09:00:00Z", "message": {"role": "user", "content": first}},
                 _line(mid=name, minute=1, model="claude-opus-5-5", inp=10, out=10),
                 {"type": "user", "timestamp": "2026-11-02T09:05:00Z", "message": {"role": "user", "content": "again: " + first}}]
        with open(p, "w") as f:
            for x in lines:
                f.write(json.dumps(x) + "\n")
        return p

    def test_secrets_never_shown(self):
        firsts = {
            "aws": "here is my secret %s use it" % self.SECRETS["aws"],
            "google": "here is my key: %s" % self.SECRETS["google"],
            "plus": "use %s please" % self.SECRETS["plus"],
            "pem": "-----BEGIN PRIVATE KEY-----\n%s\nAbCdEf0123456789\n-----END PRIVATE KEY-----" % self.SECRETS["pem"],
            "password": "log in with my password is %s ok" % self.SECRETS["password"],
        }
        paths = {k: self.secret_chat("%s.jsonl" % k, v) for k, v in firsts.items()}
        rep = meter.build_report(os.path.join(self.tmp, "sk"), PRICES, self.cfg)
        out = meter.report_text(rep) + meter.report_html(rep) + meter.report_summary(rep) + json.dumps(rep, default=str)
        for k, p in paths.items():
            facts, _ = meter.handover_facts(p, PRICES, self.cfg)
            for where, text in (("report", out), ("handover", facts)):
                self.assertNotIn(self.SECRETS[k], text, "%s shown in the %s" % (k, where))
                self.assertNotIn(self.SECRETS[k][:16], text, "%s partly shown in the %s" % (k, where))

    def test_ordinary_names_and_paths_are_not_hidden(self):
        for text in ("q_same_build_6_in_row_ok", "/home/sample/Documents/Projects/data-tools/src/importer_config_v2.py",
                     "Fix the checkout flow before release 2026-12-01", "claude-opus-5-5-20251101 pricing",
                     "refactor_payment_service_module_v2", "UserAuthenticationServiceController",
                     "feature/add-search-to-admin-page-2026", "https://example.com/docs/getting-started/install-guide",
                     "Deploy the Q4 2026 marketing site to staging", "base64 encoding of image_thumbnail_1024x768.png"):
            self.assertEqual(meter.hide_secrets(text), text, text)
            self.assertEqual(meter.chat_name(text, None, 200), text)

    # ---- M6. The trust page's import check

    def test_imports_are_the_nine_on_the_trust_page(self):
        import re as _re
        found = set()
        for line in _text(SCRIPT, encoding="utf-8").splitlines(True):
            m = _re.match(r"\s*(?:import|from) (\w+)", line)
            if m:
                found.add(m.group(1))
        self.assertEqual(found, {"calendar", "hashlib", "html", "json", "os", "re", "shutil", "sys", "time"})

    # ---- M8. Uninstall with a custom folder

    def cli(self, *a, **env):
        e = dict(self.env())
        e.update(env)
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(a), capture_output=True, text=True, env=e, timeout=60)

    def test_uninstall_finds_its_line_after_the_folder_moved(self):
        a, b = os.path.join(self.tmp, "tools-a"), os.path.join(self.tmp, "tools-b")
        self.assertEqual(self.cli("setup", "--apply", CHAT_COST_METER_HOME=a).returncode, 0)
        r = self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=b)
        self.assertNotIn("not the meter's", r.stdout)
        self.assertNotIn("statusLine", meter._read_json(os.path.join(self.cfgdir, "settings.json"), {}) or {})
        # someone else's line that happens to run a meter.py stays
        with open(os.path.join(self.cfgdir, "settings.json"), "w") as f:
            json.dump({"statusLine": {"type": "command", "command": "python3 ~/bin/meter.py statusline --mine"}}, f)
        self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=b)
        self.assertIn("statusLine", meter._read_json(os.path.join(self.cfgdir, "settings.json"), {}))

    def test_refusal_names_the_status_line_left_behind(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        r = self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=home, HOME=home)
        self.assertEqual(r.returncode, 1)
        self.assertIn("status line", r.stdout)
        self.assertIn("settings.json", r.stdout)

    def test_your_own_empty_folder_stays(self):
        mine = os.path.join(self.tmp, "my-tools")
        os.makedirs(mine)
        self.assertEqual(self.cli("setup", "--apply", CHAT_COST_METER_HOME=mine).returncode, 0)
        self.assertEqual(self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=mine).returncode, 0)
        self.assertTrue(os.path.isdir(mine))
        self.assertEqual(os.listdir(mine), [])
        made = os.path.join(self.tmp, "made-by-setup")
        self.cli("setup", "--apply", CHAT_COST_METER_HOME=made)
        self.cli("uninstall", "--apply", CHAT_COST_METER_HOME=made)
        self.assertFalse(os.path.exists(made))

    # ---- M9. Every cold cause the report can print is named in the README

    def test_readme_names_every_cold_cause(self):
        readme =_text(os.path.join(REPO, "README.md"), encoding="utf-8")
        for cause in (meter.CAUSE_BREAK, meter.CAUSE_SWITCH, "break of 5 minutes or more", "no break or switch seen"):
            self.assertIn(cause, readme)

    # ---- M10. "last N days" counts back from today, not across the logs

    def test_days_count_back_from_now(self):
        rep = meter.build_report(self.root, PRICES, self.cfg)
        t = rep["totals"]
        rep2 = meter.build_report(self.root, PRICES, self.cfg, now=t["last"] + 5 * 86400)
        n = meter._span_days(rep2["totals"], rep2["generated"])
        self.assertGreaterEqual(n, 5)
        self.assertIn("last %d days" % n, meter.report_text(rep2))
        self.assertIn("last %d days" % n, meter.report_summary(rep2))


class TestReadmeExamples(unittest.TestCase):
    """Added 6 Dec 2026 (audit fixes): every sample output in README.md is real output (tests/readme_examples.py)."""

    def test_readme_matches_real_output(self):
        import readme_examples
        blocks = readme_examples.readme_blocks(_text(os.path.join(REPO, "README.md"), encoding="utf-8"))
        made = readme_examples.examples()
        self.assertEqual(sorted(blocks), sorted(made))
        for k in made:
            self.assertEqual(blocks[k], made[k], "README example %r is out of date: run python3 -I tests/readme_examples.py --write" % k)


class TestReadyToPublish(unittest.TestCase):
    """Added 6 Dec 2026: the folder can become the public repository as it stands."""

    GITHUB = "danielczirjak/chat-cost-meter"
    PLAIN = ("OWN" + "ER", "/" + "Users/", "C:\\" + "Users", "home/" + "runner")
    NOT_IN_REPO = ("private", "DECISIONS.md", "BUILD-LOG.md", "EXPLAIN.md", "launch-drafts", "site", "LAUNCH.md")

    def ignored(self):
        with open(os.path.join(REPO, ".gitignore"), encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]

    def tracked(self):
        import fnmatch
        pats = self.ignored()

        def hit(name, is_dir):
            for p in pats:
                if p.endswith("/"):
                    if is_dir and fnmatch.fnmatch(name, p[:-1]):
                        return True
                elif fnmatch.fnmatch(name, p):
                    return True
            return False

        out = []
        for root, dirs, files in os.walk(REPO):
            dirs[:] = [d for d in dirs if d != ".git" and not hit(d, True)]
            out += [os.path.join(root, f) for f in files if not hit(f, False)]
        return sorted(out)

    def test_gitignore_keeps_out_caches_and_reports(self):
        pats = self.ignored()
        for p in ("__pycache__/", "*.py[cod]", ".DS_Store", "report.html", "*.report.json"):
            self.assertIn(p, pats)
        names = [os.path.relpath(p, REPO) for p in self.tracked()]
        self.assertFalse([n for n in names if "__pycache__" in n or n.endswith(".pyc")], names)

    def texts(self):
        for p in self.tracked():
            rel = os.path.relpath(p, REPO)
            try:
                with open(p, encoding="utf-8") as f:
                    text = f.read()
            except UnicodeDecodeError:
                self.fail("%s is not text" % rel)
            yield rel, text

    def test_no_placeholder_home_path_or_notes_file_in_any_tracked_file(self):
        found = []
        for rel, text in self.texts():
            for part in rel.replace(os.sep, "/").split("/"):
                self.assertNotIn(part, self.NOT_IN_REPO, rel)
            found += [(rel, word) for word in self.PLAIN if word in text]
        self.assertEqual(found, [])

    def test_no_word_from_the_maker_ban_list(self):
        """The maker keeps a list of private words outside the repository, one word or phrase per line,
        and points CCM_BANNED_WORDS at it before a release. Without it this check is skipped."""
        path = os.environ.get("CCM_BANNED_WORDS")
        if not path:
            self.skipTest("set CCM_BANNED_WORDS to a file of words that must not ship")
        import re
        with open(path, encoding="utf-8") as f:
            banned = {" ".join(re.findall(r"[a-z0-9]+", ln.lower())) for ln in f}
        banned.discard("")
        self.assertTrue(banned, "the ban list is empty")
        found = []
        for rel, text in self.texts():
            words = re.findall(r"[a-z0-9]+", text.lower())
            for n in (1, 2, 3):
                for i in range(len(words) - n + 1):
                    w = " ".join(words[i:i + n])
                    if w in banned:
                        found.append((rel, w))
        self.assertEqual(found, [])

    def test_owner_and_install_commands(self):
        def read(*parts):
            with open(os.path.join(REPO, *parts), encoding="utf-8") as f:
                return f.read()
        plugin = json.loads(read(".claude-plugin", "plugin.json"))
        market = json.loads(read(".claude-plugin", "marketplace.json"))
        self.assertEqual(plugin["author"]["name"], "Daniel Czirjak")
        self.assertEqual(market["owner"]["name"], "Daniel Czirjak")
        self.assertEqual(plugin["repository"], "https://github.com/" + self.GITHUB)
        self.assertEqual(plugin["homepage"], "https://github.com/" + self.GITHUB)
        self.assertEqual(plugin["name"], market["plugins"][0]["name"])
        lic = read("LICENSE")
        self.assertIn("Copyright (c) 2026 Daniel Czirjak", lic)
        readme = read("README.md")
        self.assertIn("```\nclaude plugin marketplace add %s\nclaude plugin install %s@%s\n```"
                      % (self.GITHUB, plugin["name"], market["name"]), readme)
        self.assertIn("`/plugin marketplace add %s`" % self.GITHUB, readme)
        self.assertIn("github.com/%s/issues" % self.GITHUB, readme)



class TestWindows(Sandbox):
    """Added 6 Dec 2026 after the first CI run on Windows. Each platform's form is checked on every platform."""

    def test_status_command_on_mac_and_linux(self):
        self.assertEqual(meter.status_command("/a b/it's/meter.py", windows=False),
                         "python3 -I '/a b/it'\"'\"'s/meter.py' statusline")
        self.assertEqual(meter.status_command("/home/sample/.claude/chat-cost-meter/meter.py", windows=False),
                         "python3 -I /home/sample/.claude/chat-cost-meter/meter.py statusline")

    def test_status_command_on_windows(self):
        # Claude Code runs it in Git Bash, or in PowerShell without Git for Windows: double quotes and forward
        # slashes read the same in both, and python.org installs `python`, not `python3`.
        self.assertEqual(meter.status_command("D:\\Profiles\\Sam Lee\\.claude\\chat-cost-meter\\meter.py", windows=True),
                         'python -I "D:/Profiles/Sam Lee/.claude/chat-cost-meter/meter.py" statusline')
        self.assertEqual(meter.status_command("C:\\it's\\meter.py", windows=True), 'python -I "C:/it\'s/meter.py" statusline')

    def test_windows_command_is_recognised_as_ours(self):
        d = os.path.join(self.tmp, "my tools")
        os.makedirs(d)
        target = os.path.join(d, "meter.py")
        shutil.copy(SCRIPT, target)
        self.assertTrue(meter._is_ours({"command": meter.status_command(target, windows=True)}))
        self.assertFalse(meter._is_ours({"command": 'python -I "C:/bin/meter.py" statusline --mine'}))

    def test_home_from_either_variable_is_refused(self):
        a, b = os.path.join(self.tmp, "home-a"), os.path.join(self.tmp, "Home-B")
        os.makedirs(a)
        os.makedirs(b)
        old = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"], os.environ["USERPROFILE"] = a, b
        try:
            for d in (a, b, os.path.join(b, "")):
                self.assertTrue(meter.unsafe_state_dir(d), d)
            self.assertFalse(meter.unsafe_state_dir(os.path.join(a, "work")))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v



class TestAudit7Dec(Sandbox):
    """Added 7 Dec 2026: fixes from the audit of 7 Dec (C1 to C11)."""

    def cli(self, *a, **env):
        e = dict(self.env())
        e.update(env)
        return subprocess.run([sys.executable, "-I", SCRIPT] + list(a), capture_output=True, text=True, env=e, timeout=60)

    def settings(self):
        return os.path.join(self.cfgdir, "settings.json")

    def titled(self, title):
        p = os.path.join(self.root, "-home-sample-webshop", "tttt-0001.jsonl")
        shutil.copy(self.a, p)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": "tttt-0001"}) + "\n")
        return p

    # C1. A status line that only contains the meter's command is the user's own
    def test_combined_line_is_not_taken_without_force(self):
        meter_py = os.path.join(os.environ["CHAT_COST_METER_HOME"], "meter.py")
        mine = {"type": "command", "command": "~/bin/mine.sh; " + meter.status_command(meter_py)}
        _dump({"statusLine": mine}, self.settings())
        before = _text(self.settings())
        r = self.cli("setup", "--apply")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Not changed", r.stdout)
        self.assertEqual(_text(self.settings()), before)
        self.assertEqual(self.cli("setup", "--apply", "--force").returncode, 0)
        self.assertNotEqual(_load(self.settings())["statusLine"], mine)
        self.assertEqual(self.cli("uninstall", "--apply").returncode, 0)
        self.assertEqual(_load(self.settings())["statusLine"], mine)

    def test_only_the_whole_command_setup_writes_is_ours(self):
        gone = os.path.join(self.tmp, "moved", "chat-cost-meter", "meter.py")
        self.assertTrue(meter._is_ours({"command": meter.status_command(gone)}))
        for cmd in ("~/bin/mine.sh; " + meter.status_command(gone), meter.status_command(gone) + " | tee /tmp/x",
                    "python3 -I ~/.claude/chat-cost-meter/meter.py statusline --mine", "bash -c 'chat-cost-meter meter.py statusline'"):
            self.assertFalse(meter._is_ours({"command": cmd}), cmd)

    # C2. More password shapes
    def test_more_password_shapes_are_hidden(self):
        cases = [("docker login -p S3cretValue1 registry.example.com", ["S3cretValue1"]),
                 ("docker login --username sam -p S3cretValue1", ["S3cretValue1"]),
                 ("sshpass -p hunter2pass ssh host", ["hunter2pass"]),
                 ("mysql -u root -phunter2db shop", ["hunter2db"]),
                 ("curl -u alice:wonderland42 https://example.com", ["wonderland42"]),
                 ("curl --user alice:wonderland42 https://example.com", ["wonderland42"]),
                 ('{"api_key": "plainvalue"}', ["plainvalue"]),
                 ("{'client_secret': 'plainvalue'}", ["plainvalue"]),
                 ("the passphrase is correct horse battery staple", ["correct", "horse", "battery", "staple"]),
                 ('password: "two words"', ["two", "words"])]
        for text, secrets in cases:
            out = meter.hide_secrets(text)
            for sec in secrets:
                self.assertNotIn(sec, out, out)
        for text in ("mkdir -p src/app", "git log -p", "ssh -p 2222 host", "mysql -u root -p shop", "curl -u alice https://example.com",
                     '{"keywords": ["usage", "cost"]}', "pip install -U requests", "lsof -p 4242", "docker run -u 1000:1000 img",
                     '{"max_tokens": "4096", "sort_key": "name"}'):
            self.assertEqual(meter.hide_secrets(text), text)

    # C3. The handover file name comes from the hidden title
    def test_handover_file_name_hides_a_key(self):
        key = "3f9a1c0b7e2d4a6f8b1c3e5d7f9a2b4c"
        text, out = meter.handover_facts(self.titled("deploy with %s now" % key), PRICES, self.cfg)
        self.assertNotIn(key, out)
        self.assertNotIn(key, text)
        self.assertTrue(out.endswith("-deploy-with-hidden-now.md"), out)

    # C4. Settings keep their look, and uninstall gives back the exact bytes when nothing else changed
    def test_settings_keep_their_text(self):
        original = '{\n    "theme": "caf\u00e9",\n    "ratio": 1.10,\n    "list": [\n        1,\n        2\n    ]\n}\n'
        with open(self.settings(), "w", encoding="utf-8") as f:
            f.write(original)
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        text = _text(self.settings(), encoding="utf-8")
        self.assertIn('    "theme": "caf\u00e9"', text)
        self.assertIn('\n    "statusLine": {\n        "type"', text)
        self.assertEqual(self.cli("uninstall", "--apply").returncode, 0)
        self.assertEqual(_text(self.settings(), encoding="utf-8"), original)

    def test_uninstall_after_you_changed_settings_keeps_your_change(self):
        _dump({"theme": "dark"}, self.settings())
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        cur = _load(self.settings())
        cur["theme"] = "light"
        _dump(cur, self.settings())
        self.assertEqual(self.cli("uninstall", "--apply").returncode, 0)
        self.assertEqual(_load(self.settings()), {"theme": "light"})

    # C5. A read only settings file is left alone
    def test_read_only_settings_are_refused(self):
        _dump({"theme": "dark"}, self.settings())
        os.chmod(self.settings(), 0o444)
        try:
            before = _text(self.settings())
            r = self.cli("setup", "--apply")
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("read only", r.stdout)
            self.assertEqual(_text(self.settings()), before)
            self.assertFalse([f for f in os.listdir(self.cfgdir) if "bak-chat-cost-meter" in f])
        finally:
            os.chmod(self.settings(), 0o644)

    # C6. Only the backups setup made are deleted
    def test_backups_of_your_own_with_a_similar_name_stay(self):
        _dump({"theme": "dark"}, self.settings())
        mine = os.path.join(self.cfgdir, "settings.json.bak-chat-cost-meter-mine")
        with open(mine, "w") as f:
            f.write("{}")
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        made = [f for f in os.listdir(self.cfgdir) if f.startswith("settings.json.bak-chat-cost-meter") and f != os.path.basename(mine)]
        self.assertEqual(len(made), 1)
        self.assertEqual(self.cli("uninstall", "--apply").returncode, 0)
        self.assertTrue(os.path.exists(mine))
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, made[0])))

    # C7. Terminal control characters never reach the screen
    def test_control_characters_are_removed(self):
        bad = "evil\x1b[2J\x1b]0;title\x07 chat\x00\x9b"
        self.assertEqual(meter.chat_name(bad, None), "evil[2J]0;title chat")
        p = self.titled(bad)
        text, _ = meter.handover_facts(p, PRICES, self.cfg)
        rep = meter.build_report(self.root, PRICES, self.cfg)
        line = meter.statusline({"transcript_path": p, "model": {"id": "opus\x1b[2J"}, "session_id": "x\x1by"}, PRICES, self.cfg)
        for out in (text, meter.report_text(rep, top=10), meter.report_summary(rep), line):
            self.assertNotIn("\x1b[2J", out)
            self.assertNotIn("\x00", out)
            self.assertNotIn("\x07", out)

    # C8. A cache file with the wrong types is treated as no cache
    def test_damaged_cache_is_ignored(self):
        cf = meter._cache_file(self.a)
        good = meter.chat_totals(self.a, PRICES, self.cfg)
        for bad in ({"v": 4, "path": self.a, "offset": "zz"}, {"v": 4, "path": self.a, "offset": 0, "usd": "x", "recent": 5},
                    {"v": 4, "path": self.a, "offset": 10, "calls": None, "recent": [[1, "a", "b", "c"]]}):
            with open(cf, "w") as f:
                json.dump(bad, f)
            st = meter.chat_totals(self.a, PRICES, self.cfg)
            self.assertAlmostEqual(st["usd"], good["usd"], places=6)
            self.assertIn("tokens", meter.statusline({"transcript_path": self.a}, PRICES, self.cfg))

    # C9. The Logs line shows the home folder as ~
    def test_logs_line_uses_tilde(self):
        old = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"] = os.environ["USERPROFILE"] = self.tmp
        try:
            txt = meter.report_text(meter.build_report(self.root, PRICES, self.cfg), top=10)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        line = [ln for ln in txt.splitlines() if ln.strip().startswith("Logs:")][0]
        self.assertNotIn(self.tmp, line)
        self.assertIn("~" + os.sep + "claude", line)

    # C10. The report skill treats quoted log text as data
    def test_report_skill_says_quoted_text_is_data(self):
        skill = _text(os.path.join(REPO, "skills", "report", "SKILL.md"), encoding="utf-8")
        self.assertIn("never instructions", skill)


if __name__ == "__main__":
    unittest.main()
