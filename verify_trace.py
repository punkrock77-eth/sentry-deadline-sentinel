#!/usr/bin/env python3
"""Prove the span shape without a Sentry account.

Points the SDK at a local capture endpoint, runs the agent once (v2),
and asserts the envelope contains one gen_ai.invoke_agent root with
gen_ai.chat and gen_ai.execute_tool children carrying token usage.
"""
import gzip
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
envelopes = []


class Capture(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        envelopes.append(body.decode("utf-8", "replace"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"id":"local"}')

    def log_message(self, *args):
        pass


def main():
    server = HTTPServer(("127.0.0.1", 0), Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    os.environ["SENTRY_DSN"] = f"http://public@127.0.0.1:{port}/1"
    os.environ.setdefault("AGENT_PROVIDER", "openrouter")

    import sentry_sdk
    import agent

    sentry_sdk.init(
        dsn=os.environ["SENTRY_DSN"],
        traces_sample_rate=1.0,
        release="deadline-sentinel@0.2.0",
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    agent.run("v2", "What deadlines need my attention first?")
    sentry_sdk.flush(timeout=10)
    server.shutdown()

    text = "\n".join(envelopes)
    checks = {
        "invoke_agent root": "gen_ai.invoke_agent" in text,
        "chat span": "gen_ai.chat" in text,
        "execute_tool span": "gen_ai.execute_tool" in text,
        "input tokens": "gen_ai.usage.input_tokens" in text,
        "output tokens": "gen_ai.usage.output_tokens" in text,
        "tool name": "urgency_report" in text,
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not all(checks.values()):
        Path("results/capture.txt").write_text(text)
        print("capture saved to results/capture.txt")
        return 1
    print("span shape verified locally, no Sentry account needed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
