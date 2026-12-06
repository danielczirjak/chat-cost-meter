"""Makes the sample outputs shown in README.md from an invented history, so every example there is real output.

Run: python3 -I tests/readme_examples.py          prints the examples
     python3 -I tests/readme_examples.py --write  puts them into README.md, between the example markers
A test checks that README.md matches what this prints.
"""
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, HERE)
import meter  # noqa: E402
from make_fixtures import asst  # noqa: E402

BASE = meter.parse_ts("2026-11-02T09:00:00Z")


def ts(minutes):
    return meter.time.strftime("%Y-%m-%dT%H:%M:%S.000Z", meter.time.gmtime(BASE + minutes * 60))


def human(minute, text):
    return {"type": "user", "timestamp": ts(minute), "cwd": "/home/sample/x", "message": {"role": "user", "content": text}}


class Chat:
    """A chat that grows by `step` tokens a reply, with breaks and model switches where asked."""

    def __init__(self, name, cwd, start_size=20000):
        self.lines, self.size, self.n, self.name, self.cwd = [], start_size, 0, name, cwd
        self.lines.append(dict(human(0, name), cwd=cwd))

    def replies(self, minute, count, model="claude-opus-5-5", step=6000, gap=2, cold_first=False, ttl_hour=True):
        for i in range(count):
            self.n += 1
            mid = "%s-%d" % (meter.hashlib.sha1(self.name.encode()).hexdigest()[:8], self.n)
            write = self.size if (cold_first and i == 0) else step
            read = 0 if (cold_first and i == 0) else self.size
            self.lines.append(dict(asst(mid, minute + i * gap, model, inp=5, out=800, read=read, write=write,
                                        w1h=write if ttl_hour else 0, cwd=self.cwd)))
            self.size += step
        return minute + count * gap

    def loop(self, minute, times, command, error):
        for i in range(times):
            self.n += 1
            mid = "%s-%d" % (meter.hashlib.sha1(self.name.encode()).hexdigest()[:8], self.n)
            tu = "tu-" + mid
            self.lines.append(asst(mid, minute + i, "claude-opus-5-5", inp=5, out=200, read=self.size, write=500, cwd=self.cwd,
                                   content=[{"type": "tool_use", "id": tu, "name": "Bash", "input": {"command": command}}]))
            self.lines.append({"type": "user", "timestamp": ts(minute + i), "cwd": self.cwd, "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tu, "content": error, "is_error": True}]}})
        return minute + times

    def save(self, root, sid):
        d = os.path.join(root, meter.encode_cwd(self.cwd))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sid + ".jsonl")
        with open(p, "w") as f:
            for x in self.lines:
                f.write(json.dumps(x, separators=(",", ":")) + "\n")
        return p


def build(root):
    a = Chat("Fix the checkout flow", "/home/sample/webshop")
    m = a.replies(0, 40)                                   # grows past 200k
    m = a.replies(m + 95, 15, cold_first=True)             # back after lunch: cold reread
    m = a.replies(m + 130, 10, cold_first=True)            # back the next morning: cold again
    pa = a.save(root, "aaaa-0001")
    b = Chat("Refactor the importer", "/home/sample/data-tools")
    m = b.replies(1440, 12)
    m = b.replies(m, 20, model="claude-fable-5-2", cold_first=True)  # switched model inside the chat
    m = b.loop(m, 5, "npm test", "Error: Cannot find module './importer/config'")
    m = b.replies(m + 70, 8, model="claude-fable-5-2", cold_first=True)
    b.save(root, "bbbb-0002")
    names = ["Write the release notes", "Add search to the admin page", "Clean up the test suite", "Plan the database move",
             "Fix the slow export", "Update the pricing page", "Review the login change", "Add CSV upload", "Tidy the README",
             "Fix the date picker", "Write the onboarding emails", "Speed up the build", "Add dark mode", "Check the backups",
             "Fix the broken links"]
    for k, name in enumerate(names):
        c = Chat(name, "/home/sample/webshop" if k % 2 else "/home/sample/data-tools")
        c.replies(2880 + k * 200, 60, step=2500)
        c.save(root, "cccc-%04d" % k)
    return pa, a


def examples():
    tmp = tempfile.mkdtemp(prefix="ccm-readme-")
    old = {k: os.environ.get(k) for k in ("CHAT_COST_METER_HOME", "NO_COLOR", "TZ")}
    os.environ.update({"CHAT_COST_METER_HOME": os.path.join(tmp, "state"), "NO_COLOR": "1", "TZ": "UTC"})
    if hasattr(meter.time, "tzset"):
        meter.time.tzset()
    try:
        root = os.path.join(tmp, "projects")
        pa, a = build(root)
        prices = meter.load_prices(os.path.join(REPO, "prices.json"))
        cfg = dict(meter.DEFAULT_CONFIG)
        rep = meter.build_report(root, prices, cfg, now=BASE + 4 * 86400)
        first = meter.report_text(rep, top=5).split("\nMore detail")[0].rstrip("\n")
        summary = meter.report_summary(rep).rstrip("\n")
        last_t = max(r["t"] for r in meter.parse_file(pa)["recs"])
        warm = meter.statusline({"transcript_path": pa, "model": {"id": "claude-opus-5-5"}}, prices, cfg, now=last_t + 120)
        cold = meter.statusline({"transcript_path": pa, "model": {"id": "claude-opus-5-5"},
                                 "prompt_cache": {"warm": False, "caching_observed": True}}, prices, cfg, now=last_t + 100 * 60)
        return {"statusline": warm + "\n" + cold, "report": first, "summary": summary}
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if hasattr(meter.time, "tzset"):
            meter.time.tzset()
        shutil.rmtree(tmp, ignore_errors=True)


MARK = re.compile(r"(<!-- example: (\w+) -->\n```\n)(.*?)(\n```)", re.S)


def readme_blocks(text):
    return {m.group(2): m.group(3) for m in MARK.finditer(text)}


def write_readme():
    p = os.path.join(REPO, "README.md")
    with open(p, encoding="utf-8") as f:
        text = f.read()
    ex = examples()
    text = MARK.sub(lambda m: m.group(1) + ex[m.group(2)] + m.group(4), text)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    if "--write" in sys.argv:
        write_readme()
    for k, v in examples().items():
        print("== %s\n%s\n" % (k, v))
