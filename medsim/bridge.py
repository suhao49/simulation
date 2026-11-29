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


def schema_for(req: dict) -> dict:
    ids = [o["id"] for o in req["options"]]
    if req["role"] == "lord":
        return {"type": "object", "additionalProperties": False, "required": ["choices", "intent"],
                "properties": {"choices": {"type": "array", "items": {"type": "string", "enum": ids},
                                           "minItems": 1, "maxItems": 4},
                               "intent": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["choice", "intent"],
            "properties": {"choice": {"type": "string", "enum": ids}, "intent": {"type": "string"}}}


def build_command(backend: str, model: str, schema_path: str, out_path: str, extra=()) -> list[str]:
    if backend == "codex":
        return ["codex", "exec", "--model", model, "--sandbox", "read-only", "--skip-git-repo-check",
                "--ephemeral", "--output-schema", schema_path, "-o", out_path, *extra, "-"]
    if backend == "claude":
        schema = open(schema_path).read()
        return ["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config",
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


def call_one(p: dict, backend: str, model: str, timeout: int, extra=()) -> dict:
    req = json.load(open(p["request"]))
    work = tempfile.mkdtemp(prefix="medsim-call-")
    schema_path = os.path.join(work, "schema.json")
    out_path = os.path.join(work, "answer.json")
    json.dump(schema_for(req), open(schema_path, "w"))
    cmd = build_command(backend, model, schema_path, out_path, extra)
    t0 = time.time()
    meta = {"backend": backend, "model": model, "key": req["key"]}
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
          max_rounds: int = 1000, extra=(), log=print) -> dict:
    model = model or DEFAULT_MODELS[backend]
    for rnd in range(max_rounds):
        _, st = engine.step(run_dir)
        if st["complete"]:
            log(f"COMPLETE after {rnd} rounds, event_hash={st['event_hash']}")
            return st
        pend = st["pending"]
        with ThreadPoolExecutor(max_workers=parallel) as ex:
            metas = list(ex.map(lambda p: call_one(p, backend, model, timeout, extra), pend))
        bad = [m for m in metas if m.get("returncode") not in (0,)]
        log(f"{st['paused_at']}: {len(pend)} calls via {backend}/{model}"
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
