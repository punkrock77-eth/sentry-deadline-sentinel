# Deadline Sentinel, traced with Sentry

A small tool-calling agent that guards hackathon and bounty deadlines —
and a before/after study of what its traces showed.

The model narrates; deterministic tools do the arithmetic, so hours-left
numbers are never hallucinated. Every run is one Sentry trace:

```
invoke_agent DeadlineSentinel        gen_ai.invoke_agent
├── chat <model>                     gen_ai.chat            tokens, messages
├── execute_tool urgency_report      gen_ai.execute_tool    arguments, result
└── chat <model>                     gen_ai.chat
```

## The finding

The first version re-read the raw deadline file and dumped it, plus the
full tool result, back into the prompt on every turn. Same question, same
model, same answer:

| mode | chat calls | tool calls | input tokens | output tokens |
|------|-----------|------------|--------------|---------------|
| v1 (raw dump) | 2 | 1 | 1,178 | 617 |
| v2 (cached + summarized) | 2 | 1 | 771 | 415 |

**35% fewer input tokens** for the identical answer, just by caching the
file read and summarizing tool results to one line per open item before
they re-enter the prompt. The waste was invisible in the output; it was
obvious in the trace waterfall, where the second `chat` span carried the
whole file.

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# Hosted free model (OpenRouter):
OPENROUTER_API_KEY=sk-or-... AGENT_PROVIDER=openrouter \
  AGENT_MODEL=nvidia/nemotron-3.5-lightning:free \
  .venv/bin/python src/agent.py --mode both

# Or fully local with Ollama:
ollama pull llama3.2:1b
AGENT_MODEL=llama3.2:1b .venv/bin/python src/agent.py --mode both

# Send traces to Sentry (free Developer plan includes Agent Tracing):
SENTRY_DSN=https://...@...ingest.sentry.io/... \
  OPENROUTER_API_KEY=sk-or-... AGENT_PROVIDER=openrouter \
  AGENT_MODEL=nvidia/nemotron-3.5-lightning:free \
  .venv/bin/python src/agent.py --mode both
```

Without `SENTRY_DSN` the agent still runs and prints per-run token totals.
`verify_trace.py` proves the span shape against a local capture endpoint,
no Sentry account needed:

```bash
OPENROUTER_API_KEY=sk-or-... .venv/bin/python verify_trace.py
```

## Instrumentation notes (sentry-sdk 3.1.0, manual)

- The operation goes in the `sentry.op` attribute; there is no `op=`
  argument in 3.x.
- `send_default_pii` is rejected in 3.x; model input/output capture is
  `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`.
- `sentry_sdk.new_trace()` per run, or consecutive runs collapse into one
  trace. `sentry_sdk.ai.set_conversation_id(...)` groups runs under
  Explore → Agents / Conversations.
- Close the `chat` span before opening `execute_tool`, or tool time is
  charged to model latency.
- `sentry_sdk.flush()` at the end of a CLI run, or spans never leave.

`data/deadlines.json` is the 20 Dec 2026 snapshot used for the measured
v1/v2 run, kept unchanged so the token numbers reproduce; it is not a
live portfolio. Demo video:
`docs/demo/deadline-sentinel-sentry-demo.mp4`. MIT license.
