"""Generate or check portable Siteplan schema and compatibility examples."""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from siteplan_app.schema import SitePlan, validate_plan

schema = SitePlan.model_json_schema()
cases = json.loads((root / "contracts/examples.json").read_text())
path = root / "contracts/siteplan.v1.schema.json"
serialized = json.dumps(schema, indent=2, sort_keys=True) + "\n"
if "--write" in sys.argv:
    path.write_text(serialized)
if path.read_text() != serialized:
    raise SystemExit("Schema drift. Review and regenerate with scripts/contract.py --write")
for case in cases:
    try:
        validate_plan(SitePlan.model_validate(case["plan"]))
        ok = True
    except ValueError:
        ok = False
    if ok != case["valid"]:
        raise SystemExit(case["name"])
if "--homenet" in sys.argv:
    sys.path.insert(0, str(root.parent / "cq_homenet"))
    from homenet import floorplan
    from typing import get_args
    for case in cases:
        if case["valid"]:
            floorplan.validate_plan(floorplan.SitePlan.model_validate(case["plan"]))
    supported = get_args(floorplan.Fixture.model_fields["kind"].annotation)
    assert set(supported) == set(schema["$defs"]["Fixture"]["properties"]["kind"]["enum"])
print("Contract checks passed")
