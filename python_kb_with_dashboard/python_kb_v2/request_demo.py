#!/usr/bin/env python3
import argparse
import sys
import time
import uuid

try:
    import requests
except ImportError:
    print("install requests first: pip install requests")
    sys.exit(1)


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:18080/test/vapi")
    parser.add_argument("--questions", default="Questions.txt")
    parser.add_argument("--agent-id", default="agent-demo-001")
    parser.add_argument("--api-key", default="test-api-key-001")
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--timeout", type=int, default=60)
    return parser.parse_args()


def load_questions(path: str):
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.startswith("#")]


def payload_for(query: str, agent_id: str, api_key: str):
    tool_call_id = f"call_{uuid.uuid4().hex[:24]}"
    return {
        "agentId": agent_id,
        "apiKey": api_key,
        "message": {
            "toolCalls": [
                {
                    "id": tool_call_id,
                    "type": "function",
                    "function": {
                        "name": "retrieve_answer_context",
                        "arguments": {"query": query},
                    },
                }
            ]
        },
    }


def main():
    args = parse_args()
    questions = load_questions(args.questions)
    for idx, query in enumerate(questions, start=1):
        started = time.perf_counter()
        response = requests.post(
            args.url,
            json=payload_for(query, args.agent_id, args.api_key),
            timeout=args.timeout,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        print(f"[{idx}/{len(questions)}] {query}")
        print(f"status={response.status_code} elapsed={elapsed_ms:.0f}ms")
        print(response.text)
        print("-" * 60)
        if idx < len(questions):
            time.sleep(args.delay)


if __name__ == "__main__":
    main()
