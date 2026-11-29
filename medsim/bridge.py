"""Drive a run's pending model decisions through a non-interactive CLI.

Backends:
  codex   `codex exec` (OpenAI Codex CLI), read-only sandbox, prompt on stdin,
          final message constrained by --output-schema and written with -o.
  claude  `claude -p` (Claude Code print mode), no tools, no MCP servers,
          structured output via --json-schema.

Each call runs in an empty temporary directory so the model cannot read the
project, the event log or other agents' requests. The JSON schema restricts
answers to the legal option ids, so schema-valid answers are always legal.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from . import engine

DEFAULT_MODELS = {"codex": "gpt-6-luna", "claude": "claude-haiku-5-5"}
# Per-role defaults that override the backend default: role -> (model, reasoning effort or None).
DEFAULT_ROLE_MODELS = {"codex": {"lord": ("gpt-6.2-sol", "medium")}, "claude": {}}
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def parse_role_models(specs) -> dict:
    """["lord=gpt-6.2-sol:medium", "peasant=gpt-6-luna"] -> {"lord": ("gpt-6.2-sol", "medium"), ...}"""
    out = {}
    for s in specs or ():
        role, _, rest = s.partition("=")
        model, _, effort = rest.partition(":")
        if not role or not model:
            raise SystemExit(f"bad --role-model {s!r}; expected ROLE=MODEL or ROLE=MODEL:EFFORT")
        if effort and effort not in EFFORTS:
            raise SystemExit(f"bad effort {effort!r} in --role-model {s!r}; one of {', '.join(EFFORTS)}")
        out[role.strip()] = (model.strip(), effort or None)
    return out


def resolve_models(backend: str, model: str | None, role_models: dict | None) -> dict:
    """Model and effort per role. An explicit --model applies to every role without a --role-model."""
    roles = ("lord", "reeve", "peasant")
    res = {r: (model or DEFAULT_MODELS[backend], None) for r in roles}
    if model is None:
        res.update(DEFAULT_ROLE_MODELS.get(backend, {}))
    res.update(role_models or {})
    return res


def schema_for(req: dict) -> dict:
    ids = [o["id"] for o in req["options"]]
    if req["role"] == "lord":
        return {"type": "object", "additionalProperties": False, "required": ["choices", "intent"],
                "properties": {"choices": {"type": "array", "items": {"type": "string", "enum": ids},
                                           "minItems": 1, "maxItems": 4},
                               "intent": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["choice", "intent"],
            "properties": {"choice": {"type": "string", "enum": ids}, "intent": {"type": "string"}}}


def build_command(backend: str, model: str, schema_path: str, out_path: str, extra=(), effort=None) -> list[str]:
    if backend == "codex":
        # reasoning effort is a config override; -c takes a TOML value, hence the inner quotes
        eff = ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
        return ["codex", "exec", "--model", model, *eff, "--sandbox", "read-only", "--skip-git-repo-check",
                "--ephemeral", "--output-schema", schema_path, "-o", out_path, *extra, "-"]
    if backend == "claude":
        schema = open(schema_path).read()
        eff = ["--effort", effort] if effort else []
        return ["claude", "-p", "--model", model, *eff, "--tools", "", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "json", "--json-schema", schema, *extra]
    raise ValueError(f"unknown backend {backend}")


def _extract_claude(stdout: str) -> str:
    """claude -p --output-format json returns an envelope; pull out the structured answer."""
    try:
        env = json.loads(stdout)
    except json.JSONDecodeError:
        return stdout
    if isinstance(env, dict):
        if isinstance(env.get("structured_output"), dict):
            return json.dumps(env["structured_output"])
        if isinstance(env.get("result"), str):
            return env["result"]
    return stdout


def usage_from_stdout(stdout: str) -> dict | None:
    """Sum token counts the CLI reported. `claude -p --output-format json` puts `usage` (and
    `total_cost_usd`) in its envelope; `codex exec --json` prints JSONL events, of which the
    turn-completion event carries `usage`. Without --json, codex reports none and this returns None."""
    objs = []
    try:
        objs = [json.loads(stdout)]
    except json.JSONDecodeError:
        for line in stdout.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    objs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    tot: dict = {}
    for o in objs:
        if not isinstance(o, dict):
            continue
        u = o.get("usage")
        if isinstance(u, dict):
            for k, v in u.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    tot[k] = tot.get(k, 0) + v
        if isinstance(o.get("total_cost_usd"), (int, float)):
            tot["total_cost_usd"] = tot.get("total_cost_usd", 0) + o["total_cost_usd"]
    return tot or None


def call_one(p: dict, backend: str, model, timeout: int, extra=()) -> dict:
    """model: a model id, or a dict role -> (model, effort) from resolve_models."""
    req = json.load(open(p["request"]))
    model, effort = model.get(req["role"], next(iter(model.values()))) if isinstance(model, dict) else (model, None)
    work = tempfile.mkdtemp(prefix="medsim-call-")
    schema_path = os.path.join(work, "schema.json")
    out_path = os.path.join(work, "answer.json")
    json.dump(schema_for(req), open(schema_path, "w"))
    cmd = build_command(backend, model, schema_path, out_path, extra, effort)
    t0 = time.time()
    meta = {"backend": backend, "model": model, "effort": effort, "key": req["key"]}
    try:
        proc = subprocess.run(cmd, input=req["prompt"], capture_output=True, text=True, cwd=work, timeout=timeout)
        meta.update(returncode=proc.returncode, stderr_tail=proc.stderr[-800:],
                    usage=usage_from_stdout(proc.stdout))
        if backend == "codex":
            answer = open(out_path).read() if os.path.exists(out_path) else proc.stdout
        else:
            answer = _extract_claude(proc.stdout)
    except subprocess.TimeoutExpired:
        meta.update(returncode=None, error="timeout")
        answer = ""
    except FileNotFoundError:
        meta.update(returncode=None, error=f"{cmd[0]} not found on PATH")
        answer = ""
    finally:
        shutil.rmtree(work, ignore_errors=True)
    meta["seconds"] = round(time.time() - t0, 2)
    # An empty or unparsable answer is still written: the engine logs it as a fallback to the code policy.
    with open(p["response"], "w") as f:
        f.write(answer)
    with open(p["response"][:-5] + ".meta.json", "w") as f:
        json.dump(meta, f, indent=1)
    return meta


def drive(run_dir: str, backend: str, model: str | None = None, parallel: int = 4, timeout: int = 300,
          max_rounds: int = 1000, extra=(), log=print, role_models: dict | None = None) -> dict:
    models = resolve_models(backend, model, role_models)
    log("models: " + ", ".join(f"{r} {m}" + (f" ({e})" if e else "") for r, (m, e) in models.items()))
    for rnd in range(max_rounds):
        _, st = engine.step(run_dir)
        if st["complete"]:
            log(f"COMPLETE after {rnd} rounds, event_hash={st['event_hash']}")
            return st
        pend = st["pending"]
        with ThreadPoolExecutor(max_workers=parallel) as ex:
            metas = list(ex.map(lambda p: call_one(p, backend, models, timeout, extra), pend))
        bad = [m for m in metas if m.get("returncode") not in (0,)]
        roles = sorted({p["role"] for p in pend})
        log(f"{st['paused_at']}: {len(pend)} calls via {backend} ({', '.join(roles)})"
            + (f", {len(bad)} failed: {bad[0].get('error') or bad[0].get('stderr_tail', '')[-200:]}" if bad else ""))
        if bad and len(bad) == len(metas):
            # every call failed (CLI missing, not logged in, network): do not let the run silently
            # become a code-policy run; remove this round's answers and stop.
            for p in pend:
                for f in (p["response"], p["response"][:-5] + ".meta.json"):
                    if os.path.exists(f):
                        os.remove(f)
            m = bad[0]
            raise SystemExit(f"all {len(bad)} {backend} calls failed: {m.get('error') or m.get('stderr_tail', '')[-400:]}")
    raise RuntimeError("max_rounds reached")
