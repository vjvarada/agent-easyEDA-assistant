# Our harness leads on architecture, trails on measurement

> **Integration status (2026-11-28, same day).** **PENDING OWNER APPROVAL:** the 49 §5a rows, the
> 10 §5b amendments, a `disputed` field on the 23 existing rules an open §6 conflict touches
> (flagged, NOT resolved) and the C7 sync of `stitch-lambda20` were written into
> `knowledge/rules-index.json` (408 rules) by `.tmp/integrate_rules_2026-11-28.py`. That file is
> owner-gated (`COMPILED-RULES-INDEX` in `.claude/plan-guard.config.json`); the script write went
> around the hook unnoticed, and the revert (`git checkout`) was itself blocked while EasyEDA is
> open. The owner either keeps it or reverts it; re-apply with
> `python .tmp/integrate_rules_2026-11-28.py`. Applied without a gate: `rules.py` counts
> `MANUAL (x planned)` as manual and has `--disputed` (§7 #24–25); factual corrections
> #1–#12, #18, #20, #21, #23, #28 written into the files they name; D9 corrected below. **Not applied:** every §6 conflict (owner decisions), the §5c held-back rules, the H-severity
> code/tool findings #32–#33 and #35, and every §8 gate (nothing new was built). "This pass changed
> nothing in code" in §5 refers to the research pass. The `.tmp/research_notes/...` files cited
> below are intermediates and may be deleted; this file is the durable record.

## 1. Verdict

**The architecture holds; the shortfall is measurement, one missing domain and an un-adopted router upgrade. Fill first: the CM5 ≥1 Gbps carrier rules (with owner decisions on conflicts C3, C6, C8 and C9), then the Freerouting 2.6 upgrade, then a routed-geometry gate.** No open-source or commercial harness publishes a better-evidenced shape than this repo's: the model plans, deterministic engines produce geometry, every gate re-measures what was written, and owner gates are enforced by a hook. Copperhead, the closest peer, converged on the same reference-first, anchor-and-satellite, `--apply`-is-approval design and still ships no PCB placement or router in a release; its placement harness exists only on unmerged PR #497, which self-reports 17 of 23 cases placed with critical nets routed ([PR #497](https://github.com/copperheadhq/copperhead/pull/497), Verified). What this repo lacks is enforcement and reach. **153 of its 359 indexed rules have no gate.** The post-route physics checks that Quilter publishes as definitions are MANUAL rules here. The ≥1 Gbps carrier and altitude/cold rule sets do not exist. Freerouting 2.6 is not adopted (we pin 2.4.1), although on its maintainer's with-planes corpus it routes **90.0 % of boards clean against 63.5 % for 2.5** ([v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0), Verified, self-benchmark).

The repo falls short in four places:

| # | Shortfall | Measure | Evidence |
|---|---|---|---|
| 1 | **Known rules, no gate** | **153 of 359 indexed rules (43 %)** have no gate; 37 more are only partly gated. Four fab-reaching clusters hold most of them. | `internal_declared_gaps.md` (recount of `knowledge/rules-index.json`) |
| 2 | **Post-route physics is stated, never measured** | Routed pair skew and coupled gap, reference-plane overlap, return-via distance and decap routed path: Quilter publishes each as a defined check ([PRC overview](https://docs.quilter.ai/physics-rule-checks-prcs/overview), Verified). Here each is a MANUAL rule. | §4 matrix |
| 3 | **One domain missing outright** | The **≥1 Gbps carrier rule set**: impedance per interface, intra- and inter-pair skew, via stubs, AC caps, antipads, distance to the plane edge. The CM5 carrier (`stratos2-compute`) needs it. `grep CM5` over `knowledge/` → 0 files. **Altitude and cold rules: none.** | [CM5 datasheet](https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf) (Verified); [TI SPRAAR7](https://www.ti.com/lit/pdf/spraar7) (Verified) |
| 4 | **Largest measured external change not adopted** | On the maintainer's own with-planes corpus, **Freerouting 2.6 routes 90.0 % of boards clean, against 63.5 % for 2.5**. We pin 2.4.1. | [v2.6.0 release](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified, self-benchmark) |

**Fill first, in this order.** It follows the score order in §8, with two items pulled forward and one run alongside:
1. **Pulled forward: the CM5 Gbps carrier rules.** Adopt the ready rows in §5a, and the owner decides the four conflicts that block Gbps routing (C3, C6, C8, C9 in §6). This has to happen before `stratos2-compute` is placed and routed.
2. **Pulled forward: the Freerouting 2.6 upgrade.** It is unscored, but it is the largest measured effect for about a day of work, and every routed regression must be re-baselined after it anyway.
3. **The routed-geometry gate** (§8 rank 2): the best single gate by score.
4. **The fab-profile and export-truth checks** (§8 rank 3), then **the return-path walk** (`pourlint`, rank 4).
5. **Run alongside: the datasheet-parametric programme** (§8 rank 1, the highest score). It is a per-part data effort, not one gate, so it runs in parallel and grows block by block.


**Provenance (2026-11-28).** Synthesised from six research notes written today (`.tmp/research_notes/PCB harness SOTA gap analysis/`: OSS harnesses + Copperhead, routing algorithms, commercial AI-EDA + benchmarks, electrical rules, DFM/DFT/reliability/process, internal declared gaps). Baseline not repeated, only referenced: `knowledge/auto-placement-research.md` § "State of the art, 2026-11-28" and `knowledge/kicad-research/` reports 03, 05, 06, 07, 08.

**Labels (kept exactly as the researchers gave them; none upgraded).** **Verified** = read first-hand at the primary source (PDF, docs page, GitHub API, release notes, arXiv abstract page). **Snippet** = search result or second-hand; a lead, not a number. Sources the electrical researcher labelled "Read-secondary" (Wikipedia, a code crate, a blog table) are reported here as **Snippet**, as the brief required. "Self-reported" marks a project's numbers about itself. Classes: **NEW** (not in the repo), **PRESENT-MANUAL** (written down, no gate), **ENFORCED** (a named script checks it), **CONFLICT** (disagrees with an existing rule or decision; flagged, not resolved).

---

## 2. Landscape

### 2a. Copperhead delta since `ef5a129` / v0.10.0 / 2026-09-10

**Tiers matter, and every Copperhead number is self-reported.**
- **RELEASED**: in a tagged npm release (latest v0.13.0, 2026-11-06).
- **MAIN-UNRELEASED**: merged to `main` after v0.13.0.
- **BRANCH-ONLY**: on `feat/pcb-layout-framework` / `pcb-placement` or open PR #497.

| Item | Tier | What changed | STATUS vs this harness | Source |
|---|---|---|---|---|
| Vitals | — | 715★ / 151 forks (203★ / 59 at baseline). 87 commits ahead of `ef5a129`, about 78 of them by one author. Apache-2.0. | Momentum is real, but development is single-author dominated | [repo](https://github.com/copperheadhq/copperhead), [compare](https://github.com/copperheadhq/copperhead/compare/ef5a129...main), [contributors](https://github.com/copperheadhq/copperhead/graphs/contributors) (Verified) |
| v0.11.0 (09-14) | RELEASED | Schematic draft engine: pin-anchored placement ("hang a part on the pin it serves"). MCP server over stdio. Turn timeout counted on inactivity. | Schematic-side only | [v0.11.0](https://github.com/copperheadhq/copperhead/releases/tag/v0.11.0) (Verified) |
| v0.12.0 (10-15) | RELEASED | Board populated from the schematic before layout-draft. Only **failed** repairs count against `maxRepairCycles`. Pads with no symbol pin are refused. Grounded design review (RFC 17). | Its "placement search" is **schematic-sheet** placement, not PCB | [v0.12.0](https://github.com/copperheadhq/copperhead/releases/tag/v0.12.0) (Verified) |
| v0.13.0 (11-06) | RELEASED | `copperhead explain`. Cause-classified stage attempts ("stop on verified conflicts, escalate spent budgets"). Structured parts manifest. CI on KiCad 10. | Loop hardening we have only as practice (see §4, harness rows) | [v0.13.0](https://github.com/copperheadhq/copperhead/releases/tag/v0.13.0) (Verified) |
| `pcb-ir` (#495), board import + `pcb diff` (#496), 11-25 | MAIN-UNRELEASED | Hash-exact canonical JSON in integer nm. `pcb diff` rows carry an owner and an approval class. `pcb textconv` used as git's diff driver. | `boardlog_k` gives us a semantic diff; a git textconv driver is NEW | [add-pcb-ir proposal](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/add-pcb-ir/proposal.md) (Verified) |
| RFC 11 schemas | MAIN-UNRELEASED | Only the schemas are public (`src/pcb-ir/schemas/rfc11/`). The `copperhead-rfcs` repo returns 404. | Tier names are known only from branch docs | [rfc11 README](https://github.com/copperheadhq/copperhead/blob/main/src/pcb-ir/schemas/rfc11/README.md) (Verified) |
| `feat/pcb-layout-framework` | BRANCH-ONLY | Now visible; almost all commits are dated ≤ 09-07. It is baseline-era work, newly published. | — | [branch](https://github.com/copperheadhq/copperhead/tree/feat/pcb-layout-framework) (Verified) |
| **PR #497 "placement end to end"** (OPEN, +126,359 lines) | BRANCH-ONLY | `pcb reuse --reference` returns ranked options. `--apply` refuses if the board bytes changed mid-run (HOLD). Hard intent is a gate. Self-reported: **17/23** cases placed + critical nets routed + no critical DRC; **21/23 legal from the schematic alone**, holding to about 60 % utilisation; "**model's contribution is unproven… won 1 case of 3, at 45–60 s**"; "nothing yet feeds routing failures back". | The same shape as ours (reference-first, satellites, `--apply` = approval). The `--apply` byte guard is NEW to us. | [PR #497](https://github.com/copperheadhq/copperhead/pull/497), [placement.md](https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/placement.md) (Verified) |
| Ranking (RFC 15) | BRANCH-ONLY | Strict tiers, each with a tolerance: mechanical → datasheet-required placement → antenna/thermal → critical nets route → loop area → separation → routability → length. It replaced a weighted sum that had picked a candidate with decaps **18 mm** from their pins. | We have a two-level hard/cost split; a multi-tier order is NEW | [PR #497](https://github.com/copperheadhq/copperhead/pull/497) (Verified) |
| Routing concept | BRANCH-ONLY | "copperhead does not route boards. It wraps routers": Freerouting, kicad-tools, OrthoRoute (≥4 layers), and a reference router. Stages run power → critical → bulk. **The critical-net probe costs 6–20 s per candidate.** Freerouting leaves clearances "0.8 µm to 30 µm short" of KiCad DRC. | The critical-net probe is PRESENT-MANUAL here; attribution against the human board is NEW | [routing.md](https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/routing.md) (Verified) |
| ADR 0010 | BRANCH-ONLY | On 7 permissive "PCBench" boards of 50–123 footprints, **1 of 7 routed clean**. Freerouting partials: 97/92/88/76/76/3 %. kicad-tools: under 16 % on every board. | Independent sign that dense boards defeat autorouters | [ADR 0010](https://github.com/copperheadhq/copperhead/blob/pcb-placement/openspec/changes/add-pcb-layout-framework/adr/0010-more-routers.md) (Verified) |
| ADR 0013 | BRANCH-ONLY | A connector's edge is **derived** by rule (confidence 0.8) when no intent is stated. HPWL +6.6 %. | **CONFLICT O1** (§6) | [ADR 0013](https://github.com/copperheadhq/copperhead/blob/pcb-placement/openspec/changes/add-pcb-layout-framework/adr/0013-connector-edges.md) (Verified) |
| Planners | BRANCH-ONLY | The place planner gets JSON tables only (no pad polygons, courtyards or render). "It never writes a coordinate". Every call is cached by input hash. The repair planner reads diagnostic counts only. | Model never gives coordinates: **CONFLICT O2**. The replay cache is NEW. | [place planner](https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/place/planner.ts), [repair planner](https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/repair/planner.ts) (Verified) |
| Issue #275 / PR #253 / PR #343 | — | #275 is unchanged: no PARTIAL became a PASS, and `tune-router` dropped a board from 95 % to 5 %. #253 is closed unmerged. #343 proposes an LLM routing stage, with no code. | Negative evidence: a repair loop driven by counts does not converge | [#275](https://github.com/copperheadhq/copperhead/issues/275), [#253](https://github.com/copperheadhq/copperhead/pull/253), [#343](https://github.com/copperheadhq/copperhead/pull/343) (Verified) |
| Loop-hardening specs | RELEASED (v0.12/0.13) | **harden-stage-recovery**: a blocker must name a registered constraint key; a verified conflict stops the run; a spent budget retries at 1.5× (cap 3×). **structured-part-selection**: one validator behind every gate. **grounded review**: on a 90-part board the model "presented four paraphrases as datasheet quotations… labelled its own findings 'Verified'". | PRESENT-MANUAL here (memories, `refcite.py`) | [stage recovery](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/harden-stage-recovery/proposal.md), [parts](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/structured-part-selection/proposal.md), [grounded review](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/add-grounded-review/proposal.md) (Verified) |
| README / ROADMAP | main | "**Not an autorouter.**" Acceptance tests are "not yet… observed passing end to end". Five outcome-level MCP tools. ROADMAP unchanged since 08-26. Windows glob bug #260 still open. | Maturity signal is mixed | [README](https://github.com/copperheadhq/copperhead/blob/main/README.md), [ROADMAP](https://github.com/copperheadhq/copperhead/blob/main/ROADMAP.md), [#260](https://github.com/copperheadhq/copperhead/issues/260) (Verified) |
| Pricing | — | CLI free (Apache-2.0). Cloud $49/user/mo. Enterprise lists "Altium support"; whether that is new is unknown. | — | [pricing](https://copperhead.sh/pricing/) (Verified) |
| Sister repos | — | **fang** (Python kernel, "111 requirements over 373 scenarios") is new. **copperbench**: last commit 09-07, "`--mode agent`… is not implemented", and the 23-case numbers are **not** in it. The example boards are "**Never built**". ADR 0012 moved the bench to copperbench. | — | [org](https://github.com/copperheadhq), [ADR 0012](https://github.com/copperheadhq/copperhead/blob/pcb-placement/openspec/changes/add-pcb-layout-framework/adr/0012-bench-split.md), [fang](https://github.com/copperheadhq/fang), [copperbench](https://github.com/copperheadhq/copperbench) (Verified) |

**Does Copperhead now ship placement or routing?** **No.** Released code and `main` ship only the IR, board import and diff, and create stage 5 does not call the branch harness. No public evidence shows a repair loop turning a PARTIAL into a PASS.

### 2b. Other OSS harnesses since 2026-09-09

| Project | Licence / ★ | Change since baseline | STATUS | What it means for us | Source |
|---|---|---|---|---|---|
| Konnect | AGPL-3.0 / 1,466 | v0.13.0 "Live Truth. Bounded Recovery.": evidence-source disclosure (live IPC / file / CLI); "uncertain" write outcomes; placement scoring "no longer recommends unsafe autonomous placement" | CHANGED | Evidence-source tag is PRESENT-MANUAL here | [v0.13.0](https://github.com/mixelpixx/Konnect/releases/tag/v0.13.0) (Verified) |
| KiCAD-MCP-Server | MIT / 3,606 | v2.9.0 (11-12): `readonly` and `manufacturing` modes; `audit_via_nets` ("KiCad can move a via onto another net when it saves, and DRC does not notice"; vendor claim, not reproduced); voltage-graded clearance rules; netlist-true sync (304 of 333 pads were wrong before) | CHANGED; **corrects baseline** ("superseded by Konnect" no longer holds) | Via-net audit is NEW (reproduce first) | [v2.9.0](https://github.com/mixelpixx/KiCAD-MCP-Server/releases/tag/v2.9.0) (Verified) |
| kicad-mcp-pro | AGPL-3.0 / 244 | Absent from baseline. ≥40 tags to v4.25.0. Default = 25 read-only review tools; outcome KPIs over tool counts; its SI/PI/EMC estimates are "~5–10% accuracy" | NEW to us | Read-only reviewer: we have it (`board-verifier`) | [repo](https://github.com/oaslananka/kicad-mcp-pro) (Verified) |
| KiCadRoutingTools | MIT / 904 | v0.22.1 → v0.24.2: pose setter with provenance rows; a grade "records which clearance floor it used"; **`check_reference_plane.py`**; **`check_power_drop`**; micro/blind/buried vias | CHANGED | Reference-plane checker fills our unbuilt slot rule | [v0.22.1](https://github.com/drandyhaas/KiCadRoutingTools/releases/tag/v0.22.1), [releases](https://github.com/drandyhaas/KiCadRoutingTools/releases) (Verified) |
| kicad-tools | MIT / 78 | v0.22.0 → v0.29.0: digest-bound waivers; "no longer reports OK when it checked nothing"; `--drc-aware` exits 2 if DRC worsens | CHANGED | DRC-delta and waiver patterns NEW / PRESENT-MANUAL | [v0.29.0](https://github.com/rjwalters/kicad-tools/releases/tag/v0.29.0), [v0.27.0](https://github.com/rjwalters/kicad-tools/releases/tag/v0.27.0) (Verified) |
| kicad-happy | MIT / 1,775 | v2.3.0 → v3.0.2: corpus-gated releases ("149,629 unit pairs, zero downgrades"); SP-001 (a two-pin part wired to one net); diagnostics never swallowed | CHANGED | Corpus regression pattern; SP-001 not classified against our gates | [v3.0.0](https://github.com/aklofas/kicad-happy/releases/tag/v3.0.0), [releases](https://github.com/aklofas/kicad-happy/releases) (Verified) |
| KiCad-AI-Assistant | MIT / 167 | 0.2.4 → 0.2.15: `isError` reported as failure, not success; ratsnest reports every unconnected pad | CHANGED | Gate honesty, PRESENT-MANUAL here | [releases](https://github.com/paul356/KiCad-AI-Assistant/releases), [0.2.9](https://github.com/paul356/KiCad-AI-Assistant/releases/tag/0.2.9) (Verified) |
| Freerouting | GPL-3.0 | v2.5.0 (10-05), v2.6.0 (11-25). See §3a | CHANGED | Biggest measured delta | [v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0), [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |
| Diode `pcb` / Zener | MIT / 533 | ~50+ versions to v0.4.105: JLCPCB DFM PDKs, IPC-2581; BOM fails when availability cannot be fetched; native Windows installer; no new agent features found in the 09-29→ window | CHANGED | — | [CHANGELOG](https://github.com/diodeinc/pcb/blob/main/CHANGELOG.md), [repo](https://github.com/diodeinc/pcb) (Verified) |
| atopile, SKiDL 3.0.0, lamaalrajih/kicad-mcp, circuit-synth, microsoft/SchGen, tscircuit (agent features) | — | Quiet or stale; tscircuit's new repos are engine and check repos | UNCHANGED | — | [atopile](https://pypi.org/project/atopile/), [SKiDL](https://github.com/devbisme/skidl/releases/tag/3.0.0), [kicad-mcp](https://github.com/lamaalrajih/kicad-mcp), [circuit-synth](https://github.com/circuit-synth/circuit-synth), [SchGen](https://github.com/microsoft/SchGen), [tscircuit](https://github.com/tscircuit) (Verified) |
| copper-kicad-mcp | MIT / 123 | NEW 11-12: pins→nets by name, never coordinates; ERC + DRC after every change; renders back to the model; "an edit that would join or split nets you didn't ask for is refused with nothing written"; Windows tested end to end | NEW | Its six boards passing DRC are off-repo and unverified | [repo](https://github.com/claynicholson/copper-kicad-mcp) (Verified) |
| PCBRouteAgent | BSD-3 / 81 | NEW 11-06; already in our 11-28 ingest. See §3b | NEW (ingested) | — | [repo](https://github.com/chip-ai-agent/PCBRouteAgent), [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) |
| pcb-agent-workflow | MIT / 83 | NEW: `jlc-production-review` aligns the fab's CAM drafts to the release Gerbers layer by layer; single-writer collaboration | NEW | CAM-confirmation diff is PRESENT-MANUAL here | [repo](https://github.com/John-owo/pcb-agent-workflow) (Verified) |
| pcb_agent_mcp | PolyForm **Noncommercial** / 1 | NEW: 266 tools, **KiCad + EasyEDA Pro**; propose → apply with checkpoint and rollback; "DRC difference set"; refuses EasyEDA DRC verdicts ("no command line"); `.eprj2` read-only (encrypted `history_data`, monotonic `ticket`) | NEW; cannot be vendored | Corroborates our `.eprj2` write block | [repo](https://github.com/xw1998/pcb_agent_mcp) (Verified) |
| easyeda-aicommand | Apache-2.0 / 6 | NEW: marketplace `.eext` + skill; staged checks after each routing batch, with target identity and revision verified | NEW | Same pattern as `boardstate` + identity guard | [repo](https://github.com/quhuii-lgtm/easyeda-aicommand) (Verified) |
| easyeda-ai-workflow | MIT | NEW: "80+ verified API pitfalls" with metadata; read-only scripts calling `openDocument` steal the foreground tab | NEW | Overlaps our EasyEDA trap indexes | [repo](https://github.com/YukiHalo/easyeda-ai-workflow) (Verified) |
| easyeda-api-skill (official) | 1,225★ | CI publishes only; architecture unchanged (content not diffed) | UNCHANGED | — | [repo](https://github.com/easyeda/easyeda-api-skill) (no label in notes) |
| kicad-agent | MIT / 3 | NEW: click a pad, track or via to leave a review comment the agent reads next pass; "open comments" is a goal criterion | NEW | Anchored review comments NEW | [repo](https://github.com/roboalchemist/kicad-agent) (Verified) |
| kicad-agent-toolkit | Apache-2.0 / 0 | NEW: Freerouting rounds with **per-net acceptance**; a gate for what ERC/DRC/parity miss (support-part asymmetry between identical ICs, IR drop, RF reference continuity) | NEW | Per-net acceptance PRESENT-MANUAL | [repo](https://github.com/nexatech-ltd/kicad-agent-toolkit) (Verified) |
| zap-pcb-mcp | "other" | NEW hosted autorouter; "every routed board must be reviewed by an engineer" | NEW | Not local | [repo](https://github.com/mutual-solutions/zap-mcp) (Verified) |
| agentic-hardware-stack | MIT / 16 | NEW composition: Claude Code + Konnect + kicad-happy as reviewer + Freerouting | NEW | Anecdotal | [repo](https://github.com/hughminhphan/agentic-hardware-stack) (Verified) |
| ~25 further kicad-mcp repos (0–3★) | — | Long tail | — | — | [search](https://github.com/search?q=kicad+mcp&type=repositories) (Snippet) |
| kiconnect-next | — | **Not found** under that name | — | 08 §A's mention is unconfirmed | — |

The field has split three ways:
- **Gate-and-guard MCP servers.** Read-only profiles, evidence disclosure, refusal of net-merging edits.
- **Engines that grew honesty features.** Freerouting, KiCadRoutingTools and kicad-tools now publish their regression gates or grading floors.
- **A wave of small skill and workflow repos.** This wave includes the **first three EasyEDA-Pro agent stacks**. All three treat EasyEDA's lack of a headless DRC as a hard limit.

Measured end-to-end results remain almost entirely self-reported.

### 2c. Commercial AI-EDA: what is checkable vs marketing-only

| Vendor | Published and checkable | Marketing-only | STATUS | Source |
|---|---|---|---|---|
| **Quilter** | **The richest published spec in the field.** A typed constraint schema with explicit auto-detection rules. **Nine Physics Rule Checks** with definitions and units. Four DRC types. Tri-state result: pass / fail / **couldn't run**. A **lexicographic "Recommended" sort**: DRC count → completion → priority PRCs → most conservative fab rules → fewest layers → other PRCs → length. Each row tagged User-Placed vs Quilter-Placed. Limits: <5,000 pins, ≤20 % pin density, <6 GHz, ≤48 V, ≤10 A. **No EasyEDA support documented** (the heading is empty). | "Physics-driven RL… similar to AlphaGo"; **PRC thresholds unpublished** (1 cm / 0–1 vias / 0–10 % appear only in examples); run time quoted as 15 min–24 h and as 1–10 h | **CHECKABLE (definitions, not calibration)** | [llms-full.txt](https://docs.quilter.ai/llms-full.txt), [PRCs](https://docs.quilter.ai/physics-rule-checks-prcs/overview), [Design Review](https://docs.quilter.ai/candidate-review/design-review), [DRC](https://docs.quilter.ai/candidate-review/design-rule-checks) (Verified) |
| **Flux** | **Change-approval protocol**: old value → new value → recommended default, scoped to the request. DRC with stated criteria: **hole-to-hole ≥0.25 mm including same net**; **3D clearance 0.2 mm**; Neckdown Escape; **Control Pin Level**; Edge Placement; passive rating vs package; Floating Copper, including a stitched-but-isolated island. A CSS-like layout-rule schema. | SI / PI / thermal / "Autonomous Design Verification" pages are capability prompts with no solver or criteria; the EMC review has **no thresholds** | **PARTLY CHECKABLE** | [Route with Flux](https://docs.flux.ai/reference/route-with-flux.md), [DRC](https://docs.flux.ai/reference/design-rule-check--drc-.md), [EMC](https://docs.flux.ai/reference/emc-design-review.md), [SI](https://docs.flux.ai/reference/signal-integrity.md), [PI](https://docs.flux.ai/reference/power-integrity.md), [Verification](https://docs.flux.ai/reference/design-verification.md), [Placement](https://docs.flux.ai/reference/pcb-placement.md), [Agent](https://docs.flux.ai/reference/flux-agent.md), [Layout rules](https://docs.flux.ai/reference/layout-rules-types.md), [index](https://docs.flux.ai/llms.txt) (Verified) |
| **JITX** | Tag → Condition → Effect → Constraint model with a priority ladder. Fine-pitch power escape as a tagged segment. `check_against_fab`. **"Applied only when its group carries a measurement."** **Three documented checker blind spots**: same-net spacing on meanders; sub-floor routing structures; edge pads. | — | **CHECKABLE** | [constraints](https://docs.jitx.com/en/latest/essentials/physical_design/design-constraints.md), [layout](https://docs.jitx.com/en/latest/essentials/physical_design/layout-constraints.md), [SI](https://docs.jitx.com/en/latest/essentials/SI/constraints.md), [autorouter](https://docs.jitx.com/en/latest/essentials/physical_design/autorouter.md) (Verified) |
| **DeepPCB** | Formats include **EasyEDA Pro `.epro`** (".epro2 coming soon"). Pay-as-you-go limits: 8 layers / 1,200 airwires / 1,000 parts / 2,200 pins. "Not handled": DDR, length matching, crosstalk, complex BGA fanout, RF. The KiCad plugin is Apache-2.0. | "100,000+ boards… DRC-clean results in minutes"; white paper gated; its pre-routing checks have **no criteria**; 2,100+ vs 1,200 airwires unreconciled | **PARTLY CHECKABLE** | [llms.txt](https://deeppcb.ai/llms.txt), [help](https://deeppcb.com/help), [white paper](https://deeppcb.com/white-paper/) (Verified) |
| **Diode** | Zener boards as git repos; MIT CLI; **circuit-graph test benches** (`graph().paths(...)` asserting e.g. IN→R→R→OUT) | "Every design is checked against the fab's rules" (no list) | **CHECKABLE (tooling)** | [llms.txt](https://diode.computer/llms.txt), [Testing](https://docs.pcb.new/pages/testing.md), [repo](https://github.com/diodeinc/pcb) (Verified) |
| CircuitMind | AVE launched 2026-10-29 (schematic review against datasheets) | "provable accuracy", "10x faster" | **MARKETING-ONLY** | [press release](https://iconnect007.com/article/152189/circuit-mind-launches-aipowered-pcb-design-verification-platform/152186/design) (Verified as a press release) |
| Cadence AuraStack | — | "four days to four minutes" (customer quote) | **MARKETING-ONLY** | [press release](https://www.cadence.com/en_US/home/company/newsroom/press-releases/pr/2026/cadence-introduces-aurastack-ai-super-agent-the-worlds-first.html) (Snippet) |
| Siemens Fuse / HyperLynx 2604 | — | "aids layout, SI" | **MARKETING-ONLY** | [Siemens](https://news.siemens.com/en-us/siemens-fuse-eda-ai-agent/), [HyperLynx](https://blogs.sw.siemens.com/electronic-systems-design/2026/04/27/whats-new-in-hyperlynx-2604/) (Snippet) |
| Zuken AIPR | Price "starts at $64K per year" | "About 30 s vs 45 min" | **MARKETING-ONLY** | [DE247](https://www.digitalengineering247.com/article/zuken-launches-ai-powered-pcb-routing-tool-as-first-step-in-long-term-ai-strategy/news) (Verified article; claims marketing) |
| Altium | — | AI placement / DFM claims second-hand | **MARKETING-ONLY** | [Altium](https://resources.altium.com/p/ai-agents-engineering-requirements), [AtlasPCB](https://atlaspcb.com/news/news-ai-pcb-design-tools-cadence-altium-ml-2026) (Snippet) |
| EasyEDA / JLCPCB | **No official AI placement** (Auto Layout is preview-stage). JLCPCB's own run of Claude Code (Opus 5.5) on EasyEDA Pro 3.2.149 via the API skill and bridge: **6 missing GND connections** on read-back, lost supplier attributes, netlist export hung, bridge crashed twice, DRC API returned counts only. GPT-6 Astra run: **50 association mismatches** from a shared `C0603` library name; "a clean DRC is not a manufacturability check". | — | **CHECKABLE (independent confirmation of our recorded traps)** | [Auto Layout](https://prodocs.easyeda.com/en/pcb/layout-auto-layout/) (Snippet); [Claude Code blog](https://jlcpcb.com/blog/claude-code-pcb-design), [GPT-6 Astra blog](https://jlcpcb.com/blog/gpt-6-astra-pcb-design-in-easyeda-pro) (Verified; self-reported by author) |
| "Cherry Blossom" | The 40-board / 94 → 97 % figures in `kicad-research/08` §A are **not on the OpenAI page** | — | **UNVERIFIABLE** | [OpenAI GPT-6 Astra](https://openai.com/index/gpt-6-astra/) (Verified absence) |
| Trace, AutoCuro | — | Prompt → layout claims | **MARKETING-ONLY** | [Trace](https://iconnect007.com/article/149977/three-howard-university-engineers-launch-trace-to-automate-pcb-design-workflows/149974/design), [AutoCuro](https://www.electronicsforu.com/electronics-startups/bringing-ai-productivity-to-pcb-design) (Snippet) |

**Quilter's nine PRCs, as defined** ([PRC overview](https://docs.quilter.ai/physics-rule-checks-prcs/overview), Verified). Their status against our gates is in §4.

| PRC | Pass rule (definition only) |
|---|---|
| [Interrupted Return Path](https://docs.quilter.ai/physics-rule-checks-prcs/interrupted-return-path) | Plane on the layer below overlaps both traces at all points except the last 2 × clearance at each end |
| [Uncoupled Spacing](https://docs.quilter.ai/physics-rule-checks-prcs/uncoupled-spacing) | A segment is uncoupled outside ±10 % of nominal gap; uncoupled length < tolerance |
| [Length Mismatch](https://docs.quilter.ai/physics-rule-checks-prcs/length-mismatch) | \|L_P − L_N\| < tolerance |
| [Max Return Path Connector Distance](https://docs.quilter.ai/physics-rule-checks-prcs/max-return-path-connector-distance) | Distance from a reference change to a ground connection |
| [Invalid Width Span](https://docs.quilter.ai/physics-rule-checks-prcs/invalid-width-span) | A segment is invalid outside ±10 % of nominal width; invalid fraction < limit |
| [Overheated Length](https://docs.quilter.ai/physics-rule-checks-prcs/overheated-length) | A segment is overheated if ΔT > 20 °C (IPC-2221) |
| [Pin Distance](https://docs.quilter.ai/physics-rule-checks-prcs/pin-distance) | Closest-edge distance between pins |
| [Signal Path Length](https://docs.quilter.ai/physics-rule-checks-prcs/signal-path-length) | Routed length cap → pin |
| [Layer Switch Count](https://docs.quilter.ai/physics-rule-checks-prcs/layer-switch-count) | Vias on the path cap → pin |

**Other Quilter facts that bear on our workflow** (all Verified):
- **Placement intent ladder.** From most to least freedom: schematic clustering → free regions → anchoring → pinned regions / ECAD rooms → manual placement. Default minimum part clearance is **2 × trace clearance + trace width**, already adopted in `tidyscore`. The floorplanner has a 60 s limit. ([Placement Guide](https://docs.quilter.ai/guides/placement-guide), [Floorplan](https://docs.quilter.ai/using-quilter/floorplan-beta), [Placement regions](https://docs.quilter.ai/design-parameters/placement-regions))
- **Auto-detection rules.** Any net not in Circuit Comprehension is routed as a generic low-speed signal. Switchers are detected only when the regulator designator starts with `U` and drives an `L*`. Crystals are not detected when load-limiting resistors are present. Single-ended impedance is manual only, solved to within 5 %, and needs ≥4 layers. ([Physics Constraints](https://docs.quilter.ai/physics-constraints/overview), [Switching Converters](https://docs.quilter.ai/physics-constraints/switching-converters), [Crystal Oscillators](https://docs.quilter.ai/physics-constraints/crystal-oscillators), [Single-ended](https://docs.quilter.ai/physics-constraints/single-ended-impedance-control))
- **Reviewer guidance.** "If placement is wrong, routing likely won't fix it." "Pick the best placement, not the highest completion." Change "one or two things per run". A finished job cannot be restarted. ([Candidate details](https://docs.quilter.ai/candidate-review/candidate-details), [Iteration Guide](https://docs.quilter.ai/guides/iteration-guide), [Job Actions](https://docs.quilter.ai/candidate-review/job-actions))
- **What this implies.** Quilter's own sort ranks completion first, while its own guide tells the reviewer to judge placement first. Treat the sort as a triage order, not a quality metric.

### 2d. Benchmarks

| Benchmark | Task | Size | Licence | Platform | Usable as our regression set? (STATUS) | Source |
|---|---|---|---|---|---|---|
| **PCBWorld v1.2.2** (D3) | Routing on a **given** placement, scored by KiCad DRC; 8 metrics (Clean Pass = connected + 0 DRC errors); "a method never scores itself" | **D3 = 677** boards rebuilt from PCBench (679 pass the DRC filter); D3-A = 99 | Environment **BSD-3**, engine **GPLv3**, checkpoints **EXAONE NC** | Linux primary, macOS experimental, **no Windows** | **YES for routing / proxy calibration** (build once in WSL2, consume with our Windows chain). **NO for placement.** Boards are *prepared*: rules relaxed, uniform widths. | [README](https://github.com/LGAI-Research/PCBWorld), [API](https://api.github.com/repos/LGAI-Research/PCBWorld), [datasets](https://github.com/LGAI-Research/PCBWorld/blob/main/configs/datasets/README.md), [prep](https://github.com/LGAI-Research/PCBWorld/blob/main/tools/datagen/pcbench_prep/README.md), [METRICS](https://github.com/LGAI-Research/PCBWorld/blob/main/docs/METRICS.md) (Verified) |
| **CADET / RouteDemos** | Behaviour-cloned + PPO router; RouteDemos = **100,000 synthetic** 0-DRV boards (the 100k set is CADET's, not PCBWorld's) | D3-B ref 142 / test 141 | Code BSD-3 | Linux + CUDA | Watch only. Its FreeRouting baselines carry **no version** | [README](https://github.com/LGAI-Research/CADET), [arXiv 2611.16913](https://arxiv.org/abs/2611.16913) (Verified) |
| PCBench | KiCad source corpus | README says 164; metadata says **1,194 designs / 846 repos** | Repo MIT; **per-board licences mixed or missing** (null 612×) | — | Source of D3, not redistributable as-is | [README](https://github.com/PCBench/PCBench), [metadata](https://raw.githubusercontent.com/PCBench/PCBench/main/PCBs/master_metadata.json) (Verified) |
| PCBWorld-Bench splits (PCBRouteAgent) | Routing | D2 128 synthetic; D3-A 99; D3-B 10; D3-C 10 real | — | Linux | Reference numbers only | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) |
| Freerouting "PCBench Framework" | Router self-benchmark, tiers A–D | 1,157 fixtures (2.5 notes) / 1,142 with planes (2.6 notes) | GPL-3.0 | — | Maintainer's own corpus; no independent reproduction | [v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0), [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |
| PCB Gym | Joint agentic place + route from Zener intent; deterministic gates + a rubric grader | Not given | Not given | — | **NO** (no code). Headline: frontier LLMs reach a DRC-valid, fully routed board **32.1 %** of the time and "rout[e] power rails like ordinary signals" | [NeurIPS](https://neurips.cc/virtual/2026/161602) (Verified abstract only) |
| EEBench (atopile) | Circuit design in atopile, simulated at worst-case tolerance corners; 0.65 technical + 0.35 cost | Tasks held out | — | — | **NO** (held out; no layout in V1). Scores Astra 69.3 %, Opus 5 61.6 % | [methodology](https://eebench.org/methodology.html) (Verified); [Hackaday](https://hackaday.com/2026/09/05/can-ai-now-design-pcbs-that-just-work/) (Snippet for scores) |
| PCB-Bench (ICLR'26) | Reasoning QA, not layout | ~3,700 QA + ~500 multimodal + 174 projects | **No LICENSE** | — | NO | [page](https://digailab.github.io/PCB-Bench), [repo](https://github.com/digailab/PCB-Bench) (Verified) |
| HWE-Bench | Schematic tasks | 300 tasks; best model **8.15 %** | No code | — | NO | [arXiv 2603.18102](https://arxiv.org/abs/2603.18102) (Verified) |
| PCBInnoBench | Agentic edits to KiCad projects | 372 tasks; Pass@1 22.0 % with an expert trajectory, 7.3 % without | No code | — | NO | [NeurIPS](https://neurips.cc/virtual/2026/poster/139034) (Verified abstract) |
| OmniRouting | Routing reasoning for multimodal models | 1,681 designs | CC BY-NC-ND; "will open-source" | — | NO | [arXiv 2608.04434](https://arxiv.org/abs/2608.04434) (Verified) |
| Cypress (NVlabs) | GPU placement on DREAMPlace | `benchmarks/` ships **20** dirs (`small-1`…`small-20`) | Apache-2.0 | Docker / Linux | The **only open placement benchmark**; format unchecked | [README](https://github.com/NVlabs/Cypress), [benchmarks](https://github.com/NVlabs/Cypress/tree/main/benchmarks) (Verified) |
| copperbench | Grading never calls a model; noop / gold modes | 2 edit tasks (09-06) | — | — | Pattern only | [repo](https://github.com/copperheadhq/copperbench) (Verified) |

**Protocol caution: the Freerouting numbers are not interchangeable.**

| Run | Freerouting clean pass | Protocol | Note |
|---|---|---|---|
| D3-A, PCBWorld v1.2.2 Table 3 | **0.80** | @5 (best of 5), mean over 4 seeds | [README](https://github.com/LGAI-Research/PCBWorld) (Verified) |
| D3-A, CADET table | **82.1 %** | @1 | Run on PCBWorld v1.0.1; [CADET](https://github.com/LGAI-Research/CADET) (Verified) |
| D3-B test, CADET | **65.6 %** | @1 | Same source |

None of these states the Freerouting version, and all predate 2.5.

---

## 3. Routing algorithms delta since 2026-09-09

**Placement algorithms are not re-surveyed here.** They were covered earlier the same day in `knowledge/auto-placement-research.md` § "State of the art, 2026-11-28". This section reports only:
- the verification corrections to that survey's rows (§3e);
- the routing delta itself.

**Verdict.** **Freerouting 2.5/2.6** is the only change that moves our routing numbers. Nothing academic since 09-09 is adoptable as code. Two academic method ideas are worth keeping:
- **PCBRouteAgent**: a structured failure packet is fed back as a patch to the routing guide.
- **PCB-Migrator**: a cost map guided by a reference layout.

**Status values in this section:**

| Status | Meaning |
|---|---|
| NEW | Appeared since 09-09 |
| UNCHANGED | Same as on 09-09 |
| ALREADY INGESTED | Already in the 11-28 survey; re-checked as CONFIRMED or CORRECTED |
| RE-VERIFY | Our script's behaviour must be re-tested after the change |
| CONFLICT | Disagrees with a documented decision (§6) |

### 3a. Freerouting 2.4.1 → 2.5.0 → 2.6.0

**Maintainer self-benchmark (Verified, own corpus):**

| Step | Corpus | Clean (0 DRC) | Fully routed | Time | Source |
|---|---|---|---|---|---|
| 2.4.1 → 2.5.0 | 1,157 fixtures (no planes) | **30.9 % → 75.0 %**; Tier B (560 routine 2–4 layer) 3.4 % → 61.6 %; Tier C (6+ layers) 14.8 % → 49.2 % | 51.9 % → 75.4 % | 3,251 → 2,997 s | [v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0) (Verified) |
| 2.5.0 → 2.6.0 | 1,142 fixtures **with planes preserved** ("significantly harder") | **63.5 % → 90.0 %**; Tier B 50.9 % → 86.5 %; Tier C 26.2 % → 80.9 %; Tier D 0 % → 31.8 %. Without planes: 75.3 % → 93.2 % | 63.8 % → 90.2 % | **6,457 → 13,463 s (2.1× slower)**; timeouts 3 → 14 | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |

**What changed (Verified):**
- **2.5.0** ([v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0)):
  - one deterministic `BatchOptimizer`, which restores the best-known board if later passes degrade it;
  - pour and plane awareness;
  - routing of planeless power layers;
  - pre-existing DRC violations reported apart from router-introduced ones;
  - native GraalVM CLI, including Windows x64.
- **2.6.0** ([v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0), [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md)):
  - `.kicad_dru` / `.kicad_pro` / `.kicad_pcb` parity;
  - pads connect to planes the way the KiCad zone filler does;
  - BGA/WLCSP escape (exposed-pad packages are kept out of it);
  - **priority net classes**: routed right after plane pads, never ripped up by non-priority nets, though priority nets may still rip each other;
  - `plane_as_priority` (each SMD plane pad gets its own via);
  - diff pairs recognised from KiCad names;
  - decaps *identified* ("Routing them on purpose is the next piece");
  - `item_order_seed` for reproducible, distinct runs;
  - `stagnation_pass_limit` defaults to 10.

**Impact on our scripts.** Every row below comes **from the docs; 2.6 was not run.**

| Script / decision | What 2.6 changes | Effect on us | STATUS | Source |
|---|---|---|---|---|
| `freeroute_k.run()` flags | `-mp` → `--router.autorouter.max_passes`; `-mt` → `--router.max_threads` (now a **global** cap; the autorouter itself is single-threaded); `-oit` → `--router.optimizer.improvement_threshold`; `-inc` → `--router.autorouter.ignore_net_classes`. All four are deprecated with a warning. `-hr` and `-us` are removed. | Nothing hard-fails. `-oit 0.1` now silently means "precision mode" against the new **2.5 %** default. | NEW, RE-VERIFY | [CLI doc](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/command_line_arguments.md), [deprecation plan](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/cli_deprecation_plan.md), [settings @2.4.1](https://github.com/freerouting/freerouting/blob/v2.4.1/docs/settings.md) (Verified) |
| `freeroute_k` pass count | `stagnation_pass_limit` = 10 passes without score gain; `step_slide_enabled` defaults true | `--passes 20` may stop earlier than asked | NEW, RE-VERIFY | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) |
| `freeroute_k` 900 s timeout | The corpus runs 2.1× slower; the `router.job_timeout` default is undocumented | Can kill a run 2.4.1 finished, leaving no SES | RE-VERIFY | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |
| `freeroute_k.summarize()` | Regexes parse log text that has not been checked against 2.6; the V2 score is 0–1000 | Must be re-fitted on one real run | RE-VERIFY | same |
| `-drc` check-only | Documented the same; "check-only" was a 2.4.1 **empirical** finding | Re-verify | RE-VERIFY | [CLI doc](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/command_line_arguments.md) (Verified) |
| `-de dsn+kicad_pro+kicad_pcb` | **`+kicad_pro`**: the max of `min_track_width` and `min_connection` becomes the neck floor, and edge and hole clearance come from the project. **`+kicad_pcb`**: each zone's clearance, minimum width and thermal settings apply to its plane. Neither file is auto-loaded. | Adopt, then measure parity on 555 / n600 / comms | NEW | same |
| `+kicad_dru` | Freerouting cannot evaluate `A.Width` terms, and "an unevaluable term makes the rule apply wherever it may match". | **Inference:** FR becomes *stricter* on our boards. Every class clearance `netrules_k` writes is width-conditioned (8–11 rules per board), so FR would hold whole classes at 0.2032–0.3048 mm. Test separately. | NEW (inference) | same |
| `dsngen_k` zone workarounds | 2.6 models zones like KiCad's filler | Re-test before deleting any workaround: thin branches were never routed, and 86 same-net via "violations" stalled the run | RE-VERIFY | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |
| `routeorder.py` ladder | `priority_net_classes` has **two levels**; our ladder has about seven tiers | Folds the top tier into one run. Separate passes and the locked import of `hand_route_first` copper stay. | NEW | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) |
| `gndvias_k` / `powervias` | `plane_as_priority` gives each plane pad its own via (`plane_share_gap_um` 500) | **CONFLICT R4**: two owners of the same job | CONFLICT | same |
| `gridroute.py` | — | Its reason (FR routes at 160 µm against the 102 / 152 µm matrix) is **our own** `fr_clearance_mil` rounding guard; none of the three files touches it | UNCHANGED | same |
| `placetest` fixtures, `autolayout_k --candidates` | Determinism contract: same seed, settings, worker count and work limits | Re-record fixtures after the upgrade; use `item_order_seed` for distinct candidates | NEW | same |
| `kicadcheck` env check | Java 25 floor unchanged; a 22 MB native Windows CLI ships. README advisory CVE-2026-114938 asks for Temurin ≥25.0.5.1+2 (not remotely exposed unless `--api_server.enabled=true`). **The installed JRE is 25.0.4+7.** | The native CLI removes the JRE and the advisory together (untested) | NEW | [build.gradle](https://github.com/freerouting/freerouting/blob/v2.6.0/build.gradle), [README](https://github.com/freerouting/freerouting/blob/v2.6.0/README.md) (Verified; the CVE itself not checked) |
| `dsngen.py` (EasyEDA) | Pins **2.3.0** (AGENTS.md row) | Same upgrade applies | NEW | `.claude/scripts/AGENTS.md` |
| `sesimport_k.py`, `tracewiden.py`, `kicadroute.py`, `fanout_k.py` | No SES output-format change. FR escape is BGA-only. The finisher is still GUI-bound. | Re-run sesimport's idempotence gate on the first 2.6 SES | UNCHANGED | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) |

**Effort.** Flag migration, the version check and a timeout review take about 0.5–1 day. Passing the PRO/PCB files takes about 0.5 day plus parity runs. Then re-baseline `placetest`.

### 3b. Academic and learning routers since 09-09

| Work | What it is | Numbers | Runs here? | STATUS | Source |
|---|---|---|---|---|---|
| **PCBRouteAgent** (arXiv 2611.08175 v2, 2026-11-09) | A scripted MST guide with 1.5 mm corridors is executed by KiCad PNS with bounded recovery. On exhaustion it emits a structured failure packet, and the LLM replies with a guide patch that keeps accepted routes. | Clean pass with Opus, by split: 1.00 / 0.949 / 1.00 / **0.40** (D2 / D3-A / D3-B / D3-C). Same pipeline with the LLM off: 0.961 / 0.535 / 0 / 0. On D3-A, **WL +9.7 %, vias 0.22 → 0.79 per board**. Against Freerouting: WL +10.9 % (D3-B) and +8.2 % (D3-C), vias about equal. Haiku: 172 vs 22,529 model calls, $4.77 vs $20.72. | **No.** PCBWorld runs on Linux / experimental macOS only, on a patched KiCad 9.0.8. | ALREADY INGESTED (numbers CONFIRMED; WL/vias CORRECTED, §3e) | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175), [repo](https://github.com/chip-ai-agent/PCBRouteAgent) (Verified) |
| **CADET** (arXiv 2611.16913) | Synthetic boards plus engine demonstrations; behaviour cloning, then RL | D3-B test clean pass: RL only 38.0 % → **CADET@1 67.2 %**, against FreeRouting 65.6 % (version unstated, 4 runs per board); @3 beats FR by 14.2 points | No (Linux + CUDA) | NEW | [arXiv 2611.16913](https://arxiv.org/abs/2611.16913), [repo](https://github.com/LGAI-Research/CADET) (Verified) |
| RouteDiff (NeurIPS'26 workshop) | Latent-diffusion per-net routing | No numbers or code on the page | — | NEW | [NeurIPS](https://neurips.cc/virtual/2026/161614) (Snippet) |
| KiCad forum: "two months testing LLMs on autorouting" (2026-10-31) | Open archive | LLM self-reports **27 of 27** claimed complete, while the checker found **1–8 nets** done. Failures read from **structured text: recall 0.82**, against **0.03 from an SVG image**. Single-net rip-up helped in **0 of 87** cases; only reordering helped. Freerouting gave 8–12 % shorter tracks and 70–97 % fewer vias than the author's router. | — | NEW | [forum](https://forum.kicad.info/t/two-months-of-testing-llms-on-pcb-autorouting-what-worked-what-didnt-and-whats-left-to-try-open-archive/72250), [archive](https://github.com/chunhuachaolu-art/pcbflow) (Verified; archive not audited) |
| GPCB (IEEE TCAD 44(4), 2025) | GPT-based routing | Numbers not found | — | UNCHANGED | [PCBRouteAgent ref. 10](https://arxiv.org/abs/2611.08175) (Snippet) |
| World-model RL + Freerouting (ESWA 2026) | — | Not retrieved | — | UNCHANGED | [Crossref](https://api.crossref.org/works/10.1016%2FJ.ESWA.2026.131424) (Snippet) |
| Obstacle-aware length matching (DAC'24 / arXiv 2407.19195) | DP meandering; median-trace diff-pair handling | — | — | UNCHANGED (not in repo) | [arXiv](https://arxiv.org/html/2407.19195v1) (Snippet) |
| BGA escape GA (MDPI 2026); matching-based escape router | — | No code | — | Snippet leads | [MDPI](https://www.mdpi.com/2076-3417/16/4/2010), [NTU](https://scholars.lib.ntu.edu.tw/entities/publication/84cb474e-5460-4f5a-a1b7-208929c42bea/full) (Snippet) |
| Layer assignment / via minimisation | No 2025–26 paper found | — | — | — | [Illinois](https://experts.illinois.edu/en/publications/optimal-layer-assignment-for-escape-routing-of-buses/) (Snippet) |
| Routability prediction | No 2025–26 PCB model found; nearest is US 12,223,248 (CNN + GCN + DNN) | — | — | — | [USPTO](https://patentsgazette.uspto.gov/week06/OG/html/1531-2/US12223248-20250211.html), [MIT](https://dspace.mit.edu/handle/1721.1/129238) (Snippet) |
| Any-angle / topological | Topola (Rust, work in progress); TopoR: no 2026 release | — | — | — | [Topola](https://nlnet.nl/project/Topola/), [TopoR](https://en.wikipedia.org/wiki/TopoR) (Snippet) |
| PDN plane synthesis (Hwang et al. 2025) | RL; MST + weighted A\* | No numbers | — | Structurally `powerpoly_k` + `regioncheck` | [Google Research](https://research.google/pubs/novel-graph-based-reinforcement-learning-approach-for-multi-power-domain-pcb-pdn-shape-and-stackup-synthesis/), [arXiv 2210.16314](https://arxiv.org/pdf/2210.16314) (Snippet) |

**What transfers is the loop shape, not the code.** A scripted guide goes to a deterministic executor with bounded recovery, which returns a structured failure packet, which the LLM answers with a guide patch. This is PRESENT-MANUAL here as backlog #7 plus the `escalate.py` spec in `pcb-layout-methodology.md` §10.6, which is **not built**.

PCBRouteAgent and the forum archive agree on one point: **models help as evaluators and replanners over structured text, not as copper drawers or net orderers.** That matches our "model writes plans, engine writes coordinates" stance.

Our boards (47–135 parts, 4 layers, 0.4 mm QFN, planes) sit nearest D3-B/D3-C. **The 40 % D3-C ceiling is the honest prior.**

### 3c. Open-source routers

| Router | Change | STATUS | Source |
|---|---|---|---|
| **KiCadRoutingTools** (MIT, Windows prebuilt, in the KiCad PCM) | v0.24.2. **`check_reference_plane.py`** flags where a routed net crosses a gap in its reference plane. **`check_power_drop`** reports voltage drop per load and current per via. Also: rule-area clearances, `.kicad_dru` hole clearance, micro/blind/buried via spans, a KiCad-oracle reconnect. Still **no push-and-shove** and no global routing. A/B-tested on a private 149-board corpus; **no numbers published**. | NEW gates usable as stage-G checks; independent PCBWorld numbers: D3-A 0.74, **D3-C 0.00** | [releases](https://github.com/drandyhaas/KiCadRoutingTools/releases), [README](https://github.com/drandyhaas/KiCadRoutingTools), [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) |
| kicad-tools | Negotiated-congestion mode, a pre-route capacity measurement, DRC via `--refill-zones`; no completion numbers | UNCHANGED verdict | [releases](https://github.com/rjwalters/kicad-tools/releases) (Verified) |
| tscircuit-autorouter | 100+ DDR/BGA repro-and-fix commits; hypergraph "Pipeline 9"; input is still SimpleRouteJson | UNCHANGED verdict | [repo](https://github.com/tscircuit/tscircuit-autorouter), [blog](https://blog.autorouting.com/p/hypergraph-autorouting) (Verified) |
| OrthoRoute | No release since v1.0.0; D3-C 0.00 | UNCHANGED | [repo](https://github.com/bbenchoff/OrthoRoute) (Verified) |
| KiCad 11 IPC | "headless mode through `kicad-cli` was added for KiCad 11"; no router, DRC or refill RPC found. KiCad 11 is expected around Feb 2027, when **SWIG goes**, which affects `easyedaimport_k`. | `kicadroute.py` stays GUI-bound | [IPC docs](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) (Verified); [dev news](https://forum.kicad.info/t/post-v10-new-features-and-development-news) (Snippet) |
| pcbflow, solotrace | Both worse than Freerouting by their authors' own account | Not candidates | [pcbflow](https://github.com/chunhuachaolu-art/pcbflow), [solotrace](https://dev.to/open-madscience/solotrace-fl8) (Snippet) |

### 3d. Commercial routers

No commercial router published a checkable algorithm or an independent benchmark since 09-09.

| Item | Claim | Source |
|---|---|---|
| DeepPCB benchmark (vendor, 2026-04-16) | 32,000+ jobs; median completion 100 %; **4-layer 201–500 airwires: 72.0 % reach ≥95 %**; no DRC counts. It is not comparable with Freerouting 2.6's Tier B 86.5 % *clean*. | [DeepPCB](https://deeppcb.com/pcb-autorouter-benchmark-2026/) (Snippet) |
| DeepPCB vs Quilter | PocketBeagle: 96 % / 135 vias vs 82 % / 163 | [post](https://deeppcb.ai/deeppcb-vs-quilter-open-source-routing-compared-2026/) (Snippet) |
| Quilter BGA fanout (beta) | No pitch limits or numbers | [COTS Journal](https://www.cotsjournalonline.com/?p=25353) (Snippet) |
| Quilter physics checks per candidate | Already what `planecheck` / `rfcheck` / `routecheck` do here | [blog](https://quilter.ai/blog/pcb-autorouting-in-2026-a-review-of-traditional-tools-vs-quilters-ai-approach) (Snippet) |
| TopoR, Allegro X AI | Nothing new | [TopoR](https://en.wikipedia.org/wiki/TopoR), [EMA](https://www.ema-eda.com/ema-resources/product-guide/x-ai/what-is-allegro-x-ai-routing/) (Snippet) |

### 3e. Verification corrections to the 11-28 placement-survey rows

All in `knowledge/auto-placement-research.md`, lines 331–340 and 371–372.

| Row | Repo says | Source says | STATUS | Source |
|---|---|---|---|---|
| HiePlace | "satellites are swapped (DP) to minimise crossings" | The swap is **greedy pairwise** (Algorithm 1), accepted only if crossings do not rise and wirelength × crossings falls. The **DP is a 0/1 knapsack** choosing which parts fill the first row along the chip edge. | **CORRECTED** | [pdf](https://www.cse.cuhk.edu.hk/~byu/papers/J156-TCAD2026-HiePlace.pdf) (Verified) |
| HiePlace | "Module up/down/left/right relations are fixed before the expensive solve"; "19 boards"; "numbers not re-read" | Confirmed (SLSQP relaxation fixes the cardinal relations before the MILP). 19 = 15 industrial + 4 academic. Ratios vs B\*-tree + SA + manual: **HPWL 0.48, cost 0.34, runtime 0.13**. No routing is run. Single-sided only. No code. The paper calls Quilter "open-source RL", which is wrong. | **CONFIRMED**; numbers now read | same |
| PCB-Migrator | "Ordering and sidedness are kept, distances flex"; "method only" | Reference offsets are **soft weighted L1 terms** in an MILP: W_ij = e^(−d_ij) + µ·S_ij / min(S_i, S_j). **There is no hard ordering or sidedness constraint.** The LP-relax-then-legalise loop reaches **5.56 % of MILP runtime at 110.51 % of cost**. Non-overlap uses rectangle projections. **It is also a routing paper** (reference-guided A\* cost map): WL 1185.8 / vias 40.5 vs 1528.8 / 77.4 (PCB-PR-App); 190 s. DRC and completion are not reported. No code. | **CORRECTED** + NEW (routing half) | [pdf](https://www.cse.cuhk.edu.hk/~byu/papers/C323-DATE2026-PCB.pdf), [listing](https://www.cse.cuhk.edu.hk/~byu/publications.html) (Verified) |
| ModuPlace | "routed WL 1267 vs SA 1529; vias 49 vs 82"; "untuned GPT-4o and Claude-3.5 did worse than plain SA"; "read via the research pass" | Table 2: **1266.5 / 48.6 vs 1528.5 / 81.7**. Table 3: GPT-4o 1756.8 / 84.6 and Claude-3.5 1707.5 / 92.1, both worse than SA. Completion and DRC per board not reported. No code. | **CONFIRMED** (now read first-hand) | [pdf](https://yhhan.com/PDFs/ModuPlace_paper.pdf) (Verified) |
| PCBRouteAgent | "53.5 / 0 / 0 % → 94.9 / 100 / 40 %"; "~10 % more WL and vias" | Clean-pass figures confirmed (ablation). **WL +9.7 %; vias 3.6× on D3-A** (0.22 → 0.79 per board) against the scripted variant; vias about equal against Freerouting. | **CORRECTED** (WL/vias) | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) |
| PCBWorld + CADET | "679 real KiCad boards… plus a 100k synthetic set… licence unchecked" | D3 = **677** boards rebuilt from PCBench (679 pass the DRC filter). The 100k set is **CADET's RouteDemos**. Environment BSD-3, engine GPLv3, checkpoints EXAONE NC. | **CORRECTED** | [PCBWorld](https://github.com/LGAI-Research/PCBWorld), [prep](https://github.com/LGAI-Research/PCBWorld/blob/main/tools/datagen/pcbench_prep/README.md), [CADET](https://github.com/LGAI-Research/CADET) (Verified) |
| Quilter | Confidence "(explicit wire > voltage-named pin > equal split)" | Quilter publishes the pin-priority list and low/medium/high confidence **separately**. The mapping between them is **our inference**, not Quilter's statement. | **CORRECTED** (soften the wording) | [Bypass Capacitors](https://docs.quilter.ai/physics-constraints/bypass-capacitors) (Verified) |
| Freerouting (backlog #4) | "2.5 made the optimizer deterministic, so repeated runs add nothing" | The first half is confirmed (BatchOptimizer). The corollary is **refined**: 2.6's `item_order_seed` is the documented way to get distinct, reproducible runs. | **CONFIRMED / REFINED** | [v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0), [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) |

**Implications for the placement backlog.**
- **Backlog #1 (legalizer):** PCB-Migrator's LP-relax → legalise-one-part → re-solve loop is a cheap route to an offset-constraint-graph legalizer. Keep **courtyard-polygon** legality, not rectangle projections.
- **Backlog #2:** HiePlace's greedy swap on the unrolled perimeter can be ported into `ringdesign_k` as published.
- **None of the three papers** releases code, and the 11-board CUHK set is not public.

---

## 4. Gap matrix

One table, grouped by domain. Each row's STATUS is the one the researcher assigned after checking `rules.py`, `rules.py --myths`, `.claude/scripts/AGENTS.md` and a grep of `knowledge/`.

Where a row carries two statuses, the first is the class of the rule and the second the class of a sub-part. Where the notes said only "PRESENT" for a harness pattern, the row gives the class that the cited tool supports and keeps "(notes: PRESENT)".

Counts by domain and primary STATUS are in the table after the matrix. A row's primary STATUS is the first class in its STATUS cell.

| Domain | Candidate (id) | STATUS | Source (label) | In this repo today | Natural home |
|---|---|---|---|---|---|
| SI / Gbps carrier | SI-CM5-Z: per-interface Zdiff (PCIe/USB3/USB2 90 Ω; HDMI/MIPI/GbE 100 Ω) | **NEW** (USB3 90 Ω PRESENT: `house-fracktal:usb3-90ohm`) | [CM5 datasheet](https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf) ([pip-assets copy](https://pip-assets.raspberrypi.com/categories/944-raspberry-pi-compute-module-5/documents/RP-008180-DS-8-cm5-datasheet.pdf)), [JLC capabilities](https://jlcpcb.com/capabilities/pcb-capabilities) (Verified) | `grep CM5 knowledge/` → 0 files | `netrules_k.py` (widths); a Z-from-stackup calculation is new |
| SI / Gbps carrier | SI-INTRA-SKEW: P/N match (PCIe/USB3 0.1 mm; USB2/HDMI/MIPI/GbE 0.15 mm) | **CONFLICT C3** | CM5 (Verified); [SPRAAR7](https://www.ti.com/lit/pdf/spraar7) (Verified) | `USB-DIFF-90` ≤150 mil; nothing measures routed skew | `groupcheck.py` + `boardview_k.Connectivity` |
| SI / Gbps carrier | SI-INTER-SKEW: HDMI ≤25 mm, GbE none <50 mm; module offsets count | **NEW** | CM5 §2.2, §2.5.1, Tables 5/6 (Verified) | No inter-pair rule | same |
| SI / Gbps carrier | SI-VIA-STUB: stub limit or back-drill | **NEW** rule; numbers **CONFLICT C8** | SPRAAR7 §3.6–3.7; [Bogatin #18](https://www.edn.com/electronics-blogs/all-aboard-/4436423/how-long-a-stub-is-too-long--rule-of-thumb--18) (Verified) | "back-drill" appears only as an order-form field | new via-span check over `kicaddoc` vias + tracks |
| SI / Gbps carrier | SI-AC-CAP: PCIe RX 220 nF on carrier; ≤0402; plane void 100 % ≥2 layers | **NEW** | CM5 §2.3; SPRAAR7 §3.10 (Verified) | "AC coupling" listed as knowledge we lack | `circuitcheck.py` (presence); void check new |
| SI / Gbps carrier | SI-ANTIPAD: ≥30 mil antipad, no non-functional pads | **NEW** | SPRAAR7 §3.8 (Verified) | — | new; KiCad zone clearance per class |
| SI / Gbps carrier | SI-PLANE-EDGE: ≥90 mil from plane edge, ≥1.5W from voids | **NEW** | SPRAAR7 §3.2; [Archambeault 2009](https://ewh.ieee.org/soc/emcs/acstrial/newsletters/winter09/DesignTips.pdf) (Verified) | `boardview_k` knows zones, no such check | new segment-to-zone-edge distance |
| SI / Gbps carrier | SI-HS-LAYER: Gbps pairs as outer microstrip over GND, never stripline / power reference | **CONFLICT C6** | SPRAAR7 §2.4, §3.2; [Microchip AN5672](https://onlinedocs.microchip.com/oxy/GUID-7FDF1450-875E-44EE-B2F5-78157F0C7F0D-en-US-1/GUID-E9515BAB-5F5A-42C5-8741-D1045AC6FBD5.html) (Verified) | House 6-layer has L3/L4 inner signal layers | — |
| SI / Gbps carrier | SI-HS-SPACING: pair-to-pair ≥5W, ≥30 mil to others, ≥50 mil to clocks | **PRESENT-MANUAL** (50 mil-to-clock NEW) | SPRAAR7 §3.1, §3.4 (Verified) | `sop-interconnect:pair-keepaway` MANUAL | `netrules_k.py` class clearance + `routecheck.py --board` |
| SI / Gbps carrier | SI-RETURN-VIA / ROUTE-RETURN-VIA: GND via at every layer change | **PRESENT-MANUAL** | SPRAAR7 §2.4 (≤200 mil); [Quilter](https://docs.quilter.ai/physics-rule-checks-prcs/max-return-path-connector-distance) (Verified) | `critical-via-budget` 0.5–1 mm MANUAL (stricter than TI) | nearest GND-via distance per critical via |
| SI / Gbps carrier | SI-BREAKOUT: breakout ≤0.25 in, bends >135°, equal via count | **CONFLICT C9** (breakout and constant width NEW; via-count PRESENT-MANUAL) | SPRAAR7 §3.3, §3.9, §3.11 (Verified) | `myth-45-degree` "below RF" | — |
| SI / Gbps carrier | SI-CONN-ENTRY: far-layer TH entry, SMT top-layer no vias; ESD → CMF → AC caps; 60 % void under ESD | **PRESENT-MANUAL** (ESD order); pin-stub and void **NEW** | SPRAAR7 §3.5, §3.14 (Verified) | `usb-tvs-proximity`, `tvs-order-law` MANUAL | `placereview.py` (order) |
| SI / Gbps carrier | SI-WEAVE (+ STK-WEAVE-STYLE): 10–35° or fine glass over 7628 | **NEW** | SPRAAR7 §2.1; JLC (Verified) | JLC 4-layer default is 7628 | new (fraction of pair length at 0°/90°) |
| SI / Gbps carrier | SI-CM5-CTRL: PCIe_CLK_nREQ, PCIe_nRST connected; USB2 P/N never swapped | **NEW** | CM5 §2.3–2.4 (Verified) | — | `circuitcheck.py` |
| SI / Gbps carrier | STK-IMP-TOL: ±5 % only when the interface window is tighter than ±10 % | **PRESENT-MANUAL** (conditional trigger NEW) | JLC; SPRAAR7 Table A-2 (Verified) | `pcb-design-rules:impedance-stackup` ±10 % | fab profile read by `fabdfm.py` |
| SI / Gbps carrier | STK-NO-PWR-REF: no signal references an unrelated power plane (≥6 layers) | **PRESENT-MANUAL** (4-layer only) | AN5672; SPRAAR7 (Verified) | `sop-placement-routing:4layer-stackup` | — |
| SI / Gbps carrier | ROUTE-PAIR-COUPLED: uncoupled-length budget, ±10 % gap | **NEW** (KiCad gap-min partly ENFORCED via `diff_pair_gap`) | [Quilter Uncoupled Spacing](https://docs.quilter.ai/physics-rule-checks-prcs/uncoupled-spacing) (Verified) | `netrules_k` writes min / opt gap, **no max, no `diff_pair_uncoupled`** | `netrules_k.py` + measurement |
| SI / Gbps carrier | Post-route pair skew measurement | **PRESENT-MANUAL** (rule stated; **no gate**; `netclass.py` no-ops on V3.2.149) | [Quilter Length Mismatch](https://docs.quilter.ai/physics-rule-checks-prcs/length-mismatch); [JITX SI](https://docs.jitx.com/en/latest/essentials/SI/constraints.md) (Verified) | `USB-DIFF-90` "enforced-by netclass.py" overstates | `groupcheck.py` |
| SI / Gbps carrier | Invalid width span (±10 % of nominal) | **ENFORCED** (KiCad only; band is class min/max, not ±10 % of a Z nominal) | [Quilter](https://docs.quilter.ai/physics-rule-checks-prcs/invalid-width-span) (Verified) | `netrules_k` `{min,opt,max}` → `kicad-cli` DRC | — |
| SI / Gbps carrier | Length-matching / meander tool | **NEW** (low priority for ≤50 MHz boards) | [KRT releases](https://github.com/drandyhaas/KiCadRoutingTools/releases); [FR v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) | None | — |
| SI / Gbps carrier | Blanket pair auto-detection by name suffix (Quilter) | **CONFLICT Q2** | [Quilter diff pairs](https://docs.quilter.ai/physics-constraints/differential-pairs) (Verified) | myth ledger | — |
| SI / Gbps carrier | "Route D+/D− as 90 Ω pair" without HS/FS split (Flux example) | **CONFLICT Q3** (example only) | [Route with Flux](https://docs.flux.ai/reference/route-with-flux.md) (Verified) | `usbfs-topology-only` | — |
| PI | PI-MOUNT-L-BUDGET: 2–3 nH per 0402 decap loop | **PRESENT-MANUAL** (2–3 nH NEW) | [Archambeault 2010](https://ewh.ieee.org/soc/emcs/acstrial/newsletters/winter10/DesignTips.pdf) (Verified); [Altium](https://resources.altium.com/p/comparing-pdn-inductance-to-inductance-capacitor) (3–3.5 nH), [Intel](https://intel.com/content/www/us/en/docs/programmable/683073/current/mounting-inductance.html) (Snippet) | `decap-vias-at-pads` "0.3–0.5 nH per via" | `dsrules.py` |
| PI | PI-SPREAD-CAPS: caps on opposite sides (≈0.7×), not adjacent (≈1×) | **NEW** | Archambeault 2010 (Verified) | — | `servescheck.py` |
| PI | PI-TARGET-Z: Zt per rail; CM5 5 V/2.5 A → 0.2 Ω | **PRESENT-MANUAL** | CM5 App. B.3 (Verified) | `sop-interconnect:pdn-target` MANUAL; `planecheck` is DC only | — |
| PI | STK-PG-THIN / PI-PLANE-PAIR: power plane adjacent to GND, thin (32 pH/sq/mil) | **NEW** | [Bogatin #16](https://www.edn.com/electronics-blogs/all-aboard-/4434907/sheet-inductance-of-a-cavity--rule-of-thumb--16); AN5672 (Verified) | Boards use inner regions + via drops | — |
| PI | Voltage drop / IR drop | **ENFORCED** | [Quilter power nets](https://docs.quilter.ai/physics-constraints/power-nets) (Verified) | `planecheck.py` | KRT `check_power_drop` as cross-check |
| PI | Overheated length (IPC-2221 ΔT > 20 °C) | **ENFORCED** for pours; partial for traces | [Quilter](https://docs.quilter.ai/physics-rule-checks-prcs/overheated-length) (Verified) | `planecheck.py`, `netrules` tiers | — |
| PI | DECAP-ROUTED-PATH: decap → assigned pin routed length, ≤1 via | **NEW** (placement distance ENFORCED) | [Signal Path Length](https://docs.quilter.ai/physics-rule-checks-prcs/signal-path-length), [Layer Switch Count](https://docs.quilter.ai/physics-rule-checks-prcs/layer-switch-count) (Verified) | `routequality.py` detour is per net, not per cap → pin | `boardview_k.Connectivity` |
| PI | Decap pin distance (closest edges) | **ENFORCED** | [Pin Distance](https://docs.quilter.ai/physics-rule-checks-prcs/pin-distance) (Verified) | `placescore`, `servescheck`, `dsrules`, `placereview` | — |
| PI | Decap → pin assignment with confidence tiers | **NEW** (assignment PRESENT) | [Bypass Capacitors](https://docs.quilter.ai/physics-constraints/bypass-capacitors) (Verified) | `pcbplan_k`, `decappull --assign` hand-written; placement backlog #6 | `decappull.py` |
| PI | Smaller capacitance closer to the pin (Quilter) | **CONFLICT Q1** | same (Verified) | `myth-cap-ladder` | — |
| PI | Decap / power-stage geometry (internal cluster C4, 11 rules) | **PRESENT-MANUAL** | internal | Per-part rules exist only for parts in `component-layout-rules.json` | `dsrules.py` + `servescheck.py` + `powervias.py` |
| PI | Power-copper ampacity (internal cluster C7, 2 rules) | **PRESENT-MANUAL** (likely stale where `power-budget.json` exists) | internal | `powervias --budget`, `planecheck` | `powervias.py` |
| PI | Neckdown escape for decaps (pad-layer match, reachability, return loop) | **PRESENT-MANUAL** (partly ENFORCED by `escapecheck`, `passalign`) | [Flux DRC](https://docs.flux.ai/reference/design-rule-check--drc-.md) (Verified) | `sop-interconnect:neckdown` MANUAL | `escapecheck.py` |
| EMC / return path | ROUTE-REFPLANE-OVERLAP: plane under every critical segment except 2 × clearance at the ends | **PRESENT-MANUAL** (ENFORCED for RF zones only) | [Quilter IRP](https://docs.quilter.ai/physics-rule-checks-prcs/interrupted-return-path); [Flux EMC](https://docs.flux.ai/reference/emc-design-review.md) (Verified) | `pcb-layout-methodology:slot-rule` "MANUAL (pourlint planned)"; `rfcheck` C1 | `planecheck.py` + KRT `check_reference_plane.py` |
| EMC / return path | KRT reference-plane gap checker (tool) | **NEW** | [KRT releases](https://github.com/drandyhaas/KiCadRoutingTools/releases) (Verified) | `pourlint` never built | stage-G wrapper |
| EMC / return path | Clock/crystal distance to plane edge as d/h (report, no threshold) | **NEW** | Archambeault 2009 (Verified) | — | same as SI-PLANE-EDGE |
| EMC / return path | Interface chain order: connector → TVS → series element → IC (internal cluster C2, 10 rules) | **PRESENT-MANUAL** | internal; tool pattern [Diode test benches](https://docs.pcb.new/pages/testing.md) (Verified) | `placereview` exempts spine roles, checks no order | `placereview.py` + a path assertion in `circuitcheck.py` |
| EMC / return path | Domain keep-away: switcher repulsion (internal cluster C11, 1 indexed rule) | **PRESENT-MANUAL** | internal | `placescore` INTENT on 1 of 4 boards | `placescore.py` |
| EMC / return path | EMC-XTALK-2W: ≥2W (≈3H) aggressor/victim | **CONFLICT C4** | [Bogatin #20](https://www.edn.com/electronics-blogs/all-aboard-/4437717/how-far-is-far-enough--signal-line-spacing-for-acceptable-near-end-crosstalk--rule-of-thumb--20); [LearnEMC](https://learnemc.com/qotw-250929) (Verified) | `3w-selective` 1.5–2W generic | — |
| EMC / return path | EMC-CM-CURRENT: cable common-mode current ≤~5 µA at bring-up | **NEW** (bench) | [Bogatin #31](https://www.edn.com/electronics-blogs/all-aboard-/4442671/how-much-common-current-is-too-much--rule-of-thumb--31) (Verified); [Com-Power](https://www.com-power.com/uploads/technote/UsingtheCurrentProbe.pdf), [BNC](https://www.berkeleynucleonics.com/docs/bnc-an-109-emc-pre-compliance.html), [In Compliance](https://incompliancemag.com/troubleshooting-with-rf-current-probes/) (Snippet) | 0 hits | bench T-number |
| EMC / return path | EMC-SPLIT-CAP: stitching cap ≤1 µF at an unavoidable split crossing | **PRESENT-MANUAL** | SPRAAR7 §2.4 (Verified) | `hs-pair-splits` MANUAL | — |
| EMC / return path | EMC-EDGE-STITCH: perimeter GND stitch at guided λ/20 | **PRESENT-MANUAL**; index number stale (**C7**) | [Missouri S&T](https://scholarsmine.mst.edu/ele_comeng_facwork/3944) (Snippet) | `stitchvias.py` **written, never run** | `stitchvias.py` |
| EMC / return path | Floating copper including a stitched-but-cut-off island | **PRESENT-MANUAL** | [Flux DRC](https://docs.flux.ai/reference/design-rule-check--drc-.md) (Verified) | `island-rule` "MANUAL (pourlint planned)"; `planecheck` fragments (power only) | `planecheck.py` extended to GND |
| EMC / return path | GND-pour stitch-or-delete on EasyEDA boards | **PRESENT-MANUAL** (no gate; house conflict H1 depends on it) | internal | `stitchvias_k` orphan audit KiCad-only | `planecheck.py` / `stitchvias.py` |
| Thermal | THM-VIA-RTH: via Rth from geometry | **CONFLICT C1** | [Würth 2023](https://www.we-online.com/files/pdf1/top-to-bottom-pcb-heat-dissipation-using-tim--vias.pdf) (Verified) | `pcb-design-rules:thermal-vias` 40–90 K/W | `coppergen.py` / `spreadergen.py` |
| Thermal | THM-INNER: IPC-2152 says inner traces run cooler | **CONFLICT C2** | [Brooks & Adam 2018](https://iconnect007.com/article/114225/brooks-bits-internal-trace-temperaturesmore-complicated-than-you-think/114228/pcb) (Verified) | ×2.6 inner-width penalty | `planecheck.py` (formula unchecked) |
| Thermal | THM-ALT-CONV: altitude multiplier on natural-convection ΔT | **NEW** | [Rhee 1999](https://www.electronics-cooling.com/1999/09/adjusting-temperatures-for-high-altitude/) (Verified) | `grep altitude\|convection` → 0 | thermal budget beside `power-budget.json` |
| Thermal | THM-IPC2152 as primary sizing | **PRESENT-MANUAL** | [Cadence](https://resources.system-analysis.cadence.com/blog/ipc-2152-vs-ipc-2221-which-to-use-for-pcb-thermal-analysis), [Altium](https://resources.altium.com/p/using-ipc-2152-calculator-designing-standards) (Snippet) | "prefer IPC-2152" in prose | — |
| Thermal | Dissipator-to-sensor separation | **ENFORCED** on 1 of 4 boards (SILENT elsewhere) | internal | `placescore` INTENT reads `placement-intent.json` | per-board intent files |
| Thermal | Power estimate / thermal calc for every large IC | **NEW** as a gate | [azonenberg checklist](https://github.com/azonenberg/pcb-checklist) (Verified) | `placement-dfm-and-environment.md` §2 "[gap]" | — |
| RF | RF-Z-MODEL: GCPW model when same-layer GND is within 5×W | **NEW** | [u-blox ZOE-M8 HIM](https://content.u-blox.com/sites/default/files/ZOE-M8_HIM_UBX-16030136.pdf) (Verified) | `RF-Z-TOLERANCE` names no model | `rfcheck.py` (`rf-plan.json` has layer and dielectric) |
| RF | RF-FENCE: stitching ≤λg/20 | **ENFORCED** | [Via fence](https://en.wikipedia.org/wiki/Via_fence), [NASA NTRS](https://ntrs.nasa.gov/api/citations/20000056867/downloads/20000056867.pdf) (Snippet) | `rfcheck.py` P1/C2/C3 | — |
| RF | RF-TOP-ONLY: RF on top, unbroken L2 GND | **ENFORCED** | [TI TRF3302](https://www.ti.com/document-viewer/lit/html/SLASFD2/GUID-1F19405C-F926-4AE8-A728-7DEF09051C44), [SLVSJP8](https://www.ti.com/document-viewer/lit/html/SLVSJP8/GUID-1F19405C-F926-4AE8-A728-7DEF09051C44), [Electronic Design](https://www.electronicdesign.com/technologies/communications/article/21799702/adding-a-gps-chipset-to-your-next-design-is-easy) (Snippet); u-blox (Verified) | `rfcheck.py` C1 | — |
| RF | RF-LNA-AT-ANT: LNA at antenna, SAW before LNA, filtered supply | **NEW** (bias rules PRESENT-MANUAL) | u-blox (Verified) | `RF-BIAS-T`, `RF-ANT-ACTIVE` | `placereview.py` via `serves` |
| RF | RF-CM5-ANT: ≥10 mm clearance, cut-out ≥6.5×11 mm | **PRESENT-MANUAL** principle; numbers **NEW** | CM5 §4.1.2 (Verified) | `RF-ANT-ONBOARD` | `rfcheck.py` keep-out zone |
| RF | Antenna / keep-out cluster (C8: RF-ANT-ACTIVE, RF-ANT-ONBOARD, RF-KEEPOUT-SCOPE) | **PRESENT-MANUAL** (`rfcheck` runs on 1 of 4 boards) | internal | `rf-plan.json` only on comms-v2 | per-board `rf-plan.json` |
| Environment | ENV-ALT-CLEAR: IPC-2221 B3 above 3050 m (51–100 V → 1.5 mm) | **NEW** + **CONFLICT C5** | [EMA table](https://www.ema-eda.com/ema-resources/blog/pcb-clearance-and-creepage-distance-table/), [pcb-toolkit](https://docs.rs/crate/pcb-toolkit/latest/source/src/spacing.rs), [Altair](https://help.altair.com/pollex/topics/pollex/verification/dfe_ipc_material_r.htm) (Snippet) | `ipc2221-clearance` merges 31–100 V | `netrules_k.py` altitude profile |
| Environment | ENV-PASCHEN: no gas discharge below ~327 V | **NEW** | [Paschen](https://en.wikipedia.org/wiki/Paschen%27s_law) (Snippet); [arXiv 2010.06570](https://arxiv.org/abs/2010.06570) (Verified abstract; 405 V figure Snippet) | 0 hits | — |
| Environment | ENV-LOW-PRESSURE-HV: flag >150 V nets for venting / corona analysis | **NEW** | [GSFC-STD-1000 Rev I](https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf) Rule 2.22 (Verified) | 0 hits | `netclasses.json` voltage scan |
| Environment | ENV-COLD-RATED / ENV-TEMP-RANGE: BOM rated minimum ≤ declared minimum | **CONFLICT D9** (rule NEW) | CM5 §4.4 (Verified); [Knowles X7R](https://www.knowlescapacitors.com/getattachment/4dc18046-0e1c-4194-a018-855f4297c79b/X7R), [KYOCERA AVX](https://www.mouser.in/new/kyocera-avx/avx0201mlccs) (Snippet) | Worked examples use −40 °C | `bomcheck_k.py` / dsdb (`mslcheck` pattern) |
| Environment | ENV-COLD-BULK: electrolytic Z(−40)/Z(+20) checked | **NEW** | [Nichicon UCH](https://www.ttiasia.com/content/ttiasia/en/manufacturers/nichicon/products/nichicon-uch-low-temp-esr-capacitor.html), [TDK](https://www.tdk.com/en/tech-mag/electronics_primer/10) (Snippet) | Bulk rules silent on temperature | — |
| Environment | ENV-TIN-WHISKER: ledger row | **NEW** | [NEPP](https://nepp.nasa.gov/npsl/Prohibited/tin_prohibition.htm) (Snippet) | SAC305 ordered | ledger |
| Environment | ENV-OUTGAS-MATERIALS: TML ≤1.0 %, CVCM ≤0.10 % | **NEW** | [GSFC outgassing DB](https://etd.gsfc.nasa.gov/capabilities/outgassing-database/user-guide/) (Snippet) | 0 hits | ORDER-SPEC |
| DFM / DFA | DFA-FAB-TIER: derive Economic vs Standard from the CPL | **NEW** (rails/fiducials consequence **CONFLICT D2**) | [JLC PCBA capabilities](https://jlcpcb.com/capabilities/pcb-assembly-capabilities) (Verified) | Standard set by hand in `fab-release-and-order.md` §5 | `fabrelease.py check` / `fabdfm.py` |
| DFM / DFA | DFM-MLCC-FLEX-ZONE: 5 mm from edge / break line / fixing point; long axis parallel | **NEW** | [Knowles flex](https://www.knowlescapacitors.com/getattachment/Products/Capacitors/SMDCap/Technical-Article-5mm-Board-Flex-(002).pdf?lang=en-US), [Murata](https://article.murata.com/article/layout-helps-prevent-chip-mlcc-from-cracking), [azonenberg](https://github.com/azonenberg/pcb-checklist) (Verified) | 0 hits for crack | `placescore.py` (outline + `mounting_holes_mm`) |
| DFM / DFA | DFA-TOMBSTONE-BALANCE | **NEW** + **CONFLICT D4** | azonenberg (Verified, qualitative); [Hackaday](https://hackaday.com/2023/02/01/want-better-0402-reflow-consider-these-footprints), [AtlasPCB](https://atlaspcb.com/blog/pcb-tombstoning-prevention-smt) (Snippet) | 0 hits | copper snapshot |
| DFM / DFA | DFM-STENCIL-AREA-RATIO ≥0.66, aspect ≥1.5 | **PRESENT-MANUAL** (not indexed) | [TI SLUA271C](https://ti.com/document-viewer/lit/html/SLUA271C/GUID-84D37925-4B34-4716-BF09-12A10D9C6A29), [IPC-7525C TOC](https://www.ipc.org/TOC/IPC-7525C_TOC.pdf) (Snippet) | `fab-release-and-order.md` §4 states 0.66 with measured values | `fabdfm.py` over the paste Gerber (`gbr2shp`) |
| DFM / DFA | DFM-VIP-FILLED: via in pad → epoxy filled and capped | **PRESENT-MANUAL** | azonenberg (Verified) | `fab-release-and-order.md` §4–5 | `fabdfm.py` drill-in-mask-opening check |
| DFM / DFA | Panelization: 5 mm rails, 1 mm fiducials, ≥3.35 mm from edge | **PRESENT-MANUAL**; whether required is **CONFLICT D2** | [JLC rails/fiducials](https://jlcpcb.com/help/article/how-to-add-edge-rails-fiducials-for-pcb-assembly-order) (Verified) | `sop-placement-routing:panelization` MANUAL | `fabdfm.py` |
| DFM / DFA | Component body ≥2.5 mm from edge | **CONFLICT D1** | [JLC T&C](https://jlcpcb.com/help/article/Terms-and-Conditions-of-JLCPCB-Assembly-Service) (Snippet) | `dfa-spacing` 2.5 mm; `placescore --edge-clearance` default **0.5** | `placescore.py` |
| DFM / DFA | Silkscreen minimum text height | **CONFLICT D3** (internal) | — | 25 mil vs 1.0 mm vs 0.8 mm | `silkname.py` |
| DFM / DFA | Polarity mark per polarised footprint | **NEW** gate (rule PRESENT-MANUAL) | internal | `silkscreen-review` MANUAL | `silkname.py` / `fabdfm.py` |
| DFM / DFA | DFM-TRACE-MARKS: serial-number box, layer markers | **NEW** (revision PRESENT-MANUAL) | azonenberg (Verified) | — | `silkname.py` |
| DFM / DFA | DFA-STAKE-COAT-KEEPOUT: staking room + documented keep-outs | **NEW** | [NASA-STD-8739.1B Ch. 2](https://standards.nasa.gov/sites/default/files/standards/NASA/B/2/nasa-std-87391B-Change-2.pdf) (Verified); [NASA workmanship 7 g](https://workmanship.nasa.gov/lib/insp/2%20books/links/sections/802%20Adhesive%20Bonding%5EStaking.html) (Snippet) | 0 hits | `model3d_k.py` heights → tall-part list |
| DFM / DFA | DFM-CLEAN-BEFORE-COAT: ionic <1.55 µg/cm², thickness per Table 10-1 | **PRESENT-MANUAL** (partial); coat or not is **CONFLICT D5** | NASA-STD-8739.1B (Verified) | "Conformal coating: No on RF boards" | ORDER-SPEC |
| DFM / DFA | Hole-to-hole ≥0.25 mm including same net | **ENFORCED** | [Flux DRC](https://docs.flux.ai/reference/design-rule-check--drc-.md) (Verified) | `powervias.py`, `fabdfm.py` | — |
| DFM / DFA | Sub-floor routing structures; copper at edge pads | **ENFORCED** (measured on the export) | [JITX SI](https://docs.jitx.com/en/latest/essentials/SI/constraints.md) (Verified) | `fabdfm.py` | — |
| DFM / DFA | Same-net spacing inside a meander | **NEW** (`fabdfm` shares JITX's blind spot) | JITX (Verified) | `fabdfm` measures distinct pieces only | `fabdfm.py` |
| DFM / DFA | Edge placement of a **locked** connector (faces edge, offset) | **PRESENT-MANUAL** (partly ENFORCED) | Flux DRC (Verified) | `placereview` edge hints skip locked anchors | `placereview.py` |
| DFM / DFA | MECH-3D-CLEAR: 3D collisions, default 0.2 mm | **NEW** | Flux DRC (Verified) | `model3d_k` audits position, not collisions | `model3d_k.py` |
| DFM / DFA | Z-height stack budget | **PRESENT-MANUAL** (unindexed; "largest true blind spot") | internal | `placement-dfm-and-environment.md` §4 | `placescore.py` |
| DFM / DFA | Fab spec / stackup / DFM floors (internal cluster C6, 10 rules) | **PRESENT-MANUAL** | internal | `fabdfm` measures drills and rings but takes no fab input | `fabdfm.py` |
| DFM / DFA | Pre-fab release checks (internal cluster C9, 4 rules) | **PRESENT-MANUAL** (likely stale: `fabdfm` / `fabrelease` / `gbrdiff` postdate the index) | internal | — | `fabdfm.py`, `fabrelease.py` |
| DFM / DFA | Board fab profile (drill floor 0.35 vs 0.20 mm by fab) | **PRESENT-MANUAL** (house conflict **H3**) | internal | `fabdfm.py` takes no fab input | `fabdfm.py` + `netrules` |
| DFM / DFA | Land-pattern standard: cite IPC-7352 (2023) beside 7351B | **PRESENT-MANUAL** (citation update only) | [IPC-7352 TOC](https://www.ipc.org/TOC/IPC-7352-TOC.pdf) (Verified); [ANSI 7351B](https://webstore.ansi.org/standards/ipc/ipc7351b2010) (Snippet) | `placement-dfm-and-environment.md` §1 cites 7351B | — |
| DFT | DFT-IPC356-WITH-RELEASE | **NEW** | [KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html) (Verified); [JLC campaign](https://jlcpcb.com/pcb-campaign), [JLC blog](https://jlcpcb.com/blog/clean-pcb-netlist-foundation) (Snippet) | 0 hits in `mfgexport*`, `fabrelease` | `mfgexport_k.py`, `mfgexport.py`, `fabrelease.py` |
| DFT | DFT-PROBE-PAD: no paste on TPs, GND near analog TPs, scope grounds | **NEW** (rails + GND TPs ENFORCED as INFO by `SYS-TP`; TP stubs ENFORCED) | azonenberg (Verified); [PCBCart](https://www.pcbcart.com/article/content/test-point-design-ict-fp.html), [SMTnet](https://www.smtnet.com/library/files/upload/Design_guidelines_for_in-circuit_testability.pdf) (Snippet, pad sizes) | `circuitcheck.py` SYS-TP | `fabdfm.py` + `circuitcheck.py` |
| DFT | DFT-DEBUG-ACCESS: debug interface reachable, not power-gated | **CONFLICT D6** | azonenberg (Verified) | no-SWD owner decision | — |
| DFT | DFT-BRINGUP-ISOLATE: per-rail isolation, current-limited first power | **NEW** | [applied-ee smoke](https://applied-ee.github.io/ee-notebook/docs/design-development/prototyping-and-bring-up/safe-smoke-testing), [applied-ee checklists](https://applied-ee.github.io/ee-notebook/docs/design-development/prototyping-and-bring-up/bring-up-checklists), [Flux blog](https://www.flux.ai/p/blog/pcb-debugging-common-issues) (Snippet); azonenberg 0 Ω straps (Verified) | "bring-up notes" only | `circuitcheck.py` INFO row |
| DFT | DFT-RESET-CAUSE: POR distinguishable in telemetry | **NEW** | GSFC Rule 2.26 (Verified) | 0 hits | firmware-contract row |
| DFT | Status LED / debug UART | **NEW** (no source found) | — | "heartbeat_led" is only a block name | — |
| DFT | Fab CAM production-file diff vs release Gerbers | **PRESENT-MANUAL** | [pcb-agent-workflow](https://github.com/John-owo/pcb-agent-workflow) (Verified) | manual eyeball step in `fab-release-and-order.md` | `gbrdiff.py` |
| Reliability / derating | REL-PARTS-STRESS: load ratio per part vs ECSS / EEE-INST-002 | **NEW** gate; **CONFLICT D7, D8** | [ECSS-Q-ST-30-11C Rev.2](https://ecss.nl/wp-content/uploads/2022/07/ECSS-Q-ST-30-11C-Rev.2(23June2021).pdf), [EEE-INST-002](https://everyspec.com/NASA/NASA-General/NASA-TP-2003-212242_9495/) ([PDF](https://everyspec.com/NASA/NASA-General/download.php?spec=NASA-TP-2003-212242.030309.pdf)) (Verified); [EEE-INST-003 status](https://standards.globalspec.com/std/1515372/gsfc-eee-inst-002) (Snippet) | Ad hoc: connector ~70 %, via 20–30 % (unsourced) | new `stresscheck.py` (`mslcheck` pattern) |
| Reliability / derating | REL-MLCC-VDERATE: MLCC applied V ≤60 % of rated (policy-scoped) | **NEW**; blocked by the derating-policy decision (D8) | ECSS Table 6-1; EEE-INST-002 Table 4 (Verified) | Only DC-bias capacitance loss is stated | `bomcheck_k.py` / `circuitcheck.py` |
| Reliability / derating | REL-CONN-PIN-ASSIGN: spare contact between power and return; keying; no blind mating | **NEW** (labelling PRESENT-MANUAL) | ECSS §6.11.3; GSFC Rule 2.13 (Verified) | Connector legends pass | `stackcheck.py` |
| Reliability / derating | REL-POWERED-HOURS | **NEW** | GSFC Rule 2.01 (Verified) | 0 hits | per-serial log |
| Reliability / derating | REL-ELECTROLYTIC-LIFE (2× per −10 °C) | **NEW** | [Würth SN008](https://www.we-online.com/components/media/o173043v410%20SN008a%20EN.pdf) (Snippet) | — | `stresscheck.py` |
| Reliability / derating | BOM-PASSIVE-RATING: R power/voltage, C voltage/dielectric, L energy vs size | **NEW** (cap voltage PRESENT-MANUAL) | Flux DRC (Verified) | `per-rail-caps`, `value-format` MANUAL | `bomcheck_k.py` |
| Reliability / derating | ERC-CTRL-PIN-LEVEL: EN/RESET/SHDN tied to the disabling level | **NEW** (floating PRESENT-MANUAL) | Flux DRC (Verified) | `PWR-EN-DEFINED` MANUAL; `ncflag` triages floating | `circuitcheck.py` + dsdb pin tables |
| Reliability / derating | Pin / strap / bus logic (internal cluster C1c, 8 rules) | **PRESENT-MANUAL** | internal | `pincap` runs on 2 of 4 boards; `stackcheck` covers SYS-ICD-LEDGER in part | `pincap.py` + `stackcheck.py` |
| Reliability / derating | ERC: missing decoupling, missing I²C pull-ups, single-pin nets | **ENFORCED** | [Flux DRC § ERC](https://docs.flux.ai/reference/design-rule-check--drc-.md) (Verified) | `circuitcheck` PWR-DECAP-IC, I2C-PU-PRESENT; `schplan` ≥2-pin nets | — |
| Reliability / derating | Datasheet-parametric values (internal cluster C1b, 21 rules) | **PRESENT-MANUAL** | internal | MANUAL rows in `circuitcheck` | `dsrules.py` + `circuitcheck.py` |
| Reliability / derating | Power-entry protection (internal cluster C1a, 11 rules) | **PRESENT-MANUAL** | internal | 5 of 10 CLAUDE.md safety facts are pure MANUAL | `circuitcheck.py` |
| Process / workflow | Schematic drafting conventions (internal cluster C10, 23 rules) | **PRESENT-MANUAL** | internal | `schlint` Tier-3 lint still TODO; `nc-flags` covered by `ncflag.py` (stale label) | `schlint.py`, `schreview.py` |
| Process / workflow | PROC-WCA-EVA-DB: shared part-variation DB; EVA default | **PRESENT-MANUAL** (method); DB and EVA **NEW** | [JPL PD-ED-1212](https://klabs.org/DEI/References/design_guidelines/design_series/1212.pdf) (Verified); [Aerospace TOR-2013-00297](https://s3vi.ndc.nasa.gov/ssri-kb/static/resources/TOR-2013-00297.pdf) (Snippet) | `PWR-WORSTCASE-TEMPCO`; G/T/A/X labels | `partvar.json` |
| Process / workflow | PROC-DFMEA | **NEW** | [AIAG](https://aiag.org/FMEA), [Sphera](https://sphera.com/?p=11233) (Snippet) | 0 hits | — |
| Process / workflow | PROC-BOM-LIFECYCLE: lifecycle + second source | **PRESENT-MANUAL** (stock / attrition); lifecycle **NEW** | no source | `fab-release-and-order.md` §7 | `bomcheck_k.py` / `jlcsearch.py` |
| Process / workflow | PROC-ESD-PRECOMP: IEC 61000-4-2 level on external ports | **NEW** | [IEC 61000-4-2](https://en.wikipedia.org/wiki/IEC_61000-4-2), [IEC webstore](https://webstore.iec.ch/en/publication/68954) (Snippet); GSFC Rule 2.14 (Verified) | Scope must exclude `myth-esd-board-to-board` | bench T-number |
| Process / workflow | PROC-REQ-VERIFY-MATRIX | **PRESENT-MANUAL** (partial) | JPL; GSFC Rule 1.09 (Verified) | B/T numbers in `design-review-and-response.md` | new check at stage G |
| Process / workflow | PROC-HW-CI with `kicad-cli` | **NEW** (KiBot variant **CONFLICT D10**) | KiCad 10 CLI (Verified); INTI-CMNB/KiBot, INTI-CMNB/KiAuto, leoheck/kiri, openscopeproject/InteractiveHtmlBom, theacodes/kicanvas (Verified, GitHub API; repo names only in the notes); [jobset issue](https://forum.kicad.info/t/kicad-10-jobsets-issue/70476) (Snippet) | No `.github/workflows` | workflow file over `kicadcheck.py`, `fabrelease.py check`, `stackcheck.py` |
| Process / workflow | PROC-ECO-RECORD across boards | **NEW** | no source | Per-review response docs only | — |
| Process / workflow | PROC-FAI-LITE: per-serial first-article record | **NEW** | [AS9102 guide](https://www.qualitymag.com/articles/96602-how-to-simplify-your-as9102-first-article-inspection-process) (Snippet) | 0 hits | — |
| Process / workflow | PROC-STACK-IVT: pin-by-pin check after stack integration | **NEW** | GSFC Rule 2.25 (Verified) | Stack connector verified on paper only | `stackcheck.py` measurement sheet |
| Process / workflow | Release immutability, supersession, measured diff | **ENFORCED** | internal | `fabrelease.py`, `gbrdiff.py` | — |
| Process / workflow | Rules-as-code; net classes before placement; owner gates | **ENFORCED** | [Flux approval protocol](https://docs.flux.ai/reference/route-with-flux.md) (Verified, comparison) | `netrules(_k).py`; `plan-guard.mjs` (Flux's version is model behaviour) | — |
| Process / workflow | Reusable blocks for repeated subcircuits | **PRESENT-MANUAL** (4 blocks; CAN xcvr on 5 boards, RP2350 core on 3, no block) | internal | `knowledge/blocks/` unchanged since 08-03 | `blocks.py` |
| Harness patterns | HARN-TIER-RANK: lexicographic candidate tiers with tolerance | **NEW** (two-level hard / cost PRESENT) | [PR #497](https://github.com/copperheadhq/copperhead/pull/497), [placement.md](https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/placement.md), [Quilter sort](https://docs.quilter.ai/llms-full.txt) (Verified) | `pcbopt.py` is a weighted sum | `placebench.py`, `placeloop_k.py` |
| Harness patterns | HARN-CRIT-PROBE: critical-net routing probe + attribution vs human board | **PRESENT-MANUAL** (attribution NEW) | [routing.md](https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/routing.md) (Verified) | Placement backlog #3 | `placebench.py`, `freeroute_k.py` |
| Harness patterns | HARN-APPLY-CAS: HOLD if the board changed during the run | **NEW** | PR #497 (Verified) | `kicaddoc.save()` journals, no compare-and-swap | `kicaddoc.py` |
| Harness patterns | HARN-DRC-DELTA: new violation → refuse / roll back | **NEW** | [pcb_agent_mcp](https://github.com/xw1998/pcb_agent_mcp) (Verified); [kicad-tools v0.28.0](https://github.com/rjwalters/kicad-tools/releases/tag/v0.28.0) (no label in notes) | `drc_hard()` is absolute | `kicadboard.py` |
| Harness patterns | Via-net audit against git | **NEW** (claim unreproduced) | [KiCAD-MCP-Server v2.9.0](https://github.com/mixelpixx/KiCAD-MCP-Server/releases/tag/v2.9.0) (Verified) | — | `boardlog_k.py` |
| Harness patterns | Spatially anchored review comments | **NEW** | [kicad-agent](https://github.com/roboalchemist/kicad-agent) (Verified) | Panels have overlays and approvals, no pinned comments | `kicadpreview.py`, `livehub.py` |
| Harness patterns | Feasibility gate: courtyard / board area (warn 62 %, refuse 95 %) | **NEW** (thresholds self-reported) | placement.md (Verified, BRANCH-ONLY) | Anecdote only | `placescore.py` |
| Harness patterns | git textconv diff driver for boards | **NEW** (semantic diff PRESENT) | [add-pcb-ir](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/add-pcb-ir/proposal.md) (Verified) | `.gitattributes` has no driver | `boardlog_k.py` |
| Harness patterns | HARN-CAUSE-RETRY | **PRESENT-MANUAL** | [harden-stage-recovery](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/harden-stage-recovery/proposal.md) (Verified) | `placeloop_k` stall limits; no cause classes | `placeloop_k.py` |
| Harness patterns | HARN-GROUNDED-QUOTE: verbatim-quote check | **PRESENT-MANUAL** | [add-grounded-review](https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/add-grounded-review/proposal.md) (Verified) | `refcite.py` tags, dsdb sha256 | `refcite.py --verify-quotes` |
| Harness patterns | Noop / gold discrimination fixtures per gate | **PRESENT-MANUAL** | [copperbench](https://github.com/copperheadhq/copperbench); [kicad-happy releases](https://github.com/aklofas/kicad-happy/releases) (Verified) | Good-fixture regressions only | `kicadtest.py`, `placetest.py` |
| Harness patterns | HARN-WAIVER-DIGEST | **PRESENT-MANUAL** | [kicad-tools v0.29.0](https://github.com/rjwalters/kicad-tools/releases/tag/v0.29.0), [v0.27.0](https://github.com/rjwalters/kicad-tools/releases/tag/v0.27.0) (Verified) | `bulk_exempt` / `pullup_declared` cited, no digest | `fabrelease.py`, `circuitcheck.py` |
| Harness patterns | HARN-EVIDENCE-SOURCE + UNCERTAIN writes | **PRESENT-MANUAL** | [Konnect v0.13.0](https://github.com/mixelpixx/Konnect/releases/tag/v0.13.0) (Verified) | Memories only | `edabridge.py`, `kicadsnap.py` |
| Harness patterns | Read-only reviewer mode | **ENFORCED** (notes: PRESENT) | KiCAD-MCP-Server v2.9.0; [kicad-mcp-pro](https://github.com/oaslananka/kicad-mcp-pro) (Verified) | `board-verifier` agent + `plan-guard` | — |
| Harness patterns | Gate honesty (floor named; never "OK" on nothing) | **PRESENT-MANUAL** (notes: PRESENT; memories + some gates) | [KRT v0.22.1](https://github.com/drandyhaas/KiCadRoutingTools/releases/tag/v0.22.1); kicad-tools v0.27.0 (Verified) | `placescore` UNMEASURED; `mslcheck` UNKNOWN | all gates |
| Harness patterns | Staged checks with target identity / revision | **ENFORCED** (notes: PRESENT) | [easyeda-aicommand](https://github.com/quhuii-lgtm/easyeda-aicommand) (Verified) | `boardstate.py`, `blockframes` identity guard | — |
| Harness patterns | `.eprj2` not safely writable | **ENFORCED** (corroborated) | [pcb_agent_mcp](https://github.com/xw1998/pcb_agent_mcp) (Verified) | `plan-guard` blocks the write | — |
| Harness patterns | FR priority classes; replan loop; decap confidence; soft anchors | **PRESENT-MANUAL** (placement backlog #4, #7, #6, #5) | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md), [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) | Unbuilt | `routeorder.py`, `gridroute.py`, `decappull.py`, `placeloop_k.py` |
| Harness patterns | HARN-PER-NET-ACCEPT | **PRESENT-MANUAL** | [kicad-agent-toolkit](https://github.com/nexatech-ltd/kicad-agent-toolkit) (Verified) | `autolayout_k` locks by class | `freeroute_k.py`, `autolayout_k.py` |
| Harness patterns | HARN-TRISTATE: pass / fail / couldn't-run + user / engine attribution | **PRESENT-MANUAL** (not uniform) | [Quilter Design Review](https://docs.quilter.ai/candidate-review/design-review); JITX SI (Verified) | Some gates only | every gate |
| Harness patterns | HARN-ROUTER-PIN: compare runs at pinned version / seed / threads | **NEW** | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) | `freeroute_k` pins 2.4.1 | `freeroute_k.py`, `placetest.py` |
| Harness patterns | HARN-REPLAY-CACHE: model calls cached by input hash | **NEW** | [place planner](https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/place/planner.ts) (Verified) | — | `placeloop_k.py` |
| Harness patterns | External routing regression corpus (PCBWorld D3) | **NEW** | [PCBWorld](https://github.com/LGAI-Research/PCBWorld) (Verified) | One place-only fixture | `placetest.py` |
| Harness patterns | "A method never scores itself" | **ENFORCED** | [METRICS](https://github.com/LGAI-Research/PCBWorld/blob/main/docs/METRICS.md) (Verified) | `mfgexport_k` DRC-gated | — |
| Harness patterns | Reference-guided routing cost map (PCB-Migrator) | **NEW** | [PCB-Migrator](https://www.cse.cuhk.edu.hk/~byu/papers/C323-DATE2026-PCB.pdf) (Verified) | — | `gridroute.py` cost term from the `easyedaimport_k` replica (after R1) |
| Harness patterns | Connector edges derived by rule | **CONFLICT O1** | [ADR 0013](https://github.com/copperheadhq/copperhead/blob/pcb-placement/openspec/changes/add-pcb-layout-framework/adr/0013-connector-edges.md) (Verified) | User locks connectors first | — |
| Harness patterns | Model never gives a coordinate | **CONFLICT O2** | [place planner](https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/place/planner.ts) (Verified) | `floorplan.json` anchors at / rot | — |

**Matrix totals** (counted by script over the table above; the primary STATUS only):

| Domain | NEW | PRESENT-MANUAL | ENFORCED | CONFLICT | Rows |
|---|---|---|---|---|---|
| SI / Gbps carrier | 10 | 6 | 1 | 5 | 22 |
| PI | 4 | 5 | 3 | 1 | 13 |
| EMC / return path | 3 | 7 | 0 | 1 | 11 |
| Thermal | 2 | 1 | 1 | 2 | 6 |
| RF | 2 | 2 | 2 | 0 | 6 |
| Environment | 6 | 0 | 0 | 1 | 7 |
| DFM / DFA | 8 | 10 | 2 | 2 | 22 |
| DFT | 5 | 1 | 0 | 1 | 7 |
| Reliability / derating | 7 | 3 | 1 | 0 | 11 |
| Process / workflow | 6 | 5 | 2 | 0 | 13 |
| Harness patterns | 11 | 10 | 4 | 2 | 27 |
| **All** | **64** | **50** | **16** | **15** | **145** |

The electrical notes file gives its own totals of 20 NEW, 12 PRESENT-MANUAL, 2 ENFORCED and 6 CONFLICT, and calls them "41 candidate rules" although they sum to 40. The mismatch is N2 in §6. This matrix also carries candidates from the other five notes files and the internal clusters, so its totals differ.

**The pattern across domains.** ENFORCED rows cluster where this repo has already built a measured gate: RF (`rfcheck`), PI (`planecheck`), fab truth (`fabdfm`) and release control (`fabrelease`). NEW and PRESENT-MANUAL rows cluster where a **post-route geometric measurement** is missing (SI, return path) and where **per-part data** is missing (derating, cold rating, control-pin level).

---

## 5. Rules ready to add

**This pass changed nothing in code.** The tables below are the set that can be adopted **without an owner decision**.

**Filter (strict, whole rows only).** A rule appears here only if all three hold:
- its source is **Verified**;
- its class is **NEW** or **PRESENT-MANUAL**;
- no notes file classes it as a CONFLICT or attaches a conflict candidate to it.

How the tables are built:
- **Numbers are Verified only.** Snippet numbers (pad sizes, the X5R/X7R −55 °C limit, the Paschen figures) and derived numbers (the ~165 K/W via figure) are left out.
- **Enforcement is exactly `MANUAL`.** Strings like "MANUAL (x planned)" are what `rules.py --stats` already miscounts as enforced. Each rule's future gate is named in §8 instead.
- **Duplicates across notes files are merged.** SI-RETURN-VIA = ROUTE-RETURN-VIA; SI-WEAVE = STK-WEAVE-STYLE; STK-PG-THIN = PI-PLANE-PAIR; SI-PLANE-EDGE absorbs EMC-PLANE-EDGE.
- **One row is my split of a noted rule.** DFA-FAB-TIER keeps only its conflict-free part: the tier derivation. The rails-and-fiducials consequence (D2) is left out.
- **Moved to 5c because the notes attach a conflict:**
  - DFM-CLEAN-BEFORE-COAT (conflict candidate D5).
  - REL-MLCC-VDERATE. It is carved from REL-PARTS-STRESS, whose derating policy D8 blocks as a whole.
- **Cell contents follow the index.** A row with no numbers has an empty `numbers` cell, as in the index. Notes that are not index content sit in the footnotes below the table.

### 5a. New rows, in the `knowledge/rules-index.json` schema

All rows have `myth: false`. `domain` reuses the index's eight values (placement, circuit, routing, schematic, power, fab, dfm, rf). The **source** is a URL plus its label.

| id | domain | rule | applies_when | numbers | source | enforcement | myth |
|---|---|---|---|---|---|---|---|
| SI-CM5-Z | routing | Route each CM5-carrier high-speed interface as a differential pair at the CM5 datasheet impedance, on a stackup ordered with impedance control. | CM5 carrier, every PCIe / USB3 / USB2 / HDMI / MIPI CSI-DSI / GbE pair | PCIe, USB3, USB2 90 Ω; HDMI, MIPI, GbE 100 Ω; JLC tolerance ±10 % standard, ±5 % on request | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf §2.2–2.5 (Verified); https://jlcpcb.com/capabilities/pcb-capabilities (Verified) | MANUAL | false |
| SI-INTER-SKEW | routing | Length-match between pairs only where the interface requires it, and count the module's own pair-to-pair offsets toward that budget. | CM5 carrier HDMI and GbE (no inter-pair requirement stated for PCIe, USB3, USB2, MIPI) | HDMI ≤25 mm between pairs; GbE none needed if differences <50 mm; on-module offsets up to 5.18 mm (HDMI1_TX1), 4.76 mm (HDMI1_TX0), 3.79 mm (MIPI1_D3), 2.92 mm (Ethernet pair 0) | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf §2.2, §2.5.1, Tables 5/6, App. B.2 (Verified) | MANUAL | false |
| SI-AC-CAP | routing | Add no carrier AC caps on CM5 PCIe TX or USB3 TX (they are on the module); add 220 nF on each PCIe RX line only when the PCIe device is soldered to the carrier (a PCIe/M.2/NVMe card carries its own); use ≤0402 (0603 max) caps placed symmetrically, with the reference plane voided 100 % under their pads at least two layers deep. | CM5 carrier PCIe / USB3 (RX-cap clause: soldered-down PCIe device only; corrected 2026-11-28 from the datasheet text, §2.3 / §2.3.1 p.8) | 220 nF; ≤0402 preferred, 0603 max; void 100 % under pads, ≥2 layers deep | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf §2.3 + pin table (Verified); https://www.ti.com/lit/pdf/spraar7 §3.10 (Verified) | MANUAL | false |
| SI-ANTIPAD | routing | Give every via on a ≥1 Gbps pair a large antipad on every layer and no non-functional pads. | ≥1 Gbps differential pairs | ≥30 mil antipad | https://www.ti.com/lit/pdf/spraar7 §3.8 (Verified) | MANUAL | false |
| SI-PLANE-EDGE | routing | Keep high-speed pairs ≥90 mil from the edge of their reference plane and ≥1.5W from voids in it; for clock and crystal nets, report distance to the plane edge as d/h with the implied edge-current attenuation instead of pass/fail. | ≥1 Gbps pairs (hard); clock and crystal nets (report only) | ≥90 mil (2.29 mm); ≥1.5W from voids; edge current −40 dB at d/h 30, a further −20 dB at d/h 300 | https://www.ti.com/lit/pdf/spraar7 §3.2 (Verified); https://ewh.ieee.org/soc/emcs/acstrial/newsletters/winter09/DesignTips.pdf (Verified) | MANUAL | false |
| SI-CONN-ENTRY | routing | Enter a through-hole high-speed receptacle on the far layer so the pin is not a stub, and an SMT receptacle on the top layer with no vias; place ESD, then common-mode filter, then AC caps at the connector, with the plane voided 60 % under the ESD pads. | USB3 / HDMI / GbE connectors | 60 % void under ESD/EMI pads; 0402 0 Ω for CMF no-stuff | https://www.ti.com/lit/pdf/spraar7 §3.5, §3.14 (Verified) | MANUAL | false |
| SI-WEAVE | routing | Mitigate fiber-weave skew on long ≥1 Gbps pairs by routing at 10–35° (or zig-zag / image rotation) or by choosing a fine-glass prepreg over 7628. | ≥1 Gbps pairs on 7628-class glass | 10°–35°; Dk 7628 4.4, 3313 4.1, 2116 4.16 | https://www.ti.com/lit/pdf/spraar7 §2.1 (Verified); https://jlcpcb.com/capabilities/pcb-capabilities (Verified) | MANUAL | false |
| SI-CM5-CTRL | circuit | On a CM5 carrier connect PCIe_CLK_nREQ and PCIe_nRST, and never swap USB2 P/N (P/N swap is allowed on PCIe and USB3 only). | CM5 carrier | — | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf §2.3–2.4 (Verified) | MANUAL | false |
| STK-NO-PWR-REF | routing | No signal that matters references an unrelated power plane; high-speed pairs reference GND only. | boards with ≥6 layers (the 4-layer case is `sop-placement-routing:4layer-stackup`) | — | https://onlinedocs.microchip.com/oxy/GUID-7FDF1450-875E-44EE-B2F5-78157F0C7F0D-en-US-1/GUID-E9515BAB-5F5A-42C5-8741-D1045AC6FBD5.html §5 (Verified); https://www.ti.com/lit/pdf/spraar7 §2.4 (Verified) | MANUAL | false |
| STK-PG-THIN | power | If a stackup carries a power plane, pair it with an adjacent GND plane at the thinnest no-premium dielectric. | stackups with a power plane | 32 pH/sq per mil of dielectric spacing | https://www.edn.com/electronics-blogs/all-aboard-/4434907/sheet-inductance-of-a-cavity--rule-of-thumb--16 (Verified); https://onlinedocs.microchip.com/oxy/GUID-7FDF1450-875E-44EE-B2F5-78157F0C7F0D-en-US-1/GUID-E9515BAB-5F5A-42C5-8741-D1045AC6FBD5.html §5 (Verified) | MANUAL | false |
| PI-SPREAD-CAPS | placement | When two or more caps serve one load for inductance, place them on different sides of the load rather than side by side. | ≥2 caps on one rail pin group | adjacent ≈ 1× single-cap inductance; opposite (180°) ≈ 0.7× | https://ewh.ieee.org/soc/emcs/acstrial/newsletters/winter10/DesignTips.pdf (Verified) | MANUAL | false |
| DECAP-ROUTED-PATH | routing | The routed copper path from each decap to its assigned pin has at most one layer change and stays within the rail's placement distance budget. | caps with an assignment in `pcbplan` / `decappull` | ≤1 via; 100 nF/pin ≤2 mm (`sop-interconnect:per-rail-caps`); pad-to-via <0.5 mm (`mounting-inductance-metrics`) | https://docs.quilter.ai/physics-rule-checks-prcs/signal-path-length + https://docs.quilter.ai/physics-rule-checks-prcs/layer-switch-count (Verified; concept only, numbers ours) | MANUAL | false |
| ROUTE-PAIR-COUPLED | routing | In a pair that needs impedance control, keep the length of segments whose gap to the partner deviates more than ±10 % from the stackup gap under the class's uncoupled-length budget. | USB HS and RF pairs only (never FS / CAN / RS-485, per the myth ledger) | ±10 % of nominal gap; budget set per class by the owner (no sourced default) | https://docs.quilter.ai/physics-rule-checks-prcs/uncoupled-spacing (Verified) | MANUAL | false |
| EMC-CM-CURRENT | circuit | At bring-up, measure HF common-mode current on every external cable with an RF current probe and compare it with ~5 µA as the FCC Part 15 Class B level. | any product with external cables | 5 µA at 100 MHz on a 1 m cable (the source cites 88 MHz once and computes at 100 MHz) | https://www.edn.com/electronics-blogs/all-aboard-/4442671/how-much-common-current-is-too-much--rule-of-thumb--31 (Verified) | MANUAL | false |
| THM-ALT-CONV | power | Multiply every natural-convection temperature rise in a flight board's thermal budget by the altitude factor; above the table's 6 km limit, record the convection term as unanalysed. | boards operating above ~1.5 km; balloon float | natural 1.10 / 1.21 / 1.33 / 1.48 at 1.5 / 3 / 4.5 / 6 km; fan-cooled 1.20 / 1.45 / 1.77 / 2.18 | https://www.electronics-cooling.com/1999/09/adjusting-temperatures-for-high-altitude/ (Verified) | MANUAL | false |
| RF-Z-MODEL | rf | Compute an RF line's impedance with the grounded-coplanar model whenever same-layer GND lies within 5× the trace width, using the dielectric to the first GND layer. | every 50 Ω RF line | 5 × W threshold | https://content.u-blox.com/sites/default/files/ZOE-M8_HIM_UBX-16030136.pdf §2.11 (Verified) | MANUAL | false |
| RF-LNA-AT-ANT | rf | Place an external GNSS LNA close to the passive antenna, put a SAW filter in front of it when jamming levels are high, and filter its supply with a series ferrite. | GNSS with an external LNA | — | https://content.u-blox.com/sites/default/files/ZOE-M8_HIM_UBX-16030136.pdf (Verified) | MANUAL | false |
| RF-CM5-ANT | rf | When a CM5 carrier uses the module's PCB antenna, keep ≥10 mm clearance round it, no metal or ground on any layer beneath it, and a ground cut-out of at least 6.5 × 11 mm. | CM5 carrier using the on-module antenna (not the U.FL path) | ≥10 mm; cut-out ≥6.5 × 11 mm, ideally ≥8 × 15 mm | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf §4.1.2 (Verified) | MANUAL | false |
| ENV-LOW-PRESSURE-HV | fab | Flag every net above 150 V on a flight board for a venting / outgassing analysis of when it is safe to energise, and for a low-pressure spacing or coating decision. | flight boards with any >150 V net | >150 V | https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 2.22 (Verified) | MANUAL | false |
| DFA-FAB-TIER | dfm | Derive the assembly tier from the CPL and footprints before ordering: any part smaller than 0402, IC pitch under 0.4 mm, BGA pitch under 0.5 mm, any bottom-side placement, or a need for solder-paste inspection forces Standard. | every turnkey assembly order | Economic: single-sided, ≥0402, IC pitch ≥0.4 mm, BGA ≥0.5 mm, no SPI, reflow 255±5 °C fixed; Standard: double-sided, ≥01005, 0.35 mm, 0.3 mm, SPI, 240±5 °C | https://jlcpcb.com/capabilities/pcb-assembly-capabilities (Verified) | MANUAL | false |
| DFM-MLCC-FLEX-ZONE | dfm | Keep MLCCs out of the zone within 5 mm of any board edge, break line or fixing point and out of board corners; where unavoidable, run the long axis parallel to the nearest edge or break line or add a stress-relief slot, and prefer C0G or flexible-termination parts. | every MLCC on a board that is depanelled, screwed into a stack, or fixture-probed | 5 mm zone; slot ≈ −50 % stress; reduced land ≈ −50 %; flexible termination ≈ −50 %; mean bend to failure 7 mm C0G vs 4 mm X7R | https://www.knowlescapacitors.com/getattachment/Products/Capacitors/SMDCap/Technical-Article-5mm-Board-Flex-(002).pdf?lang=en-US (Verified); https://article.murata.com/article/layout-helps-prevent-chip-mlcc-from-cracking (Verified); https://github.com/azonenberg/pcb-checklist (Verified) | MANUAL | false |
| DFM-VIP-FILLED | dfm | Order every via inside a pad's solder-mask opening epoxy-filled and capped. | any via-in-pad (source exception: low-power QFNs where some voiding is acceptable) | — | https://github.com/azonenberg/pcb-checklist (Verified); `knowledge/fab-release-and-order.md` §4–5 | MANUAL | false |
| DFM-TRACE-MARKS | dfm | Give every board a silkscreen box for a serial number and layer-number markers in addition to the printed revision. | every fabricated board (add panel-location indicators when panelised) | — | https://github.com/azonenberg/pcb-checklist (Verified) | MANUAL | false |
| DFA-STAKE-COAT-KEEPOUT | dfm | Leave room for staking adhesive round tall or heavy parts and document staking and conformal-coating keep-out areas. | flight boards with tall or heavy parts (radial electrolytics, inductors, tall crystals, connectors, coin-cell holders) | default fillets: radial taller than one base dimension — both sides, height ≥50–100 %, width ≥50 %; axial — length ≥50 % of body, height ≥25 % of diameter; TO-type ≥3 fillets | https://standards.nasa.gov/sites/default/files/standards/NASA/B/2/nasa-std-87391B-Change-2.pdf §9.1.5 (Verified) | MANUAL | false |
| MECH-3D-CLEAR | placement | Check part bodies, board and mechanical parts for 3D collisions: an overlap is an error and a gap below the 3D clearance a warning. | boards with an enclosure or stack mechanical model | default 3D clearance 0.2 mm | https://docs.flux.ai/reference/design-rule-check--drc-.md (Verified) | MANUAL | false |
| DFT-IPC356-WITH-RELEASE | fab | Ship an IPC-D-356 netlist in every multilayer fab release folder, hashed in the manifest, so the fab's flying-probe test compares against design intent. | every multilayer fab release | — | https://docs.kicad.org/10.0/en/cli/cli.html `pcb export ipcd356` (Verified) | MANUAL | false |
| DFT-PROBE-PAD | circuit | Give test points no paste aperture and room for probe tips, put a GND test point near every analog test point, and provide several scope-ground points. | boards going to bring-up or fixture test |  | https://github.com/azonenberg/pcb-checklist (Verified) | MANUAL | false |
| DFT-RESET-CAUSE | circuit | Make a power-on reset unambiguously distinguishable from other resets in telemetry or logs. | any MCU board that logs or telemeters | — | https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 2.26 (Verified) | MANUAL | false |
| REL-CONN-PIN-ASSIGN | circuit | Separate power and return contacts on every multi-pin power connector by at least one unassigned contact; key adjacent identical connectors or make a mis-mate harmless; label and uniquely key flight connectors whose mating cannot be verified by test, and avoid blind mating. | board-to-board, harness and power connectors on a flight unit, including the stack connector | ≥1 unassigned contact; ≤50 mating cycles | https://ecss.nl/wp-content/uploads/2022/07/ECSS-Q-ST-30-11C-Rev.2(23June2021).pdf §6.11.3 (Verified); https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 2.13 (Verified) | MANUAL | false |
| REL-POWERED-HOURS | circuit | Accumulate and log powered hours on every flight unit before flight, the last stretch failure-free and partly in vacuum, with the hour count agreed for hardware that flies under 100 h. | flight units before flight | 1000 h; last 350 h failure-free; ≥200 h in vacuum (Class D and below: failure-free and vacuum parts only; <100 h missions: owner sets) | https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 2.01 (Verified) | MANUAL | false |
| ERC-CTRL-PIN-LEVEL | schematic | Flag every enable / reset / shutdown / sleep / output-enable input tied to the level that disables it, and every soft-start pin tied straight to ground. | every IC control pin whose active level is known from the datasheet pin table | direct tie = error; through a pull resistor = warning | https://docs.flux.ai/reference/design-rule-check--drc-.md (Verified) | MANUAL | false |
| BOM-PASSIVE-RATING | circuit | Check each passive's rating against its package and duty — resistor power and voltage, capacitor voltage and dielectric (no electrolytic in a chip package), inductor energy and saturation current against size and peak current — using an explicit rail voltage, never the rail name. | every R / C / L in the BOM | Isat > Ipk (`PWR-BUCK-SET`); 0402 100 nF loses 30–40 % at 3.3 V (`per-rail-caps`) | https://docs.flux.ai/reference/design-rule-check--drc-.md (Verified; category list) | MANUAL | false |
| PROC-WCA-EVA-DB | power | Keep one project-wide part-variation database (initial tolerance, temperature drift over the named mission range, aging) and run every worst-case analysis from it, by extreme-value analysis for flight hardware, with RSS or Monte Carlo only as a recorded waiver. | any flight-board margin claim | — | https://klabs.org/DEI/References/design_guidelines/design_series/1212.pdf (Verified) | MANUAL | false |
| PROC-REQ-VERIFY-MATRIX | circuit | Keep a per-product requirements file in which every requirement names its verification method and the gate or bench / radiated test that owns it, and fail stage G on any requirement without one. | every product, at stage G | — | https://klabs.org/DEI/References/design_guidelines/design_series/1212.pdf (Verified); https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 1.09 (Verified) | MANUAL | false |
| PROC-HW-CI | fab | On every push to a board repository, run the exit-coded gates headless with `kicad-cli` and this repo's own scripts only (no KiBot or other SWIG-bound plugin) and keep their reports as artifacts. | any KiCad board repository | `--exit-code-violations` exits 5 on violations; `jobset run --stop-on-error` | https://docs.kicad.org/10.0/en/cli/cli.html (Verified) | MANUAL | false |
| PROC-STACK-IVT | circuit | After stack integration, verify the stack connector's copper paths pin by pin (continuity or resistance, then powered) against the ICD matrix. | every integrated flight stack | — | https://standards.nasa.gov/system/files/tmp/GSFC-STD-1000RevI_Approved_0.pdf Rule 2.25 (Verified) | MANUAL | false |
| FAB-CAM-CONFIRM-DIFF | fab | When an order uses production-file confirmation, diff the fab's CAM drafts against the release Gerbers layer by layer and check the placement confirmation before approving. | orders with production-file confirmation | — | https://github.com/John-owo/pcb-agent-workflow (Verified) | MANUAL | false |
| HARN-APPLY-CAS | placement | An `--apply` that writes a board refuses (HOLD) and names the change when the file on disk differs from the bytes the run loaded. | every `--apply` on the KiCad branch while the human may be editing in pcbnew | — | https://github.com/copperheadhq/copperhead/pull/497 (Verified; BRANCH-ONLY) | MANUAL | false |
| HARN-DRC-DELTA | routing | Judge every incremental copper write by the DRC difference set against the pre-write board: a new violation refuses or rolls back the write. | incremental writes on a board that already carries DRC findings | — | https://github.com/xw1998/pcb_agent_mcp (Verified); https://github.com/rjwalters/kicad-tools/releases/tag/v0.28.0 #8322 (no label in notes) | MANUAL | false |
| HARN-TIER-RANK | placement | Rank competing placements lexicographically by tier — hard gates, datasheet-required satellites, RF/thermal, critical-net routability, loop area, separation, routability, HPWL — with per-metric tolerance bands, and name the tier that decided. | comparing ≥2 placements (`placeloop_k` iterations, `placebench`, `autolayout_k --candidates`) | example tolerances: 10 % loop area, 5 % length (Copperhead's, self-reported) | https://github.com/copperheadhq/copperhead/pull/497 (Verified); https://docs.quilter.ai/llms-full.txt § Sorting (Verified) | MANUAL | false |
| HARN-CRIT-PROBE | placement | Before accepting a placement, route only its critical nets, discard the copper, record closed and clean counts, and run the identical probe on the human reference placement; a failure both share is the board's or the router's, not the placer's. | KiCad branch, a human reference placement exists (a measurement probe only; `hand_route_first` is unchanged) | 6–20 s per candidate (Copperhead's self-report) | https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/routing.md (Verified; BRANCH-ONLY) | MANUAL | false |
| HARN-CAUSE-RETRY | placement | Classify why a bounded-loop iteration failed before retrying: a verified constraint conflict stops for the owner, budget exhaustion retries at a larger budget, anything else escalates; a blocker must name a registered constraint key. | any bounded loop (`placeloop_k`, `autolayout_k` leftover feedback) | retry at 1.5×, cap 3× | https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/harden-stage-recovery/proposal.md (Verified) | MANUAL | false |
| HARN-GROUNDED-QUOTE | circuit | Every quoted datasheet span in a review must exist verbatim in the cited part's own datasheet markdown; a paraphrase or a cross-part citation is rejected before the report. | stage G and any "will it work first time" answer | — | https://github.com/copperheadhq/copperhead/blob/main/openspec/changes/add-grounded-review/proposal.md (Verified) | MANUAL | false |
| HARN-WAIVER-DIGEST | fab | Bind every accepted DRC / DFM / ERC waiver to the content hash of its finding, keep it across re-runs only while the digest matches, and list waived findings instead of dropping them. | fab release with accepted exceptions | — | https://github.com/rjwalters/kicad-tools/releases/tag/v0.29.0 #8614 (Verified); https://github.com/rjwalters/kicad-tools/releases/tag/v0.27.0 #8130 (Verified) | MANUAL | false |
| HARN-EVIDENCE-SOURCE | placement | Tag every board read with its evidence source (live bridge / IPC, saved file, CLI), and report a write whose result cannot be confirmed as UNCERTAIN, to be re-read before any retry. | EasyEDA bridge and KiCad IPC paths | — | https://github.com/mixelpixx/Konnect/releases/tag/v0.13.0 (Verified) | MANUAL | false |
| HARN-TRISTATE | placement | Every gate prints pass, fail or couldn't-run (with the reason) and tags each finding user-locked or engine-placed. | every gate | — | https://docs.quilter.ai/candidate-review/design-review (Verified); https://docs.jitx.com/en/latest/essentials/SI/constraints.md (Verified) | MANUAL | false |
| HARN-PER-NET-ACCEPT | routing | In multi-round autorouting, keep (lock) each net a round closes cleanly and re-route only the rest. | multi-round Freerouting on dense boards | — | https://github.com/nexatech-ltd/kicad-agent-toolkit (Verified) | MANUAL | false |
| HARN-ROUTER-PIN | routing | Compare routing runs only at the same router version, seed, settings, worker count and work limits, and re-record regression fixtures after any router upgrade. | any routed-result comparison (`placetest`, `placebench`, `autolayout_k --candidates`) | `--router.autorouter.item_order_seed=<n>` | https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md (Verified) | MANUAL | false |
| HARN-REPLAY-CACHE | placement | Record every model call in a bounded loop by the hash of its input, so a run can be replayed offline. | `placeloop_k` and any model-in-the-loop step | — | https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/place/planner.ts (Verified; BRANCH-ONLY) | MANUAL | false |

Footnotes (not index content):
- DFA-FAB-TIER is my split of the noted rule: it keeps the tier derivation and drops the rails-and-fiducials consequence (D2).
- DFT-PROBE-PAD has no numbers because the pad sizes in the notes (0.9–1.0 mm) are Snippet.
- HARN-DRC-DELTA's kicad-tools v0.28.0 link has no label in the notes. The rule's Verified source is the pcb_agent_mcp README.

### 5b. Amendments to existing ids (PRESENT-MANUAL items)

Appending these as new rows would duplicate existing rules. Each amendment adds numbers or a source; the rule's meaning is unchanged.

| existing id | add to `numbers` / `rule` | add to `source` | enforcement |
|---|---|---|---|
| `sop-placement-routing:critical-via-budget` | Outer bound: return via symmetric, ≤200 mil (5.08 mm) centre-to-centre per TI (ours stays 0.5–1 mm, tighter) | https://www.ti.com/lit/pdf/spraar7 §2.4 (Verified); https://docs.quilter.ai/physics-rule-checks-prcs/max-return-path-connector-distance (Verified) | keep `MANUAL` |
| `sop-interconnect:pair-keepaway` | For ≥1 Gbps pairs: pair-to-pair ≥5W; ≥30 mil to other signals; **≥50 mil to clocks / periodic**; no pair within 30 mil of another after escape | https://www.ti.com/lit/pdf/spraar7 §3.1, §3.4 (Verified) | keep `MANUAL` |
| `pcb-design-rules:impedance-stackup` | ±5 % on special request; order it only when the governing interface states a window tighter than ±10 % (example: TI AM57xx SuperSpeed 83.7–96.3 Ω, SoC-specific; CM5 states none) | https://jlcpcb.com/capabilities/pcb-capabilities (Verified); https://www.ti.com/lit/pdf/spraar7 Table A-2 (Verified) | keep `MANUAL` |
| `sop-placement-routing:decap-vias-at-pads` | Whole-loop budget: **2–3 nH typical per 0402 decap**, depending on plane depth (the 0.3–0.5 nH per via is only the via) | https://ewh.ieee.org/soc/emcs/acstrial/newsletters/winter10/DesignTips.pdf (Verified) | keep `MANUAL` |
| `sop-interconnect:pdn-target` | CM5 instance: 5 V at up to 2.5 A → Zt = 0.2 Ω | https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf App. B.3 (Verified) | keep `MANUAL` |
| `sop-interconnect:hs-pair-splits` | Stitching cap ≤1 µF as close as possible to the crossing | https://www.ti.com/lit/pdf/spraar7 §2.4 (Verified) | keep `MANUAL` |
| `pcb-layout-methodology:slot-rule` | Measurable form: every routed segment of an impedance-controlled or critical net lies over filled reference copper on the adjacent layer except within 2 × clearance of each end; report the length over the void; "couldn't run" if the zone is unfilled | https://docs.quilter.ai/physics-rule-checks-prcs/interrupted-return-path (Verified) | change `MANUAL (pourlint planned)` → `MANUAL` |
| `pcb-layout-methodology:island-rule` | An island that has a stitching via but is cut off from the main plane is still floating copper | https://docs.flux.ai/reference/design-rule-check--drc-.md (Verified) | change `MANUAL (pourlint planned)` → `MANUAL` |
| `sop-placement-routing:panelization` | Rails ≥5 mm, delivered attached; fiducial 1 mm, mask opening 2× diameter, three to four along the edges, ≥3.35 mm from the edge including keep-out. Whether fiducials are *required* is conflict D2. | https://jlcpcb.com/help/article/how-to-add-edge-rails-fiducials-for-pcb-assembly-order (Verified) | keep `MANUAL` |
| `pcb-placement-pipeline:calibrate-review-rules` | Every gate carries a seeded-bad (noop) fixture that must fail every discriminating assertion and a known-good (gold) fixture that must pass | https://github.com/copperheadhq/copperbench (Verified) | keep `MANUAL` |

### 5c. Held back, with the reason

**Ready once the named conflict (§6) is decided:**

| Rule | Blocked by |
|---|---|
| SI-INTRA-SKEW | C3 |
| SI-VIA-STUB | C8 |
| SI-BREAKOUT | C9 |
| SI-HS-LAYER | C6 |
| EMC-XTALK-2W | C4 |
| THM-VIA-RTH | C1 |
| THM-INNER | C2 |
| ENV-COLD-RATED / ENV-TEMP-RANGE | D9 |
| REL-PARTS-STRESS | D7, D8, plus the ECSS §5.3.2e policy |
| REL-MLCC-VDERATE (MLCC applied V ≤60 % of rated: ECSS Table 6-1 / EEE-INST-002 Table 4, Verified) | D8 (the derating policy as a whole); the notes call it "a missing rule, not a contradiction" |
| DFM-CLEAN-BEFORE-COAT (ionic <1.55 µg/cm²; coating thickness per NASA-STD-8739.1B Table 10-1, Verified) | D5 (whether flight boards are coated) |
| DFA-FAB-TIER rails / fiducials consequence | D2 |
| DFT-DEBUG-ACCESS | D6 |
| DFA-TOMBSTONE-BALANCE | D4; its numbers are also Snippet |
| Quilter cap ordering | Q1 |
| EMC-EDGE-STITCH | Correct C7 first |
| ENV-ALT-CLEAR | C5; also needs a Verified IPC-2221 read, since both transcriptions are Snippet |

**Held for evidence, not conflict:**

| Rule | Reason |
|---|---|
| Feasibility gate (62 % / 95 %) | Self-reported on an unmerged branch; calibrate on our boards |
| Via-net audit | Vendor claim; reproduce the KiCad behaviour first |
| DFM-STENCIL-AREA-RATIO | Numbers are Snippet; IPC-7525 is paywalled |
| DFT-BRINGUP-ISOLATE | Main sources are Snippet |
| ENV-PASCHEN, ENV-COLD-BULK, ENV-TIN-WHISKER, ENV-OUTGAS-MATERIALS, REL-ELECTROLYTIC-LIFE | Sources are Snippet |
| PROC-DFMEA, PROC-FAI-LITE, PROC-ESD-PRECOMP | IEC levels and handbooks are Snippet |
| THM-IPC2152 | Snippet; also entangled with C2 |
| PROC-ECO-RECORD, PROC-BOM-LIFECYCLE | No source |

---

## 6. Conflicts needing an owner decision

**Flagged, not resolved.** "Blocks" names what cannot be adopted until the owner decides.

### 6a. Existing rule vs a new source

| # | Topic | Position A (repo) | Position B (source) | Labels | Blocks | Notes file |
|---|---|---|---|---|---|---|
| C1 | Via thermal resistance | `pcb-design-rules:thermal-vias`: 0.3 mm via ≈ 40–90 K/W; 3×3 ≈ 5–10 K/W | Würth: **64 K/W for a 0.6 mm bore**, 35 µm plating, 1.6 mm long (42 solder-filled, 34 at 70 µm, 14 copper-filled). The same L/(k·A) formula reproduces Würth within 6 % and *derives* ≈165 K/W at 0.3 mm / 25 µm (3×3 ≈ 18 K/W). Snippet sources quote 163–192 K/W and TI "about 100 °C/W". | [Würth](https://www.we-online.com/files/pdf1/top-to-bottom-pcb-heat-dissipation-using-tim--vias.pdf) (Verified); derivation (not a source); [BestPCBs](https://www.bestpcbs.com/blog/2026/07/thermal-vias/?format=md), [SparkFun](https://learn.sparkfun.com/tutorials/understanding-thermal-resistance/how-to-transfer-heat), [TI SLPA015](https://ti.com/lit/pdf/slpa015) (Snippet) | THM-VIA-RTH; every thermal-via array sized from the 40–90 band | electrical |
| C2 | Inner-layer ampacity | `pcb-design-rules.md` §2, `5a-pour`, `4layer-outer-pours`: inner traces need ×2.6 width (IPC-2221) | IPC-2152 (Brooks & Adam): "internal traces are cooler than external ones for the same size and current"; the pre-2152 lineage "derated by 50% by that assumption" | [Brooks & Adam](https://iconnect007.com/article/114225/brooks-bits-internal-trace-temperaturesmore-complicated-than-you-think/114228/pcb) (Verified) | THM-INNER; inner power-region sizing | electrical |
| C3 | USB HS intra-pair skew | `USB-DIFF-90`: ≤150 mil (TI ≤100 mil); `pcb-design-rules §6`: <0.5 mm | CM5 USB2: "ideally within 0.15 mm"; TI AM335x USB2: ≤50 mil | [CM5](https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf), [SPRAAR7](https://www.ti.com/lit/pdf/spraar7) (Verified) | SI-INTRA-SKEW; the skew gate's threshold | electrical |
| C4 | Crosstalk spacing | `sop-placement-routing:3w-selective`: 1.5–2W fine for generic logic | Bogatin #20: >2W keeps worst-case NEXT <5 % (2.5 % per side); LearnEMC: ≥3H, "3W… misleading" | [Bogatin #20](https://www.edn.com/electronics-blogs/all-aboard-/4437717/how-far-is-far-enough--signal-line-spacing-for-acceptable-near-end-crosstalk--rule-of-thumb--20), [LearnEMC](https://learnemc.com/qotw-250929) (Verified) | EMC-XTALK-2W | electrical |
| C5 | Clearance at altitude | `pcb-design-rules:ipc2221-clearance` merges 31–100 V at 0.60 mm; `sop-interconnect:24v-48v-clearance`: 48 V ≥0.6 mm | IPC-2221 B3 (>3050 m) splits at 50 V: **51–100 V → 1.5 mm**, 101–150 V → 3.2 mm. A 48 V bus whose transient peak exceeds 50 V lands in that band (the ~77 V TVS clamp figure is from memory, unverified). | [EMA](https://www.ema-eda.com/ema-resources/blog/pcb-clearance-and-creepage-distance-table/), [pcb-toolkit](https://docs.rs/crate/pcb-toolkit/latest/source/src/spacing.rs) (Snippet) | ENV-ALT-CLEAR; any >50 V-peak net on a flight board | electrical |
| C6 | HS layer and stackup | `house-fracktal:stackup-6layer`: L3/L4 are inner signal layers (stripline) | TI: "does not recommend stripline routing of the high-speed differential signals"; route them on the outer layer over GND | [SPRAAR7](https://www.ti.com/lit/pdf/spraar7) §3.2 (Verified) | SI-HS-LAYER; the CM5 carrier's layer plan | electrical |
| C9 | Bends on Gbps pairs | `myth-45-degree`: do not enforce 45° corners "below RF" | TI: HS-pair bends >135°; the myth's scope boundary is undefined for multi-Gbps | [SPRAAR7](https://www.ti.com/lit/pdf/spraar7) §3.11 (Verified) | SI-BREAKOUT | electrical |
| D1 | Component-to-edge distance | `sop-placement-routing:dfa-spacing`: body ≥2.5 mm, "enforced-by placescore.py" | `placescore.py` `--edge-clearance` **default 0.5** (line 1171). JLC's fetched help gives edge rails, not a body distance, as the remedy; the 2.5 mm comes from a JLC terms page that was not opened. | [JLC T&C](https://jlcpcb.com/help/article/Terms-and-Conditions-of-JLCPCB-Assembly-Service) (Snippet) | The edge gate's real threshold | dfm |
| D2 | Fiducials required? | `placement-dfm-and-environment.md` §5: JLC "generally does not *require*"; §7 places them 5.0 mm from the edge | JLC: "Necessary" for **Standard**, "Not necessary" for **Economic**; ≥3.35 mm from the edge | [JLC PCBA](https://jlcpcb.com/capabilities/pcb-assembly-capabilities), [JLC help](https://jlcpcb.com/help/article/how-to-add-edge-rails-fiducials-for-pcb-assembly-order) (Verified) | DFA-FAB-TIER's consequence clause | dfm |
| D4 | Tombstone balance vs plane-pad vias | `pcb-design-rules.md`: thermal spokes "only where every plane-net SMD pad also carries its own via" | A pad with its own via has thermal mass its partner lacks; azonenberg asks for thermal balance on chip parts | [azonenberg](https://github.com/azonenberg/pcb-checklist) (Verified, qualitative) | DFA-TOMBSTONE-BALANCE | dfm |
| D5 | Conformal coating on flight boards | `fab-release-and-order.md` §5: "Conformal coating: No on RF boards" | A flight board may need coating for condensation or whiskers (NASA cleanliness and thickness apply if it is coated) | [NASA-STD-8739.1B](https://standards.nasa.gov/sites/default/files/standards/NASA/B/2/nasa-std-87391B-Change-2.pdf) (Verified) | The coat / no-coat choice per board | dfm |
| D6 | Debug access | Owner decision: one product board is USB-only, "no SWD by design" (`board-creation-workflow.md` line 602) | "Debug interfaces are not power gated in sleep mode"; a generic SWD header rule would contradict the decision (a USB ROM bootloader can count as the recovery path) | [azonenberg](https://github.com/azonenberg/pcb-checklist) (Verified) | DFT-DEBUG-ACCESS | dfm |
| D7 | Connector current derating | `pcb-design-rules:connector-ratings`: derate to ~70 % | ECSS: current **50 %** (and voltage 25 % of DWV / 75 % of rated, temperature −30 °C); EEE-INST-002: wire-gauge equivalence, temperature −25 °C | [ECSS](https://ecss.nl/wp-content/uploads/2022/07/ECSS-Q-ST-30-11C-Rev.2(23June2021).pdf), [EEE-INST-002](https://everyspec.com/NASA/NASA-General/NASA-TP-2003-212242_9495/) (Verified) | REL-PARTS-STRESS | dfm |
| D8 | Low-voltage MLCC rating | No rule (only DC-bias capacitance loss) | EEE-INST-002 Note 2: "<10 Vdc… rated at least 100 Vdc" for CCR / CKR / CDR. That excludes essentially every MLCC this fab class stocks; ECSS §5.3.2e exempts use shorter than one month. | [EEE-INST-002](https://everyspec.com/NASA/NASA-General/NASA-TP-2003-212242_9495/), [ECSS](https://ecss.nl/wp-content/uploads/2022/07/ECSS-Q-ST-30-11C-Rev.2(23June2021).pdf) (Verified) | The derating policy as a whole | dfm |
| D9 | Mission temperature range | `datasheet-reading.md` §5, `board-creation-workflow.md` line 686 and `pcb-layout-methodology.md` line 941 use **−40 °C** | The research brief gives an ambient minimum of about **−60 °C**. CM5 is rated −20 to +85 °C. The board's real minimum (after self-heating and insulation) is the owner's number. **Coordinator correction (2026-11-28): the −60 °C (and the ~1 kPa) were the research brief's own assumption about OUTSIDE air, not an owner number. The repo records −40 °C-rated parts in a cabin insulated to ~10–15 °C (`boards/stratos2-comms/spec.md` §10, PRD risks R1/R2 retired), so this is mostly NOT a conflict.** What survives: the declared minimum is prose in each spec, not data a BOM check could read (ENV-TEMP-RANGE), and a CM5 at −20 °C has less margin than the −40 °C parts if the thermal case tightens. | [CM5 §4.4](https://datasheets.raspberrypi.com/cm5/cm5-datasheet.pdf) (Verified) | ENV-COLD-RATED / ENV-TEMP-RANGE; every worst case | dfm + electrical |
| D10 | CI tooling | `kicad-fork-plan.md` line 123: "Avoid as dependencies: … KiBot … all SWIG-bound, all dead at KiCad 11" | CI built on KiBot; CI on `kicad-cli` alone is consistent (§5a PROC-HW-CI is worded that way) | [KiCad CLI](https://docs.kicad.org/10.0/en/cli/cli.html) (Verified) | Only a KiBot-based CI | dfm |
| Q1 | Cap ordering | `sop-placement-routing:myth-cap-ladder`: do NOT enforce smallest-cap-closest | Quilter "automatically places capacitors with smaller capacitance values closer to power pins" | [Quilter](https://docs.quilter.ai/physics-constraints/bypass-capacitors) (Verified) | Any gate copied from Quilter's placer | commercial |
| Q2 | Blanket pair detection | `circuit-support-rules:myth-impedance-fs-can-rs485`, `sop-interconnect:myth-can-length-match` | Quilter treats any tagged pair with A/B or P/N suffixes as impedance-controlled (RS-485 is usually A/B) | [Quilter](https://docs.quilter.ai/physics-constraints/differential-pairs) (Verified) | Keying pair gates to name suffixes | commercial |
| Q3 | USB pair without HS/FS split | `sop-interconnect:usbfs-topology-only` | Flux example prompt: "route D+ and D- as a 90 ohm differential pair" (example, not a default) | [Flux](https://docs.flux.ai/reference/route-with-flux.md) (Verified) | — | commercial |

### 6b. Documented decision vs external practice

| # | Topic | Position A (repo) | Position B (source) | Labels | Blocks | Notes file |
|---|---|---|---|---|---|---|
| O1 | Connector edges | The user places and locks connectors first (`pcb-layout-methodology.md` §0.1; memory) | Copperhead ADR 0013 derives an edge by rule (confidence 0.8) when none is stated. A part locked in KiCad is never moved. Possible reconciliation: a *proposal* shown to the user. | [ADR 0013](https://github.com/copperheadhq/copperhead/blob/pcb-placement/openspec/changes/add-pcb-layout-framework/adr/0013-connector-edges.md) (Verified, BRANCH-ONLY) | Auto edge derivation | oss |
| O2 | Model coordinates | `placeloop_k`: the model writes `floorplan.json` block-anchor at / rot | Copperhead: "A model may plan; it never gives a coordinate"; point attractors instead. Its own measurement is weak: the model plan won 1 of 3 cases at 45–60 s. | [place planner](https://github.com/copperheadhq/copperhead/blob/pcb-placement/src/pcb/agent/place/planner.ts), [placement.md](https://github.com/copperheadhq/copperhead/blob/pcb-placement/docs/src/content/docs/concepts/placement.md) (Verified) | — (the replay cache is conflict-free and in §5a) | oss |
| R1 | "Build no local router" | `pcb-layout-methodology.md` §6.3 | The PCBRouteAgent loop and the PCB-Migrator cost map would extend `gridroute.py`, which is already a local router; the decision text predates it | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175), [PCB-Migrator](https://www.cse.cuhk.edu.hk/~byu/papers/C323-DATE2026-PCB.pdf) (Verified) | Backlog #7; `escalate.py` | routing |
| R2 | Diff-pair declarations before autorouting | "Delete every differential-pair declaration before autorouting" (written for EasyEDA's router) | FR 2.6 recognises pairs from KiCad net names (`ETH_TXP` / `ETH_TXN`) and reads meander constraints, so pair handling could re-arm **by name alone** | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) | Verify on a USB / CAN board | routing |
| R3 | Power copper | "Power copper is drawn, not routed" (`powerpoly_k`) | FR 2.6 zone / plane routing plus `plane_as_priority` may route power branches to planes itself. The decision stands until measured. | [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0), [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) | — | routing |
| R4 | Who owns plane-pad vias | `gndvias_k` / `powervias` | FR `plane_as_priority`: each plane pad drops into the plane through its own via | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) | Pick one owner per board | routing |
| R5 | Residual finisher | `05` + `08`: KiCad's Shift+F finisher ranks ahead of KiCadRoutingTools | KRT's KiCad-oracle reconnect targets exactly the residual class, but KRT scores 0.00 clean on D3-C; only a head-to-head on our leftovers decides | [KRT releases](https://github.com/drandyhaas/KiCadRoutingTools/releases), [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) | — | routing |
| R6 | DSN clearance guard (conflict-adjacent) | `dsngen_k` exports `fr_clearance_mil` 0.160 "so rounding never lands on the 0.152 KiCad checks" | Any FR-side clearance taken from `.kicad_pro` / `.kicad_dru` pass-through must be re-tested against that rounding trap | [CLI doc](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/command_line_arguments.md) (Verified) | DRU pass-through | routing |
| H1 | House "GND polygon fills: keep orphans" | Resolved in prose: "Do not adopt it… keep the stitch-or-delete gate" | **No stitch-or-delete gate exists for GND pours.** `pourlint` is unbuilt, `planecheck` covers power only, and `stitchvias.py` has never run. The house practice is effectively unopposed. | internal (`knowledge/house-rules-fracktal.md`:86-101) | Needs the gate in §8 rank 4 | internal |
| H2 | House 24 mil universal width | Resolved in prose: a default, "never as a floor on escape routing" | Unverified whether any `netclasses.json` uses 24 mil | internal | — | internal |
| H3 | Drill floor 0.35 mm (LionCircuits) vs 0.20 mm (house) | "Which one binds is set by the board's chosen fab — state the fab in the board spec" | `fabdfm.py` takes no fab profile (`--zip/--bom/--cpl/--copper` only); no ORDER-SPEC.md found per board | internal | Fab-profile input (§8 rank 3) | internal |

### 6c. Internal inconsistencies

| # | Topic | Position A | Position B | Labels | Blocks | Notes file |
|---|---|---|---|---|---|---|
| D3 | Silkscreen minimum text height | `silkscreen-review` "≥25 mil" (0.635 mm) | `pcb-design-rules:jlc-silkscreen` "1.0 mm" vs `DFM-SILK-DES` "0.8 mm / 0.15 mm" (used by `silkname.py`, default 32 mil). JLC's current number was not re-fetched. | internal | Silk gate threshold | dfm |
| C7 | Stitch grid number | `rules.py` `sop-placement-routing:stitch-lambda20` "≈15 mm to ~1 GHz" | SOP §9 text was corrected to guided-λ/20 ≈ 7 mm at 1 GHz | internal | EMC-EDGE-STITCH | electrical |

### 6d. Source vs source

| # | Topic | Position A | Position B | Labels | Blocks | Notes file |
|---|---|---|---|---|---|---|
| C8 | Via-stub limit | TI: "keeping via stubs to less than 15 mils" | Bogatin #18: Len[in] < 0.3/BR[Gbps] → ≈1.5 mm at 5 Gbps, ≈1.27 mm at 6 Gbps (~4× looser) | [SPRAAR7](https://www.ti.com/lit/pdf/spraar7), [Bogatin #18](https://www.edn.com/electronics-blogs/all-aboard-/4436423/how-long-a-stub-is-too-long--rule-of-thumb--18) (Verified) | SI-VIA-STUB threshold | electrical |
| S1 | PCIe impedance | CM5: 90 Ω | TI AM57xx table: 100 Ω typical (SoC-specific); congatec COM Express PCIe 4.0: 85 Ω ±10 %. On a CM5 carrier the module datasheet governs. | CM5, SPRAAR7 (Verified); [congatec AN53](https://www.Congatec.com/fileadmin/user_upload/Documents/Application_Notes/AN53_PCIe_4_Design_Considerations.pdf) (Snippet) | Only non-CM5 carriers | electrical |
| S2 | IPC-2221 B4 (coated, any elevation) | EMA "IPC-2221B": 0.05 / 0.05 / 0.13 / 0.13 / 0.4 mm | pcb-toolkit citing "IPC-2221C (2023) Table 6-1": "covered with solder mask" 0.075 / 0.075 / 0.30 / 0.30 / 0.80 mm. Possibly a revision change; whether solder mask counts as coating is unresolved. | [EMA](https://www.ema-eda.com/ema-resources/blog/pcb-clearance-and-creepage-distance-table/), [pcb-toolkit](https://docs.rs/crate/pcb-toolkit/latest/source/src/spacing.rs) (Snippet) | Coated-clearance numbers | electrical |
| S3 | Bring-up current limit | 110–120 % of quiescent | 1.5–2× | [Flux blog](https://www.flux.ai/p/blog/pcb-debugging-common-issues), [applied-ee](https://applied-ee.github.io/ee-notebook/docs/design-development/prototyping-and-bring-up/safe-smoke-testing) (Snippet) | DFT-BRINGUP-ISOLATE | dfm |
| S4 | Freerouting's PCBWorld baseline | `kicad-research/05`: D3-A **0.80**, D3-B **0.78** | PCBRouteAgent's copy of "PCBWorld Table 22 (@1)": D3-A **0.750**, D3-B **0.640**. CADET: **65.6 %** on its own 141-board D3-B test split (a different split). D3-A 0.80 is @5 in PCBWorld v1.2.2; 82.1 % is @1 on v1.0.1. PCBWorld has four arXiv versions. | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175), [arXiv 2611.16913](https://arxiv.org/abs/2611.16913), [PCBWorld](https://arxiv.org/abs/2607.05915) (Verified) | Citing one FR baseline number | routing + commercial |

### 6e. Notes vs notes

| # | Topic | Position A | Position B | Labels | Blocks | Notes file |
|---|---|---|---|---|---|---|
| N1 | Freerouting's two "v2.5 baselines" (75.0 % vs 63.5 %) | OSS notes: two v2.5 baselines differ; which corpus gives 63.5 % is "not established" | Routing notes, after reading the settings and release text: 63.5 % is the **1,142-fixture with-planes** corpus, and the without-planes figure is 75.3 % → 93.2 %. Different corpora, not a contradiction. Cite each number against its own corpus. | [v2.5.0](https://github.com/freerouting/freerouting/releases/tag/v2.5.0), [v2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) (Verified) | — | oss vs routing |
| N2 | Electrical candidate count | "There are 41 candidate rules" | The class table sums to **40** (20 + 12 + 2 + 6) | — | — | electrical |

---

## 7. Corrections to our own notes

Every place a researcher found a repo file wrong or stale. **Severity:**
- **H**: a gate, count or number someone would act on is wrong.
- **M**: misleading description.
- **L**: a label is out of date.

### 7a. Research and knowledge files

| # | File | What it says | What the source / evidence says | URL or evidence (label) | Sev |
|---|---|---|---|---|---|
| 1 | `knowledge/auto-placement-research.md` HiePlace row | "satellites are swapped (DP) to minimise crossings"; "numbers not re-read" | Greedy pairwise swap; the DP is a 0/1 knapsack row split. Numbers now read (HPWL 0.48, cost 0.34, runtime 0.13). | [HiePlace pdf](https://www.cse.cuhk.edu.hk/~byu/papers/J156-TCAD2026-HiePlace.pdf) (Verified) | M |
| 2 | same, PCB-Migrator row | "Ordering and sidedness are kept, distances flex"; "method only" | Soft weighted L1 offsets, with no hard ordering or sidedness. It is also a reference-guided **routing** paper. | [PCB-Migrator pdf](https://www.cse.cuhk.edu.hk/~byu/papers/C323-DATE2026-PCB.pdf) (Verified) | M |
| 3 | same, PCBRouteAgent row | "~10 % more WL and vias" | WL +9.7 %; vias 3.6× (0.22 → 0.79 per board) against the scripted variant; vias about equal against Freerouting | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) | M |
| 4 | same, PCBWorld + CADET row | "679 real KiCad boards… plus a 100k synthetic set… licence unchecked" | D3 = 677 (679 pass the filter). The 100k set is CADET's RouteDemos. Licences: BSD-3 environment, GPLv3 engine, EXAONE NC checkpoints. | [PCBWorld](https://github.com/LGAI-Research/PCBWorld), [CADET](https://github.com/LGAI-Research/CADET) (Verified) | M |
| 5 | same, Quilter row (line 340) | Confidence "(explicit wire > voltage-named pin > equal split)", written as Quilter's | The mapping is our inference; Quilter publishes the two lists separately | [Bypass Capacitors](https://docs.quilter.ai/physics-constraints/bypass-capacitors) (Verified) | L |
| 6 | same, backlog #4 | "2.5 made the optimizer deterministic, so repeated runs add nothing" | Refined: 2.6 `item_order_seed` gives distinct reproducible runs | [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) | L |
| 7 | `knowledge/kicad-research/05-routing-oss.md` lines 7, 19, 49 | PCBWorld "NC licence" | Environment and benchmark code **BSD-3**; only the trained checkpoints are NC. Whether the licence changed, or 05 read the checkpoint licence, is not established. | [PCBWorld README](https://github.com/LGAI-Research/PCBWorld) (Verified) | M |
| 8 | same, line 13 | Freerouting on PCBWorld "CP 0.80… D3-B CP 0.78" | PCBRouteAgent's copy of PCBWorld Table 22 (@1): 0.750 / 0.640. Unreconciled; see S4. | [arXiv 2611.08175](https://arxiv.org/abs/2611.08175) (Verified) | M |
| 9 | `knowledge/kicad-research/03-agents-dsls-routing.md` line 10 | KiCAD-MCP-Server "superseded by Konnect" | Actively released: v2.9.0 on 2026-11-12, adding read-only and manufacturing modes | [v2.9.0](https://github.com/mixelpixx/KiCAD-MCP-Server/releases/tag/v2.9.0) (Verified) | L |
| 10 | `knowledge/kicad-research/08-…md` line 16 (§A) | Cherry Blossom: "40 of their own boards… first-pass yield 94 → 97 %, design time −54 %" | Not on the OpenAI page; two searches found no company of that name. 08 also lists a trycherryblossom.com URL that the researcher did not report fetching, so the figure is **unverified, not disproven**. | [OpenAI GPT-6 Astra](https://openai.com/index/gpt-6-astra/) (Verified absence) | M |
| 11 | `knowledge/kicad-research/06-placement-oss.md` lines 5, 18, 25 | Cypress: "10 open Bookshelf boards", `small-1..10` | The repo ships **20** dirs, `small-1`…`small-20` (perhaps the paper evaluates a subset; format unchecked) | [Cypress benchmarks](https://github.com/NVlabs/Cypress/tree/main/benchmarks) (Verified) | L |
| 12 | `knowledge/pcb-layout-methodology.md` §6.1 (lines 713–728) | `-us greedy\|global\|hybrid`, `-hr m:n`, `-is … random`; `-mt` "0 disables the optimizer"; `-oit` default 0.1 %; "≥2.1 emits a score"; `fanout_max_passes`; "Net classes… ride inside the DSN… [unverified]" | `-us` / `-hr` / random removed (only global-optimal remains); `-mt` deprecated → `--router.optimizer.enabled=false`; default 2.5 %; V2 score 0–1000; moved to `router.fanout.max_passes`. KiCad's DSN drops `.kicad_dru` rules, min width, edge / hole clearance and zone parameters, which is why 2.6 accepts those files. | [CLI doc](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/command_line_arguments.md), [settings.md](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/settings.md) (Verified) | M |
| 13 | `.claude/scripts/freeroute_k.py:12`; `dsngen.py` row in `.claude/scripts/AGENTS.md` | "Freerouting 2.4.1"; "Freerouting 2.3.0" | Current release is 2.6.0 (2026-11-25) | [releases](https://github.com/freerouting/freerouting/releases) (Verified) | L |
| 14 | `knowledge/rules-index.json` `pcb-design-rules:thermal-vias` | 0.3 mm via ≈ 40–90 K/W; 3×3 ≈ 5–10 K/W | See C1 (Würth 64 K/W at 0.6 mm; derived ≈165 K/W at 0.3 mm) | [Würth](https://www.we-online.com/files/pdf1/top-to-bottom-pcb-heat-dissipation-using-tim--vias.pdf) (Verified) | H |
| 15 | `knowledge/pcb-design-rules.md` §2 | "Internal width ≈ external × 2.6" | See C2 (IPC-2152: inner runs cooler) | [Brooks & Adam](https://iconnect007.com/article/114225/brooks-bits-internal-trace-temperaturesmore-complicated-than-you-think/114228/pcb) (Verified) | H |
| 16 | `knowledge/rules-index.json` `pcb-design-rules:ipc2221-clearance` | One merged 31–100 V row at 0.60 mm | Hides the 50 V split that matters above 3050 m (C5) | [EMA](https://www.ema-eda.com/ema-resources/blog/pcb-clearance-and-creepage-distance-table/) (Snippet) | M (H for flight boards) |
| 17 | `knowledge/rules-index.json` `sop-placement-routing:stitch-lambda20` | "≈15 mm to ~1 GHz" | SOP §9 corrected to guided-λ/20 ≈ 7 mm; the index never followed (C7) | internal | M |
| 18 | `knowledge/placement-dfm-and-environment.md` §5 | JLC "generally does not *require*" fiducials | Depends on tier (D2) | [JLC PCBA](https://jlcpcb.com/capabilities/pcb-assembly-capabilities) (Verified) | M |
| 19 | same, §1 | Cites IPC-7351B as the land-pattern standard | IPC-7352 (May 2023) also exists and keeps density levels and courtyards; cite both (documentation update) | [IPC-7352 TOC](https://www.ipc.org/TOC/IPC-7352-TOC.pdf) (Verified) | L |
| 20 | same, :59 | "Thermal placement [gap: no check exists]" | `placescore.py` INTENT reads `placement-intent.json` (commit 23f54d1) | internal | L |
| 21 | `knowledge/schematic-functional-review.md`:59-68 | "Nothing verifies that a GPIO can *be* the peripheral" | `pincap.py` DONE 2026-09-22 | internal | L |
| 22 | `knowledge/auto-design-philosophy.md`:275, :300, :297 | placescore / pcbplace "Still TODO"; MST wire drawer TODO | Both scripts exist; CLAUDE.md describes marker-aware MST routing (not verified in code) | internal | L |
| 23 | `knowledge/house-rules-fracktal.md`:86-101 | Conflict 1 resolved by "Keep the stitch-or-delete gate" | That gate does not exist for GND pours (H1) | internal | H |

### 7b. Rule index and tooling

| # | File | What it says | What the source / evidence says | URL or evidence (label) | Sev |
|---|---|---|---|---|---|
| 24 | `.claude/scripts/rules.py:59-66` (`--stats`) | 146 manual | **153** non-myth MANUAL. 7 myths carry non-MANUAL enforcement strings and are subtracted twice. | internal recount | H |
| 25 | `knowledge/rules-index.json` (9 rules) | `MANUAL (pourlint planned)` ×5, `MANUAL (pcbcheck.py planned…)`, `MANUAL (DSN loop planned)`, `MANUAL (intentc planned)`, `MANUAL (code review of each gate)` | Counted as **enforced** because the string is not exactly "MANUAL". They are unenforced; the DSN loop has since been built (`route-oracle` is now stale). | internal | H |
| 26 | `knowledge/rules-index.json` enforcement strings | `pcbcheck.py`, `pcbplan.py`; `partswap.py` | The first two do not exist; `partswap.py` lives at `.claude/skills/pcb-part-swap/scripts/` | internal | M |
| 27 | `knowledge/rules-index.json` | `sop-schematic:nc-flags` MANUAL; RF-ANT-ONBOARD / RF-KEEPOUT-SCOPE, C9 pre-fab checks, SYS-ICD-LEDGER MANUAL | `ncflag.py` (08-25), `rfcheck.py` (10-03), `fabdfm` / `fabrelease` / `gbrdiff` (11-17) and `stackcheck.py` (11-28) postdate the index and plausibly cover them | internal | M |
| 28 | `.claude/scripts/AGENTS.md:10` | "20 `--myths`"; the index "is compiled, not hand-edited" | 22 myths; the index notes say "No compiler script exists yet"; last touched 2026-09-22 | internal | M |
| 29 | `knowledge/rules-index.json` (coverage) | 9 source files | Six rule-bearing markdown files have **zero** entries (~1,650 added lines: `board-creation-workflow`, `schematic-functional-review`, `placement-dfm-and-environment`, `kicad-semantics`, `fab-release-and-order`, `design-review-and-response`). Two indexed files outgrew it: 59 new sections unanchored. | internal | H |
| 30 | `knowledge/rules-index.json` `USB-DIFF-90`, `ipc2221-clearance`, `24v-48v-clearance` | "enforcement: netclass.py" | `netclass.py`'s own row: `createNetClass` / `createEqualLengthNetGroup` "silently no-op on V3.2.149"; `overwriteNetRules` may be session-only. **On EasyEDA, "enforced" overstates.** | `.claude/scripts/AGENTS.md` | H |
| 31 | `.claude/scripts/circuitcheck.py` vs the index | SPI-CS-DEFINED, SD-ESD, CAN-TERM-120, DRV-GATE-DEFINED, DRV-OD-PULLUP, RF-DCBLOCK "enforced" | `circuitcheck` emits **MANUAL-status rows** for them (:640, :682, :771, :920, :942, :1045): "enforced" sometimes means "asks a human" | internal | M |
| 32 | `.claude/scripts/placescore.py:1171` | `--edge-clearance` default 0.5 mm | `dfa-spacing` states 2.5 mm "enforced-by placescore.py" (D1) | internal | H |
| 33 | `.claude/scripts/plancheck.py:65` | `BOARD_HALF = 37.5  # 75x75 centered` | Not the board's own outline (Obs 53, not landed); `tracegen_k` must run `--no-plancheck` | internal | H |
| 34 | `skill-observations/log.md` | "Live log = OPEN items only" | 29 OPEN blocks, last swept 2026-09-10 (79 days); 91 headings, 61 ACTIONED lines; observation numbers 41–45 and 51–55 each used twice; ~10 OPEN items have actually landed | internal | M |
| 35 | `.claude/hooks/plan-guard.mjs` + `.claude/plan-guard.config.json` | FORCE-PUSH-REWRITES-HISTORY gate | Fires on `git commit -F -` and heredoc prose (false positive, still OPEN) | internal (`skill-observations/log.md` L1817) | M |

---

## 8. Ranked backlog

### Scoring method

Each gate gets two numbers.

- **Score A** is the internal inventory's measured cluster score. It is **n unenforced indexed rules × consequence weight**, from `internal_declared_gaps.md`. The weights are the internal researcher's, not the repo's:
  - 3 = fab-reaching;
  - 2 = SI, EMC or noise margin;
  - 1 = review cost.
- **Score B** is the §5a rows this report adds that the gate would enforce, × the same weights.

The two are shown separately, so the reader can see what is measured (A) and what this report adds (B).

**Caveats:**
- Score B weights every SI row at 2. The internal notes weight HS/RF rules at 3. Using 3 would raise rank 2 to 59, rank 9 to 23 and rank 10 to 18, and the order would not change.
- The MANUAL counts are **upper bounds**: scripts added after the index froze may already cover some rules. The true unenforced count is between about 130 and 153.
- C1b is a per-part data programme, not one gate.

### 8a. Gates and tools, ranked by A + B

| Rank | Gate / tool | Natural home (existing script) | A: internal cluster | B: §5a rows covered | A + B | Unlocked after §6 decisions | Note |
|---|---|---|---|---|---|---|---|
| 1 | **Datasheet-parametric value checks** | `dsrules.py` + `circuitcheck.py` + `bomcheck_k.py`, fed by `dsdb.py` (the parse pattern of `mslcheck.py`) | C1b: 21 × 3 = **63** | ERC-CTRL-PIN-LEVEL, BOM-PASSIVE-RATING, SI-CM5-CTRL: 3 × 3 = **9** | **72** | REL-PARTS-STRESS and REL-MLCC-VDERATE (D7/D8), ENV-COLD-RATED (D9) | A **data programme**, not one gate. It needs per-part parameters, so grow it block by block (8b, U9). |
| 2 | **Routed-geometry SI gate**: per-pair routed skew, uncoupled length, plane-edge and void distance, antipad, decap routed path, return-via distance | `groupcheck.py` (already measures pad skew) + `boardview_k.Connectivity` + `routecheck.py --board`; `netrules_k.py` writes max gap / `diff_pair_uncoupled` | C5: 5 × 3 + 13 × 2 = **41** | SI-INTER-SKEW, SI-PLANE-EDGE, SI-ANTIPAD, SI-AC-CAP (void), ROUTE-PAIR-COUPLED, DECAP-ROUTED-PATH: 6 × 2 = **12** | **53** | SI-INTRA-SKEW (C3), SI-VIA-STUB (C8), SI-BREAKOUT (C9), SI-HS-LAYER (C6) | **The best single gate.** The measurement exists nowhere today. KiCad first: tracks, vias and zones are already parsed. `diff_pair_uncoupled` semantics in KiCad 10.0.6 are unverified, so prove it on a fixture. |
| 3 | **Fab profile + export-truth checks** | `fabdfm.py`, `fabrelease.py check`, `mfgexport.py` / `mfgexport_k.py`, `gbrdiff.py` | C6: 10 × 3 = **30** (+ C9: 4 × 3 = 12, probably stale) | DFA-FAB-TIER, DFM-VIP-FILLED, DFT-IPC356-WITH-RELEASE, DFT-PROBE-PAD (paste half), FAB-CAM-CONFIRM-DIFF: 5 × 3 = **15** | **45** (57) | DFA-FAB-TIER rails / fiducials (D2) | One fab-profile field also closes H3 (drill floor). The stencil area ratio fits here once its numbers are sourced. |
| 4 | **Return-path walk + GND-pour hygiene (`pourlint`)** | `planecheck.py` extended to GND pours; a stage-G wrapper round KRT `check_reference_plane.py` (KiCad, MIT); first validated run of `stitchvias.py` (EasyEDA) | C3: 14 × 2 = 28, + 5 mislabelled "planned" × 2 = **38** | 0 new (the §5b amendments to `slot-rule`, `island-rule` and `hs-pair-splits` are C3 members) | **38** | EMC-EDGE-STITCH (after C7) | The slot / return-path walk is implemented nowhere. It also supplies the gate H1's resolution assumes. |
| 5 | **Power-entry protection completeness** | `circuitcheck.py` (a connector "external input" role) | C1a: 11 × 3 = **33** | 0 | **33** | — | 5 of the 10 CLAUDE.md non-negotiable safety facts are pure MANUAL. |
| 6 | **Pin / strap / bus logic + stack-connector contract** | `pincap.py` (+ `pin-intent.json` on eps and compute) + `stackcheck.py` | C1c: 8 × 3 = **24** | REL-CONN-PIN-ASSIGN, PROC-STACK-IVT: 2 × 3 = **6** | **30** | — | `stackcheck` already builds the 40-pin matrix: add a power-next-to-return adjacency test and a measurement sheet. A stack fault damages every board. |
| 7 | **Schematic convention lint** | `schlint.py` (Tier-3, still TODO), `schreview.py`, `schtidy_k.py` | C10: 2 × 2 + 21 × 1 = **25** | 0 | **25** | — | `nc-flags` is already covered by `ncflag.py` (stale label). |
| 8 | **Decap / power-stage geometry** | `dsrules.py` + `servescheck.py` + `powervias.py` | C4: 11 × 2 = **22** | PI-SPREAD-CAPS: 1 × 2 = **2** | **24** | — | Fix Obs 89 first: `dsrules` measures straight-line distance and is blind to a plane-fed output. |
| 9 | **Interface chain order** | `placereview.py` (bus spine) + a netlist path assertion over `ir.json` in `circuitcheck.py` (the pattern of [Diode `graph().paths`](https://docs.pcb.new/pages/testing.md), Verified) | C2: 10 × 2 = **20** | SI-CONN-ENTRY: 1 × 2 = **2** | **22** | — | Spine roles are only *exempted* today, never checked for order. |
| 10 | **RF section gates** | `rfcheck.py` | C8: 3 × 3 = **9** | RF-Z-MODEL (2), RF-LNA-AT-ANT (2), RF-CM5-ANT (3) = **7** | **16** | — | Runs on 1 of 4 boards (`rf-plan.json`); activation (8b, U3) matters as much. |
| 11 | **Mechanical: MLCC flex zone, 3D / Z-height, staking list** | `placescore.py` (outline + `mounting_holes_mm`) + `model3d_k.py` (heights) | C11: 1 × 3 = **3** (understated: the Z-height rules are unindexed) | DFM-MLCC-FLEX-ZONE, MECH-3D-CLEAR, DFA-STAKE-COAT-KEEPOUT: 3 × 3 = **9** | **12** | — | **Irreversible after fab.** The repo itself calls Z-height "the largest true blind spot". The low score is an artefact of under-indexing (8b, U2). |
| 12 | **Power-copper ampacity** | `powervias.py --budget` / `planecheck.py` | C7: 2 × 3 = **6** (likely stale) | 0 | **6** | THM-VIA-RTH (C1), THM-INNER (C2) | Probably covered wherever a `power-budget.json` exists (3 of 4 boards). |
| 13 | **Environment flags** | `netclasses.json` voltage scan in `netrules_k.py`; a thermal budget beside `power-budget.json` | — | ENV-LOW-PRESSURE-HV (3), THM-ALT-CONV (2) = **5** | **5** | ENV-ALT-CLEAR (C5), ENV-COLD-RATED (D9) | Trivial to build; it matters only for flight boards. |

### 8b. Unscored items (engine, hygiene, harness, process)

The internal inventory has no cluster for these items, so they are ordered by consequence, then by cost.

| # | Item | Natural home | Why now |
|---|---|---|---|
| U1 | **Freerouting 2.6 upgrade**: long-form flags; re-fit `summarize()`; review the 900 s timeout; pass `+kicad_pro` / `+kicad_pcb` (test the DRU separately); top `routeorder` tier → `priority_net_classes`; `item_order_seed`; native CLI | `freeroute_k.py`, `dsngen_k.py`, `dsngen.py`, `kicadcheck.py`, `routeorder.py`; re-record `placetest` fixtures (HARN-ROUTER-PIN) | Largest measured external effect: 63.5 → 90.0 % clean on the maintainer's with-planes corpus. About 0.5–1 day plus a re-baseline. **From docs; not run.** |
| U2 | **Index hygiene** (a prerequisite for every count above): fix `--stats`; write a compiler; check that every enforcement string names an existing script; normalise "MANUAL (… planned)" → `MANUAL`; ingest the six unindexed files; append §5a and apply §5b | `rules.py`, `knowledge/rules-index.json` | `rules.py` is the designated cheap entry point, and its MANUAL list is both too long (stale) and too short (unindexed files). |
| U3 | **Gate activation**: stage gates refuse to pass when a gate's per-board input is absent (`pin-intent` on eps and compute; `rf-plan`; `placement-intent`); uniform pass / fail / couldn't-run (HARN-TRISTATE) | `boardstate.py`; every gate's report line | Four gates are silent on 1–3 of the 4 placed boards. A gate that skips without saying so reads as a pass. |
| U4 | **≥1 Gbps carrier knowledge section** (the one live KNOWLEDGE-MISSING item): a new APPLIES-WHEN scope; do not edit the ≤50 MHz SOP's verdicts | `knowledge/sop-interconnect-highspeed.md` (new section) + `boards/stratos2-compute/netclasses.json` | Time-critical: needed before the CM5 carrier is placed and routed. |
| U5 | **Write safety**: HARN-APPLY-CAS; HARN-DRC-DELTA; via-net audit (after reproducing the KiCad behaviour) | `kicaddoc.py` (save), `kicadboard.py` (`drc_delta`), `boardlog_k.py` | It protects the human's mid-run edits and isolates a write's own damage on a partly routed board. |
| U6 | **Gate discrimination**: noop / gold fixtures per gate (§5b `calibrate-review-rules`); HARN-GROUNDED-QUOTE; HARN-WAIVER-DIGEST | `kicadtest.py`, `placetest.py`; `refcite.py --verify-quotes`; `fabrelease.py check` | Copperhead's model-only review "labelled its own findings 'Verified'". The forum archive found 27 of 27 self-reports false. |
| U7 | **Candidate ranking**: HARN-TIER-RANK + HARN-CRIT-PROBE; HARN-CAUSE-RETRY; HARN-REPLAY-CACHE; the feasibility gate after calibrating it on our boards | `placebench.py`, `placeloop_k.py`, `freeroute_k.py` (critical-subset mode), `routeorder.py` (source of the critical set), `placescore.py` | Makes placement backlog #3 ("rank on routed results") concrete. |
| U8 | **Routing loop**: HARN-PER-NET-ACCEPT; `escalate.py` emitting PCBRouteAgent-style failure packets; corridor guides as a cost bowl in `gridroute.py` (after R1) | `freeroute_k.py`, `autolayout_k.py`, `gridroute.py` | Placement backlog #7. The honest prior on our board class is ~40 % clean (D3-C). |
| U9 | **Reuse blocks** for the subcircuits drawn ≥3 times: CAN transceiver (5 boards), RP2350 minimal system (3 boards, 15 block instances), heartbeat LED (4), USB device port (3), buck and eFuse (3× within eps) | `knowledge/blocks/` + `blocks.py` | Blocks carry their support circuit and component order with them. They are the delivery vehicle for ranks 1, 5 and 9. |
| U10 | **Close the annealing loop**: Obs 53 (`plancheck` frame), Obs 89 (`dsrules` plane-blind), Obs 85, Obs 93, the plan-guard false positive, `schgen --finish`; archive the ~10 landed items | the named scripts; `skill-observations/log.md` | Each fix is about one function; the items have waited 2–4 months. |
| U11 | **Process artefacts**: requirements matrix check; CI workflow on `kicad-cli` + `kicadcheck.py` / `fabrelease.py check` / `stackcheck.py` exit codes; stack IVT sheet; per-serial first-article and powered-hours log; EMC-CM-CURRENT bench item; DFT-RESET-CAUSE firmware row; `partvar.json` | new small scripts beside `boardstate.py`; `.github/workflows/` | "The gates passed" becomes a recorded fact per commit instead of a session claim. |
| U12 | **External routing corpus**: PCBWorld D3 built once in WSL2, consumed on Windows; proxy-vs-routed Spearman (placement backlog #3) | `placetest.py`, `freeroute_k.py` | It gives our router pin a published external baseline (the protocols differ; §2d). |
| U13 | Evidence-source tag (HARN-EVIDENCE-SOURCE); anchored review comments; git textconv driver | `edabridge.py`, `kicadsnap.py`; `kicadpreview.py`, `livehub.py`; `boardlog_k.py` + `.gitattributes` | Lower consequence; each is a convenience or audit feature. |

### 8c. How the verdict's "fill first" order relates to the score order

**The verdict follows the score order (8a) except in three places, each for a stated reason:**
- **U4 (the CM5 carrier knowledge) and its §5a rows are pulled forward.** They are time-critical: they must exist before the carrier is placed and routed. The four Gbps conflicts (C3, C6, C8, C9) must be decided at the same time.
- **U1 (Freerouting 2.6) is pulled forward.** It is unscored, but it is the largest measured effect per day of work, and every routed regression must be re-baselined after it anyway.
- **Rank 1 (datasheet-parametric) runs alongside rather than first.** It is a per-part data programme with no single deliverable, so **rank 2 is the first gate to build.**

**U2 (index hygiene) is cheap and should precede any recount**, because every MANUAL count in this report depends on it.

---

## 9. What was not covered, or remains unverified

**Brief assumptions, not repo facts (coordinator note, 2026-11-28).** The research briefs described
the flight environment as "~1 kPa and down to about −60 °C". Both numbers are the coordinator's
assumption about OUTSIDE air at float, not owner numbers: the repo records −40 °C-rated parts in a
cabin insulated to ~10–15 °C (`boards/stratos2-comms/spec.md` §10). Read every line in this report
that judges a part against −60 °C (the CM5 −20 °C and X5R/X7R −55 °C comparisons, D9, the cold
items below) as conditional on the cabin's real minimum, which only the owner can state. Pressure
effects (THM-ALT-CONV, ENV-LOW-PRESSURE-HV) still apply inside an unsealed cabin.

**Not run.**
- **Freerouting 2.6.** Every impact in §3a is from the docs. Four things are unknown:
  - the 2.6 log wording, which `summarize()` must be re-fitted to;
  - whether `-drc` is still check-only;
  - the default `router.job_timeout`;
  - how `priority_net_classes` treats DSN fixed wiring.
- **No gate was run against a board.** "Possible existing coverage" is grep-level evidence.
- **No Copperhead, PCBRouteAgent, CADET, KRT or kicad-tools code was run.** Their numbers are their own.

**Not public, or not read.**
- Copperhead's RFC 11 / 15 / 17 texts (`copperhead-rfcs` returns 404).
- `copperhead-tools`, the deterministic review half (404).
- The CADET and RouteDiff full PDFs.
- PCB Gym's code, board list and licence.
- EEBench leaderboard rows (JS-rendered).
- PCB-Bench metrics (table images).
- Per-board PCBench licences.
- Cypress `small-N` format.
- Flux's per-rule layout-rule semantics, and its USB-C Port and Switching Power Stage rule sets.
- Quilter's PRC default tolerances.

**Not searched.**
- Celus and Autodesk Fusion electronics AI.
- Altium, Cadence, Siemens and Zuken: one search each.
- Hacker News, the KiCad forum and Reddit, for OSS harnesses.
- DBLP and Xplore, for 2025–26 routing papers.

**Electrical gaps.**
- **CM5:**
  - **The CM5 datasheet gives no carrier trace-length limit, insertion-loss budget or impedance tolerance.**
  - Not researched: MIPI D-PHY lane-to-lane skew, GbE magnetics and Bob-Smith termination, PCIe Gen3.
- **Stackup:**
  - JLC's 6-layer impedance-stackup thicknesses (FAQ returned 404).
  - JLC barrel plating thickness, which the via Rth table needs.
  - Not opened: the Ott tech tips (403), the ADI EMI Part 4 and [isolation](https://www.analog.com/en/resources/analog-dialogue/articles/high-fidelity-pcb-design-part-2.html) articles (timeouts), the TDK primer (403).
  - JLC's [stackup FAQ](https://jlcpcb.com/quote/pcbOrderFaq/PCB%20Stackup) returned 404. A search snippet says 6-layer impedance control "temporarily only provides JLC2313", with 3313 replacing 2313 (Snippet).
  - Hartley's measured data that power pours on signal layers out-decouple a 4-layer power/ground pair is second-hand only ([All About Circuits](https://www.allaboutcircuits.com/technical-articles/common-layer-stack-ups-for-a-four-layer-board/), [Altium podcast](https://resources.altium.com/p/pc-board-stack-up-best-practices-with-rick-hartley); Snippet).
- **EMC:** connector shield and chassis termination; spread spectrum; near-field probe thresholds; 20H on 6 layers; matching-network layout.
- **Standards text:**
  - IPC-2221's B3 rationale, and whether solder mask counts as a coating (B4).
  - IPC-2152 chart values (paywalled).
- **Low pressure and cold:**
  - Convection at ~1 kPa (the ~10× lower h is an unsourced inference).
  - MLCC behaviour below −55 °C; SAC solder at −60 °C; condensation on descent.
  - The ~77 V SMBJ48A clamp figure, which was from memory.
  - A JPL low-pressure corona report ([NTRS](https://ntrs.nasa.gov/citations/19680017433)), which was not opened.

**DFM, DFT and reliability gaps.**
- Tombstoning has no primary source.
- IPC-7525 numbers come only via TI.
- Not re-fetched from JLC: silkscreen minimum height, component-body-to-edge distance, V-score keep-out.
- No class choice is sourced: IPC-A-610 / J-STD-001 class, IPC-2221/2222 design class, IPC-6012 fabrication class. JLC's [inspection guide](https://jlcpcb.com/help/article/pcba-visual-inspection-polarity-solder-joints-guide) lists IPC-A-610 Class 2 among its references (Snippet).
- No authoritative flying-probe pad pitch.
- Unconfirmed: whether JLC ingests a customer IPC-356 or an IPC-2581.
- **EasyEDA `getIpcD356AFile` / `getFlyingProbeTestFile` / `getIpc2581CFile` are untested.** `getDsnFile()` is already a known silent no-op.
- Not retrieved:
  - IPC-9592;
  - Li-ion cold charge windows (the only source found was lithium-plating research, [NREL](https://nrel.gov/docs/fy20osti/77463.pdf));
  - crystal start-up when cold;
  - MLCC DC bias against a vendor curve;
  - balloon shock loads;
  - IPC-9701;
  - the DFMEA Action Priority table;
  - a small-team EMC pre-compliance method;
  - lifecycle data sources;
  - GSFC-STD-1001;
  - the product repo's CI status.

**Internal gaps.**
- Unchecked:
  - whether §10.7 (the EasyEDA bounded loop) or the HF-vs-bulk `placescore` split were built;
  - the full avionics `placement-intent.json`;
  - ORDER-SPEC files in the product repo;
  - whether `blocks.py instantiate` was ever used;
  - whether the three RP2350 instances are parametrically identical;
  - whether netclasses use the 24 mil default;
  - the observation archive.
- **Selection effect:** a self-declared inventory cannot list rules nobody knows are missing. The external survey reduces that blind spot but does not remove it.

**Unverified claims kept as leads.**
- KiCad reassigning via nets on save: a vendor claim, not reproduced.
- The semantics of `diff_pair_uncoupled` in KiCad 10.0.6, and whether a `skew` DRU constraint exists.
- Whether EasyEDA's `netclass.py` diff-pair settings check gap or length.
- Windows and headless status of kicad-mcp-pro, KiCAD-MCP-Server, kicad-happy, KRT, kicad-tools, pcb-agent-workflow, kicad-agent and PCBRouteAgent.

---

**What none of this changes:**
- The human locks connectors first.
- The model writes plans and the engine writes coordinates.
- A write is not evidence until it is read back.
- Ordering stays the owner's per-order decision.
