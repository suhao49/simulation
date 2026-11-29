"""Compare model decisions with the counterfactual code-policy choice in the same state."""
import json
import os
import sqlite3
from collections import Counter


def compare(run: str) -> str:
    con = sqlite3.connect(os.path.join(run, "sim.sqlite"))
    rows = con.execute("SELECT role, choice, policy_choice, actions FROM decisions WHERE source != 'policy'").fetchall()
    out = ["| Role | Decisions | Same action as code policy |", "|---|---|---|"]
    dist = {}
    for role in ("lord", "reeve", "peasant"):
        rs = [r for r in rows if r[0] == role]
        if not rs:
            continue
        same = 0
        llm_c, pol_c = Counter(), Counter()
        for _, ch, pc, acts in rs:
            acts = json.loads(acts)
            ch, pc = json.loads(ch), json.loads(pc)
            a = sorted(acts[i] for i in (ch if isinstance(ch, list) else [ch]))
            b = sorted(acts[i] for i in (pc if isinstance(pc, list) else [pc]))
            same += a == b
            llm_c.update(a)
            pol_c.update(b)
        out.append(f"| {role} | {len(rs)} | {same} ({100 * same / len(rs):.0f}%) |")
        dist[role] = (llm_c, pol_c)
    for role, (l, p) in dist.items():
        out.append(f"\n**{role}: action counts, model vs code policy (same states)**\n")
        out.append("| Action | Model | Code policy |\n|---|---|---|")
        for a in sorted(set(l) | set(p)):
            out.append(f"| {a} | {l.get(a, 0)} | {p.get(a, 0)} |")
    return "\n".join(out)


if __name__ == "__main__":
    import sys
    print(compare(sys.argv[1]))


def usage(runs: list[str]) -> str:
    """Calls, failures, wall time and reported tokens over one or more runs' decision logs."""
    recs = []
    for run in runs:
        path = os.path.join(run, "decisions.jsonl")
        if os.path.exists(path):
            recs += [json.loads(l) for l in open(path)]
    called = [r for r in recs if r.get("meta")]
    src = Counter(r["source"] for r in recs)
    roles = Counter(r["role"] for r in called)
    failed = [r for r in called if r["meta"].get("returncode") != 0]
    secs = [r["meta"].get("seconds") or 0 for r in called]
    tok: dict = {}
    with_usage = 0
    for r in called:
        u = r["meta"].get("usage")
        if u:
            with_usage += 1
            for k, v in u.items():
                tok[k] = tok.get(k, 0) + v
    models = Counter(f"{r['meta'].get('backend')}/{r['meta'].get('model')}" for r in called)
    out = [f"runs: {len(runs)}  decisions: {len(recs)}  CLI calls: {len(called)}  ({', '.join(f'{k} {v}' for k, v in models.items())})",
           f"by source: {dict(src)}  by role: {dict(roles)}",
           f"failed calls (non-zero exit or timeout): {len(failed)}"]
    if failed:
        out.append(f"  last failure ({failed[-1]['date']}): "
                   + (failed[-1]['meta'].get('error') or failed[-1]['meta'].get('stderr_tail', '')[-300:]).strip())
    if secs:
        out.append(f"seconds per call: mean {sum(secs) / len(secs):.1f}, max {max(secs):.1f}, total {sum(secs) / 60:.1f} min of calls")
    if tok:
        out.append(f"reported usage on {with_usage}/{len(called)} calls:")
        for k, v in sorted(tok.items()):
            out.append(f"  {k}: {v:,.4f}" if isinstance(v, float) else f"  {k}: {v:,} (mean {v / with_usage:,.0f} per call)")
    else:
        out.append("no token usage recorded (for codex, drive with --extra=--json)")
    return "\n".join(out)
