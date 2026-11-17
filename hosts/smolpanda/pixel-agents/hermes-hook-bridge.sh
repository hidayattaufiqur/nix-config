#!/usr/bin/env bash
# Hermes shell hook -> pixel-agents office bridge.
#
# Hermes fires shell hooks for its own lifecycle (VALID_HOOKS in
# hermes_cli/plugins.py). The office speaks Claude Code's hook vocabulary
# (SessionStart / PreToolUse / PostToolUse / Stop / SubagentStart / SubagentStop)
# and accepts them on POST /api/hooks/claude behind a bearer token. This maps
# one to the other, so neither side needs patching.
#
# Why a shell hook and not a provider plugin: the office's provider registry
# (server/src/providers/) is compile-time, so adding "hermes" means forking or
# vendoring upstream. The HTTP endpoint is part of its published AsyncAPI
# contract, so a 40-line shim is the whole integration.
#
# Contract: emits NOTHING on stdout and always exits 0. Hermes parses hook
# stdout as a decision payload; noise here could block a tool call, and a
# timeout must never stall a turn. All failures are swallowed by design.
set -uo pipefail

PORT=${PIXEL_AGENTS_PORT:-3199}
TOKEN_FILE=${PIXEL_AGENTS_TOKEN_FILE:-$HOME/.pixel-agents/standalone-token}

# No token file => the office was never started as this user. Nothing to report to.
TOK=$(cat "$TOKEN_FILE" 2>/dev/null) || exit 0
[ -n "$TOK" ] || exit 0

payload=$(cat)

# node is a hard dependency of the office itself, so it is always present here;
# jq is not guaranteed in a hook's minimal PATH.
#
# One value per line, read with readarray: tab/space delimited `read` collapses
# runs of IFS whitespace, so an empty tool_name (every session event) silently
# shifted cwd into the session id. Empty lines survive readarray.
mapfile -t fields < <(
  printf '%s' "$payload" | node -e '
    let s = "";
    process.stdin.on("data", d => s += d).on("end", () => {
      let p = {};
      try { p = JSON.parse(s); } catch {}
      // Strip newlines: they are the wire separator.
      const one = v => String(v ?? "").replace(/[\r\n]+/g, " ");
      process.stdout.write([
        one(p.hook_event_name),
        one(p.tool_name),
        one(p.session_id || "hermes"),
        one(p.cwd || process.env.HOME),
      ].join("\n") + "\n");
    });
  ' 2>/dev/null
) || exit 0

event=${fields[0]:-}
tool=${fields[1]:-}
sid=${fields[2]:-hermes}
cwd=${fields[3]:-$HOME}

case "$event" in
  on_session_start)                    ce=SessionStart ;;
  on_session_end | on_session_finalize) ce=SessionEnd ;;
  pre_llm_call)                        ce=UserPromptSubmit ;;
  post_llm_call)                       ce=Stop ;;
  subagent_start)                      ce=SubagentStart ;;
  subagent_stop)                       ce=SubagentStop ;;
  pre_tool_call | post_tool_call)
    if [ "$event" = pre_tool_call ]; then ce=PreToolUse; else ce=PostToolUse; fi
    # Collapse Hermes' tool namespace onto the names the office knows, because
    # the sprite animation is chosen from the tool name (write => typing at the
    # desk, read => reading, anything else => typing).
    case "$tool" in
      read_file | search_files | skills_list | skill_view | web_extract | web_search) tool=Read ;;
      write_file | patch)                                                             tool=Edit ;;
      *)                                                                              tool=Bash ;;
    esac
    ;;
  *) exit 0 ;;
esac

body=$(node -e '
  const [sid, ev, tool, cwd] = process.argv.slice(1);
  const o = { session_id: sid, hook_event_name: ev, cwd };
  if (tool) o.tool_name = tool;
  process.stdout.write(JSON.stringify(o));
' "$sid" "$ce" "$tool" "$cwd" 2>/dev/null) || exit 0

curl -sS -m 2 -o /dev/null \
  -X POST "http://127.0.0.1:${PORT}/api/hooks/claude" \
  -H "Authorization: Bearer ${TOK}" \
  -H 'content-type: application/json' \
  -d "$body" 2>/dev/null || true

exit 0
