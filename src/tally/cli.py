"""Tally from the terminal.

tally serve [--host H] [--port P]   the web chat (what the container runs)
tally chat                          a conversation in the terminal
tally settle "message"              one message, print the structured answer
tally resume SESSION_ID             finish a turn a client abandoned
tally eval                          the 13 eval cases; exits non-zero on failure
"""

import argparse
import os
import sys
from typing import Any

import logfire

from tally.settings import Settings, get_settings


def _print(text: str) -> None:
    print(text, end="", flush=True)


def _setup() -> Settings:
    settings = get_settings()
    settings.export_keys()
    # Sends the client's spans when LOGFIRE_TOKEN is set; otherwise nothing leaves the process.
    logfire.configure(service_name="tally", send_to_logfire="if-token-present", console=False)
    return settings


def main() -> None:
    reconfigure: Any = getattr(sys.stdout, "reconfigure", None)  # £ on a Windows console
    if reconfigure is not None:
        reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="tally")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("chat")
    settle = sub.add_parser("settle")
    settle.add_argument("message")
    resume = sub.add_parser("resume")
    resume.add_argument("session_id")
    sub.add_parser("eval")
    args = parser.parse_args()

    settings = _setup()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set (environment or .env)")

    if args.command == "serve":
        import copy

        import uvicorn
        from uvicorn.config import LOGGING_CONFIG

        from tally.web.app import create_app

        # uvicorn's own logging, minus the probes' /healthz lines in the access log.
        log_config = copy.deepcopy(LOGGING_CONFIG)
        log_config["filters"] = {"hide_health_checks": {"()": "tally.web.app.HideHealthChecks"}}
        log_config["handlers"]["access"]["filters"] = ["hide_health_checks"]
        uvicorn.run(create_app(settings), host=args.host, port=args.port, log_config=log_config)
        return
    if args.command == "eval":
        from tally.evals import main as run_evals

        run_evals()
        return

    import anthropic

    from tally.client import Conversation, Turn

    client = anthropic.Anthropic()

    def summary(convo: Conversation, turn: Turn) -> None:
        print()
        if turn.rejections:
            print(f"[rejected and retried: {turn.rejections}]")
        u = convo.usage()
        print(
            f"[agent v{convo.agent_version} | {turn.stop_reason} | sandbox: {turn.used_sandbox} | "
            f"${u.priced_usd():.4f} | {u.active_seconds:.0f}s running | {convo.session_id}]"
        )

    if args.command == "settle":
        convo = Conversation.start(client, settings, title="tally settle")
        turn = convo.send(args.message, on_text=_print)
        summary(convo, turn)
        if turn.output is not None:
            print(turn.output.model_dump_json(indent=2))
    elif args.command == "resume":
        convo = Conversation.open(client, args.session_id)
        if (convo.agent_id, convo.agent_version) != (settings.agent_id, settings.agent_version):
            sys.exit(
                f"{convo.session_id} was started on {convo.agent_id} v{convo.agent_version}; "
                f"this release is {settings.agent_id} v{settings.agent_version}. Not resuming it."
            )
        turn = convo.resume()
        print(turn.reply, end="")
        summary(convo, turn)
    else:
        convo = Conversation.start(client, settings, title="tally chat")
        print(f"Agent v{convo.agent_version}, session {convo.session_id}. Empty line to quit.")
        while text := input("\n> ").strip():
            turn = convo.send(text, on_text=_print)
            summary(convo, turn)
