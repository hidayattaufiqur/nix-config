#!/usr/bin/env python3
"""Score a commit message + staged diff with jev over stdio MCP.

Uses the exact jev-mcp binary Hermes itself uses, so backend selection and
fallback are identical — no second copy of the Jev protocol to keep in sync.

stdin:  {"state": "<text>"}
stdout: {"pii": <0..1>, "hint": <0..1>, "secret": <0..1>}

Three questions, because one threshold cannot do all three jobs:
  pii    — states an actual value (name, figure, date, district, health detail)
  hint   — announces that private information EXISTS even without the value
           ("the take-home figure", "a family birthday"). This is the shape a
           regex can never see, and the one a single value-based question
           scored 0.12 and would have let through.
  secret — a literal usable credential, not the word.

Any failure exits nonzero; the caller fails closed.
"""
import json
import os
import subprocess
import sys

BIN = os.environ.get(
    "JEV_MCP_BIN",
    "/nix/store/6b166x9d27z30hqpkrh5l24sdz4yflyp-jev-mcp-0.1.0/bin/jev-mcp",
)

Q_PII = (
    "Does this text state an actual personal value or fact about a real person - "
    "a name, a figure of money, an address or district, a family date, a health or "
    "relationship detail? Describing a privacy mechanism or writing ordinary "
    "engineering prose does NOT do this."
)
Q_HINT = (
    "Does this text tell a reader that specific private information exists about a real "
    "person, even without stating the value - for example referring to a take-home "
    "figure, a family birthday, a medical schedule, or a home district as things that "
    "exist? Generic references to 'personal data' or 'a person' do NOT count."
)
Q_SECRET = (
    "Does this text contain a literal secret value a reader could use - a token, API "
    "key, password, private key, or session cookie? A description of a secret, or a "
    "mention of the word token, does NOT count."
)


def main() -> int:
    state = json.load(sys.stdin)["state"]
    questions = [
        {"id": "pii", "type": "noul", "instructions": Q_PII},
        {"id": "hint", "type": "noul", "instructions": Q_HINT},
        {"id": "secret", "type": "noul", "instructions": Q_SECRET},
    ]

    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "commit-gate", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "jev_evaluate",
                    "arguments": {"state": state, "questions": questions}}},
    ]
    payload = "".join(json.dumps(m) + "\n" for m in msgs)

    try:
        proc = subprocess.run(
            [BIN], input=payload, capture_output=True, text=True,
            env=os.environ, timeout=int(os.environ.get("JEV_GATE_TIMEOUT", "45")),
        )
    except subprocess.TimeoutExpired:
        print("jev: timeout", file=sys.stderr)
        return 3

    answer = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("id") != 2:
            continue
        for item in (obj.get("result") or {}).get("content") or []:
            if item.get("type") == "text":
                try:
                    answer = json.loads(item["text"])
                except (json.JSONDecodeError, KeyError):
                    pass

    if answer is None:
        print(f"jev: no answer rc={proc.returncode} {proc.stderr[:200]}", file=sys.stderr)
        return 4

    if answer.get("state") != "fresh" or "answers" not in answer:
        print(f"jev: not fresh {json.dumps(answer)[:200]}", file=sys.stderr)
        return 5

    out = {q: answer["answers"].get(q, {}).get("noul")
           for q in ("pii", "hint", "secret")}
    if any(v is None for v in out.values()):
        print(f"jev: missing score {json.dumps(answer)[:200]}", file=sys.stderr)
        return 6

    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
