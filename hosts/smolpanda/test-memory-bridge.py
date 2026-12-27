#!/usr/bin/env python3
"""Self-test without a memory server: python3 test-memory-bridge.py"""
import importlib.util
import time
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
LABELS = ("DB_PASSWORD", "SERVICE_API_KEY", "APP_TOKEN", "PRIVATE_KEY", "SECRET_KEY", "clientSecret", "access token",
          "private key", "passphrase", "Kata sandi", "DB_KATA_SANDI", "recovery code", "PIN", "password",
          "token-prod", "prod-db-password-2", "X-Api-Key",
          "kunci_api", "APP_KUNCI_API_PROD", "KUNCI-API-PROD")
refuse += [f"{label}{sep}{value}" for label in LABELS for sep in ("=", ": ", " is ", " = \"")
           for value in ("abc12", "abcdefgh", "two short words")]
refuse += [f"The password {rest}" for rest in ("for the test server is abc12", "of the vault changed to abc-12", "abc12x")] + ["abc-12x is the new password"]
refuse += [f"{{\"{label}\":\"{value}\"}}" for label in LABELS for value in ("x", "abc 12")]
refuse += [f"Authorization: Bearer {value}" for value in ("abcdefgh1", "abcdefghijkl", MIXED)]
refuse += [ "postgres://" + "user:abc" + "@host/db", "Note.\nThe " + "pwd" + ": x"]
allow = [
    "Budi moved to the finance team on 5 January 2027.", "They use a password manager now.",
    "The client wants the token refresh fixed before go-live.", "Decision: DOT_SalesInvoiceSummaryController stays.",
    "Ticket ABC-1234 is about the grinding output report in PROD.", "Password rotation is due in March.",
    "They store passwords in Bitwarden since 26 December 2026.", "Spinning: the pinned kernel is 6.12.",
    "The token budget was discussed with Siti on 3 March.", "Key decision: the hours page stays public.",
    "The client uses Key Vault for secrets, decided in the design meeting.", "Their secretary is Rina.",
    "Go-live moved to 14:30 on 1 February 2027.", "Three phases: design, build, test.", "Agreed with Budi: no change to DOT_SalesInvoiceSummaryController.",
    "The board is at https://example.org/wiki/Main_Page now.",
]
refuse += [pair.format(name, "x7") for name in ("ANY_NAME", "anything", "any-name")
           for pair in ("{}={}", "export {} = {}", '{{"{}": "{}"}}', "'{}': '{}'")]
refuse += [f'{{"offset": {value}}}' for value in ("-5", "-1.5", ".5", "true", "null", "[1]")]
for text in refuse:
    n = len(sent)
    assert tool("memory_save", fact=text, about="x").get("isError") and len(sent) == n, f"saved: {text[:20]}"
for text in allow:
    assert "isError" not in tool("memory_save", fact=text, about="x"), f"refused: {text}"
start = time.monotonic()
for part in ("_key", "a", "a_b-", "x:", "password-", "= ", "eyJ"):
    bridge.SECRET.search((part * 4000)[:4000])
assert time.monotonic() - start < 10, "the filter hangs on repeated text"
assert sent[-1][1]["items"][0]["tags"] == ["source:test"]
assert tool("memory_save", fact="a " * 3000, about="x")["isError"]
assert tool("memory_search", query="q")["content"][0]["text"] == "- x [2026-01-02]"
assert tool("delete_bank")["isError"] and tool("memory_search")["isError"]
assert [t["name"] for t in bridge.answer({"method": "tools/list"}, "t")["tools"]] == ["memory_search", "memory_save"]
assert bridge.answer({"method": "resources/list"}, "t") is None
print(f"ok  {len(refuse)} refused, {len(allow)} allowed, only search and save offered")
