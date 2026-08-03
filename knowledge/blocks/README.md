# Reusable parametric blocks

Verified subcircuit plan fragments, instantiated by `.claude/scripts/blocks.py`
into schlayout plan fragments. One JSON file per block.

## Schema

| Field | Meaning |
|---|---|
| `name`, `description`, `category`, `tags` | identity + search surface |
| `provenance` | where this circuit was verified (board, datasheet, SOP) |
| `ports` | the block's **iface**: external nets, written as `{PORT_X}` templates inside `plan.nets[]`. Unmapped ports become `NC_<block>_<port>` nets — never silently shared |
| `parameters` | numeric operating values: `nominal`/`min`/`max`, `allow_recalc` |
| `plan` | schlayout fragment: `blocks[]` (template + parts) and `nets[]` (`pins` as `PART.PIN` dotted refs) |
| `values` | current passive values, available to formulas as `R1`/`R1_value` |
| `recalc` | formulas re-computing passives from `PARAM_*` (safe AST eval); recalculated parts emit a `sourcing` entry with an LCSC search query |
| `subblocks` | **composition** (pattern adopted from aeCAD's netlist DSL): instantiate other blocks and wire them by mapping child ports onto this block's frame |
| `usage_notes` | human caveats (datasheet checks, tolerance judgment) |

## Composition (`subblocks`)

```json
"subblocks": [
  {"id": "FB", "use": "feedback-divider",
   "map": {"VOUT": "{PORT_VOUT}", "FB": "N_FB", "GND": "GND"},
   "params": {"VOUT": 5.0}}
]
```

- `map` targets resolve in the **parent frame**: `{PORT_X}` = one of the
  parent's own ports; any other name = a parent-internal net (gets the parent
  prefix; `GND` never prefixed).
- Child part ids and internal nets get `parentPrefix + id + "_"`.
- Same-final-name nets merge their pin lists into one net entry — that's how a
  parent capacitor and a child divider share `{PORT_VOUT}`.
- Cycles are rejected; child port names are validated against the child's
  declared iface.
- Verified example: a composite instantiating feedback-divider +
  mosfet-lowside-switch merged into one flat 3-block/6-net fragment with the
  child recalc (VOUT=5.0 → R_TOP 52.5k) applied and prefixed.

## Rules

- Parts carry `lcsc` only when verified on a real board; otherwise
  `lcsc: null` + `search_query`, and the id lands in `resolve_before_layout` —
  resolve via jlcpcb-parts MCP / `lib_Device` BEFORE schlayout. Never fabricate
  LCSC ids.
- Prefer a matching block over re-deriving the subcircuit; after a design is
  verified, consider promoting its proven fragments back into this library.
- `EDA_BLOCKS_DIR` env var overrides this directory (used for tests).
