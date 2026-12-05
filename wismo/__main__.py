"""Command line.

  python -m wismo ask "where is XD-10011?"     one message, full detail
  python -m wismo chat                         interactive chat
  python -m wismo replay                       one-line summary for every mock shipment
Add --offline to force the rule-based agent (no API key needed).
"""

from __future__ import annotations

import argparse
import uuid

from .pipeline import Pipeline
from .render import render


def main() -> None:
    parser = argparse.ArgumentParser(prog="wismo", description="Where's my shipment? agent")
    parser.add_argument("--offline", action="store_true", help="use the rule-based agent, no LLM")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="answer one message")
    ask.add_argument("message")
    sub.add_parser("chat", help="interactive chat")
    sub.add_parser("replay", help="run every mock shipment")
    args = parser.parse_args()

    pipeline = Pipeline(offline=args.offline)
    print(f"(agent: {pipeline.agent.name})\n")

    if args.command == "ask":
        print(render(pipeline.handle(args.message), verbose=True))
    elif args.command == "chat":
        session = uuid.uuid4().hex[:12]
        print("Ask about a shipment (Ctrl-D to quit).")
        while True:
            try:
                message = input("\nyou> ").strip()
            except EOFError:
                break
            if message:
                print(render(pipeline.handle(message, session_id=session)))
    else:
        for shipment in pipeline.network.shipments:
            r = pipeline.handle(f"Where is my parcel {shipment.id}?", tags=["replay"])
            print(f"{shipment.id}  {r.verdict.status:19} {r.decision.action.value:13} {shipment.scenario}")


if __name__ == "__main__":
    main()
