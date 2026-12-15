"""Build the offline catalog and audit ledger from an extracted vanilla data pack."""
import argparse
import csv
from functools import cache
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "src/baritone_client/common/crafting_recipes.json"
LEDGER = ROOT / "docs/crafting-coverage.csv"


def generate(data):
    @cache
    def expand(item):
        if not item.startswith("#"):
            return (item,)
        tag = item.removeprefix("#minecraft:")
        values = json.loads((data / f"tags/item/{tag}.json").read_text())["values"]
        return tuple(choice for value in values for choice in expand(value))

    def selector(value):
        if value is None:
            return None
        choices = value if isinstance(value, list) else [value]
        return "|".join(dict.fromkeys(i for v in choices for i in expand(v)))

    catalog = {}
    report = io.StringIO()
    writer = csv.writer(report, lineterminator="\n")
    writer.writerow(["recipe", "type", "result", "count", "coverage"])
    entries = [(path.stem, json.loads(path.read_text()))
               for path in sorted((data / "recipe").glob("*.json"))]
    # Prefer the recipe named after its output (e.g. planks before bamboo for sticks).
    def alternate(entry):
        name, recipe = entry
        result = recipe.get("result", {})
        return isinstance(result, dict) and result.get("id") != "minecraft:" + name

    for name, recipe in sorted(entries, key=alternate):
        kind = recipe["type"].removeprefix("minecraft:")
        result = recipe.get("result", {})
        if isinstance(result, str):
            result = {"id": result}
        item = result.get("id", "")
        count = result.get("count", 1)
        if kind not in ("crafting_shaped", "crafting_shapeless"):
            status = "special" if kind.startswith("crafting_") else "workstation"
        elif "components" in result:
            status = "component-specific"
        else:
            if kind == "crafting_shaped":
                rows = recipe["pattern"]
                width = 2 if max(len(rows), len(rows[0])) <= 2 else 3
                grid = [selector(recipe["key"][key]) if key != " " else None
                        for row in rows for key in row.ljust(width)]
            else:
                grid = [selector(v) for v in recipe["ingredients"]]
                width = 2 if len(grid) <= 4 else 3
            grid.extend([None] * (width * width - len(grid)))
            spec = {"output": count, "grid": grid}
            if item in catalog:
                catalog[item].setdefault("variants", []).append(spec)
                status = "variant"
            else:
                catalog[item] = spec
                status = "primary"
        writer.writerow([name, kind, item, count if item else "", status])
    lines = [f'  {json.dumps(k)}: {json.dumps(v, separators=(",", ":"))}'
             for k, v in sorted(catalog.items())]
    return "{\n" + ",\n".join(lines) + "\n}\n", report.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="Path to data/minecraft")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for path, content in zip((CATALOG, LEDGER), generate(args.data)):
        if args.check:
            if path.read_text() != content:
                raise SystemExit(f"Stale data: {path}")
        else:
            path.write_text(content, encoding="utf-8")
