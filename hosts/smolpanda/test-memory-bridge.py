#!/usr/bin/env python3
"""Self-test without a memory server: python3 test-memory-bridge.py"""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("bridge", Path(__file__).with_name("memory-bridge.py"))
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
sent = []
bridge.post = lambda path, body: sent.append((path, body)) or {"results": [{"text": "x", "mentioned_at": "2026-01-02T00:00"}]}


def tool(name, **args):
    return bridge.answer({"method": "tools/call", "params": {"name": name, "arguments": args}}, "test")


MIXED = "a1B2" * 10
refuse = [f"{label}{sep}{MIXED[:12]}" for label in ("password", "api_key", "token", "kata sandi", "client secret")
          for sep in (": ", "=", " is ")]
refuse += [f"{prefix}{MIXED}" for prefix in ("ghp_", "sk-proj-", "ntn_", "")]
refuse += [".".join(["eyJ" + MIXED[:12]] * 2), " ".join(["-----BEGIN", "RSA", "PRIVATE", "KEY-----"])]
allow = [
    "Budi moved to the finance team on 5 January 2027.", "They use a password manager now.",
    "The client wants the token refresh fixed before go-live.", "Decision: DOT_SalesInvoiceSummaryController stays.",
    "Ticket ABC-1234 is about the grinding output report in PROD.", "Password rotation is due in March.",
]
for text in refuse:
    n = len(sent)
    assert tool("memory_save", fact=text, about="x").get("isError") and len(sent) == n, f"saved: {text[:20]}"
for text in allow:
    assert "isError" not in tool("memory_save", fact=text, about="x"), f"refused: {text}"
assert sent[-1][1]["items"][0]["tags"] == ["source:test"]
assert tool("memory_save", fact="a " * 3000, about="x")["isError"]
assert tool("memory_search", query="q")["content"][0]["text"] == "- x [2026-01-02]"
assert tool("delete_bank")["isError"] and tool("memory_search")["isError"]
assert [t["name"] for t in bridge.answer({"method": "tools/list"}, "t")["tools"]] == ["memory_search", "memory_save"]
assert bridge.answer({"method": "resources/list"}, "t") is None
print(f"ok  {len(refuse)} refused, {len(allow)} allowed, only search and save offered")
