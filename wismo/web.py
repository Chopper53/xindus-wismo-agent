"""Three web pages over one server (HTTP only; the desk logic is in desk.py):

  /          customer chat: what the buyer sees, nothing else
  /ops       ops inbox for a support person: what needs them, in plain words, reply, approve, close tasks
  /ops/tech  technical portal: every stage, API call, LLM call, check, scenario and eval

  python -m wismo.web            # http://localhost:8765
  python -m wismo.web --offline  # force the rule-based agent

Standard library only. Cases and chats are saved to SQLite (data/wismo.db, see store.py), so a
restart keeps the history. A real deployment would add a queue and auth in front of /ops.
"""

from __future__ import annotations

import argparse
import json
import os
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from . import tracing
from .config import ROOT
from .desk import NEEDS_PERSON, Desk
from .inbox import inbox_item
from .partners import CODE_MAP, PARTNER_API, PARTNER_REF
from .pipeline import Pipeline
from .store import Store

STATIC = Path(__file__).with_name("static")


def make_handler(desk: Desk):
    pipeline = desk.pipeline
    info = {"agent": pipeline.agent.name, "mode": getattr(pipeline.agent, "mode", "-"), "router": pipeline.router.name,
            "now": pipeline.network.now.isoformat(), "langfuse": tracing.ENABLED,
            "shipments": [{"id": s.id, "scenario": s.scenario} for s in pipeline.network.shipments]}
    pages = {"/": "customer.html", "/ops": "inbox.html", "/ops/tech": "ops.html"}
    scenarios = [{"id": s.id, "scenario": s.scenario, "seller": s.seller, "origin": s.origin,
                  "destination": s.destination, "promised_delivery": s.promised_delivery, "refs": s.refs,
                  "simulate": s.simulate, "feeds": s.feeds} for s in pipeline.network.shipments]
    partners = [{"partner": p, **api, "ref_field": PARTNER_REF[p],
                 "codes": {code: m.value for code, m in CODE_MAP[p].items()}} for p, api in PARTNER_API.items()]

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status: int = 200) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _body(self) -> dict:
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")

        def do_GET(self):
            path = self.path.split("?")[0]
            parts = path.strip("/").split("/")
            if path in pages:
                return self._send(200, (STATIC / pages[path]).read_bytes(), "text/html; charset=utf-8")
            if path == "/api/info":
                return self._json(info)
            if path == "/api/health":
                return self._json({"ok": True, "agent": info["agent"], "mode": info["mode"],
                                   "langfuse": info["langfuse"], "cases": len(desk.cases)})
            if parts[:2] == ["api", "chat"] and len(parts) == 3:
                with desk.lock:
                    return self._json({"messages": [asdict(m) for m in desk.chats.get(parts[2], [])],
                                       "typing": parts[2] in desk.typing})
            if path == "/api/inbox":
                with desk.lock:
                    open_by_chat: dict[str, int] = {}
                    for c in desk.cases.values():
                        if c.state in NEEDS_PERSON:
                            open_by_chat[c.session] = open_by_chat.get(c.session, 0) + 1
                    items = [inbox_item(c, [asdict(m) for m in desk.chats.get(c.session, [])],
                                        open_by_chat.get(c.session, 0) - (c.state in NEEDS_PERSON))
                             for c in reversed(desk.cases.values())]
                return self._json({"items": items, "counts": {
                    "needs_you": sum(i["needs_you"] for i in items),
                    "tasks_open": sum(i["task_open"] for i in items),
                    "partner_waiting": sum((i["partner"] or {}).get("state") == "queued" for i in items),
                    "auto": sum(i["auto_reply"] for i in items),
                    "by_you": sum(i["state"] == "human_sent" for i in items), "total": len(items)}})
            if path == "/api/scenarios":
                return self._json(scenarios)
            if path == "/api/partners":
                return self._json(partners)
            if path == "/api/evals":  # saved eval runs (python -m evals.run_evals), newest first
                runs = [json.loads(f.read_text()) | {"file": f.name}
                        for f in sorted((ROOT / "evals" / "results").glob("*.json"),
                                        key=lambda f: f.stat().st_mtime, reverse=True)]
                cases = yaml.safe_load((ROOT / "evals" / "cases.yaml").read_text())
                return self._json({"runs": runs, "cases": cases})
            if path == "/api/cases":
                with desk.lock:
                    return self._json([c.summary() for c in reversed(desk.cases.values())])
            if parts[:2] == ["api", "cases"] and len(parts) == 3 and parts[2] in desk.cases:
                with desk.lock:
                    return self._json(asdict(desk.cases[parts[2]]))
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            parts, body = self.path.strip("/").split("/"), self._body()
            if parts == ["api", "chat"]:
                text, session = str(body.get("message", "")).strip()[:2000], str(body.get("session", ""))[:40]
                if not text or not session:
                    return self._json({"error": "message and session are required"}, 400)
                return self._json(desk.receive(session, text).summary())
            if parts == ["api", "run"]:  # ops: run a scenario as if a customer asked about it
                text = str(body.get("message", "")).strip()[:2000]
                if not text:
                    return self._json({"error": "message is required"}, 400)
                return self._json(desk.receive("ops-" + uuid.uuid4().hex[:6], text, source="scenario").summary())
            if parts[:2] == ["api", "cases"] and len(parts) == 4 and parts[2] in desk.cases:
                if parts[3] == "approve":
                    return self._json(asdict(desk.approve(parts[2], str(body.get("text", "")))))
                if parts[3] == "task-done":
                    return self._json(asdict(desk.task_done(parts[2])))
                if parts[3] == "approve-partner":
                    return self._json(asdict(desk.approve_partner(parts[2])))
            self._json({"error": "not found"}, 404)

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--db", default=os.getenv("WISMO_DB", str(ROOT / "data" / "wismo.db")),
                        help="SQLite file for cases and chats (':memory:' to keep nothing)")
    args = parser.parse_args()
    desk = Desk(Pipeline(offline=args.offline), Store(args.db))
    server = ThreadingHTTPServer((args.host, args.port), make_handler(desk))
    print(f"Customer chat: http://localhost:{args.port}/   Ops console: http://localhost:{args.port}/ops   "
          f"(agent: {desk.pipeline.agent.name})")
    server.serve_forever()


if __name__ == "__main__":
    main()
