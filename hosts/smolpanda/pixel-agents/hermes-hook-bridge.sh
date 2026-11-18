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

# Debug side-channel: `touch /tmp/pa_debug` to dump every inbound payload.
# Gated on a file so it costs one stat() in the normal path and nothing else.
if [ -e /tmp/pa_debug ]; then
  printf '%s\n' "$payload" >> /tmp/pa_debug.log 2>/dev/null || true
fi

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

# ── One persona = one character ──────────────────────────────────────────
# The office keys its agent roster by session_id, and Hermes mints a fresh id
# per SESSION — so every conversation spawned a new cat named after the cwd
# ("hermes-work" x N) and the office filled with duplicates.
#
# Hermes' unit of identity is the PROFILE, so that is what the office should
# key on. Deriving it from HERMES_HOME (inherited from the gateway that spawned
# this hook) collapses all of a profile's sessions — chats, cron ticks, kanban
# cards, subagents — onto one character. That is the intent: Hermes, Atlas and
# Dossier are people, not processes.
#
# HERMES_HOME=/var/lib/hermes/.hermes          -> "hermes"   (default profile)
# HERMES_HOME=/var/lib/hermes/.hermes/profiles/atlas -> "atlas"
profile=hermes
case "${HERMES_HOME:-}" in
  */profiles/*) profile=$(basename "${HERMES_HOME%/}") ;;
esac
sid="profile:$profile"

# The office renders the nameplate from basename(projectDir), and takes
# projectDir from the event's `cwd`. Hermes' real cwd is the project being
# worked on ("hermes-work", "nix-config"), which is exactly the duplication
# this replaces. Anchor each profile to one real directory under the office's
# own state dir: the label becomes the persona ("hermes", "atlas", "dossier").
# mkdir -p keeps it honest — the path is real, not a fabricated label.
cwd="$HOME/.pixel-agents/agents/$profile"
mkdir -p "$cwd" 2>/dev/null || true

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

send() {
  curl -sS -m 2 -o /dev/null \
    -X POST "http://127.0.0.1:${PORT}/api/hooks/claude" \
    -H "Authorization: Bearer ${TOK}" \
    -H 'content-type: application/json' \
    -d "$1" 2>/dev/null || true
}

# The office adopts an external session via a SessionStart it then confirms with
# the next real event. Hermes only fires on_session_start once per session, so a
# RESUMED gateway session (a rebuild, a restart, this exact case) sends nothing
# but PreToolUse — which the office drops as an unknown session and the agent
# never appears. Self-prime: the first event we see for a session emits the
# SessionStart the office is waiting for, then the real event.
#
# Keyed on a marker file rather than memory because each hook is its own
# process. session_end clears it so a recycled id re-primes.
state_dir="${XDG_RUNTIME_DIR:-/tmp}/hermes-pixel-agents"
mkdir -p "$state_dir" 2>/dev/null || true
marker="$state_dir/session-$(printf '%s' "$sid" | tr -c 'A-Za-z0-9_-' '_')"

if [ "$ce" = SessionEnd ]; then
  # No-op on purpose. The character represents a PERSONA, not a session: ending
  # one chat must not evict Hermes from the office. The office's own idle timer
  # walks the cat to the sofa, which is the behaviour we want.
  exit 0
fi

if [ ! -e "$marker" ]; then
  : > "$marker" 2>/dev/null || true
  send "$(node -e '
    const [sid, cwd] = process.argv.slice(1);
    process.stdout.write(JSON.stringify({
      session_id: sid, hook_event_name: "SessionStart", cwd,
    }));
  ' "$sid" "$cwd" 2>/dev/null)" || true
  # Only prime once per session; a SessionStart hook itself is already the prime.
  [ "$ce" = SessionStart ] && exit 0
fi

send "$body"
exit 0
