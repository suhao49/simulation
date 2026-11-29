import json
import os

import pytest

from medsim import bridge, engine, kingdom

from test_bridge import _install


def test_kingdom_headless_is_deterministic():
    a = kingdom.headless(3, 1376, 36, 3, scenario="stress")
    b = kingdom.headless(3, 1376, 36, 3, scenario="stress")
    assert kingdom.event_hash(a) == kingdom.event_hash(b)
    assert len({w.manor.name for w in a.worlds}) == 3
    assert all(w.t == a.t for w in a.worlds)


def test_news_migration_and_crown_campaign():
    k = kingdom.headless(5, 1340, 720, 4, scenario="historical")
    kinds = {x["type"] for x in k.log}
    assert {"NEWS_SENT", "MIGRATION", "CROWN_CAMPAIGN"} <= kinds
    # every migration that was not lost arrived as an IMMIGRANT household on its destination manor
    moved = [x for x in k.log if x["type"] == "MIGRATION"]
    arrived = sum(1 for w in k.worlds for e in w.events if e["type"] == "IMMIGRANT")
    pending = len(k.arrivals_due)
    assert arrived + pending == len(moved)
    # news reached other manors as NEWS events with the travelling text
    assert any(e["type"] == "NEWS" and e["text"].startswith("News comes from Brinkley")
               for w in k.worlds if w.manor.name != "Brinkley" for e in w.events)
    # lords see their neighbours
    assert all(len(w.manor.peer_lines) == 3 for w in k.worlds)


def test_immigrant_household_is_well_formed():
    k = kingdom.headless(5, 1340, 720, 4, scenario="historical")
    for w in k.worlds:
        for e in w.events:
            if e["type"] == "IMMIGRANT":
                h = w.households[e["hh"][0]]
                assert h.tenure == "free" and h.head in w.persons
                assert all(w.persons[p].household == h.id for p in w.persons if w.persons[p].household == h.id)


def test_kingdom_run_through_bridge(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "codex")
    run = str(tmp_path / "run")
    engine.new_run(run, seed=4, start_year=1380, months=6, k_agents=1, villages=3)
    logs = []
    st = bridge.drive(run, "codex", None, parallel=4, log=logs.append)
    assert st["complete"]
    recs = [json.loads(l) for l in open(os.path.join(run, "decisions.jsonl"))]
    assert {r["key"].split("_")[0] for r in recs} == {"v0", "v1", "v2"}
    assert all(r["source"] == "llm" for r in recs)
    lords = [r for r in recs if r["role"] == "lord"]
    assert lords and all(r["meta"]["model"] == "gpt-6.2-sol" and r["meta"]["effort"] == "medium" for r in lords)
    assert all(r["meta"]["model"] == "gpt-6-luna" and r["meta"]["effort"] is None for r in recs if r["role"] != "lord")
    # a paused round holds the pending decisions of all three villages at once
    assert any("3 calls" in l for l in logs)
    h, rec = engine.replay(run)
    assert h == rec
    for i in range(3):
        assert os.path.exists(os.path.join(run, f"v{i}", "sim.sqlite"))


def test_role_model_parsing_and_effort_flags():
    rm = bridge.parse_role_models(["lord=gpt-6.2-sol:high", "peasant=gpt-6-luna"])
    assert rm == {"lord": ("gpt-6.2-sol", "high"), "peasant": ("gpt-6-luna", None)}
    with pytest.raises(SystemExit):
        bridge.parse_role_models(["lord=gpt-6.2-sol:extreme"])
    assert bridge.resolve_models("codex", None, None)["lord"] == ("gpt-6.2-sol", "medium")
    assert bridge.resolve_models("codex", "gpt-6-luna", None)["lord"] == ("gpt-6-luna", None)
    cmd = bridge.build_command("codex", "gpt-6.2-sol", "s.json", "o.json", effort="medium")
    assert cmd[cmd.index("-c") + 1] == 'model_reasoning_effort="medium"'
    cmd = bridge.build_command("claude", "claude-haiku-5-5", __file__, "o.json", effort="low")
    assert cmd[cmd.index("--effort") + 1] == "low"


def test_new_run_refuses_existing_run(tmp_path):
    run = str(tmp_path / "run")
    engine.new_run(run, seed=1, start_year=1380, months=3)
    open(os.path.join(run, "decisions.jsonl"), "w").write("{}\n")
    with pytest.raises(SystemExit):
        engine.new_run(run, seed=2, start_year=1380, months=3)
    engine.new_run(run, seed=2, start_year=1380, months=3, force=True)
    assert not os.path.exists(os.path.join(run, "decisions.jsonl"))
