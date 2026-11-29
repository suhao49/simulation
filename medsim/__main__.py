"""CLI.

  python -m medsim new RUN --seed 7 --start 1380 --months 24 [--agents 3] [--roles lord,reeve,peasant] [--villages N]
  python -m medsim step RUN          # simulate until the next pending model decision (or the end)
  python -m medsim drive RUN --backend codex|claude [--model M] [--role-model lord=M:EFFORT]
                                     # answer pending decisions via a CLI (codex lords: gpt-6.2-sol, medium)
  python -m medsim replay RUN        # strict replay from the decision log; no model calls
  python -m medsim narrate RUN YEAR  # write a narration request for one year
  python -m medsim check RUN YEAR    # check a narration against the event log
  python -m medsim report RUN        # decision and outcome summary
  python -m medsim usage RUN [RUN ...]  # CLI calls, failures, time and reported tokens
  python -m medsim phase1 [--runs 30 --years 60]
"""
import argparse
import json
import os
import sys

from . import engine, narrate


def main(argv=None):
    ap = argparse.ArgumentParser(prog="medsim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("run")
    n.add_argument("--seed", type=int, default=7)
    n.add_argument("--start", type=int, default=1380)
    n.add_argument("--months", type=int, default=24)
    n.add_argument("--agents", type=int, default=3)
    n.add_argument("--roles", default="lord,reeve,peasant")
    n.add_argument("--scenario", default="historical")
    n.add_argument("--lord-info", default="reeve", choices=["reeve", "perfect"])
    n.add_argument("--villages", type=int, default=None, help="simulate a kingdom of N manors (default: one manor)")
    n.add_argument("--force", action="store_true", help="overwrite an existing run in this directory")
    d = sub.add_parser("drive")
    d.add_argument("run")
    d.add_argument("--backend", choices=["codex", "claude"], default="codex")
    d.add_argument("--model", default=None, help="model for every role without a --role-model")
    d.add_argument("--role-model", action="append", default=[], metavar="ROLE=MODEL[:EFFORT]",
                   help="per-role model and reasoning effort, e.g. lord=gpt-6.2-sol:medium (repeatable)")
    d.add_argument("--parallel", type=int, default=4)
    d.add_argument("--timeout", type=int, default=300)
    d.add_argument("--extra", action="append", default=[], help="extra CLI argument passed through (repeatable)")
    for c in ("step", "replay", "report"):
        sub.add_parser(c).add_argument("run")
    for c in ("narrate", "check"):
        p = sub.add_parser(c)
        p.add_argument("run")
        p.add_argument("year", type=int)
    sub.add_parser("usage").add_argument("runs", nargs="+")
    p1 = sub.add_parser("phase1")
    p1.add_argument("--runs", type=int, default=30)
    p1.add_argument("--years", type=int, default=60)
    a = ap.parse_args(argv)

    if a.cmd == "new":
        roles = [r for r in a.roles.split(",") if r]
        cfg = engine.new_run(a.run, a.seed, a.start, a.months, a.agents, roles, a.scenario, lord_info=a.lord_info,
                             villages=a.villages, force=a.force)
        print(json.dumps(cfg))
    elif a.cmd == "drive":
        from . import bridge
        bridge.drive(a.run, a.backend, a.model, a.parallel, a.timeout, extra=a.extra,
                     role_models=bridge.parse_role_models(a.role_model))
    elif a.cmd == "step":
        eng, st = engine.step(a.run)
        if st["complete"]:
            print(f"COMPLETE event_hash={st['event_hash']}")
        else:
            print(f"PAUSED at {st['paused_at']}: {len(st['pending'])} pending")
            for p in st["pending"]:
                print(f"  {p['role']:8s} {p['request']} -> {p['response']}")
    elif a.cmd == "replay":
        cfg = json.load(open(os.path.join(a.run, "config.json")))
        try:
            h, rec = engine.replay(a.run)
        except RuntimeError as e:
            print(f"replay failed: {e} Run produced at code version {cfg.get('code_version', 'unknown')}.")
            sys.exit(1)
        print(f"replay hash={h} recorded={rec} identical={h == rec}")
        sys.exit(0 if h == rec else 1)
    elif a.cmd == "narrate":
        print(narrate.write_request(a.run, a.year))
    elif a.cmd == "check":
        print(json.dumps(narrate.check(a.run, a.year), indent=1))
    elif a.cmd == "report":
        cfg = json.load(open(os.path.join(a.run, "config.json")))
        if cfg.get("villages") is not None:
            from . import kingdom
            k, _ = kingdom.step(a.run)
            print(kingdom.summary(k))
        else:
            print(narrate.report(a.run))
    elif a.cmd == "usage":
        from .analysis import usage
        print(usage(a.runs))
    elif a.cmd == "phase1":
        from .montecarlo import phase1
        print(json.dumps(phase1(a.runs, a.years), indent=1))


if __name__ == "__main__":
    main()
