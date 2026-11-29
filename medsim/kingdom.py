"""A kingdom of several manors, simulated together month by month.

Each village is a full World (households, reeve, lord, its own event log and RNG streams) driven by its
own Engine. The kingdom layer is code-owned and couples the villages only between their months:

  weather    one regional shock plus a local one sets every village's harvest; grain sells at a regional
             price (half local, half the kingdom's mean yield).
  migration  a household that flees is placed on another manor after travelling (one month per step
             along the road), chosen by wage, vacant holdings, rent and labour service; some are lost to
             the towns. It arrives as free landless labourers and can take up a vacant holding in January.
  news       risings, burned rolls, dispersals, royal commissions, hangings and concessions on one manor
             reach the others as NEWS after the same travel delay, moving the unrest of those who hear it.
             A rising one step away puts a manor in crisis (monthly decision turns) for two months.
  Crown      the tax schedule of the scenario applies to every manor. If two or more manors rise within
             six months, the king's justices ride through the shire: force on every manor for a year and
             a commission on each manor that rose (if one was not already set).
  lords      each lord's prompt lists the neighbouring manors' rents, services, size and recent risings,
             and how many households fled his manor or settled on it in the last year.

Villages lie along a road: the distance between villages i and j is |i - j| steps.
Decision keys carry a village prefix (v0_, v1_, ...) and all villages share one decision log, so a
paused round contains the pending decisions of every village and the bridge answers them in parallel.
"""
from __future__ import annotations

import hashlib
import json
import math
import os

from . import engine, names, rules
from .engine import Engine, Pause, PolicySource, RunSource
from .rng import stream
from .world import LORD, POST_PLAGUE_MIX, PRE_PLAGUE_MIX, Household, Person, World, date_str, generate

MAX_VILLAGES = len(names.MANOR_NAMES)
LOST_TO_TOWNS = 0.15
CAMPAIGN_RISINGS = 2      # manors that must rise within CAMPAIGN_WINDOW months to bring the justices
CAMPAIGN_WINDOW = 6

# event type -> (news template, unrest change for those who hear it)
NEWS = {
    "RISING": ("News comes from {v}: the tenants of {lord} have risen against him.", 0.08),
    "RECORDS_BURNED": ("News comes from {v}: the rebels there burned the court rolls, and all record of their "
                       "arrears is lost.", 0.06),
    "DISPERSED": ("News comes from {v}: the rising there was faced down at the manor gate and the crowd "
                  "dispersed.", -0.03),
    "COMMISSION": ("News comes from {v}: a royal commission sat there to punish the rising.", -0.04),
    "HANGED": ("News comes from {v}: {who} was hanged by the king's justices after the rising.", -0.03),
    "CONCESSION": ("News comes from {v}: {lord} has lowered his rents and remitted a day of labour "
                   "service.", 0.03),
}


def village_seed(seed: int, i: int) -> int:
    return int.from_bytes(hashlib.sha256(repr((seed, "village", i)).encode()).digest()[:4], "big")


def village_mix(seed: int, i: int, start_year: int) -> dict:
    base = PRE_PLAGUE_MIX if start_year < 1349 else POST_PLAGUE_MIX
    if i == 0:
        return dict(base)
    r = stream(seed, "mix", i)
    return {k: max(0 if k == "landless" else 1, round(n * r.uniform(0.75, 1.25))) for k, n in base.items()}


def dist(i: int, j: int) -> int:
    return abs(i - j)


class Kingdom:
    def __init__(self, cfg: dict, source):
        n = cfg["villages"]
        if not 1 <= n <= MAX_VILLAGES:
            raise ValueError(f"villages must be between 1 and {MAX_VILLAGES}")
        self.seed = cfg["seed"]
        self.engines: list[Engine] = []
        for i in range(n):
            w = generate(village_seed(self.seed, i), cfg["start_year"], village_mix(self.seed, i, cfg["start_year"]),
                         names.MANOR_NAMES[i], names.LORD_NAMES[i])
            w.manor.village = i
            w.manor.scenario = cfg.get("scenario", "historical")
            w.manor.lord_info = cfg.get("lord_info", "reeve")
            self.engines.append(Engine(w, source, cfg.get("k_agents", 3), prefix=f"v{i}_"))
        self.t = cfg["start_year"] * 12
        self.log: list[dict] = []          # kingdom-level events (travelling news, migration, the Crown)
        self.news_due: list[dict] = []     # {"due", "to", "text", "unrest", "crisis"}
        self.arrivals_due: list[dict] = [] # {"due", "to", "from", "hh"}
        self.campaign_until = -1
        self._peer_info()

    @property
    def worlds(self) -> list[World]:
        return [e.w for e in self.engines]

    def _log(self, kind: str, text: str, **data):
        self.log.append({"t": self.t, "date": date_str(self.t), "type": kind, "text": text, **data})

    # ---- one month ---------------------------------------------------------
    def month(self):
        t = self.t
        self._deliver(t)
        if t % 12 == 7:
            self._weather(t)
        pending = []
        for e in self.engines:  # villages are independent within a month; collect every pending decision
            try:
                e.month()
            except Pause as p:
                pending += p.requests
        if pending:
            raise Pause(pending)
        self._after_month(t)
        self.t += 1

    def run(self, t_end: int):
        while self.t < t_end:
            self.month()

    def _weather(self, t: int):
        year = t // 12
        z = stream(self.seed, year, "weather").gauss(0, 1)
        ys = []
        for i, w in enumerate(self.worlds):
            zl = stream(self.seed, year, "weather", i).gauss(0, 1)
            ys.append(max(1.6, 4.0 + 0.75 * (0.7 * z + 0.714 * zl)))
        mean_y = sum(ys) / len(ys)
        for w, y in zip(self.worlds, ys):
            w.manor.forced_yield = round(y, 4)
            w.manor.forced_price = round(7.0 * (4.0 / (0.5 * y + 0.5 * mean_y)) ** 1.1, 2)

    def _deliver(self, t: int):
        due, self.news_due = [n for n in self.news_due if n["due"] <= t], [n for n in self.news_due if n["due"] > t]
        for k, n in enumerate(due):
            rules.deliver_news(self.worlds[n["to"]], n["text"], n["unrest"], crisis=n["crisis"], force=n.get("force", 0),
                               key=f"knews{k}", data={"from": n.get("from")})
        arr, self.arrivals_due = ([a for a in self.arrivals_due if a["due"] <= t],
                                  [a for a in self.arrivals_due if a["due"] > t])
        for a in arr:
            immigrate(self.worlds[a["to"]], a["hh"], names.MANOR_NAMES[a["from"]])

    def _after_month(self, t: int):
        ws = self.worlds
        risen_now = []
        for i, w in enumerate(ws):
            m = w.manor
            evs = [e for e in w.recent_events(1) if e["t"] == t]  # the village clock is already at t + 1
            for e in evs:
                kind = e["type"]
                who = ""
                if kind == "DEATH" and e["data"].get("cause") == "hanged":
                    kind, who = "HANGED", e["text"].split(" died")[0]
                if kind not in NEWS:
                    continue
                if kind == "RISING":
                    risen_now.append(i)
                tmpl, du = NEWS[kind]
                text = tmpl.format(v=m.name, lord=m.lord_name, who=who)
                for j in range(len(ws)):
                    if j != i:
                        self.news_due.append({"due": t + dist(i, j), "to": j, "from": i, "text": text, "unrest": du,
                                              "crisis": 2 if kind == "RISING" and dist(i, j) == 1 else 0})
                self._log("NEWS_SENT", text, village=i, event=kind)
            for k, em in enumerate(m.emigrants):
                r = stream(self.seed, t, "migrate", i, k)
                if r.random() < LOST_TO_TOWNS or len(ws) == 1:
                    self._log("LOST_TO_TOWNS", f"The {em['surname']} household, fled from {m.name}, was not heard "
                              "of again (gone to the towns).", village=i)
                    continue
                j = self._destination(i, r)
                self.arrivals_due.append({"due": t + dist(i, j), "to": j, "from": i, "hh": em})
                self._log("MIGRATION", f"The {em['surname']} household fled {m.name} for {ws[j].manor.name}.",
                          village=i, to=j, persons=len(em["persons"]))
            m.emigrants = []
        self._crown(t, risen_now)
        self._peer_info()

    def _destination(self, i: int, r) -> int:
        cands, weights = [], []
        for j, w in enumerate(self.worlds):
            if j == i:
                continue
            m = w.manor
            s = (m.paid_wage - 0.6 * (m.rent_level - 1.0) - 0.15 * m.services_days
                 + 0.25 * min(4, len(m.vacant)) - 0.35 * dist(i, j))
            cands.append(j)
            weights.append(math.exp(2.0 * s))
        x = r.random() * sum(weights)
        for j, wt in zip(cands, weights):
            x -= wt
            if x <= 0:
                return j
        return cands[-1]

    def _crown(self, t: int, risen_now: list[int]):
        if not risen_now or self.campaign_until >= t:
            return
        recent = sorted({i for i, w in enumerate(self.worlds)
                         for e in w.recent_events(CAMPAIGN_WINDOW) if e["type"] == "RISING" and e["t"] > t - CAMPAIGN_WINDOW})
        if len(recent) < CAMPAIGN_RISINGS:
            return
        self.campaign_until = t + 12
        where = " and ".join(self.worlds[i].manor.name for i in recent)
        text = f"The king's justices are riding through the shire to punish the risings at {where}."
        self._log("CROWN_CAMPAIGN", text, villages=recent)
        for j, w in enumerate(self.worlds):
            self.news_due.append({"due": t + 1, "to": j, "from": None, "text": text, "unrest": -0.05, "crisis": 0,
                                  "force": 12})
            m = w.manor
            if j in recent and m.reprisal_at < t:
                last = next(e for e in reversed(w.events) if e["type"] == "RISING")
                m.reprisal_at = t + 2
                m.reprisal_targets = list(last["hh"])
                m.reprisal_leaders = list(last["data"].get("leaders", []))

    def _peer_info(self):
        ws = self.worlds
        for i, w in enumerate(ws):
            lines = []
            for j, o in enumerate(ws):
                if j == i:
                    continue
                om = o.manor
                rose = any(e["type"] == "RISING" for e in o.recent_events(24))
                fled = sum(1 for e in o.recent_events(12) if e["type"] == "FLIGHT")
                where = "the next manor along the road" if dist(i, j) == 1 else f"{dist(i, j)} manors along the road"
                lines.append(f"- {om.name} ({om.lord_name}, {where}): rents at {om.rent_level:.2f} of the customary rate, {om.services_days} "
                             f"day{'s' if om.services_days != 1 else ''} of service, about {o.population()} souls; "
                             + ("its tenants rose in the last two years" if rose else "no rising in two years")
                             + (f"; {fled} household{'s' if fled != 1 else ''} fled it this year" if fled else "")
                             + ".")
            w.manor.peer_lines = lines


def immigrate(w: World, em: dict, origin: str):
    """Settle a fled household on this manor as free landless labourers, with new person ids."""
    if not em["persons"]:
        return
    r = stream(w.seed, w.t, "immigrant", len(w.households))
    h = Household(w.next_hid, em["surname"], "landless", "free", grain=em["grain"], coin=em["coin"])
    w.households[h.id] = h
    w.next_hid += 1
    ids = {}
    for p in em["persons"]:
        q = Person(w.next_pid, p["first"], p["surname"], p["sex"], p["born"], h.id,
                   boldness=p["boldness"], piety=p["piety"])
        w.persons[q.id] = q
        w.living[q.id] = q
        w.next_pid += 1
        ids[p["id"]] = q.id
    for p in em["persons"]:
        if p["spouse"] in ids:
            w.persons[ids[p["id"]]].spouse = ids[p["spouse"]]
    h.head = ids.get(em["head"]) or max(ids.values(), key=lambda pid: w.persons[pid].age(w.t))
    h.unrest = round(max(0.1, em["unrest"] * 0.6), 4)
    h.grievances = [dict(g) for g in em["crown_grievances"]]
    others = [x for x in w.active_households() if x.id != h.id]
    for o in (r.sample(others, min(2, len(others))) if others else []):
        h.neighbours[str(o.id)] = 0.35
        o.neighbours[str(h.id)] = 0.35
    w.emit("IMMIGRANT", f"{w.hh_label(h.id)} came from {origin} seeking work and settled here as landless "
           "labourers.", hh=[h.id], knowers=[h.id] + [int(n) for n in h.neighbours] + [LORD])


# ---- run directories -------------------------------------------------------
def event_hash(k: Kingdom) -> str:
    return hashlib.sha256(json.dumps([w.events for w in k.worlds] + [k.log], sort_keys=True).encode()).hexdigest()


def step(run_dir: str, strict: bool = False):
    cfg = json.load(open(os.path.join(run_dir, "config.json")))
    src = RunSource(run_dir, cfg["llm_roles"], strict=strict)
    k = Kingdom(cfg, src)
    t_end = k.t + cfg["months"]
    status = {"complete": False, "pending": []}
    try:
        k.run(t_end)
        status["complete"] = True
        status["event_hash"] = event_hash(k)
    except Pause as p:
        status["pending"] = p.requests
        status["paused_at"] = date_str(k.t)
    for i, e in enumerate(k.engines):
        d = os.path.join(run_dir, f"v{i}")
        os.makedirs(d, exist_ok=True)
        engine.write_db(d, e)
    with open(os.path.join(run_dir, "kingdom.json"), "w") as f:
        json.dump({"villages": [{"village": i, "manor": w.manor.name, "lord": w.manor.lord_name}
                                for i, w in enumerate(k.worlds)], "log": k.log}, f, indent=1)
    with open(os.path.join(run_dir, "status.json"), "w") as f:
        json.dump(status, f, indent=1)
    return k, status


def headless(seed: int, start_year: int, months: int, villages: int, scenario: str = "historical",
             lord_info: str = "reeve") -> Kingdom:
    cfg = {"seed": seed, "start_year": start_year, "months": months, "villages": villages, "scenario": scenario,
           "lord_info": lord_info, "k_agents": 0}
    k = Kingdom(cfg, PolicySource())
    k.run(k.t + months)
    return k


def summary(k: Kingdom) -> str:
    out = ["| Village | Lord | Pop. | Households | Rent | Service | Lord's coin | Mean unrest (last yr) | Risings | "
           "Fled | Arrived |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for e in k.engines:
        w, m = e.w, e.w.manor
        snaps = e.snapshots[-12:]
        mu = sum(s["mean_unrest"] for s in snaps) / max(1, len(snaps))
        cnt = lambda ty: sum(1 for x in w.events if x["type"] == ty)
        out.append(f"| {m.name} | {m.lord_name} | {w.population()} | {len(w.active_households())} | "
                   f"{m.rent_level:.2f} | {m.services_days} | {m.lord_coin:.0f} | {mu:.3f} | {m.risings} | "
                   f"{cnt('FLIGHT')} | {cnt('IMMIGRANT')} |")
    kinds = {}
    for x in k.log:
        kinds[x["type"]] = kinds.get(x["type"], 0) + 1
    out += ["", "Kingdom log: " + (", ".join(f"{v} {kk}" for kk, v in sorted(kinds.items())) or "empty")]
    out += [f"- {x['date']}: {x['text']}" for x in k.log if x["type"] == "CROWN_CAMPAIGN"]
    return "\n".join(out)
