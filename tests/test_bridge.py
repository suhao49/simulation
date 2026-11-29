import json
import os
import stat
import sys

from medsim import bridge, engine

STUB = r'''#!{py}
import json, re, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
if "--output-schema" in args:            # codex exec
    schema = json.load(open(args[args.index("--output-schema") + 1]))
    out = args[args.index("-o") + 1]
else:                                     # claude -p
    schema = json.loads(args[args.index("--json-schema") + 1])
props = schema["properties"]
assert "--model" in args
if "choices" in props:
    ans = {{"choices": [props["choices"]["items"]["enum"][-1]], "intent": "stub"}}
else:
    ans = {{"choice": props["choice"]["enum"][0], "intent": "stub"}}
if "--output-schema" in args:
    open(out, "w").write(json.dumps(ans))
    if "--json" in args:
        print(json.dumps({{"type": "thread.started"}}))
        print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 900, "cached_input_tokens": 300, "output_tokens": 40}}}}))
    else:
        print("final message")
else:
    print(json.dumps({{"type": "result", "result": "", "structured_output": ans, "total_cost_usd": 0.0001,
                      "usage": {{"input_tokens": 800, "output_tokens": 50, "server_tool_use": {{}}}}}}))
'''


def _install(tmp_path, monkeypatch, name):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(STUB.format(py=sys.executable))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")


def _check(run):
    recs = [json.loads(l) for l in open(os.path.join(run, "decisions.jsonl"))]
    assert recs and all(r["source"] == "llm" for r in recs)
    assert all(r["meta"] and r["meta"]["returncode"] == 0 for r in recs)


def test_codex_backend(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "codex")
    run = str(tmp_path / "run")
    engine.new_run(run, seed=3, start_year=1380, months=6, k_agents=2)
    st = bridge.drive(run, "codex", "gpt-6-luna", parallel=3, log=lambda *_: None)
    assert st["complete"]
    _check(run)


def test_claude_backend(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "claude")
    run = str(tmp_path / "run")
    engine.new_run(run, seed=3, start_year=1380, months=6, k_agents=1, llm_roles=["lord"])
    st = bridge.drive(run, "claude", "claude-haiku-5-5", log=lambda *_: None)
    assert st["complete"]
    _check(run)


def test_missing_cli_stops_without_fallbacks(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))  # nothing on PATH
    run = str(tmp_path / "run")
    engine.new_run(run, seed=3, start_year=1380, months=6, llm_roles=["lord"])
    try:
        bridge.drive(run, "codex", log=lambda *_: None)
        raise AssertionError("should have stopped")
    except SystemExit as e:
        assert "failed" in str(e)
    assert not os.path.exists(os.path.join(run, "decisions.jsonl"))


def test_perfect_info_report():
    eng = engine.headless(4, 1380, 12, lord_info="perfect")
    rep = eng.w.manor.reeve_report["lines"]
    assert rep[0].startswith("True state") and "mean discontent" in rep[1]


def test_usage_recorded(tmp_path, monkeypatch):
    from medsim.analysis import usage
    _install(tmp_path, monkeypatch, "codex")
    run = str(tmp_path / "run")
    engine.new_run(run, seed=3, start_year=1380, months=3, k_agents=1)
    bridge.drive(run, "codex", "gpt-6-luna", extra=["--json"], log=lambda *_: None)
    recs = [json.loads(l) for l in open(os.path.join(run, "decisions.jsonl"))]
    assert all(r["meta"]["usage"] == {"input_tokens": 900, "cached_input_tokens": 300, "output_tokens": 40} for r in recs)
    assert "input_tokens: 2,700" in usage([run])
    _install(tmp_path, monkeypatch, "claude")
    run2 = str(tmp_path / "run2")
    engine.new_run(run2, seed=3, start_year=1380, months=3, k_agents=0, llm_roles=["lord"])
    bridge.drive(run2, "claude", "claude-haiku-5-5", log=lambda *_: None)
    r = json.loads(open(os.path.join(run2, "decisions.jsonl")).readline())
    assert r["meta"]["usage"] == {"input_tokens": 800, "output_tokens": 50, "total_cost_usd": 0.0001}
