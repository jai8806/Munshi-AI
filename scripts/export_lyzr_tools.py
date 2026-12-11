"""Write the OpenAPI file for the agent's tools, to import into Lyzr Agent Studio as a custom tool.

    python scripts/export_lyzr_tools.py https://munshi-api-xxxx.onrender.com

Writes lyzr/munshi_tools.openapi.json: three read-only tools (reconcile, gstr3b, late_fee),
authenticated with the X-API-Key header (your API_TOKEN, entered in Studio, never in this file).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app  # noqa: E402

if len(sys.argv) != 2:
    sys.exit(__doc__)

TOOLS = {
    "/api/reconcile": ("reconcile", "GST credit (ITC) at risk this period: matched vs supplier GSTR-2B, per supplier, "
                                    "with ready-to-send supplier messages. All amounts computed by code."),
    "/api/gstr3b": ("gstr3b", "Draft GSTR-3B: output tax, credit used, cash to pay, due date, and the cost of filing "
                              "on a given date (filed_on=YYYY-MM-DD)."),
    "/api/late-fee": ("late_fee", "Late fee and 18% interest for any return: days_late, prev_fy_turnover, nil_return, cash_tax."),
}

full = app.openapi()
paths = {}
for path, (op_id, desc) in TOOLS.items():
    op = dict(full["paths"][path]["get"])
    op["parameters"] = [x for x in op.get("parameters", []) if x.get("name", "").lower() != "x-api-key"]
    op.update(operationId=op_id, summary=op_id, description=desc, security=[{"ApiKey": []}])
    paths[path] = {"get": op}

spec = {
    "openapi": "3.0.3",
    "info": {"title": "Munshi AI tools", "version": "1.0.0",
             "description": "Read-only bookkeeping tools for the Munshi reconciliation agent."},
    "servers": [{"url": sys.argv[1].rstrip("/")}],
    "paths": paths,
    "components": {"schemas": full.get("components", {}).get("schemas", {}),
                   "securitySchemes": {"ApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}}},
}
out = Path(__file__).resolve().parents[1] / "lyzr" / "munshi_tools.openapi.json"
out.write_text(json.dumps(spec, indent=2))
print(f"Wrote {out} with tools: {', '.join(v[0] for v in TOOLS.values())}")
