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
# The fixed path every profile's skills.external_dirs must name (hermes.nix).
SHARED_SKILLS_DIR = "/etc/hermes/shared-skills"
TIMEOUT_START = 60
SETTLE = 12
RECALL_TIMEOUT = 180
RECALL_QUERY = "commit gate policy"
# A handful of results is the pass bar: 0 means the provider answered with nothing,
# which is what a wrong key, wrong bank or unreachable server all look like.
MIN_RESULTS = 1
# A rotation restarts the container on the same switch; this is how long to wait for it.
SERVER_WAIT = 60
# The board dispatcher lock (kanban_watchers.py) and how long to wait for the
# main gateway to take it. The watcher sleeps 5s before its first tick and the
# lock is taken just before that sleep, so a healthy start takes ~10s; 2 minutes
# leaves room for a slow boot without stalling a switch for long.
DISPATCHER_LOCK = "/var/lib/hermes/.hermes/kanban/.dispatcher.lock"
DISPATCHER_WAIT = 120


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


def worker_vision_ok(expect_provider: str, expect_model: str) -> tuple[bool, str]:
    """Read each worker's REAL config.yaml and check the vision pin the switch set.

    Why a real read: the activation patcher that sets `auxiliary.vision` can fail
    without killing the switch, so its own exit code proves nothing. Reading the
    file the gateway will load is the assertion that cannot be faked.

    Every worker profile is checked, and every wrong one is NAMED in the detail, so
    a single bad file cannot hide behind five good ones. The default profile is not
    checked here: Nix generates its config.yaml from `auxVision` directly.

    Deliberately not `import yaml` (this script runs on the system python3 which has
    no PyYAML — see operator_mentions): `auxiliary.vision` is two scalar keys under a
    fixed indentation, which a line scan reads exactly.
    """
    profiles = ["atlas", "dossier", "eris", "janus", "nix", "pandr"]
    problems: list[str] = []
    ok_ones: list[str] = []
    for prof in profiles:
        cfg = PROFILES_DIR / "profiles" / prof / "config.yaml"
        if not cfg.exists():
            problems.append(f"{prof}: config.yaml missing")
            continue
        lines = cfg.read_text(encoding="utf-8").splitlines()
        top = None
        for i, line in enumerate(lines):
            if line.rstrip() == "auxiliary:":
                top = i
                break
        if top is None:
            problems.append(f"{prof}: no top-level auxiliary: block")
            continue
        vision = None
        for i in range(top + 1, len(lines)):
            raw = lines[i]
            if raw.strip() and (len(raw) - len(raw.lstrip(" "))) <= 0:
                break
            if raw.rstrip() == "  vision:":
                vision = i
                break
        if vision is None:
            problems.append(f"{prof}: no auxiliary.vision block")
            continue
        got: dict[str, str] = {}
        for line in lines[vision + 1:]:
            if not line.strip() or line.strip().startswith("#"):
                continue
            if len(line) - len(line.lstrip(" ")) <= 2:
                break
            stripped = line.strip()
            if stripped.startswith("provider:"):
                got["provider"] = stripped.split(":", 1)[1].strip().strip("'\"")
            elif stripped.startswith("model:"):
                got["model"] = stripped.split(":", 1)[1].strip().strip("'\"")
        if got.get("provider") != expect_provider or got.get("model") != expect_model:
            problems.append(
                f"{prof}: auxiliary.vision reads {got.get('provider')}/{got.get('model')}, "
                f"expected {expect_provider}/{expect_model}")
            continue
        ok_ones.append(prof)
    if problems:
        return False, "; ".join(problems)
    return True, (f"auxiliary.vision = {expect_provider}/{expect_model} in all "
                  f"{len(ok_ones)} worker profiles ({', '.join(ok_ones)})")


def ariadne_config_ok() -> tuple[bool, str]:
    """Read every profile's REAL config.yaml and check what the ariadne switch set.

    Why this check exists: the activation patchers run with `|| true` so a bad
    config shape cannot roll the switch back, which means a failed patch would
    otherwise be silent. Reading the file the gateway will actually load is the
    only assertion that cannot be faked by the patcher's own exit code.

    Deliberately not `import yaml` (this script runs on the system python3 which
    has no PyYAML — see operator_mentions): both settings are flat and a line
    scan reads them exactly.
    """
    problems: list[str] = []
    profiles = ["default", "atlas", "dossier", "eris", "janus", "nix", "pandr"]
    for prof in profiles:
        cfg = PROFILES_DIR / "config.yaml" if prof == "default" else PROFILES_DIR / "profiles" / prof / "config.yaml"
        if not cfg.exists():
            problems.append(f"{prof}: config.yaml missing")
            continue
        text = cfg.read_text(encoding="utf-8")
        if SHARED_SKILLS_DIR not in text:
            problems.append(f"{prof}: skills.external_dirs has no {SHARED_SKILLS_DIR}")
        if prof in ("default", "atlas"):
            # the d365fo MCP entry must read enabled: false in the block the gateway loads
            lines = text.splitlines()
            on = None
            for i, line in enumerate(lines):
                if line.rstrip() == "  d365fo:":
                    on = i
                    break
            if on is None:
                problems.append(f"{prof}: no mcp_servers.d365fo block")
            else:
                block = []
                for line in lines[on + 1:]:
                    if line.strip() and (len(line) - len(line.lstrip())) <= 2:
                        break
                    block.append(line)
                if not any(l.strip() == "enabled: false" for l in block):
                    problems.append(f"{prof}: mcp_servers.d365fo is not enabled: false")
    return (not problems), ("; ".join(problems) if problems else "all 7 profiles: external_dirs + d365fo off")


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
# Written by the arming pre-step; read here to decide whether a human must confirm.
STATE_RESTARTED = Path("/run/hermes-rebuild/gateways-restarted")
HEALTHY = Path("/run/hermes-rebuild/healthy")
NOTICE_CHANNEL = "1534949397044138045"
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

    The `switch-needs-ok` arm is gone with the ok step itself. It used to force the
    restart (and the operator prompt) even when the rendered env was unchanged, so that
    a "go" was asked for on every switch a human had asked for. Without the prompt there
    is nothing to force: an unchanged env means there is nothing to prove.
    """
    if SENTINEL.exists():
        return True, "sentinel present"
    now, last = env_fingerprint(), (STAMP.read_text().strip() if STAMP.exists() else "")
    if not now:
        return False, "rendered env absent (sops not set up?) -- nothing to verify"
    if now != last:
        return True, f"rendered env changed ({last[:12] or 'none'} -> {now[:12]})"
    return False, "rendered env unchanged since the last verified restart"


def profile_settings_check(profile: str, py: str, script: str, settings_json: str,
                           gateway_json: str, skills_dir: str) -> tuple[bool, str]:
    """Run the settings check against the REAL profile files, as the gateway's user.

    The check itself is a python that needs PyYAML and the agent's gateway package
    (it asks Hermes' own load_gateway_config what the profile resolves), so this
    only launches it: the unit passes the interpreter and the script in, both from
    the new generation. A non-zero exit is the failure; its one-line output names a
    setting, never a value.
    """
    prof_dir = PROFILES_DIR / "profiles" / profile
    if not (prof_dir / "config.yaml").exists():
        return False, f"{profile}: config.yaml missing"
    env = profile_env(profile)
    args = [RUNUSER, "-u", "smolpanda", "--",
            "/usr/bin/env", f"HOME={env['HOME']}", f"HERMES_HOME={env['HERMES_HOME']}",
            f"USER={env['USER']}", f"PATH={env['PATH']}",
            py, script, str(prof_dir), settings_json, gateway_json, skills_dir]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001
        return False, f"{profile}: settings check could not run ({type(e).__name__})"
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        return False, f"{profile}: " + ("; ".join(lines[-3:]) if lines else "settings check failed")
    return True, out.splitlines()[-1] if out else "profile-settings: ok"


def _external_dirs(cfg_text: str) -> list[str]:
    """The `skills.external_dirs` entries of a config.yaml, read as text.

    The generated default profile writes them as an indentless block sequence
    (`  external_dirs:\\n  - /etc/...`), a CLI-owned worker writes them indented
    (`  external_dirs:\\n    - /etc/...`) and an inline `[a, b]` shape is possible
    too. All three are read here, because the check must not pass just because the
    CLI happened to choose a shape it likes.
    """
    lines = cfg_text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() == "skills:":
            start = i
            break
    if start is None:
        return []
    # end of the skills block: the next top-level key
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].strip() and not lines[j].startswith((" ", "\t", "#")):
            end = j
            break
    block = lines[start + 1:end]
    out: list[str] = []
    for k, line in enumerate(block):
        if line.strip().startswith("external_dirs:"):
            rest = line.split(":", 1)[1].strip()
            if rest.startswith("["):
                out += [x.strip().strip("'\"") for x in rest.strip("[]").split(",") if x.strip()]
            else:
                base = len(line) - len(line.lstrip())
                m = k + 1
                while m < len(block):
                    s = block[m]
                    if not s.strip():
                        m += 1
                        continue
                    ind = len(s) - len(s.lstrip())
                    if ind < base or (s.strip() and not s.strip().startswith("- ") and ind <= base):
                        break
                    if s.strip().startswith("- "):
                        out.append(s.strip()[2:].strip().strip("'\""))
                    m += 1
            break
    return out


def _walk_skill_names(root: Path, names: set[str]) -> list[str]:
    """Live skill dirs under root (outside `.archive`) whose name is in `names`."""
    found: list[str] = []
    if not root.is_dir():
        return found
    for dirpath, dirnames, _ in os.walk(root):
        here = Path(dirpath)
        if here.name == ".archive" or ".archive" in here.parts:
            continue
        if here.name in names:
            found.append(here.name)
            dirnames[:] = []
    return found


def shared_d365fo_skills_ok(names: list[str], d365fo_dir: str,
                           archive_extra: list[str] | None = None,
                           shared_dir: str = SHARED_SKILLS_DIR,
                           profiles_dir: Path | None = None) -> tuple[bool, str]:
    """The shared D365FO tree is on the two profiles that get it, and nowhere else.

    Three questions, each answered from the REAL file/folder, never from the
    activation's own exit code:

      1. default and atlas LIST the D365FO dir in `skills.external_dirs` AND the
         folder's nine skill dirs are really there (`SKILL.md` present). A config
         that names a path nothing is behind is not a working shared skill.
      2. NO profile holds a local skill with one of the names (`.archive` excluded —
         Hermes skips it), and no profile other than default/atlas names this dir.
         A local copy WINS over an external one, silently, which is the whole reason
         the archive step exists; a check that trusted the step would miss it.
      3. no profile other than the two names this dir at all.
    """
    pd = profiles_dir or PROFILES_DIR
    problems: list[str] = []
    got: list[str] = []
    for prof in ("default", "atlas"):
        cfg = pd / "config.yaml" if prof == "default" else pd / "profiles" / prof / "config.yaml"
        if not cfg.exists():
            problems.append(f"{prof}: config.yaml missing")
            continue
        dirs = _external_dirs(cfg.read_text(encoding="utf-8", errors="replace"))
        if d365fo_dir not in dirs:
            problems.append(f"{prof}: skills.external_dirs has no {d365fo_dir}")
        else:
            got.append(prof)
    folder = Path(d365fo_dir)
    if not folder.is_dir():
        problems.append(f"shared folder {d365fo_dir} is missing")
    else:
        for n in names:
            if not (folder / n / "SKILL.md").is_file():
                problems.append(f"shared folder lacks {n}/SKILL.md")
    # every profile: no live local copy of a shared name; only the two may name the dir
    all_names = set(names) | set(archive_extra or [])
    for prof in ("default", "atlas", "dossier", "eris", "janus", "nix", "pandr"):
        root = pd / "skills" if prof == "default" else pd / "profiles" / prof / "skills"
        for n in _walk_skill_names(root, all_names):
            if n in names:
                problems.append(f"{prof}: local skill {n} shadows the shared one")
            else:
                problems.append(f"{prof}: local skill {n} is not archived")
        if prof not in ("default", "atlas"):
            cfg = pd / "profiles" / prof / "config.yaml"
            if cfg.exists() and d365fo_dir in _external_dirs(cfg.read_text(encoding="utf-8", errors="replace")):
                problems.append(f"{prof}: names {d365fo_dir}, which is default+atlas only")
    if problems:
        return False, "; ".join(problems)
    return True, (f"shared D365FO tree on {', '.join(got)}: {len(names)} skills in {d365fo_dir}, "
                  f"no local copy of any of them in 7 profiles")


def ariadne_version_ok(shared_dir: str = SHARED_SKILLS_DIR) -> tuple[bool, str]:
    """The `ariadne:` pin in the shared skill matches the installed binary.

    A skill that names commands the CLI does not have is a skill that sends an agent
    down a path that errors. Read the front-matter version, run the CLI, compare —
    the same two facts the skill itself tells an agent to compare before the first
    call.
    """
    f = Path(shared_dir) / "ariadne" / "SKILL.md"
    if not f.is_file():
        return False, f"{f} missing"
    try:
        text = f.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return False, f"{f} unreadable: {e}"
    m = re.search(r'^\s*ariadne:\s*["\']?([^"\'\s]+)', text, re.M)
    if not m:
        return False, f"{f} has no ariadne: version"
    pinned = m.group(1).strip()
    try:
        r = subprocess.run(["/run/current-system/sw/bin/ariadne", "version"],
                           capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        return False, f"ariadne version could not run: {type(e).__name__}"
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        return False, f"ariadne version exited {r.returncode}: {out.strip()[:120]}"
    vm = re.search(r"\b(\d+\.\d+\.\d+)\b", out)
    if not vm:
        return False, f"no version in `ariadne version` output: {out.strip()[:120]}"
    installed = vm.group(1)
    if installed != pinned:
        return False, (f"ariadne skill pins {pinned} but the installed CLI is {installed} "
                       f"(the skill names commands a lower CLI lacks)")
    return True, f"ariadne skill pins {pinned} = installed CLI {installed}"


def command_rules_ok(profiles: tuple[str, ...] = ("default", "atlas", "dossier")) -> tuple[bool, str]:
    """The installed jev-gate plugin makes its decisions with fixed rules.

    Three facts, read from the FILE THE GATEWAY LOADS (not the flake source):
      * the plugin file imports no network module (no urllib/requests/socket);
      * a harmless command is allowed;
      * `git push --force` is blocked.

    Why the installed file: activation copies the plugin from the store on every
    switch, so an old file left in place (a failed install, a profile reset) would
    still gate the gateway. Checking the store copy would pass while the gateway
    keeps the old behaviour. The hook is called with the exact args shape Hermes
    passes a pre_tool_call plugin hook.
    """
    problems: list[str] = []
    for prof in profiles:
        plugin = (PROFILES_DIR / "plugins" / "jev-gate" if prof == "default"
                  else PROFILES_DIR / "profiles" / prof / "plugins" / "jev-gate")
        path = plugin / "__init__.py"
        if not path.is_file():
            problems.append(f"{prof}: {path} missing")
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for mod in ("urllib", "requests", "socket", "httpx"):
            if re.search(rf"^\s*(?:import|from)\s+{mod}\b", text, re.M):
                problems.append(f"{prof}: installed plugin imports {mod} (a network call is not allowed)")
        code = (
            "import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('g', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "if not hasattr(m, '_hook'):\n"
            "    print(json.dumps({'error': 'no _hook entry point'})); sys.exit(0)\n"
            "allow = m._hook(tool_name='terminal', args={'command': 'git status --short'})\n"
            "block = m._hook(tool_name='terminal', args={'command': 'git push --force origin main'})\n"
            "print(json.dumps({'allow': allow, 'block': block}))\n"
        )
        try:
            r = subprocess.run(["/run/current-system/sw/bin/python3", "-c", code, str(path)],
                               capture_output=True, text=True, timeout=60)
        except Exception as e:  # noqa: BLE001
            problems.append(f"{prof}: probe could not run: {type(e).__name__}")
            continue
        if r.returncode != 0:
            problems.append(f"{prof}: probe exited {r.returncode}: {(r.stderr or r.stdout).strip()[:160]}")
            continue
        try:
            import json as _json
            got = _json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            problems.append(f"{prof}: probe output unreadable: {(r.stdout or '')[:120]}")
            continue
        if got.get("error"):
            problems.append(f"{prof}: {got['error']} (an old gate file is still installed)")
            continue
        if got.get("allow") is not None:
            problems.append(f"{prof}: a harmless command was blocked: {str(got.get('allow'))[:160]}")
        blk = got.get("block")
        if not (isinstance(blk, dict) and blk.get("action") == "block"):
            problems.append(f"{prof}: `git push --force` was not blocked")
    return (not problems), ("; ".join(problems) if problems
                            else "all three installed plugins: no network import, harmless allowed, force push blocked")


def profile_skills_single_profile(skills_dir: str, owner: str) -> tuple[bool, str]:
    """The extra skills dir belongs to ONE profile and no other config names it.

    Read as text (this script has no PyYAML by design). The path is the fixed
    /etc path, so the scan is exact and cannot match a store hash.
    """
    problems: list[str] = []
    for prof in ("default", "atlas", "dossier", "eris", "janus", "nix", "pandr"):
        cfg = PROFILES_DIR / "config.yaml" if prof == "default" \
            else PROFILES_DIR / "profiles" / prof / "config.yaml"
        if not cfg.exists():
            continue
        has = skills_dir in cfg.read_text(encoding="utf-8", errors="replace")
        if prof == owner and not has:
            problems.append(f"{prof}: skills.external_dirs has no {skills_dir}")
        if prof != owner and has:
            problems.append(f"{prof}: names {skills_dir}, which is {owner}'s only")
    return (not problems), ("; ".join(problems) if problems
                            else f"extra skills dir is {owner}'s only")


def dispatcher_owner_ok(lock_path: str = DISPATCHER_LOCK,
                        unit: str = "hermes-agent.service",
                        wait: int = DISPATCHER_WAIT) -> tuple[bool, str]:
    """The board dispatcher lock is held by the MAIN gateway (hermes-agent) only.

    Whichever gateway takes /var/lib/hermes/.hermes/kanban/.dispatcher.lock owns
    board dispatch. Since 2026-12-25 only the main gateway is allowed to (its
    worker siblings run with HERMES_KANBAN_DISPATCH_IN_GATEWAY=0), so the holder
    must be that unit's MainPID.

    Two facts are needed, and /proc/locks is the only place both come from:
    the PID in the 5th field, and the inode in the 6th (format MAJ:MIN:INO, the
    inode in DECIMAL as the kernel prints it; the kernel's device numbers are
    hex, which only matters if a different device somehow holds the same inode,
    so the device is compared too).

    The lock is taken a few seconds AFTER the gateway starts (the dispatcher
    watcher has an initial sleep), and the post-check's own restart loop already
    waits, so a short bounded wait here covers a fresh start. No holder at all,
    or another PID: fail with a message that names what was found.
    """
    try:
        want_dev = os.stat(lock_path)
    except OSError as exc:
        return False, f"{lock_path} cannot be stat'ed: {exc}"

    # Re-read BOTH facts each pass, not once: a gateway restart between the two
    # reads would otherwise compare an old holder pid with a new MainPID and fail
    # a switch that is fine. The wait is bounded by the caller's budget.
    deadline = time.time() + max(0, wait)
    pid = 0
    dev = ""
    main_pid = ""
    while True:
        holder = _dispatcher_lock_holder(lock_path, want_dev)
        main_pid = unit_prop(unit, "MainPID")
        if holder and main_pid:
            pid, dev = holder
            want_dev_str = f"{os.major(want_dev.st_dev):02x}:{os.minor(want_dev.st_dev):02x}"
            # str(pid): /proc/locks gives an int, systemd's MainPID a string, and
            # an int == str is always False — which read as "wrong gateway" on a
            # perfect switch (caught by the selftest, case 3).
            if str(pid) == main_pid and dev == want_dev_str:
                return True, f"{lock_path} held by {unit} MainPID {pid}"
        if time.time() >= deadline:
            break
        time.sleep(2)

    if not holder:
        return False, (f"nobody holds {lock_path} after {wait}s — the board "
                       f"dispatcher is not running (expected {unit} MainPID "
                       f"{main_pid or '?'})")
    if not main_pid or main_pid == "0":
        return False, (f"{lock_path} is held by pid {pid} but {unit} has no "
                       f"MainPID ({main_pid or 'unset'})")
    return False, (f"{lock_path} is held by pid {pid} (device {dev}) but {unit} "
                   f"MainPID is {main_pid} — the wrong gateway is dispatching "
                   f"board jobs")


def _dispatcher_lock_holder(lock_path: str, want: os.stat_result) -> tuple[int, str] | None:
    """(pid, device) of the process holding a FLOCK on `lock_path`, or None.

    /proc/locks line shape: `1: FLOCK  ADVISORY  WRITE 1234 08:02:10355443 0 EOF`.
    Field 4 is the PID, field 5 is MAJOR:MINOR:INODE (device numbers hex, inode
    decimal). Reading the file is world-readable; no root needed.
    """
    target_ino = want.st_ino
    try:
        with open("/proc/locks", "r", encoding="ascii", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) < 6:
            continue
        if parts[1] != "FLOCK" or parts[3] != "WRITE":
            continue
        dev_ino = parts[5].rsplit(":", 1)
        if len(dev_ino) != 2 or not dev_ino[1].isdigit():
            continue
        if int(dev_ino[1]) != target_ino:
            continue
        try:
            pid = int(parts[4])
        except ValueError:
            continue
        return pid, dev_ino[0]
    return None


def parse_args() -> tuple[str, str, str, str, dict, dict]:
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
    ap.add_argument("--expect-vision-provider", default="",
                    help="auxVision.provider from Nix, the value every worker profile must carry")
    ap.add_argument("--expect-vision-model", default="",
                    help="auxVision.model from Nix, the value every worker profile must carry")
    ap.add_argument("--settings-profile", default="",
                    help="profile whose settings JSON must be on its real files")
    ap.add_argument("--settings-python", default="",
                    help="interpreter with PyYAML + the gateway package")
    ap.add_argument("--settings-script", default="")
    ap.add_argument("--settings-json", default="")
    ap.add_argument("--settings-gateway", default="")
    ap.add_argument("--settings-skills-dir", default="")
    ap.add_argument("--d365fo-skills-dir", default="",
                    help="the fixed /etc path of the shared D365FO tree (from Nix)")
    ap.add_argument("--d365fo-skill-names", default="",
                    help="space-separated list of the nine shared D365FO skill names, from Nix")
    ap.add_argument("--d365fo-archive-names", default="",
                    help="names archived everywhere but not shared: the third-party stub")
    ap.add_argument("--shared-skills-dir", default=SHARED_SKILLS_DIR,
                    help="the shared ariadne tree, for the version check")
    a = ap.parse_args()
    ps = {
        "profile": a.settings_profile,
        "python": a.settings_python,
        "script": a.settings_script,
        "settings_json": a.settings_json,
        "gateway_json": a.settings_gateway,
        "skills_dir": a.settings_skills_dir,
    }
    d3 = {
        "dir": a.d365fo_skills_dir,
        "names": [n for n in a.d365fo_skill_names.replace(",", " ").split() if n],
        "archive_names": [n for n in a.d365fo_archive_names.replace(",", " ").split() if n],
        "shared_dir": a.shared_skills_dir,
    }
    return a.expect_url, a.expect_bank, a.expect_vision_provider, a.expect_vision_model, ps, d3


def main() -> int:
    expect_url, expect_bank, expect_vp, expect_vm, ps, d3 = parse_args()
    # Checked FIRST and regardless of whether anyone restarts: the activation
    # patchers run with `|| true`, so this is the only thing that proves the
    # patched settings actually landed. A failure leaves the rollback timer armed.
    ok, detail = ariadne_config_ok()
    if not ok:
        log(f"ariadne profile config check FAILED: {detail}")
        return disarm_rollback(f"ariadne profile config: {detail}")
    log(f"ariadne profile config check passed: {detail}")
    ok, detail = command_rules_ok()
    if not ok:
        log(f"command rules check FAILED: {detail}")
        return disarm_rollback(f"command rules: {detail}")
    log(f"command rules check passed: {detail}")
    # The shared D365FO tree: read the real config and the real folder. Three ways it
    # fails, each one a thing a working switch must never allow:
    #   - default/atlas does not list the nine skills (config or folder)
    #   - ANY profile still holds a local copy with a shared name (local wins silently)
    #   - a profile other than the two names the tree
    #
    # The arguments themselves are a failure, not a skip: if the unit loses
    # --d365fo-skills-dir or --d365fo-skill-names (a broken line continuation is
    # exactly how that happened before), an unchecked tree must not pass in
    # silence. Same treatment as a failed lookup: log FAILED, timer stays armed.
    if not (d3["dir"] and d3["names"]):
        log("shared D365FO skills check FAILED: no --d365fo-skills-dir/names passed by the unit")
        return disarm_rollback("shared D365FO skills: no --d365fo-skills-dir/names passed by the unit")
    ok, detail = shared_d365fo_skills_ok(d3["names"], d3["dir"],
                                        archive_extra=d3["archive_names"])
    if not ok:
        log(f"shared D365FO skills check FAILED: {detail}")
        return disarm_rollback(f"shared D365FO skills: {detail}")
    log(f"shared D365FO skills check passed: {detail}")
    ok, detail = ariadne_version_ok(d3["shared_dir"])
    if not ok:
        log(f"ariadne version check FAILED: {detail}")
        return disarm_rollback(f"ariadne version: {detail}")
    log(f"ariadne version check passed: {detail}")
    if expect_vp and expect_vm:
        ok, detail = worker_vision_ok(expect_vp, expect_vm)
        if not ok:
            log(f"worker vision check FAILED: {detail}")
            return disarm_rollback(f"worker auxiliary.vision: {detail}")
        log(f"worker vision check passed: {detail}")
    else:
        log("worker vision check SKIPPED: no auxVision passed by the unit")
    if ps["profile"]:
        ok, detail = profile_skills_single_profile(ps["skills_dir"], ps["profile"])
        if not ok:
            log(f"profile skills check FAILED: {detail}")
            return disarm_rollback(f"profile skills: {detail}")
        log(f"profile skills check passed: {detail}")
        ok, detail = profile_settings_check(
            ps["profile"], ps["python"], ps["script"], ps["settings_json"],
            ps["gateway_json"], ps["skills_dir"])
        if not ok:
            log(f"profile settings check FAILED: {detail}")
            return disarm_rollback(f"profile settings: {detail}")
        log(f"profile settings check passed: {detail}")
    else:
        log("profile settings check SKIPPED: no --settings-profile passed by the unit")
    run, why = should_run()
    log(f"=== post-switch Hindsight verification === ({why})")
    if not run:
        # NOT a bare `return 0`. This unit's ExecStartPost is the only thing that
        # cancels the rollback timer that arm-rollback just armed, so returning here
        # without cancelling turns "nothing changed, so there is nothing to verify" into
        # "the switch rolls back in 15 minutes". Live defect on 2026-12-06 14:07: the
        # switch landed correctly and the timer was left running because this branch
        # returned early.
        #
        # A switch that had nothing to verify is still a switch that succeeded, so it gets
        # the same treatment as one that was fully verified: timer cancelled, healthy
        # marker written. `should_run` decides whether the GATEWAY RESTARTS are needed, not
        # whether the switch succeeded -- conflating the two is what armed a rollback
        # against a good generation.
        log("skipping gateway restarts: nothing changed")
        log("cancelling the rollback timer anyway — the switch itself succeeded")
        ok, detail = dispatcher_owner_ok()
        if not ok:
            log(f"dispatcher owner check FAILED: {detail}")
            return disarm_rollback(f"dispatcher owner: {detail}")
        log(f"dispatcher owner check passed: {detail}")
        ok, detail = command_rules_ok()
        if not ok:
            log(f"command rules check FAILED: {detail}")
            return disarm_rollback(f"command rules: {detail}")
        log(f"command rules check passed: {detail}")
        cancel_timer(write_healthy_marker=True, why="post-check passed (no restart needed)")
        return 0
    url, src = resolved_url("default")
    log(f"configured api_url before restart: {url or '(unset)'} from {src}")

    # hermes-agent is the profile that actually has Hindsight. Restart it FIRST,
    # because it is the one whose key path changed; atlas and dossier carry no
    # memory block, so restarting them proves nothing about the provider and only
    # risks taking a working gateway down for no information.
    if not restart_and_check("hermes-agent.service", "default", expect_provider=True, expect_url=expect_url, expect_bank=expect_bank):
        log("STOPPING: hermes-agent failed. Not restarting any other unit.")
        return disarm_rollback("hermes-agent failed its post-switch check")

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
            return disarm_rollback(f"{unit} is not active after the restart")

    # Whichever gateway holds the dispatcher lock owns board jobs. Only the main
    # gateway may (workerDispatchEnv). Checked LAST because it depends on the
    # restarts above having happened; the lock is taken a few seconds after the
    # main gateway starts, so the check waits for the holder.
    ok, detail = dispatcher_owner_ok()
    if not ok:
        log(f"dispatcher owner check FAILED: {detail}")
        return disarm_rollback(f"dispatcher owner: {detail}")
    log(f"dispatcher owner check passed: {detail}")

    fp = env_fingerprint()
    if fp:
        STAMP.parent.mkdir(parents=True, exist_ok=True)
        STAMP.write_text(fp + "\n")
    if SENTINEL.exists():
        SENTINEL.unlink()

    return disarm_rollback(None)


def disarm_rollback(reason: str | None) -> int:
    """Cancel the rollback timer on success, or leave it armed on failure.

    Two outcomes, and the old third one is gone:

      check failed  -> timer stays ARMED, FAIL posted, NO healthy marker
      check passed  -> timer CANCELLED, healthy marker written, done

    There used to be a third: "passed but a gateway restarted -> keep the timer armed
    and ask the operator for an ok in Discord". That whole path is removed, along with
    the prompt timestamp, ~/.hermes/switch-confirmed, the confirm-switch script and its
    .path unit. It cost two switches on 2026-12-06 -- once because a gateway restart
    killed the turn that would have posted the prompt, once because the agent could not
    produce the Discord snowflake the guard demanded. A switch the post-check has already
    verified does not need a second signature from a human.

    What still guards a switch, and is not touched here: the clean-tree refusal, the
    exact-commit clone, this post-check with its readiness wait, and the 15-minute timer
    that rolls back anything this function does not explicitly cancel.
    """
    if reason:
        log(f"post-check FAILED: {reason} — rollback timer left ARMED, no healthy marker")
        action_notice(
            f"**post-check failed** ({reason}). The switch itself landed; the verification "
            f"did not. Rolling back to the previous generation. "
            f"`journalctl -u hermes-rebuild`.")
        return 1

    restarted = STATE_RESTARTED.read_text().strip() if STATE_RESTARTED.exists() else ""
    log(f"post-check passed (restarted: {restarted or 'nothing'}) — cancelling rollback")
    cancel_timer(write_healthy_marker=True, why="post-check passed")
    action_notice(
        f"switch verified and kept ({restarted or 'nothing restarted'}; recall and config "
        f"checks passed). No confirmation needed.")
    return 0


def write_healthy(why: str) -> None:
    """Mark the current generation verified. Only called when the timer is cancelled.

    Stamps the GENERATION, not just a timestamp: "the generation that is live right now
    was verified" is the fact worth recording, and a bare timestamp cannot answer it.
    With the ok step removed nothing reads this marker to make a decision any more — the
    rollback fires whenever the post-check did not cancel the timer — but it is still the
    durable record of which generation passed, and the switch-report check reads it.
    """
    try:
        HEALTHY.parent.mkdir(parents=True, exist_ok=True)
        gen = subprocess.run(["/run/current-system/sw/bin/readlink", "-f", "/run/current-system"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if not gen:
            log("WARN could not resolve the current generation; not writing a healthy marker")
            return
        HEALTHY.write_text(f"{gen} {time.strftime('%Y-%m-%dT%H:%M:%S')}\n", encoding="utf-8")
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
