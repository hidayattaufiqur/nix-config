#!/usr/bin/env python3
"""Post-switch: restart one gateway at a time and prove Hindsight recall still works.

Runs as ROOT from the hermes-rebuild oneshot, after `nixos-rebuild switch` succeeds.
That is the only place this can run: the gateways are system units and the agent is
uid 1000 with no sudo, so an agent-side restart is impossible by construction -- and a
restart issued from inside a gateway would be killed by the SIGTERM it propagates.

Design constraints, each one from a defect in the first attempt:

1. Two different questions, two different probes, and neither is faked:

   - "does the provider answer, for this bank, at this URL?" -> an HTTP recall against
     the resolved api_url. This runs as root because root is what the unit gives us;
     it is a network call, so the calling user is irrelevant to the answer.
   - "is the gateway's OWN install configured for hindsight?" -> `runuser -u smolpanda`
     with the profile's HOME/HERMES_HOME/USER, running `hermes memory status` and
     requiring `Provider: hindsight`. This is the check that a root HTTP call cannot
     make: it exercises the same config resolution the gateway process uses.

2. Pass is an EXIT CODE plus a RESULT COUNT, never a text grep. In the first attempt
   "pass" required a 20+ letter word (rare in real output) and "fail" matched
   "error|failed", which any recalled memory about this very gate contains. A check
   that reports FAIL on a working system is worse than no check.

3. The API URL is NOT read from /proc/<pid>/environ. Measured on 2026-12-05: the
   hermes-agent process environ has 29 vars and ZERO HINDSIGHT_* entries, because
   load_hermes_dotenv(override=True) mutates os.environ in-memory after exec -- /proc
   shows the exec-time stack, not the resolved config.

   The EXPECTED value comes from the Nix option, passed in as --expect-url by the
   unit. Reading it back out of config.yaml would compare that file to itself and
   could never fail: config.yaml is generated FROM the Nix option, so both sides of
   the comparison would move together and a wrong option would look correct.

4. Stop at the first failure. A broken key takes every gateway down with it; one
   working gateway is worth more than three dead ones, and the operator needs the
   others still serving.

Provider scope: Hindsight is configured for the DEFAULT profile only
(memory.provider = "hindsight" in hermes.nix is under the default profile's block).
atlas and dossier carry no memory block, so 'recall works there' was never a true
statement and must not be asserted as one. For them this script verifies the unit
restarts clean AND that it starts with no Hindsight error in its journal.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERMES = "/run/current-system/sw/bin/hermes"
# Absolute, because a bare name is not on the agent PATH and a missing runuser would
# surface as "provider not configured" -- a false FAIL blamed on the wrong thing.
RUNUSER = "/run/current-system/sw/bin/runuser"
PROFILES_DIR = Path("/var/lib/hermes/.hermes")
TIMEOUT_START = 60
SETTLE = 12
RECALL_TIMEOUT = 180
RECALL_QUERY = "commit gate policy"
# A handful of results is the pass bar: 0 means the provider answered with nothing,
# which is what a wrong key, wrong bank or unreachable server all look like.
MIN_RESULTS = 1
# A rotation restarts the container on the same switch; this is how long to wait for it.
SERVER_WAIT = 60


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}", flush=True)


def sh(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=kw.pop("timeout", 60), **kw)


def unit_prop(unit: str, prop: str) -> str:
    r = sh(["/run/current-system/sw/bin/systemctl", "show", unit, f"-p{prop}", "--value"])
    return r.stdout.strip()


def profile_env(profile: str) -> dict[str, str]:
    """The environment the gateway unit itself gives its child.

    User/HOME/HERMES_HOME are what decide which .env and which config.yaml hermes
    reads; getting them wrong makes the probe test a different installation.
    """
    home = PROFILES_DIR if profile == "default" else PROFILES_DIR / "profiles" / profile
    env = {
        "PATH": "/run/current-system/sw/bin:/usr/bin:/bin",
        "HOME": "/home/smolpanda",
        "HERMES_HOME": str(home),
        "USER": "smolpanda",
        "LOGNAME": "smolpanda",
    }
    return env


def bank_id(expect_bank: str = "") -> str:
    """The bank to probe, from the env the gateway loads -- not a hardcoded name.

    HINDSIGHT_BANK_ID is what the provider reads, so a renamed bank must move this
    probe with it. Hardcoding "hermes-agent" would keep passing after a rename while
    the gateways read a different bank, which is the worst kind of green.
    """
    if expect_bank:
        return expect_bank
    envf = PROFILES_DIR / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("HINDSIGHT_BANK_ID="):
                return line.split("=", 1)[1].strip()
    return "hermes"


def provider_status(profile: str) -> tuple[bool, str]:
    """Ask the gateway's own install whether it is configured for hindsight.

    Runs as smolpanda with that profile's HOME/HERMES_HOME, via runuser, because the
    question is about config resolution inside the user's home -- the thing a root
    HTTP call cannot see. Requires the literal line `Provider: hindsight`.
    """
    env = profile_env(profile)
    args = [RUNUSER, "-u", "smolpanda", "--",
            "/usr/bin/env", f"HOME={env['HOME']}", f"HERMES_HOME={env['HERMES_HOME']}",
            f"USER={env['USER']}", f"LOGNAME={env['LOGNAME']}", f"PATH={env['PATH']}",
            HERMES, "memory", "status"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    out = (r.stdout or "") + (r.stderr or "")
    m = re.search(r"^\s*Provider:\s*(.+)$", out, re.M)
    if not m:
        return False, f"no Provider line in `hermes memory status` output (rc={r.returncode})"
    got = m.group(1).strip()
    return ("hindsight" in got.lower()), f"Provider: {got}"


def config_json_absent(profile: str) -> tuple[bool, str]:
    """A plaintext hindsight/config.json silently outranks every env var.

    _load_config() returns that file INSTEAD of the environment when it exists, so
    its absence is the whole point of the sops change and must be asserted per
    profile, not assumed from the default.
    """
    env = profile_env(profile)
    p = Path(env["HERMES_HOME"]) / "hindsight" / "config.json"
    legacy = Path(env["HOME"]) / ".hindsight" / "config.json"
    found = [str(x) for x in (p, legacy) if x.exists()]
    return (not found), ("absent" if not found else "PRESENT: " + ", ".join(found))


def resolved_url(profile: str) -> tuple[str, str]:
    """(url, source) as the provider actually resolves it.

    config.yaml is consulted first because Hindsight reads `config["api_url"]`
    BEFORE the environment, and falls back to the PUBLIC cloud endpoint when neither
    is set -- the one setting in this file whose default is not safe.
    """
    cfg = PROFILES_DIR / "config.yaml"
    if cfg.exists():
        txt = cfg.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"hindsight:\s*\n(?:\s+\w+:.*\n)*?\s+api_url:\s*(\S+)", txt)
        if m:
            return m.group(1).strip("\"'"), "config.yaml memory.hindsight.api_url"
    envf = (PROFILES_DIR / ".env")
    if envf.exists():
        for line in envf.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("HINDSIGHT_API_URL="):
                return line.split("=", 1)[1].strip(), ".env HINDSIGHT_API_URL"
    return "", "unset (provider default = public cloud)"


def _api_key() -> str:
    """The key the gateway itself loads, from the same file hermes reads.

    Read, never logged and never echoed: only its presence and length are reported,
    because this script's output goes to the journal.
    """
    envf = PROFILES_DIR / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("HINDSIGHT_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def wait_for_server(url: str, timeout: int = 0) -> bool:
    """Poll /health until the Hindsight API answers, or give up.

    Only waits when there is something to wait for: a container restart is the case that
    needs it, and polling costs 1s per attempt. Returns True once /health answers 200.
    """
    import urllib.error
    import urllib.request

    limit = timeout or SERVER_WAIT
    deadline = time.time() + limit
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        try:
            with urllib.request.urlopen(f"{url.rstrip('/')}/health", timeout=5) as r:
                if r.status == 200:
                    if attempt > 1:
                        log(f"Hindsight at {url} ready after {attempt} attempts")
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1)
    return False


def recall(url: str, bank: str) -> tuple[int, int, str]:
    """(http_status, result_count, detail) straight from the provider.

    Deliberately NOT `hermes chat -t hindsight_recall`: that costs a model turn,
    depends on the model emitting a well-formed tool call (measured 2026-12-05: the
    DeepSeek route printed a DSML invoke block and the toolset name was rejected as
    unknown, so the probe tested the model's plumbing rather than the provider), and
    its output then has to be text-grepped -- which is the defect being fixed.

    This is the same request the plugin's own `arecall` makes: bank, query, budget,
    against the resolved api_url. Pass is the HTTP status plus a result count.
    """
    import json
    import urllib.error
    import urllib.request

    key = _api_key()
    if not key:
        return 0, 0, "no HINDSIGHT_API_KEY in the profile .env"
    body = json.dumps({"query": RECALL_QUERY, "budget": "mid"}).encode()
    req = urllib.request.Request(
        f"{url.rstrip('/')}/v1/default/banks/{bank}/memories/recall",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=RECALL_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
            count = len(payload.get("results") or [])
            return resp.status, count, f"{count} results"
    except urllib.error.HTTPError as e:
        return e.code, 0, f"HTTP {e.code}: {e.read()[:160].decode('utf-8', 'replace')}"
    except Exception as e:  # noqa: BLE001 - any failure is a failed probe
        return 0, 0, f"{type(e).__name__}: {e}"


def restart_and_check(unit: str, profile: str, expect_provider: bool, expect_url: str = "",
                        expect_bank: str = "") -> bool:
    log(f"restarting {unit}")
    before = unit_prop(unit, "ActiveEnterTimestamp")
    r = sh(["/run/current-system/sw/bin/systemctl", "restart", unit], timeout=120)
    if r.returncode != 0:
        log(f"FAIL could not restart {unit}: {r.stderr.strip()[:200]}")
        return False

    # Wait for a NEW MainPID, not just 'active': a failed restart can leave the unit
    # active on its old process, which is how the first attempt at this silently
    # did nothing while reporting success.
    deadline = time.time() + TIMEOUT_START
    state = "unknown"
    while time.time() < deadline:
        state = unit_prop(unit, "ActiveState")
        started = unit_prop(unit, "ActiveEnterTimestamp")
        if state == "active" and started != before:
            break
        time.sleep(2)
    else:
        log(f"FAIL {unit} did not come back with a new start timestamp (state={state})")
        return False

    pid = unit_prop(unit, "MainPID")
    log(f"{unit} active, MainPID={pid}, since {unit_prop(unit, 'ActiveEnterTimestamp')}")
    try:
        # Append without duplicating. The file is truncated once per switch by
        # arm-rollback; before that it accumulated across runs, so the operator prompt
        # listed the same units three and four times.
        STATE_RESTARTED.parent.mkdir(parents=True, exist_ok=True)
        seen = STATE_RESTARTED.read_text(encoding="utf-8").splitlines() if STATE_RESTARTED.exists() else []
        if unit not in seen:
            with STATE_RESTARTED.open("a", encoding="utf-8") as fh:
                fh.write(unit + "\n")
    except OSError:
        pass
    time.sleep(SETTLE)

    # Filter the journal by THIS invocation's ID, not by a time window. `--since
    # -2min` can only ever be an approximation: it catches the previous run's tail
    # when restarts are close together, and misses anything slower than two minutes.
    # InvocationID is exact -- it identifies the process that was just started.
    inv = unit_prop(unit, "InvocationID")
    jr = sh(["/run/current-system/sw/bin/journalctl", f"_SYSTEMD_INVOCATION_ID={inv}",
             "--no-pager", "-p", "warning"])
    bad = [l for l in jr.stdout.splitlines()
           if re.search(r"hindsight", l, re.I) and re.search(r"error|fail|401|403|refused|timeout", l, re.I)]
    if not inv:
        log(f"WARN could not read InvocationID for {unit}; journal check skipped")
    if bad:
        log(f"FAIL {unit} logged a Hindsight error after restart: {bad[-1][:200]}")
        return False
    log(f"{unit} journal clean of Hindsight errors")

    if not expect_provider:
        ok, detail = config_json_absent(profile)
        if not ok:
            log(f"FAIL {profile}: plaintext hindsight config {detail} -- it outranks the env")
            return False
        log(f"OK   {unit} restarted clean, no plaintext hindsight config "
            f"(provider not configured for this profile, so recall is not asserted)")
        return True

    # The gateway's own install must be configured for the provider. This is the
    # check a root HTTP call cannot make: it exercises the same config resolution
    # the gateway process uses, as the gateway's user.
    ok, detail = provider_status(profile)
    if not ok:
        log(f"FAIL {profile}: {detail} (expected Provider: hindsight)")
        return False
    log(f"OK   {profile}: {detail}")

    ok, detail = config_json_absent(profile)
    if not ok:
        log(f"FAIL {profile}: plaintext hindsight config {detail} -- it outranks the env")
        return False
    log(f"OK   {profile}: no plaintext hindsight config")

    got, source = resolved_url(profile)
    if not got:
        log("FAIL api_url unset -> provider would use the PUBLIC cloud default")
        return False
    if expect_url and got != expect_url:
        log(f"FAIL api_url resolves to {got} ({source}), Nix option says {expect_url}")
        return False
    log(f"OK   api_url {got} from {source} (Nix option: {expect_url or 'not passed'})")

    # WAIT FOR THE SERVER BEFORE PROBING. A rotation restarts hindsight.service on the
    # same switch (its template declares restartUnits), so the probe can arrive while
    # the container is still coming up and see connection-refused. That is exactly what
    # happened on 2026-12-05 at 22:43:27: recall returned 0 with [Errno 111] Connection
    # refused while the container had been up only a few seconds, the post-check gave up
    # at the first gateway, and the switch was reported FAILED even though both keys
    # behaved correctly minutes later. The check was right about the symptom and wrong
    # about the cause.
    if not wait_for_server(got):
        log(f"FAIL Hindsight at {got} was not ready within {SERVER_WAIT}s")
        return False

    bank = bank_id(expect_bank)
    status, count, detail = recall(got, bank)
    if status != 200:
        log(f"FAIL recall against {got} bank={bank} returned {status}: {detail}")
        return False
    if count < MIN_RESULTS:
        log(f"FAIL recall bank={bank} returned {count} results (need >= {MIN_RESULTS}): {detail}")
        return False
    log(f"OK   recall bank={bank} returned {count} results")
    return True


STAMP = Path("/var/lib/hermes/.hindsight-env.sha")
SENTINEL = Path("/home/smolpanda/.hermes/hindsight-recheck")
# Written by the AGENT when it triggers a switch that needs the operator's go (and by
# the drill). Its presence means "this switch must be confirmed by a human", so the
# post-check keeps the timer armed and asks for ok REGARDLESS of whether the rendered
# env changed. Without it the old env-fingerprint gate decides, exactly as before.
NEEDS_OK = Path("/home/smolpanda/.hermes/switch-needs-ok")
# Written by the arming pre-step; read here to decide whether a human must confirm.
STATE_RESTARTED = Path("/run/hermes-rebuild/gateways-restarted")
HEALTHY = Path("/run/hermes-rebuild/healthy")
NOTICE_CHANNEL = "1534949397044138045"
# When the "reply ok" prompt was posted. confirm-switch.sh refuses an ok whose Discord
# timestamp is not newer than this, so a rolled-back switch cannot be confirmed with the
# go that belonged to it.
OK_PROMPT_AT = Path("/run/hermes-rebuild/ok-prompt-at")
# Fallback only: the authoritative list is the gateway's own discord.allow_from. Kept as a
# tuple so the code still pings somebody if the config cannot be read; a hardcoded ID
# would rot the moment the account changes, which is why it is a fallback and not the source.
MENTION_FALLBACK_IDS = ("384880233288957952",)


def operator_mentions() -> str:
    """Discord mention strings for the operator(s), from discord.allow_from.

    The user asked for the ID to come from the existing allow_from config rather than a
    literal in the script. Read from the generated config.yaml, which is the same file the
    gateway uses to decide who may talk to it -- so "who gets pinged" and "who is allowed"
    cannot drift apart.
    """
    ids: list[str] = []
    # Deliberately NOT `import yaml`: this script runs on /run/current-system/sw/bin/python3,
    # which has no PyYAML, so a hard import would kill the post-check before it restarted a
    # single gateway. The block is a flat list of quoted ids under `discord: allow_from:`,
    # which a four-line scan reads correctly and cannot fail on.
    try:
        lines = (PROFILES_DIR / "config.yaml").read_text(encoding="utf-8").splitlines()
        in_discord = in_allow = False
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            if indent == 0:
                in_discord = stripped.startswith("discord:")
                in_allow = False
                continue
            if in_discord and stripped.startswith("allow_from:"):
                inline = stripped.split(":", 1)[1].strip()
                if inline.startswith("["):
                    ids = [x.strip("'\" ") for x in inline.strip("[]").split(",") if x.strip()]
                    continue
                in_allow = True
                continue
            if in_allow:
                if stripped.startswith("- "):
                    ids.append(stripped[2:].strip().strip("'\" "))
                else:
                    in_allow = False
    except Exception as e:  # noqa: BLE001 — a notice must never fail on config parsing
        log(f"could not read discord.allow_from ({e}); falling back to the built-in id")
    if not ids:
        ids = list(MENTION_FALLBACK_IDS)
    return " ".join(f"<@{i}>" for i in ids)


def action_notice(msg: str) -> None:
    """A notice that NEEDS the operator: ping them. Info messages stay unmentioned."""
    notify(f"{operator_mentions()} {msg}")
RENDERED = Path("/run/secrets/rendered/hermes-hindsight.env")


def env_fingerprint() -> str:
    import hashlib

    if not RENDERED.exists():
        return ""
    try:
        return hashlib.sha256(RENDERED.read_bytes()).hexdigest()
    except OSError:
        return ""


def should_run() -> tuple[bool, str]:
    """Only restart gateways when there is something to prove.

    An unconditional post-switch restart of three gateways would kill in-flight
    kanban workers on every unrelated switch, so this runs when the rendered env
    changed (a rotation) or when the operator asks for it with the sentinel.
    """
    if NEEDS_OK.exists():
        return True, "operator go required (switch-needs-ok present)"
    if SENTINEL.exists():
        return True, "sentinel present"
    now, last = env_fingerprint(), (STAMP.read_text().strip() if STAMP.exists() else "")
    if not now:
        return False, "rendered env absent (sops not set up?) -- nothing to verify"
    if now != last:
        return True, f"rendered env changed ({last[:12] or 'none'} -> {now[:12]})"
    return False, "rendered env unchanged since the last verified restart"


def parse_args() -> str:
    """--expect-url is the Nix option's value, passed by the unit.

    It must come from Nix, not from config.yaml: config.yaml is GENERATED from the
    same option, so reading it back and comparing would be the file checking itself.
    """
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--expect-bank", default="",
                    help="the bank from the Nix option; the probe reads it, never a literal")
    ap.add_argument("--expect-url", default="",
                    help="the api_url from the Nix option; compared against the "
                         "value the provider actually resolves")
    a = ap.parse_args()
    return a.expect_url, a.expect_bank


def main() -> int:
    expect_url, expect_bank = parse_args()
    run, why = should_run()
    log(f"=== post-switch Hindsight verification === ({why})")
    if not run:
        log("skipping: nothing changed, not restarting gateways")
        return 0
    url, src = resolved_url("default")
    log(f"configured api_url before restart: {url or '(unset)'} from {src}")

    # hermes-agent is the profile that actually has Hindsight. Restart it FIRST,
    # because it is the one whose key path changed; atlas and dossier carry no
    # memory block, so restarting them proves nothing about the provider and only
    # risks taking a working gateway down for no information.
    if not restart_and_check("hermes-agent.service", "default", expect_provider=True, expect_url=expect_url, expect_bank=expect_bank):
        log("STOPPING: hermes-agent failed. Not restarting any other unit.")
        return 1

    for unit, prof in (("hermes-gateway-atlas.service", "atlas"),
                       ("hermes-gateway-dossier.service", "dossier")):
        if not restart_and_check(unit, prof, expect_provider=False):
            log(f"FAIL at {unit}. hermes-agent is healthy; this one needs a look.")
            return disarm_rollback(f"{unit} failed its post-switch check")

    # Everything passed. Now the rollback timer, and this is the part that must not
    # be got wrong: cancelling it commits us to the new generation, so it happens
    # only when every gateway is confirmed up.
    for unit in ("hermes-agent.service", "hermes-gateway-atlas.service",
                 "hermes-gateway-dossier.service"):
        if unit_prop(unit, "ActiveState") != "active":
            log(f"FAIL {unit} is not active — leaving the rollback timer armed")
            return 1

    fp = env_fingerprint()
    if fp:
        STAMP.parent.mkdir(parents=True, exist_ok=True)
        STAMP.write_text(fp + "\n")
    if SENTINEL.exists():
        SENTINEL.unlink()

    return disarm_rollback(None)


def disarm_rollback(reason: str | None) -> int:
    """Cancel the rollback timer, or ask the operator first.

    Three outcomes, and only two of them write the healthy marker:

      check failed                -> timer ARMED, FAIL posted, no marker
      passed, nothing restarted   -> timer CANCELLED, marker written, no prompt
      passed, a gateway restarted -> timer ARMED, "ok" prompt posted, NO MARKER

    The marker is written ONLY when the timer is actually cancelled. Writing it while
    waiting for an "ok" would be a silent auto-confirm: the rollback script refuses to
    act when the marker exists, so silence would never roll back and the prompt would
    be decoration. The marker means "this generation is confirmed", not "this
    generation finished starting".
    """
    if reason:
        log(f"post-check FAILED: {reason} — rollback timer left ARMED")
        action_notice(
            f"**post-check failed** ({reason}). The switch itself landed; the verification "
            f"did not. Rollback to the previous generation is armed for 15 min and fires "
            f"unless something cancels it. `journalctl -u hermes-rebuild`.")
        return 1

    restarted = STATE_RESTARTED.read_text().strip() if STATE_RESTARTED.exists() else ""

    # The operator's rule, not the env gate: if this switch needed a go, the timer stays
    # armed and the ok is asked for EVEN IF nothing restarted. Before this, a switch that
    # changed nothing about the rendered env skipped the gateways, saw no restart, and
    # cancelled its own rollback -- so the "ok" contract silently did not apply to
    # exactly the switches most likely to need it.
    if NEEDS_OK.exists():
        log(f"switch-needs-ok present (restarted: {restarted or 'nothing'}) — "
            f"keeping the rollback armed and asking for ok")
        try:
            NEEDS_OK.unlink()   # one switch, one go
        except OSError:
            pass
        # Record WHEN this prompt goes out, before it goes out. confirm-switch.sh
        # compares the operator's Discord message time against this, so the ordering has
        # to be prompt-first: an ok timestamped before this file existed cannot belong to
        # this prompt. Writing it after the send would race the reply.
        try:
            OK_PROMPT_AT.parent.mkdir(parents=True, exist_ok=True)
            OK_PROMPT_AT.write_text(datetime.now().astimezone().isoformat(), encoding="utf-8")
            log(f"ok prompt posted at {OK_PROMPT_AT.read_text(encoding='utf-8').strip()}")
        except OSError as e:
            log(f"could not record the ok-prompt timestamp ({e}) — confirm will refuse")
        action_notice(
            f"switch verified ({restarted or 'nothing restarted'}). **Rollback is armed for "
            f"15 min because this switch needed your go.** Reply `ok` to confirm this "
            f"generation, or say nothing and the previous generation comes back.")
        return 0

    if restarted:
        log(f"gateways restarted ({restarted}) — asking the operator before cancelling rollback")
        # Tell them HOW to answer, because "ok" has to reach root somehow and there is
        # no sudo on this host: their reply is turned into a file by the gateway, and a
        # root .path unit does the cancelling.
        try:
            OK_PROMPT_AT.parent.mkdir(parents=True, exist_ok=True)
            OK_PROMPT_AT.write_text(datetime.now().astimezone().isoformat(), encoding="utf-8")
            log(f"ok prompt posted at {OK_PROMPT_AT.read_text(encoding='utf-8').strip()}")
        except OSError as e:
            log(f"could not record the ok-prompt timestamp ({e}) — confirm will refuse")
        action_notice(
            f"switch verified: gateways restarted ({restarted}), recall and config checks "
            f"passed. **Rollback is armed for 15 min.** Reply `ok` to confirm this "
            f"generation; if you say nothing, the previous generation comes back.")
        # Left armed on purpose, and NO healthy marker: silence must be able to roll back.
        return 0

    log("nothing restarted and env unchanged — cancelling rollback (no go needed)")
    cancel_timer(write_healthy_marker=True, why="post-check passed, nothing restarted")
    return 0


def write_healthy(why: str) -> None:
    """Mark the current generation confirmed. Only called when the timer is cancelled."""
    try:
        HEALTHY.parent.mkdir(parents=True, exist_ok=True)
        # Stamp the GENERATION confirmed, not just the reason: the rollback compares it
        # against the live generation and refuses only on a match. A timestamp alone
        # cannot tell "this generation was confirmed" from "some generation once was".
        gen = subprocess.run(["/run/current-system/sw/bin/readlink", "-f", "/run/current-system"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if not gen:
            log("WARN could not resolve the current generation; not writing a healthy marker")
            return
        HEALTHY.write_text(f"{gen} {time.strftime('%Y-%m-%dT%H:%M:%S')} {why}\n", encoding="utf-8")
        log(f"healthy marker written for {gen} ({why})")
    except OSError as e:
        log(f"WARN could not write healthy marker: {e}")


def cancel_timer(write_healthy_marker: bool = False, why: str = "timer cancelled") -> None:
    sh(["/run/current-system/sw/bin/systemctl", "stop", "hermes-rebuild-rollback.timer"])
    sh(["/run/current-system/sw/bin/systemctl", "reset-failed", "hermes-rebuild-rollback.service"])
    log("rollback timer cancelled")
    if write_healthy_marker:
        write_healthy(why)


def notify(msg: str) -> None:
    """One line to the operator channel. Best effort: never fails the switch.

    HERMES_HOME is set explicitly so the profile is deterministic rather than inherited.
    HOME is deliberately NOT overridden: root's own HOME is /root, which is correct, and
    an earlier attempt to "fix" it here was a misdiagnosis -- the PermissionError on
    /root/.hermes/.env that motivated it was reproduced as uid 1000, which cannot read
    /root at all, not as root, which can. The real defect was the transport (`send ...
    -` posts a literal hyphen), not the environment.
    """
    env = dict(os.environ)
    env.setdefault("HERMES_HOME", str(PROFILES_DIR))
    try:
        r = subprocess.run([HERMES, "send", "--to", f"discord:{NOTICE_CHANNEL}", "--quiet", msg],
                           capture_output=True, text=True, timeout=25, env=env)
        if r.returncode != 0:
            log(f"notify FAILED rc={r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")
    except Exception as e:  # noqa: BLE001
        log(f"notify FAILED: {e}")


# WITHOUT THIS the module is a library nobody calls: `python3 script.py` defines main()
# and exits 0, having done nothing and printed nothing. That is exactly what happened
# on 2026-12-05 -- ExecStartPost returned success with no output, no gateway restarts,
# no "ok" prompt and no healthy marker, and every static check still passed because
# none of them executes the file.
if __name__ == "__main__":
    import sys

    sys.exit(main())
