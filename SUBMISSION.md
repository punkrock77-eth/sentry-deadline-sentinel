---
title: My deadline agent re-read the same file into every prompt — Sentry traces showed the 35% token tax
published: false
tags: sentrychallenge, ai, python, agents
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

**Deadline Sentinel** guards my hackathon and bounty deadlines. It is a
small tool-calling agent with one rule: the model narrates, deterministic
tools do the arithmetic, so "hours left" numbers are never hallucinated.
Ask it what needs attention and it calls `urgency_report`, then answers
most-urgent-first.

It runs on a free hosted model (`nvidia/nemotron-3.5-lightning:free` via
OpenRouter) or fully local on Ollama. Code (MIT):
https://github.com/punkrock77-eth/sentry-deadline-sentinel

Demo (70s, real run, v1 vs v2):
https://github.com/punkrock77-eth/sentry-deadline-sentinel/blob/master/docs/demo/deadline-sentinel-sentry-demo.mp4

## How I Traced My Agent with Sentry

No framework, so manual Agent Tracing instrumentation with
`sentry-sdk` 3.1.0. One run is one trace:

```
invoke_agent DeadlineSentinel        gen_ai.invoke_agent
├── chat <model>                     gen_ai.chat
├── execute_tool urgency_report      gen_ai.execute_tool
└── chat <model>                     gen_ai.chat
```

`chat` spans carry `gen_ai.usage.input_tokens` /
`gen_ai.usage.output_tokens` straight from the provider's usage field,
plus input/output messages. `execute_tool` spans carry
`gen_ai.tool.name`, arguments, and result; a failed tool sets error
status and `error.type`. Each run gets a conversation ID via
`sentry_sdk.ai.set_conversation_id(...)`, so v1 and v2 runs land as
separate conversations under Explore → Agents, ready to diff once traces
are sent with a DSN.

[SCREENSHOT: Agents overview, v1 vs v2 conversations]
[SCREENSHOT: v1 trace waterfall, second chat span input tokens]
[SCREENSHOT: v2 trace waterfall]

Gotchas the docs don't say out loud: in SDK 3.x the operation goes in
the `sentry.op` attribute (no `op=` argument), `send_default_pii` is
rejected outright (use `data_collection={"gen_ai": {...}}`), consecutive
runs collapse into one trace until you call `sentry_sdk.new_trace()`,
and a CLI run needs `sentry_sdk.flush()` or spans never leave the
process.

## What the Traces Showed

Same question, same model, same correct answer:

| mode | chat calls | tool calls | input tokens | output tokens |
|------|-----------|------------|--------------|---------------|
| v1 | 2 | 1 | 1,178 | 617 |
| v2 | 2 | 1 | 771 | 415 |

v1 re-read the raw deadline file and dumped it — plus the full tool
result — back into the prompt on every turn. Nothing in the output
hinted at it. In the waterfall it was unmissable: the second `chat`
span's input ballooned with text the model had already seen.

## How I Fixed It

Cache the file read, summarize tool results to one line per open item
before they re-enter the prompt, cap the loop. **35% fewer input
tokens**, identical answer. `verify_trace.py` in the repo proves the
span shape against a local capture endpoint, so anyone can check the
instrumentation without a Sentry account.

## Bonus

Conversations: each run gets its own conversation ID, so v1 and v2 land
as separate conversations in Explore → Agents when traces are sent with
a DSN. The token diff above was read from the provider usage fields in
the local run and cross-checked with `verify_trace.py`. Wasted tokens: the
raw-file dump was exactly that — see the table.
