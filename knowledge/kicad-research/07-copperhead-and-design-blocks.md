# Research report 7 — Copperhead, and KiCad 10 design blocks vs our `blocks/` (2026-09-10)

**Bottom line:** Copperhead is a real but young (created 2026-07-18, 203★, one dominant author) Apache-2.0 TypeScript CLI agent for KiCad ≥ 8 that does one thing well — a deterministic, coordinate-free-intent → `.kicad_sch` drafting engine with a legibility scorer — and does **no** PCB placement, **no** routing, **no** parts-API integration, and has **no Windows guarantees**. Its schematic engine is conceptually the same design as ours (templates/idioms + wire-vs-label threshold + power ports per pin), so it is a cross-check and a source of a few ideas, not a library to adopt. KiCad 10 design blocks map onto `blocks/` well **as file artifacts** (a folder of `.kicad_sch` + `.kicad_pcb` + a 3-key `.json`) but **cannot be instantiated by any script/API/CLI** — only by the GUI panel.

**Update 2026-11-28 (`knowledge/sota-gap-analysis-2026-11.md` §2a, verified via the GitHub API):** v0.11–v0.13 (latest 2026-11-06) still ship **no PCB placement and no router** ("Not an autorouter"); 203 → 715★, 59 → 151 forks, one author ~78 of 87 commits since `ef5a129`. Released: MCP server (still five outcome-level tools), cause-classified stage retries (verified constraint conflict → stop for a human; budget exhaustion → retry ×1.5, cap ×3), a validated parts manifest, a grounded design review whose deterministic half is in a non-public repo, Windows `kicad-cli` discovery (#260 still open). Merged but unreleased (2026-11-25): a hash-exact layout IR, board import, `pcb diff` (#495, #496). **Open PR #497** (unmerged): a reference-first placement harness — strict-tier lexicographic ranking (mechanical → datasheet-required → … → length; a weighted sum had let decaps 18 mm from their pins win on loop area), critical-net-only routing of the top 5 candidates as a throw-away probe (6–20 s each) attributed against the designer's own board, `--apply` refusing if the file changed mid-run; self-reported 17/23 cases placed with critical nets routed. Its own docs: "nothing yet feeds routing failures back"; the model planner "won 1 case of 3". The model is fed JSON tables only (no geometry, no render), so #275's geometry-plus-render proposal (still open, untouched since 09-07) was not implemented. No public evidence that any repair loop turned a PARTIAL into a PASS. Two decisions conflict with ours (connector edges derived by rule; the model never gives coordinates) — flagged in the gap analysis §6b O1/O2, not adopted.

**Update 2026-11-29: no Copperhead placement paper was found.** The user reported seeing one; its link is still wanted.

Checked through the GitHub API, plus one arXiv search:
- releases v0.9–v0.13 and commits up to 2026-11-27;
- the open PRs;
- `copperhead-research`, which holds only `diffpair-meanders`;
- the site's `research/` and `blog/` sections, including drafts and every branch up to 2026-11-28.

The placement document is `docs/src/content/docs/concepts/placement.md` in PR #497, still open, at head `313cc2a`. It adds detail the 11-28 entry lacked:
- **The packer:** phased packing (mechanical → regions → anchors → support → loops → separation → remaining). Parts from later phases are left out of each solve. It uses a vendored `calculate-packing` at `a2d60ae` with five patches.
- **Net weights:** hot loop 8, decoupling 6, signal 1, power 0.25, ground 0.
- **Point attractors:** a one-pad static part on a private net pulls a part toward its planned spot.
- **Free-space search:** a grid search when the packer fails, which took schematic-only placement from 8 to 12 of 13 boards.
- **Feasibility prior:** median 48 %, p90 62 %, max 93 % courtyard cover over 23 designer boards.
- **Subsystem purity:** sheets 0.78, nearest anchor 0.74, Louvain 0.58.
- **Schematic-only results:** 21 of 23 legal, holding to about 60 % utilisation.
- **Failures:** at 51 % and 62 % utilisation, from greedy packing with no relocation.

It does not price crossings. The mechanism-by-mechanism comparison with our engine, and what to adopt, are in `knowledge/auto-placement-research.md` § "Net-aware floorplanning, 2026-11-29".

## A. copperheadhq/copperhead

| Item | Value |
|---|---|
| What it is | CLI agent (Node ≥ 20, TypeScript) + experimental MCP server; not a KiCad plugin, not a DSL, not a Python library |
| Target | KiCad ≥ 8 with `kicad-cli` on PATH; emits KiCad **8** format `(version "20231120")`, generator `copperhead-draft` |
| License / model | Apache-2.0 CLI; open core (Cloud $49/user/mo, Team, Enterprise) |
| Maturity | 203★ / 59 forks; created 2026-07-18; v0.10.0 2026-08-26 ("deterministic schematic drafting engine, legibility gate, scoring"); 16 contributors, one with 255 commits vs next 27; 182 open issues; hackathon origin |
| Self-declared status | "Deterministic operations (`init`, `check`) production-ready; agentic loop (`do`, `create`) complete but acceptance testing incomplete" |
| Architecture | files-first, own hand-rolled s-expression emitter (`emit.ts`, "string-template module, NOT a serializing parser"), validation-only reader; KiCad only as `kicad-cli` subprocess; **no kiutils, no IPC, no SWIG**; "Edit s-expressions surgically; never regenerate a whole file" |

**Schematic engine** (`src/kicad/draft/engine.ts`, 176 KB): input `schematic.intent.json` (parts, nets with `REF.PIN` pins, noConnect, hints) — "coordinates, rotations, wire routes … are deliberately absent" (same contract as our `plan.json`). Groups tile left→right as captioned rectangles; layering by BFS from connectors over IC-to-IC edges; barycenter ordering, ICs lead rows; idiom micro-templates (crystal flanking, **pin-anchored hangs**, inline series parts, drop chains ≤ 4, passive banks); wire-vs-label rule: real wires only when the net stays in one group, ≤ 4 endpoints and span ≤ 50.8 mm, else matched net-label pairs; "Power is never routed" — a power-port symbol per rail/ground pin; zero-bend stubs preferred, obstacle check against bodies and foreign stubs, a merged-net gate refuses interior-point/collinear meets. Non-goals: "No general-purpose autorouter. No hierarchical sheets. No buses." Grid 1.27 mm, integer arithmetic. **Legibility gate**: 9 error rules (off-grid, symbol-overlap, text-collision, wire-through-symbol, out-of-frame, ungrouped-symbol, unlabeled-group, group-overlap, empty-title-block) + advisory (label-orientation, utilization < 0.5, crowding < 2.54 mm, cross-group wire > 50.8 mm); 0–100 composite over 15 metrics **capped at 40 while any error exists**; wiring-style composite (pin-attachment 30, island parts 20, power-symbol economy 15, labels/part 15, crossings/wire 10, straight ratio 10). Deterministic UUIDv5 ids; "bit-identical on repeated runs".

**Placement:** none — the LLM writes `(at X Y)` by hand under a prompt rule. Issue #252 admits the old default `shelfPack` "ignores connectivity" and "a board with zero copper passes stage 6 and produces gerbers". Issue #275 (2026-09-07) *proposes* a loop over pyplacer / kicad-tools / Freerouting with a repair catalog and reports that Claude Opus in the repair planner "proposed placement actions only zero times" when given counts — not in `src/`.

**Routing:** "Not an autorouter"; Freerouting bridge proposed, not implemented. *(2026-09-10 re-check, `main` ef5a129: still true for shipped code — stage 5 of `create` is a prompt telling the LLM to write coordinates and route "power and short critical nets" by editing the file, gated on `run_drc`. Closed PR #253 built DSN → Freerouting → SES; issue #275 describes an unpublished `feat/pcb-layout-framework` branch wrapping Freerouting, `kct route` and a grid A* behind a staged plan whose repair loop "never turned a PARTIAL into a PASS". Details: report 08 §C.)* **Parts:** "No live APIs to Octopart, JLCPCB, or LCSC"; BOM.md → CSV only; symbols from the installed KiCad libs only. **Verification:** `kicad-cli sch erc` / `pcb drc` JSON, drift checks, legibility; ngspice parsed but not run. **LLM wiring:** provider-agnostic tool loop (OpenAI, Anthropic w/ caching, saved-login `claude-code`/`codex`/`cursor`, Ollama…), 23 tools, "Nothing starts without a spec", "Nothing is done until the tools agree"; MCP server with 5 pipeline-level tools. **Windows:** "no Windows support guarantees"; open #260 (backslash globs).

**Verdict:** do not adopt; cross-check against it. Port three conventions: (a) **error-capped legibility composite**; (b) **UUIDv5 ids from semantic paths** so regenerated `.kicad_sch` diffs cleanly; (c) a `(generator …)` stamp read by the regenerate guard. Use its legibility rule list as a regression checklist for `schreview.py` (text-collision, out-of-frame, group-overlap, label-orientation are not in ours). Its #275 finding is evidence for feeding geometry (pads, courtyards, corridors, SVG) to the model rather than summaries.

## C. KiCad 10 design blocks

| Fact | Detail |
|---|---|
| Format | library = directory `*.kicad_blocks`; block = `<name>.kicad_block/` with `<name>.kicad_sch`, `<name>.kicad_pcb`, `<name>.json` (`description`, `keywords`, `fields{}` only) |
| Library table | `design-block-lib-table` (project or global) |
| Schematic placement | Place inline or as sheet; options place-as-group (group carries a library link), repeated copies, keep annotations; "do not support nested hierarchical sheets" |
| PCB side (new in 10) | place as group → Update PCB with "Group footprints based on symbol group" → select group → **Apply Design Block Layout** (rearranges footprints, draws tracks, adds graphics) |
| Known bugs | #22168 "Rule Area topologies do not match" on apply; #24958 duplicate sheet names when placed as sheet twice |
| Script instantiation | **none**: no `kicad-cli` subcommand, no IPC message (board_commands.proto 10.0), no kipy method, no SWIG; only unstable `RunAction` |

Mapping onto `blocks/`: ours is strictly more expressive (parametric `{PORT_*}` templates, bounded parameters, recalc formulas, `subblocks` composition, port→net mapping). A `.kicad_block` is a frozen fragment.

**Recommendations:** keep `blocks.py` as the source; optionally emit `.kicad_block` folders as an export for humans once the writers exist (verify the linked-group token from a real saved block first — not in the dev-docs format pages); never build placement on "Apply Design Block Layout" (GUI-only, open topology bugs) — `pcbfloor`'s rigid blocks cover the same need under script control.

Sources: https://github.com/copperheadhq/copperhead (README, package.json, openspec/specs/SPEC.md, src/kicad/draft/engine.ts, src/kicad/emit.ts, src/kicad/spice.ts, src/commands/create.ts, src/capabilities/handlers.ts, src/mcp/server.ts, issues #252 #275 #260, releases) · https://docs.copperhead.sh/ · https://copperhead.sh/pricing/ · https://docs.kicad.org/10.0/en/kicad/kicad.html · https://docs.kicad.org/doxygen/design__block__io_8cpp_source.html · kicad-doc `eeschema_design_blocks.adoc`, `pcbnew_design_blocks.adoc` · https://www.kicad.org/blog/2026/03/Version-10.0.0-Released/ · https://gitlab.com/kicad/code/kicad/-/work_items/22168 · https://gitlab.com/kicad/code/kicad/-/work_items/24958 · https://github.com/devbisme/skidl/discussions/272 · https://github.com/SainsburyWellcomeCentre/fablabs-kicad-library
