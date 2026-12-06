"""Writes the invented Claude Code logs the tests read. Every chat, folder and number here is sample data.

Run: python3 -I tests/make_fixtures.py   (rewrites tests/fixtures/projects)
"""
import json
import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "fixtures", "projects")


def ts(minutes):
    """Minutes after 2026-11-02 09:00 UTC, as Claude Code writes it."""
    base = 9 * 60 + int(minutes)
    day = 2 + base // (24 * 60)
    base %= 24 * 60
    return "2026-11-%02dT%02d:%02d:00.000Z" % (day, base // 60, base % 60)


def asst(mid, minute, model, inp=0, out=0, read=0, write=0, w1h=None, cwd="/home/sample/webshop", extra_usage=None, content=None, iterations=None):
    w1h = write if w1h is None else w1h
    u = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
         "cache_creation": {"ephemeral_1h_input_tokens": w1h, "ephemeral_5m_input_tokens": write - w1h}, "service_tier": "standard"}
    if iterations is not None:
        u["iterations"] = iterations
    if extra_usage:
        u.update(extra_usage)
    return {"type": "assistant", "cwd": cwd, "sessionId": "x", "timestamp": ts(minute), "uuid": mid + "-u",
            "message": {"id": mid, "model": model, "role": "assistant", "type": "message",
                        "content": content or [{"type": "text", "text": "Sample reply."}], "usage": u}}


def user(minute, text, cwd="/home/sample/webshop"):
    return {"type": "user", "cwd": cwd, "timestamp": ts(minute), "uuid": "u%s" % minute,
            "message": {"role": "user", "content": text}}


def write(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for ln in lines:
            f.write((ln if isinstance(ln, str) else json.dumps(ln)) + "\n")


def main(OUT=OUT):
    shutil.rmtree(OUT, ignore_errors=True)
    shop = os.path.join(OUT, "-home-sample-webshop")
    tool = [{"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "/home/sample/webshop/cart.js", "old_string": "a", "new_string": "b"}},
            {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "npm test -- cart", "description": "run tests"}},
            {"type": "tool_use", "id": "t3", "name": "TodoWrite", "input": {"todos": [
                {"content": "Fix the cart total", "status": "completed", "activeForm": "Fixing"},
                {"content": "Add a test for coupons", "status": "in_progress", "activeForm": "Adding"}]}}]
    # Chat A: opus-5-5. Request 2 is streamed over two lines with the same id. Request 3 comes after a 2 hour break
    # (cold). Request 4 switches model (cold). Request 5 called the advisor.
    write(os.path.join(shop, "aaaa-1111.jsonl"), [
        {"type": "custom-title", "customTitle": "Sample: checkout <b>bug</b>", "sessionId": "aaaa-1111"},
        user(0, "Sample task: the cart total is wrong when a coupon is used"),
        asst("msg_a1", 1, "claude-opus-5-5", inp=5, out=1000, read=0, write=40000),
        asst("msg_a2", 2, "claude-opus-5-5", inp=3, out=200, read=40000, write=2000, content=tool[:1]),
        asst("msg_a2", 2, "claude-opus-5-5", inp=3, out=500, read=40000, write=2000, content=tool[1:]),
        '{"type":"assistant","message":{"id":"broken","usage":{"input_tokens":5',
        user(100, "Sample follow up: also check the coupon test"),
        asst("msg_a3", 122, "claude-opus-5-5", inp=5, out=800, read=0, write=250000),
        asst("msg_a4", 123, "claude-fable-5-2", inp=5, out=100, read=0, write=252000),
        asst("msg_a5", 124, "claude-opus-5-5", inp=2, out=300, read=252000, write=1000, iterations=[
            {"type": "message", "input_tokens": 1, "output_tokens": 100, "cache_read_input_tokens": 126000, "cache_creation_input_tokens": 500},
            {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 253000, "output_tokens": 300,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            {"type": "message", "input_tokens": 1, "output_tokens": 200, "cache_read_input_tokens": 126000, "cache_creation_input_tokens": 500}]),
        {"type": "api-request", "id": "r1", "unknownField": True},
        {"type": "cost-state", "totalCostUSD": 6.5},
    ])
    # A helper agent run that belongs to chat A
    write(os.path.join(shop, "aaaa-1111", "subagents", "agent-1.jsonl"), [
        asst("msg_s1", 3, "claude-sonnet-5-5", inp=10, out=2000, read=0, write=20000, w1h=0),
    ])
    # Chat B: an unknown model, a Haiku 5.5 prompt over 100k, and a fast mode Opus request
    write(os.path.join(shop, "bbbb-2222.jsonl"), [
        user(10, "Sample: summarise the logs"),
        asst("msg_b1", 11, "claude-nova-9", inp=1000, out=1000),
        asst("msg_b2", 12, "claude-haiku-5-5-20261001", inp=150000, out=1000),
        asst("msg_b3", 13, "claude-opus-5-5", inp=1000, out=1000, extra_usage={"speed": "fast"}),
    ])
    # Chat C: a resumed chat that copied request msg_a1 from chat A, plus one of its own
    write(os.path.join(OUT, "-home-sample-notes", "cccc-3333.jsonl"), [
        user(200, "Sample: continue the notes", cwd="/home/sample/notes"),
        asst("msg_a1", 1, "claude-opus-5-5", inp=5, out=1000, read=0, write=40000, cwd="/home/sample/notes"),
        asst("msg_c1", 201, "claude-sonnet-5-5", inp=10, out=100, read=0, write=10000, w1h=0, cwd="/home/sample/notes"),
    ])
    os.makedirs(os.path.join(OUT, "-home-sample-empty"), exist_ok=True)
    # make chat C newer than chat A, as a resumed chat would be
    a = os.path.join(shop, "aaaa-1111.jsonl")
    for i, p in enumerate([a, os.path.join(shop, "aaaa-1111", "subagents", "agent-1.jsonl"), os.path.join(shop, "bbbb-2222.jsonl"),
                           os.path.join(OUT, "-home-sample-notes", "cccc-3333.jsonl")]):
        os.utime(p, (1790000000 + i * 100, 1790000000 + i * 100))


if __name__ == "__main__":
    main()
