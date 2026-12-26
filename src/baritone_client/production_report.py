"""Summarize retained job evidence without contacting a client or opening a checkpoint."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import time


def history(directory, since):
    # Oldest first. Ignore partial tails while the controller is appending.
    for suffix in (".3", ".2", ".1", ""):
        try:
            with (directory / ("job_history.jsonl" + suffix)).open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    stamp = row.get("unix_time") if isinstance(row, dict) else None
                    if type(stamp) in (float, int) and math.isfinite(stamp) and stamp >= since:
                        yield row
        except FileNotFoundError:
            continue


def report(records):
    jobs = {}
    first = last = None
    pending = {}

    def job(name):
        return jobs.setdefault(name, dict(attempts=0, deferred_streak=0, output=Counter(),
                                          last_output_at=None))

    def add(name, item, count):
        if name and item and type(count) is int and count > 0:
            entry = job(name)
            entry["output"][item] += count
            entry["last_output_at"] = stamp

    for row in records:
        stamp = row["unix_time"]
        if first is None:
            first = stamp
        last = stamp
        event, kind = row.get("event"), row.get("kind")
        attempt = row.get("attempt_id")
        if event == "production_status" and kind:
            job(kind)["snapshot"] = {k: row[k] for k in (
                "unix_time", "status", "observed", "unit", "target", "action", "not_before") if k in row}
        elif event == "blueprint_site_search" and row.get("key"):
            job(row["key"]).setdefault("site_search", {})[str(row.get("width"))] = {
                k: row[k] for k in ("unix_time", "selected", "rejected") if k in row}
        elif event == "machine_materials" and attempt:
            pending[attempt] = {k: row[k] for k in ("reason", "shortages", "suppliers") if k in row}
        elif event == "job_outcome" and kind and row.get("outcome") in ("verified", "deferred"):
            entry = job(kind)
            entry["attempts"] += 1
            ok = row["outcome"] == "verified"
            entry["deferred_streak"] = 0 if ok else entry["deferred_streak"] + 1
            entry.update(last_attempt_at=stamp, outcome=row["outcome"], detail=row.get("detail"),
                         materials=pending.pop(attempt, None))
            if ok:
                entry["last_verified_at"] = stamp
            if kind == "animal_pen" and str(row.get("detail")).startswith("pen holds "):
                entry["last_population"] = row.get("after")
                entry["last_census_at"] = stamp
        elif event == "craft_outcome":
            item = row.get("item")
            entry = job(row.get("source") or "crafting")
            if not isinstance(item, str) or not item:
                continue
            crafts = entry.setdefault("crafting", {}).setdefault(item, dict(attempts=0, successes=0, failures=0,
                requested=0, produced=0, surplus=0, observed_input_loss=Counter(), unknown_input_loss=0,
                blockers=Counter(), phases={}))
            crafts["attempts"] += 1
            crafts["requested"] += row["requested"] if type(row.get("requested")) is int else 0
            produced = row.get("produced")
            if type(produced) is int and produced >= 0:
                crafts["produced"] += produced
                crafts["surplus"] += max(0, produced - (row.get("requested") if type(row.get("requested")) is int else 0))
            if row.get("success") is True:
                crafts["successes"] += 1
            else:
                crafts["failures"] += 1
                reason = row.get("reason")
                if isinstance(reason, str) and reason:
                    crafts["blockers"][reason] += 1
                    phase = row.get("phase")
                    phase_entry = crafts["phases"].setdefault(str(phase or "unknown"), Counter())
                    phase_entry[reason] += 1
                consumed = row.get("consumed")
                if isinstance(consumed, dict):
                    for input_item, amount in consumed.items():
                        if type(amount) is int and amount > 0:
                            crafts["observed_input_loss"][input_item] += amount
                else:
                    crafts["unknown_input_loss"] += 1
        elif event == "furnace_station":
            entry = job("furnace_bank")
            status = row.get("status")
            if isinstance(status, str):
                entry.setdefault("station_checks", Counter())[status] += 1
        elif event == "pen_yield":
            entry = job("animal_pen")
            entry["last_pen_check"] = {k: row[k] for k in (
                "unix_time", "action", "family", "success", "gate_closed", "after", "detail") if k in row}
            if row.get("success") is True and row.get("gate_closed") is True:
                action = row.get("action")
                if action == "lure":
                    count = row.get("secured")
                    if type(count) is int and count > 0:
                        entry["animals_secured"] = entry.get("animals_secured", 0) + count
                elif action == "breed":
                    add("animal_pen", "offspring", row.get("offspring"))
                elif action == "cull":
                    meat = {"pig": "porkchop", "cow": "beef", "chicken": "chicken",
                            "sheep": "mutton"}.get(str(row.get("family")))
                    if meat:
                        add("animal_pen", "minecraft:" + meat, row.get("meat_collected"))
        elif event == "production_yield":
            for item, count in row.get("items", {}).items():
                add(row.get("source"), item, count)
        elif event == "mining_trip" and row.get("returned") is True and kind in ("iron", "gold"):
            before, after = row.get("raw_before"), row.get("raw_after")
            if type(before) is int and type(after) is int:
                add("iron_refill" if kind == "iron" else "gold_trip", "minecraft:raw_" + kind, after - before)
        elif event == "food_cycle_observed":
            for key, item in (("wheat_harvested", "wheat"), ("carrots_harvested", "carrot"),
                              ("bread_crafted", "bread")):
                add(row.get("source"), "minecraft:" + item, row.get(key))
        elif event == "cane_machine":
            add(event, "minecraft:sugar_cane", row.get("gain"))
        elif event == "crafter_machine" and row.get("success") is True and row.get("recipe"):
            add(event, "minecraft:" + row["recipe"], 1)
        elif event == "xp_farm":
            add(event, "xp", row.get("gain"))
        elif event == "iron_farm_visit":
            add("iron_farm_work", "minecraft:iron_ingot", row.get("replenished_iron"))
    for entry in jobs.values():
        for crafts in entry.get("crafting", {}).values():
            crafts["success_rate"] = crafts["successes"] / crafts["attempts"] if crafts["attempts"] else 0
            crafts["observed_input_loss"] = dict(crafts["observed_input_loss"])
            crafts["blockers"] = dict(crafts["blockers"])
            crafts["phases"] = {phase: dict(counts) for phase, counts in crafts["phases"].items()}
    return dict(first_record=first, last_record=last, jobs=jobs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("telemetry"))
    parser.add_argument("--hours", type=float, default=24)
    args = parser.parse_args()
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("hours must be positive and finite")
    print(json.dumps(report(history(args.directory, time.time() - args.hours * 3600)), indent=2))


if __name__ == "__main__":
    main()
