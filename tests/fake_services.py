"""One local HTTP server standing in for the Wauldo API and the main LLM."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOOD = "Rust was first released in 2010 by Mozilla Research."
BAD = "Rust was first released in 1999 by Google."
WEAK = "Rust was maybe released in 2010."
CONTEXT = "Rust was first released in 2010 by Mozilla Research."


class FakeServices:
    """Blocks any text containing "1999", reviews any containing "maybe"."""

    def __init__(self):
        self.answer = GOOD
        self.status = 200
        self.headers = {}
        self.delay = 0.0
        self.raw_body = None
        self.checks = []  # bodies received by /v1/fact-check and /v1/verify
        self.llm_calls = 0
        services = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self._json({"object": "list", "data": []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if self.path.endswith("/chat/completions"):
                    services.llm_calls += 1
                    self._completion(body.get("stream"))
                    return
                services.checks.append(body)
                time.sleep(services.delay)
                if services.status != 200:
                    self._json({"error": body["text"]}, services.status, services.headers)
                elif services.raw_body is not None:
                    self._json(services.raw_body)
                elif self.path.endswith("/v1/verify"):
                    self._json(citation_verdict(body))
                else:
                    self._json(fact_check_verdict(body))

            def _json(self, payload, status=200, headers=None):
                data = json.dumps(payload).encode()
                self.send_response(status)
                for name, value in {**(headers or {}), "content-length": len(data)}.items():
                    self.send_header(name, str(value))
                self.send_header("content-type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client timed out, as some tests intend

            def _completion(self, stream):
                base = {"id": "c", "created": 0, "model": "fake"}
                if not stream:
                    message = {"role": "assistant", "content": services.answer}
                    choice = {"index": 0, "message": message, "finish_reason": "stop"}
                    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
                    kind = "chat.completion"
                    self._json({**base, "object": kind, "choices": [choice], "usage": usage})
                    return
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                self.close_connection = True
                words = services.answer.replace(" ", " \0").split("\0")
                deltas = [({"role": "assistant", "content": w}, None) for w in words]
                for delta, reason in [*deltas, ({}, "stop")]:
                    choice = {"index": 0, "delta": delta, "finish_reason": reason}
                    chunk = {**base, "object": "chat.completion.chunk", "choices": [choice]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def fact_check_verdict(body):
    text = body["text"]
    if "1999" in text:
        verdict, action, rate, reason = "rejected", "block", 1.0, "numerical_mismatch"
    elif "maybe" in text:
        verdict, action, rate, reason = "weak", "review", 0.4, "insufficient_evidence"
    else:
        verdict, action, rate, reason = "verified", "allow", 0.0, None
    claim = {
        "text": text[:80],
        "claim_type": "Fact",
        "supported": action == "allow",
        "confidence": 0.9,
        "confidence_label": "high",
        "verdict": verdict,
        "action": action,
        "reason": reason,
        "evidence": CONTEXT,
    }
    return {
        "verdict": verdict,
        "action": action,
        "hallucination_rate": rate,
        "mode": body["mode"],
        "total_claims": 1,
        "supported_claims": int(claim["supported"]),
        "confidence": 0.9,
        "claims": [claim],
        "relevance": {"score": 0.9, "verdict": "relevant"} if body.get("query") else None,
        "processing_time_ms": 1,
    }


def citation_verdict(body):
    cited = "[1]" in body["text"]
    return {
        "citation_ratio": float(cited),
        "has_sufficient_citations": cited,
        "sentence_count": 1,
        "citation_count": int(cited),
        "uncited_sentences": [] if cited else [body["text"]],
        "processing_time_ms": 1,
    }
