#!/usr/bin/env python3
"""Deadline Sentinel, traced with Sentry Agent Tracing.

A small tool-calling agent that guards hackathon/bounty deadlines.
The model narrates; deterministic tools do the arithmetic, so hours-left
numbers are never hallucinated.

Two modes, same task, so the traces can be diffed in Sentry:
  --mode v1   the original loop: re-reads the whole deadline file and
              re-sends the full conversation on every turn, and lets the
              model call tools until it stops on its own.
  --mode v2   the fixed loop: deadlines are read once and cached, tool
              results are summarized before they re-enter the prompt, and
              the loop is capped.

Tracing: manual Sentry Agent Tracing instrumentation (sentry-sdk 3.x).
One run = one trace:
  invoke_agent DeadlineSentinel        gen_ai.invoke_agent
  ├── chat qwen2.5:1.5b                gen_ai.chat
  ├── execute_tool urgency_report      gen_ai.execute_tool
  ├── chat qwen2.5:1.5b                gen_ai.chat
  └── ...

Set SENTRY_DSN to send traces to Sentry. Without it the agent still runs
and prints the span tree locally.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import sentry_sdk

MODEL = os.environ.get("AGENT_MODEL", "qwen2.5:1.5b")
OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DATA = Path(__file__).resolve().parent.parent / "data" / "deadlines.json"
AGENT_NAME = "DeadlineSentinel"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "urgency_report",
            "description": "Compute hours left and urgency for every open deadline. "
            "Call this before answering any deadline question.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_deadlines",
            "description": "Read the raw deadline list from disk.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

_cache = {}


def read_deadlines(cached: bool):
    if cached and "deadlines" in _cache:
        return _cache["deadlines"]
    items = json.loads(DATA.read_text())
    if cached:
        _cache["deadlines"] = items
    return items


def urgency_report(cached: bool):
    now = datetime.now(timezone.utc)
    rows = []
    for item in read_deadlines(cached):
        due = datetime.fromisoformat(item["due"])
        hours = (due - now).total_seconds() / 3600
        rows.append(
            {
                "name": item["name"],
                "kind": item["kind"],
                "done": item["done"],
                "hours_left": round(hours, 1),
                "urgency": "CRITICAL" if hours < 48 else "soon" if hours < 168 else "ok",
            }
        )
    rows.sort(key=lambda r: r["hours_left"])
    return rows


def run_tool(name: str, cached: bool):
    if name == "urgency_report":
        return urgency_report(cached)
    if name == "read_deadlines":
        return read_deadlines(cached)
    raise ValueError(f"unknown tool: {name}")


PROVIDER = os.environ.get("AGENT_PROVIDER", "ollama")


def chat(messages):
    """One model call. Returns {message, prompt_eval_count, eval_count}."""
    if PROVIDER == "openrouter":
        import requests

        key = os.environ["OPENROUTER_API_KEY"]
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            json={
                "model": os.environ.get(
                    "AGENT_MODEL", "nvidia/nemotron-3.5-lightning:free"
                ),
                "messages": messages,
                "tools": TOOLS,
            },
            headers={"Authorization": f"Bearer {key}"},
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage", {})
        return {
            "message": data["choices"][0]["message"],
            "prompt_eval_count": usage.get("prompt_tokens", 0),
            "eval_count": usage.get("completion_tokens", 0),
        }
    body = json.dumps(
        {"model": MODEL, "messages": messages, "tools": TOOLS, "stream": False}
    ).encode()
    req = urllib.request.Request(
        f"{OLLAMA}/api/chat", data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read())


def msg(role, content):
    return {"role": role, "parts": [{"type": "text", "content": content}]}


def run(mode: str, question: str):
    cached = mode == "v2"
    max_turns = 4 if mode == "v2" else 10
    sentry_sdk.new_trace()
    try:
        sentry_sdk.ai.set_conversation_id(f"deadline-sentinel-{mode}-{int(time.time())}")
    except Exception:
        pass
    messages = [
        {
            "role": "system",
            "content": "You guard deadlines. Always call urgency_report before "
            "answering. Answer in 3 short lines max, most urgent first.",
        },
        {"role": "user", "content": question},
    ]
    totals = {"input": 0, "output": 0, "chat_calls": 0, "tool_calls": 0}
    started = time.time()
    with sentry_sdk.start_span(
        name=f"invoke_agent {AGENT_NAME}",
        attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.provider.name": PROVIDER,
            "gen_ai.request.model": MODEL,
            "agent.mode": mode,
            "gen_ai.input.messages": json.dumps([msg("user", question)]),
        },
    ) as root:
        answer = ""
        for _ in range(max_turns):
            with sentry_sdk.start_span(
                name=f"chat {MODEL}",
                attributes={
                    "sentry.op": "gen_ai.chat",
                    "gen_ai.operation.name": "chat",
                    "gen_ai.provider.name": PROVIDER,
                    "gen_ai.request.model": MODEL,
                    "gen_ai.agent.name": AGENT_NAME,
                    "gen_ai.input.messages": json.dumps(
                        [msg(m["role"], str(m.get("content", ""))[:2000]) for m in messages]
                    ),
                    "gen_ai.tool.definitions": json.dumps(TOOLS),
                },
            ) as span:
                resp = chat(messages)
                totals["chat_calls"] += 1
                totals["input"] += resp.get("prompt_eval_count", 0)
                totals["output"] += resp.get("eval_count", 0)
                span.set_attribute("gen_ai.usage.input_tokens", resp.get("prompt_eval_count", 0))
                span.set_attribute("gen_ai.usage.output_tokens", resp.get("eval_count", 0))
                span.set_attribute(
                    "gen_ai.usage.total_tokens",
                    resp.get("prompt_eval_count", 0) + resp.get("eval_count", 0),
                )
                span.set_attribute("gen_ai.response.finish_reasons", json.dumps(["stop"]))
            message = resp["message"]
            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                answer = message.get("content", "").strip()
                break
            for call in calls:
                name = call["function"]["name"]
                totals["tool_calls"] += 1
                with sentry_sdk.start_span(
                    name=f"execute_tool {name}",
                    attributes={
                        "sentry.op": "gen_ai.execute_tool",
                        "gen_ai.operation.name": "execute_tool",
                        "gen_ai.tool.name": name,
                        "gen_ai.tool.call.arguments": json.dumps(
                            call["function"].get("arguments", {})
                        ),
                    },
                ) as span:
                    try:
                        result = run_tool(name, cached)
                        span.set_attribute(
                            "gen_ai.tool.call.result", json.dumps(result)[:4000]
                        )
                    except Exception as exc:  # broken tool call, recorded in trace
                        span.set_status("internal_error")
                        span.set_attribute("error.type", type(exc).__name__)
                        result = {"error": str(exc)}
                if mode == "v2":
                    # Summarize: only open items, one line each.
                    if isinstance(result, list):
                        result = [
                            f"{r['name']}: {r['hours_left']}h ({r['urgency']})"
                            for r in result
                            if not r.get("done")
                        ]
                    content = "\n".join(result) if isinstance(result, list) else json.dumps(result)
                else:
                    # v1: dump the raw result plus re-read the file into the prompt.
                    content = json.dumps(result) + "\nRAW FILE:\n" + DATA.read_text()
                messages.append({"role": "tool", "tool_call_id": call.get("id", name), "content": content})
        root.set_attribute("gen_ai.usage.input_tokens", totals["input"])
        root.set_attribute("gen_ai.usage.output_tokens", totals["output"])
        root.set_attribute("gen_ai.output.messages", json.dumps([msg("assistant", answer)]))
    elapsed = time.time() - started
    print(f"[{mode}] {answer}\n")
    print(
        f"[{mode}] chat_calls={totals['chat_calls']} tool_calls={totals['tool_calls']} "
        f"input_tokens={totals['input']} output_tokens={totals['output']} "
        f"wall={elapsed:.1f}s"
    )
    return {**totals, "wall_s": round(elapsed, 1), "answer": answer}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["v1", "v2", "both"], default="both")
    parser.add_argument(
        "--question",
        default="What deadlines need my attention first, and how long do I have?",
    )
    args = parser.parse_args()
    dsn = os.environ.get("SENTRY_DSN") or None
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        release="deadline-sentinel@0.2.0",
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    print(f"Sentry DSN: {'set, traces will be sent' if dsn else 'not set, local span print only'}")
    results = {}
    for mode in ["v1", "v2"] if args.mode == "both" else [args.mode]:
        results[mode] = run(mode, args.question)
    sentry_sdk.flush(timeout=10)
    out = Path(__file__).resolve().parent.parent / "results" / "last-run.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    print(f"results -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
