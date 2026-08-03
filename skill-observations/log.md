# Skill Observation Log

Observations captured during task-oriented work. Each entry identifies a
potential skill improvement or new skill opportunity.

**Status key:** OPEN = not yet actioned | ACTIONED = skill updated/created |
DECLINED = user decided not to pursue

---

## 2026-07-23

### Observation 1: New skill candidates — schematic-lint and auto-layout engines

**Status:** OPEN
**Date:** 2026-07-23
**Session context:** Research + brainstorm on improving the EasyEDA co-pilot's automatic schematic creation and PCB placement capabilities
**Skill:** New skill candidate: `schematic-lint` (verifier) and `auto-layout` (generation)
**Type:** internal
**Phase/Area:** From-scratch design generation
**Reference file:** knowledge/auto-design-philosophy.md

**Issue:** The agent has deep repair/verification skills (pcb-part-swap, pcb-bulk-select) but no capability for generating schematics or placements from scratch. Research (4-agent fan-out) converged on a proven pattern: LLM decides structure, deterministic code computes geometry, machine verifier gates the result. The full spec now lives in knowledge/auto-design-philosophy.md with a 6-step build roadmap (schlint.py first, then placescore.py, IR schema, schlayout.py, pcbplace.py, then skill wrappers).

**Suggested improvement:** Build the roadmap scripts in order; wrap as project skills once stable. schlint.py is the highest-value first step because it also verifies manual edits.

**Principle:** For generation tasks, verification tooling should ship before generation tooling — a verifier makes every workflow (manual or automated) safer immediately, and the generator can then be built against an existing quality gate.

*(2026-07-25 progress note: schematic side complete — schlint tier-1+2, schplan, schgen hardened, schlayout MVP, all verified live. Remaining: placescore.py, pcbplace.py, schlint tier-3, MST wire drawer, skill wrappers.)*

### Observation 4: Long multi-call bridge runs can drop the gateway mid-sequence; surface reconnect, don't emit a raw 500

**Status:** ACTIONED — 2026-07-25. edabridge.py (and the pcb-part-swap fork) now raises `BridgeDisconnected` with reconnect instructions from `ex()` and a new `preflight()`; schgen.py preflights before mutating; documented in CLAUDE.md tooling table.
**Date:** 2026-07-23
**Session context:** Annealing the 555 workflow into schgen.py/schlint.py; a second schgen run failed on the placement call with `HTTP 500: No EDA window connected`, and `/health` showed `edaConnected:false, edaWindowCount:0`. It did not auto-reconnect; the gateway's port scan only runs at startup, so it needed a manual header-menu Reconnect.
**Skill:** edabridge.py (canonical bridge client) / schgen.py; also a candidate CLAUDE.md operating note
**Type:** internal
**Phase/Area:** Bridge reliability during from-scratch generation

**Issue:** A from-scratch generation run makes many bridge round-trips in a row (place, read pins, draw, verify). If the EasyEDA gateway websocket drops partway, `ex()` raises a bare `HTTP 500: No EDA window connected` from the middle of the run, which reads like a code bug rather than the environmental blocker it is. The fix is a one-time manual reconnect (header menu → Reconnect / Connect Bridge), but nothing in the tooling says so.

**Suggested improvement:** In edabridge.py `ex()`, detect the `No EDA window connected` / `edaConnected:false` case and raise a distinct, actionable error ("gateway disconnected — in EasyEDA click Agent Assistant → Connect Bridge, or API Gateway → Reconnect"). Optionally have schgen.py pre-flight `health()` and abort early with the same message before mutating anything.

**Principle:** Distinguish environmental faults from logic faults at the boundary — a client wrapping a flaky transport should translate transport-layer failures into an actionable operator instruction, so a dropped connection never masquerades as a bug in the caller.

## 2026-07-25

### Observation 5: Designators NEVER auto-annotate after create() — assign them yourself via modify(), with supplierId passed back

**Status:** ACTIONED — 2026-07-25. schgen.py `assign_designators()` forces designator = IR id; encoded in auto-design-philosophy.md substrate notes, CLAUDE.md workflow §3, and memory lcsc-devices-ship-a-designator-template (updated).
**Date:** 2026-07-25
**Session context:** Live smoke test of the schlayout→schgen pipeline; verify failed on every net because expected designators were `U?`/`R?` templates
**Skill:** schgen.py / knowledge/auto-design-philosophy.md
**Type:** internal
**Phase/Area:** Schematic generation — designator resolution

**Issue:** The prior model ("the real designator is annotated a moment later; re-read it") is wrong: polling `sch_PrimitiveComponent.get(pid).designator` for 6+ seconds returns the vendor template (`U?`, `R?`, `LED?`) forever — no auto-annotation ever fires in this project. Confusingly, the PADS netlist export auto-numbers the templates on the fly (shows `U1`, `LED1`), so the sheet *looks* annotated in the netlist while the document objects are not, and the expected-vs-live diff fails on every net. The robust fix is to stop depending on annotation entirely: force each part's designator to its IR id via `modify(pid, {designator, supplierId})` — passing `supplierId` back explicitly because v3 `modify()` otherwise clobbers it (memory easyeda-sch-modify-clobbers-supplierid). This also makes sheets deterministic: plan refs, sheet designators, and netlist names are identical by construction.

**Suggested improvement:** (applied) schgen `assign_designators()`; document that the netlist export auto-numbers templates independently of the document state, so a netlist with real names is NOT evidence that annotation ran.

**Principle:** When a generated artifact needs stable identifiers, assign them explicitly instead of waiting on an editor's background process — and treat "the export shows the right value" as evidence only about the export path, not the document state.

### Observation 6: sch getPrimitivesBBox returns the symbol BODY only — pins stick out beyond it

**Status:** ACTIONED — 2026-07-25. schlayout.py `grown()` unions pin endpoints into the bbox before adding margins; noted in auto-design-philosophy.md substrate + CLAUDE.md tooling table; memory easyeda-sch-bbox-is-body-only.
**Date:** 2026-07-25
**Session context:** First live `--measure` run: passive body bbox came back ±10.5 while the pins sit at ±20
**Skill:** schlayout.py / knowledge/auto-design-philosophy.md
**Type:** internal
**Phase/Area:** Symbol metrics measurement / spacing math

**Issue:** `sch_Primitive.getPrimitivesBBox([pid])` on a component excludes the pin stubs: a 0402 resistor symbol reports a body of ±10.5 units while `getAllPinsByPrimitiveId` puts the pin endpoints at ±20. Spacing computed from the raw bbox would let adjacent parts' pins (and their wire stubs) collide even though the "boxes" don't. Any grown-bbox/pitch computation must first union the pin coordinates into the body bbox.

**Suggested improvement:** (applied) `grown()` = bbox ∪ pin endpoints + margin. If other tools ever consume the metrics cache, they must do the same union — or the cache writer could store the pre-unioned bbox.

**Principle:** Measure what a primitive actually occupies, not what its bounding-box API claims — verify a measurement API's coverage against a second source (here, pin coordinates) before building geometry on it.

### Observation 7: Recovering a dead bridge connection from the CLI — launch EasyEDA detached via explorer.exe; the gateway auto-connects at startup

**Status:** OPEN
**Date:** 2026-07-25
**Session context:** Bridge up but `edaConnected:false` and no EasyEDA process; needed the live path for measuring symbols and the smoke test
**Skill:** edabridge.py / CLAUDE.md operating notes; complements Observation 4
**Type:** internal
**Phase/Area:** Environment recovery / session bootstrap

**Issue:** Three verified facts. (1) `Start-Process easyeda-pro.exe` from the agent's (sandboxed) shell dies instantly — the Electron process exits before showing a window; launching via `explorer.exe "C:\Program Files\easyeda-pro-3\easyeda-pro.exe"` detaches it into the user session and it survives. (2) Once the app starts with the bridge already listening, the gateway extension auto-connects with no manual Reconnect click — so "app not running" is actually the EASIEST disconnection to recover from the CLI, easier than a dropped websocket on a running app (which still needs the manual menu click). (3) `dmt_Project.createProject` returns undefined in local-projects mode both with no teamUuid and with the local folder path as teamUuid — scratch projects can't be created via API in this mode; reuse the existing "TEST 555" local scratch project for generation tests.

**Suggested improvement:** Add the explorer.exe launch + auto-connect fact to the preflight error message or CLAUDE.md so a future session doesn't conclude the live path is unavailable when EasyEDA is merely closed; note the TEST 555 project as the designated scratch sheet.

**Principle:** For a tool chain with a manual-recovery step, map which failure states are actually self-recovering — the worst-looking state (app not even running) can be the most automatable one.

### Observation 8: External-repo review surfaced a checkpoint/restore pattern our swap skill lacks

**Status:** ACTIONED — Built as preview server /api/checkpoint save/list/restore (setDocumentSource verified, base64 transport); documented in CLAUDE.md + preview/README.md (2026-07-26). pcb-part-swap skill doc references the checkpoint/restore endpoints as of 2026-08-01.

**Date:** 2026-07-25
**Session context:** Reviewing biosshot/easyeda-copilot (MIT) for integration ideas into agent-easyEDA-assistant
**Skill:** pcb-part-swap
**Type:** internal
**Phase/Area:** Evidence/rollback workflow

**Issue:** easyeda-copilot implements document checkpoints inside the extension: `eda.sys_FileManager.getDocumentSource()` snapshot -> AppDB storage -> restore-by-id, exposed as three MCP tools (list/save/restore). Our pcb-part-swap skill proves changes against pre-change evidence but has NO one-call rollback — if a swap goes wrong we hand-repair. A getDocumentSource checkpoint taken in preflight would make every mutation reversible. Verified APIs: getDocumentSource works on our bridge (we already use document-source decoding in pcb-bulk-select v2 fallback).

**Suggested improvement:** Add a "checkpoint before mutate" step to pcb-part-swap (and schgen preflight): capture document source via bridge before the first mutation, save to scratchpad/named file, and document the restore path. Needs verifying which API restores a source snapshot (sys_FileManager write-back vs re-import).

**Principle:** Evidence proves damage happened; a checkpoint makes it cheap to undo. Any skill that mutates a live document should snapshot the document source first when a one-call snapshot API exists.

### Observation 9: Bridge mutation calls slow down with document size — chunk EVERYTHING (place 8, draw 20, measure 5)

**Status:** ACTIONED — 2026-07-25. place_parts (8/call), draw (20/call), measure (5/call) all chunked; verified on the 31-part RP2040+ADXL345 generation.
**Date:** 2026-07-25
**Session context:** First >30-part generation (RP2040 + ADXL345). One-call draw() of 130 wires + 72 ports hit the bridge's 30 s /execute kill twice — even a 60-item chunk timed out, because each sch_PrimitiveWire.create gets slower as the sheet accumulates primitives (net recompute per create).
**Skill:** schgen.py / schlayout.py / edabridge.py operating note
**Type:** internal
**Phase/Area:** Bridge scale limits during generation

**Issue:** The 555-scale (7 parts, 35 creates) fit comfortably in single /execute calls, which hid the scale cliff: per-create cost is not constant but grows with document size, so a chunk size that worked early in a run can time out later in the same run. 20 items/call held for a 31-part sheet (~200 creates); placement (getByLcscIds + create + pin read) holds at 8 parts/call; measure holds at 5 ids/call.
**Suggested improvement:** (applied) chunk every mutation loop; keep chunk sizes conservative because per-item cost RISES during the run. If a future board is much larger and chunks still time out, make draw() adaptive (halve chunk size on timeout and retry the failed chunk — creates already on the sheet are harmless to re-attempt only if idempotent, which wire creates are NOT; so retry must resume from the failed chunk, never re-run completed ones).

**Principle:** For a rate-limited transport driving an editor whose per-operation cost grows with document size, batch sizing must assume the LAST batch's cost, not the first's — and a retry strategy must resume, not replay.

## 2026-07-26

### Observation 9: Design-guidance knowledge must carry "APPLIES WHEN" qualifiers and an explicit myth ledger

**Status:** ACTIONED — 2026-07-26. Three SOP files written (sop-placement-routing.md, sop-schematic-style.md, sop-interconnect-highspeed.md) with normative myth ledgers / applies-when columns; registered in CLAUDE.md knowledge table.
**Date:** 2026-07-26
**Session context:** Distilling human best-practice research (Hartley/Ott/Bogatin, TI/ST/NXP app notes, IPC) into an SOP knowledge base for the copilot
**Skill:** knowledge/ SOP files; future placement/routing engine prompts
**Type:** internal
**Phase/Area:** Design-rule knowledge representation

**Issue:** Raw best-practice lore is dominated by rules that are real only in a narrow regime (90 Ω control, 3W spacing, length matching, cap ladders, split planes). An agent that enforces them blanket-style over-constrains slow boards and burns routing freedom needed for the actual hard problems (24 V current paths, kelvin sense). The distinguishing variable is usually edge rate, not clock or interface name.

**Suggested improvement:** (applied) Every quantitative rule in the SOPs states its applicability condition; each SOP ends with a normative "do NOT enforce" myth ledger so lint/generation code has an explicit negative list, not just positives.

**Principle:** A rule base for an autonomous designer needs scope conditions and anti-rules with the same normative weight as the rules — otherwise the agent's failure mode is over-constraint, which is invisible in review because everything "looks conservative".

### Observation 10: Datasheet figures are readable tools, not just prose — and BETA create-APIs must be verified by read-back

**Status:** ACTIONED — 2026-07-26. Built datasheet.py (fetch/find/render), coppergen.py, pcbplace.py, tracegen.py, netclass.py; new skill datasheet-layout; two memories (pour closed-ring format, netclass create no-op); all live-tested on TD Toolboard with checkpoint/restore.
**Date:** 2026-07-26
**Session context:** Building datasheet-ingestion + copper-generation tooling (user: "the suggestions for good routing/pad/heat-sink design exist in the datasheet itself — read the picture and create polygons/pours")
**Skill:** datasheet-layout / coppergen.py / netclass.py
**Type:** internal
**Phase/Area:** Datasheet mining → PCB geometry

**Issue:** Two systematic gaps surfaced. (1) The agent treated datasheets as text sources; the highest-value guidance (TMC2209 §21 layout example) is a *figure*, reachable by rendering the PDF page to PNG and reading it visually (Read has no PDF renderer on this machine — pymupdf render is the path). (2) Three separate EasyEDA create-APIs failed in ways return values don't reveal: pour create rejects open polygon rings with a generic error; createNetClass returns undefined AND creates nothing; pours need rebuildCopperRegion to actually fill. Only read-back (getAllNetClasses, via-coordinate queries, preview PNG) told the truth.

**Suggested improvement:** (applied) Every mutating plan executor verifies by read-back and auto-checkpoints; the skill doc's "verified traps" section records the exact failure signatures.

**Principle:** For live-app automation, a returned object or `true` is a claim, not evidence — the loop is only closed by an independent read-back channel (query the primitives, render the board, diff the netlist). And for documentation ingestion, route figures to the vision channel instead of degrading them to extracted text.

### Observation 11: Artifact classes must be declared once, centrally — scripts defaulting to cwd/root recreate clutter forever

**Status:** ACTIONED — 2026-08-01. Repo reorganized per the DOE framework (vjvarada/DOE-Framework-Agentic-AI): AGENTS.md layer map + artifact rules; `.tmp/` (intermediates, gitignored) and `outputs/<project>/<dated-run>/` (deliverables ledger) created; loose root artifacts relocated (jlcpcb-export*, td-toolboard-v2_2, .tmp-partswap, scratch-server.log, superseded export_jlcpcb.py); mfgexport.py now auto-archives every run into outputs/.
**Date:** 2026-08-01
**Session context:** User asked to organize the agent per their DOE framework "so that we manage our artifacts properly"
**Skill:** repo-wide; mfgexport.py; AGENTS.md
**Type:** internal
**Phase/Area:** Artifact management / repo hygiene

**Issue:** Six weeks of sessions left deliverables (Gerber/BOM/CPL folders + zip), debug intermediates (.tmp-partswap JSON), a dead log, and a superseded script loose in the repo root — because each script chose its own output location (cwd, Desktop, ad-hoc folder) and no directive declared artifact classes. Clutter is a slow failure: nothing breaks, so nothing triggers the annealing loop.

**Suggested improvement:** (applied) One central artifact policy (AGENTS.md table: deliverable / intermediate / cache / source-of-truth / memory), and every file-writing script routes its output through that policy (mfgexport archives to outputs/, scratch goes to .tmp/).

**Principle:** Every script that writes files must have a declared artifact class and destination at the time it's written; "where does this file live and when can it be deleted" is part of a tool's contract, not a cleanup task for later. Hygiene defects don't self-report — they need a standing policy, not error-driven annealing.

### Observation 12: Geometry rules must live in a solver with a verified physics model — and the physics must be measured, not assumed

**Status:** ACTIONED — 2026-08-02. schgen/schlayout rebuilt as a staged solver (collector rails via channel-routing track assignment, global lane+jog marker allocation with wire obstacles, marker-aware MST router, rip-up repair pass, chain-orientation solver); `_seg_conflict` encodes live-verified EasyEDA touch semantics; `wire_merge_lint` + extended overlap lint gate every run. Stratos-2 (83 parts) lints fully clean. Knowledge: auto-design-philosophy § "The overlap-free wiring solver"; memory: easyeda-wire-touch-semantics.
**Date:** 2026-08-02
**Session context:** User crops showed J1 stack connector spaghetti (per-pin flags on a 20-net dual-row connector) and asked for a researched, robust solver that prevents overlaps/shorts "on the first try".
**Skill:** schgen.py / schlayout.py / schpreview.py
**Type:** internal
**Phase/Area:** Schematic generation / wire routing

**Issue:** Three compounding gaps. (1) The marker allocator reserved glyph BOXES but drew lane-lengthened stub WIRES blind — wires were obstacles for nothing, so long stubs swept through other markers. (2) No same-net collection across non-adjacent pins: a connector with GND on every other pin produced one flag per pin instead of one rail. (3) The conflict model was folklore: "any touch merges" (over-strict, blocked the human layout) had never been decomposed. A 3-case scratch-wire experiment settled it: crossings safe, endpoint-touch and collinear overlap fatal (absorbed wire's net silently destroyed).

**Suggested improvement:** (applied) Research the published algorithms first (channel routing/left-edge, libavoid nudging, ELK hyperedge slots, Weave's rails-as-flags), then encode each clash class as a solver rule — obstacle, cost term, or geometry law — never a coordinate patch.

**Principle:** When output must satisfy geometric invariants, hand-tuning individual instances is unpayable debt: every defect class needs a rule in the generator so the SAME plan recompiles clean. And before building on an editor-behaviour assumption, spend the two minutes to measure it live — the wrong physics model makes the right layout unreachable.

### Observation 13: A lint that cannot see a defect class guarantees the class survives — add the check the moment the user names it

**Status:** ACTIONED — 2026-08-02. Added label-on-wire lint + `repair_labels` (4 slots × slides, scored post-routing); fixed preview pin legs (run to the real body edge) and narrow-body pin names; built `.claude/scripts/schcheck.py` offline regression; new skill `schematic-generation`.
**Date:** 2026-08-02
**Session context:** User crops flagged "pins floating away from the block", "text overlapping with the blocks", and separately "just because the line is overlapping doesn't mean it is shorted — recreate faithfully".
**Skill:** schematic-generation / schgen.py / schpreview.py
**Type:** internal
**Phase/Area:** Schematic generation / review fidelity

**Issue:** The overlap lint covered glyph-vs-body, glyph-vs-glyph and glyph-vs-wire — but never label-vs-wire. So seven designators sat on wires through several "clean" iterations, and only a human eye caught it. The moment the check existed it found all seven; a candidate-search repair pass then cleared them. Two adjacent fidelity bugs also mattered because the user reviews the PREVIEW, not the sheet: pin legs were drawn a fixed 10 units instead of back to the real body edge (dots looked detached), and rotated pin names were rendered on bodies too narrow to hold them. A sign error in the first leg fix drew legs straight through the bodies — caught only by looking at the render.

**Suggested improvement:** (applied) Every user-reported visual defect becomes (a) a lint rule so it self-reports forever, and (b) a solver rule so it self-corrects — plus a regression script so the pair cannot silently rot.

**Principle:** When a reviewer reports a defect the automated check did not, the check is the bug. Fixing the instance without adding the rule guarantees the class returns. And when the human reviews a rendering rather than the artifact, the renderer's fidelity is part of the product — verify it visually, because a sign error there is invisible to every numeric gate.

### Observation 14: Batch size must be budgeted by measured COST, not item count

**Status:** ACTIONED — 2026-08-02. `schgen.draw()` now fills each `/execute` call to a cost budget (wire 2, marker 25, text 1; budget 120 ≈ 10 s); memory `easyeda-sch-create-cost-model`; rule added to the `schematic-generation` skill.
**Date:** 2026-08-02
**Session context:** A full Stratos-2 redraw died two-thirds through with a gateway timeout after ~10 minutes of work.
**Skill:** schematic-generation / schgen.py
**Type:** internal
**Phase/Area:** Live-app bulk mutation

**Issue:** The chunker used a fixed 8 items per call. Measurement showed the items differ by 20x: `sch_PrimitiveWire.create` is ~0.1 s, but `createNetFlag`/`createNetPort` are 1.1–2.3 s each because they instantiate a library device. So a chunk was ~1 s of wires or ~18 s of markers, and the marker-heavy tail blew the gateway's fixed 30 s window. Worse, the built-in "retry the same chunk" is unsafe here: the client timed out but the app kept executing, so a retry can duplicate primitives. The failure looked like a bridge outage ("bridge server is not running") when the bridge was healthy the whole time — the error mapping hid the real cause.

**Suggested improvement:** (applied) Measure per-call latency by primitive type once, then size batches to a time budget. Where a retry could duplicate state, prefer read-back reconciliation over blind re-issue.

**Principle:** A batch size is a time budget in disguise. If the items in a batch differ in cost by an order of magnitude, a fixed count guarantees both wasted round-trips and timeouts — measure the unit cost and pack to the deadline. And when a long job fails, verify the diagnosis the error text suggests before acting on it; a generic "connection" error is often a slow operation, not a dead service.

### Observation 15: The cost model was wrong because the benchmark wasn't in the real document state — and "connection lost" was never a connection problem

**Status:** ACTIONED — 2026-08-02. `schgen.draw()` now creates markers BEFORE wires (captions last) in addition to cost-budgeted chunks; memory `easyeda-sch-create-cost-model` rewritten around the ordering cliff; skill traps updated.
**Date:** 2026-08-02
**Session context:** Two full Stratos-2 redraws (~10 min each) died at the marker phase after Observation 14's cost-budget fix was already in place.
**Skill:** schematic-generation / schgen.py
**Type:** internal
**Phase/Area:** Live-app bulk mutation

**Issue:** Observation 14 measured `createNetFlag` at 1.1–1.9 s and sized batches accordingly — but that benchmark created a flag **in empty space with a fresh net name**. In the real workload the same call costs **~148 s** once the sheet carries its full wire set: a ~100x cliff, so no batch size could ever have worked. The right fix was ordering, not sizing — markers on a wire-free sheet, wires afterwards (wires are ~0.1 s in both regimes). Two further traps compounded it: the failure surfaced as `BridgeDisconnected: bridge server is not running` while `/health` showed the bridge healthy the entire time (it is a client socket timeout, and acting on that message would have meant a pointless restart); and checkpoint/restore proved the diagnosis in seconds — the restored document ran the identical call in 1.6 s, isolating the fault to the generated document rather than the app.

**Suggested improvement:** (applied) Benchmark the operation in the document state it will actually run in; when a long job fails, use checkpoint/restore as an A/B probe to separate "my artifact is pathological" from "the tool is broken" before changing anything.

**Principle:** A micro-benchmark measures the state you put it in, not the state your job runs in — if the cost depends on accumulated context, the isolated number is worse than no number, because it looks authoritative and points the fix the wrong way. And error text names a symptom, not a cause: verify the claim independently before acting on it, especially when the suggested remedy is destructive.

### Observation 16: The fix I published was disproved by my own next test — and the real answer was an architecture change, not a parameter

**Status:** OPEN — bulk `setDocumentSource` write path not yet built. Diagnosis, corrected memory and skill traps are in place; `schgen`'s incremental draw path is known-unusable for whole-sheet generation at this scale.
**Date:** 2026-08-02
**Session context:** Three consecutive full-sheet redraws (~10 min each) failed at the marker phase, after two successive "fixes".
**Skill:** schematic-generation / schgen.py
**Type:** internal
**Phase/Area:** Live-app bulk mutation

**Issue:** Three diagnoses, two of them wrong, each confidently written up before the next test refuted it. (1) "Chunks are too big" — cost-budgeted them; still failed. (2) "Markers are slow once wires exist, so draw markers first" — measured a 1.6 s vs 148 s cliff and shipped the reordering; it stalled after 30 markers on a **wire-free** sheet, disproving the theory outright. (3) The actual behaviour: `createNetFlag`/`createNetPort` cost grows with how populated the target net already is, so ~240 markers is unreachable by incremental creates at any batch size or order. The right answer is a different write path entirely — generate the document source and write it in ONE `setDocumentSource` call, which checkpoint/restore already demonstrates loads a full document in ~3 s. Compounding it: `setDocumentSource` later entered a state where it returns `false` in 1 ms even for the document's own source, which silently broke checkpoint/restore — the safety net — leaving the sheet partially drawn.

**Suggested improvement:** State a diagnosis as a hypothesis until a test that could falsify it has run; when two successive parameter fixes fail on the same wall, stop tuning and question the architecture. Verify the recovery path still works *before* relying on it to make a risky run safe.

**Principle:** Two failed fixes in the same place is the signal to change the approach, not the constant — parameter tuning against a superlinear wall always looks like it is nearly working. And a safety net is only real if it is exercised: a checkpoint you have not verified since the state changed is an assumption, not a rollback.

### Observation 17: One probe at the default value is not a measurement — parameterised geometry needs a case per value

**Status:** ACTIONED — 2026-08-02. `schsource.py` now carries measured rotation tables (API→source rotation map plus per-orientation Symbol/Name offset, align and rotation); generator asserted against all 12 measured cases before redrawing; memory `easyeda-document-source-format` extended with the table.
**Date:** 2026-08-02
**Session context:** User crop showed net ports on top/bottom pins rendering with the wrong direction and rotated text overlapping the symbol.
**Skill:** schematic-generation / schsource.py
**Type:** internal
**Phase/Area:** Document-source generation

**Issue:** The bulk marker writer was built from a single probe of each marker kind created at rotation 0, and I generalised that one sample into the generator — hardcoding the Name/Symbol offsets, alignments and attr-rotations, and passing the API's `rot` straight into the source `rotation` field. Both assumptions were wrong off-axis. Measuring one marker per rotation showed (a) the source `rotation` is not the API `rot` — the y-flip swaps 90 and 270, and (b) the `Symbol` and `Name` attributes each carry their own offset/align/rotation per orientation rather than inheriting the component's. Horizontal-exit markers looked perfect throughout, which is exactly why it survived a full verification pass: nets and designators matched, so every structural gate went green while the drawing was visibly wrong.

**Suggested improvement:** (applied) When reverse-engineering a format, probe every value of a discrete parameter, not just the default; then assert the generator reproduces all measured cases before writing to the live document.

**Principle:** A sample at the default value tells you nothing about how a parameter behaves — and defaults are the case most likely to be degenerate (identity rotation hides both a coordinate-sense flip and per-attribute overrides). Enumerate the discrete cases, and make the measured table the test oracle. Structural checks (counts, names, netlists) cannot catch orientation errors, so geometry needs its own visual or table-based verification.

### Observation 18: When the tool fights your output, change the design so the tool has nothing to fix

**Status:** ACTIONED — 2026-08-02. Solver now guarantees every net carries one visible name (single port on a horizontal exit for otherwise-unmarked nets; vertical-only chains degrade gracefully); `schsource.hide_net_labels` thins the rest in the same write. Marker-less nets on Stratos-2: 14 -> 4. Lint clean, regression PASS.
**Date:** 2026-08-02
**Session context:** User crops showed net names stacked 4-5 deep on vertical wires (CAN_TERM_MID, VEXC_SNS) overlapping components and each other.
**Skill:** schematic-generation / schgen.py / schsource.py
**Type:** internal
**Phase/Area:** Schematic generation / readability

**Issue:** The generator treated a fully-routed net as "self-evident" and deliberately left it unlabelled. EasyEDA disagrees: it auto-paints the net name on EVERY segment of any net that has no named marker, so the tidiest-looking design choice produced the worst clutter. Hiding the labels via the wire's `valueVisible` attribute worked for 372 of them but was silently overridden for exactly the marker-less nets — fighting the app write-by-write was unwinnable. Two further missteps on the way: I tested "add a port to suppress it" without re-running the hide afterwards, so a valid fix looked like a failure; and the first version of the rule placed the new port on whichever pin came first, landing five of them on top of components.

**Suggested improvement:** (applied) Make the invariant the app wants part of the design — every net gets exactly one marker — instead of suppressing the symptom. Where the invariant genuinely cannot be met (a net living entirely inside a tight vertical chain), degrade explicitly rather than force a placement that clashes.

**Principle:** If a tool keeps regenerating something you keep deleting, it is asserting an invariant — satisfy it in the design rather than fighting it in post-processing. And when a fix appears not to work, check that the test actually exercised it end-to-end before discarding the hypothesis; a stale intermediate step can make a correct fix look wrong.

## 19 — a node drawn as a daisy-chain has nowhere to put its name (2026-08-02)

User cropped the CAN split termination: `CAN_TERM_MID` painted 5× down one
tall column. Netlist was CORRECT (`R_T1.2 R_T2.2 C_T.1`) — purely a drawing
defect, and worth checking before assuming a short.

Root cause chain, each link a real bug:
1. `R_T1/R_T2/C_T` were three loose `side:right` passives on `stack_if`, so
   `central-ic` column-stacked them and the 3-pin node daisy-chained.
2. A daisy-chain leaves no free perpendicular gap, so the net could not carry
   a port; `side_plan` skipped it (`if not horiz: continue`).
3. Unmarked ⇒ EasyEDA auto-paints the name on EVERY segment.

Fixes: `series-tap` template (series pair + tap off the midpoint = a real
tee), and `_junction_port` — a node's stubs all aim inward, so its name has
to ride a SPUR off the routed tee, never a stub end.

**Generalizable:** a fallback in a quality rule is a bug in disguise. The SOP
said "every net gets one visible name" but degraded to "…unless there's no
room". The user read that as "sometimes ports, sometimes labels — is there an
SOP?" There wasn't. Fix the layout so the rule can always hold; assert
`nets with NO visible name: none`.

## 20 — fewer markers is not the goal; a readable page is (2026-08-02)

Having built per-block grouping (wire same-block pins together, one port
instead of N), I applied it everywhere. It removed 15 redundant ports and
created ~8 elbows snaking across `stack_if` — the exact spaghetti the user
has objected to all session. User's rule: *"create an internal interconnect
only if it can be added without cluttering the chart; otherwise keep
components separate with net ports."*

`_clean_interconnect()` now accepts a straight RUN or a proper TEE and
nothing else. I over-applied a good idea because I optimised the metric I
could count (ports) instead of the one that mattered (legibility). When a
change trades one countable thing for an uncountable one, LOOK at the render
before rolling it out.

## 21 — a write is not evidence; only a read-back is (2026-08-02)

Three separate "success then revert" failures in one session: `modify()`
returned the new designator with 77/83 reverting to auto-annotation seconds
later; every wire in the first draw chunks threw `create failed!` while the
identical call worked by hand; label thinning reported 400 thinned and came
back visible. All are the app still settling after a big redraw.

Also self-inflicted: I round-tripped the document source to unstick a hung
netlist export and thereby clobbered the designators — the exact trap
`easyeda-document-source-format` warns about. **Read the memory before
reaching for the workaround it documents.**

Now: `assign_designators_settled` (apply→read→repeat), `_draw_chunk` retry,
and `schgen --repair`. Verification never trusts a return value.

## 22 — a guard that shares the rule it guards cannot fail (2026-08-02)

Annealing pass: turned the two defects the user caught by eye into automated
gates in `schcheck.py` — `UNNAMED-NET` and `MESSY-INTERCONNECT`.

Then tested whether they actually fire, by disabling the solver rule each one
guards. `MESSY-INTERCONNECT` reported **0 hits** with the rule fully removed.
Cause: the checker called `schgen._clean_interconnect(ps)` — the same function
the solver uses — looked up at call time. Monkeypatching the solver patched
the checker too, so the guard tested nothing. Bound at import; it now reports
15 hits on the regression. `UNNAMED-NET` verified the same way (1 hit).

**Generalizable:** a verifier that imports its criterion from the thing it
verifies is a tautology. Bind it independently, and always demonstrate a new
gate FAILING before trusting it. "Tests pass" after adding a test is only
meaningful if you have seen that test go red.

Second lesson from the same pass: I renumbered a markdown list with
`str.replace(..., count=1)`, which silently hit the FIRST match in the whole
file — corrupting two unrelated numbered lists. The file was untracked, so
git could not undo it. Scope structural edits to the section you mean, and
check `git status` for untracked files before relying on being able to revert.

## 23 — the pipeline had no reverse gear (2026-08-02)

User asked for co-pilot mode: they edit EasyEDA directly, I absorb the changes
instead of reverting them. The pipeline was strictly one-way and `schgen`
WIPES the sheet first, so every hand edit was destroyed on the next run and
nothing ever read the document back.

Built `schsync.py` (pull / diff / guard) and wired the guard into schgen so it
REFUSES to wipe over unabsorbed edits. Two false-diff traps found by
measuring rather than assuming: the API reads back a rotation mirrored from
the one passed to `create()` (0->0, 90->270, 270->90), which reported all 42
vertical passives as "rotated"; and marker glyphs are components too, giving
344 "parts" instead of 83.

**Generalizable:** a generator that owns its output is fine until a human
touches it. The moment a second author exists, READ BEFORE WRITE becomes
mandatory and the destructive path needs a guard, not a warning in a doc.
Also: validate a differ by proving it reports NOTHING on an unchanged sheet
before trusting what it reports on a changed one — zero false positives is
what makes the real signal visible.

Ordering fix that fell out: designators must be the LAST live mutation. The
app's annotation pass fires seconds after a redraw, so settling designators
and then running a ~2 min label sweep let annotation clobber all 77 again.
Sequence: draw -> markers -> hide labels -> designators.

## 24 — diff against what you WROTE, not against your model of it (2026-08-02)

Asked to make sure co-editing was complete, I ran `schsync diff` and it said
"no hand edits". Rather than report that, I audited what the differ could
actually SEE. It compared only designator/lcsc/x/y/rot — so a changed
resistor value, a swapped footprint, a mirrored part, a renamed designator, a
hand-placed net port and any wire redraw were all invisible. "No changes"
was a much weaker statement than it sounded.

Root cause: I was diffing the live sheet against the **IR**, which is a lossy
model of the sheet. It can only ever surface changes the model represents.
Fix: `schsync baseline` snapshots EVERYTHING we wrote (parts with values/MPN/
footprint/mirror/uniqueId, markers, wires, netlist) and `changes` diffs
against that, so edits nobody anticipated still show up. schgen writes the
baseline after every run and its guard prefers it.

Two details that mattered: keying on `uniqueId` rather than designator turns
a rename into RENAMED instead of a spurious delete+add; and the guard was
re-tested by doctoring the baseline rather than by running the destructive
path (the mistake from observation 23).

**Generalizable:** when a checker reports "nothing wrong", the useful question
is not "is that true?" but "what is this incapable of noticing?" A verifier
built on a lossy model inherits its blind spots and reports silence for them.

Also recorded: a MOVE must not be absorbed as a coordinate. The plan is
deliberately coordinate-free, so a user moving a part is a signal the solver
placed it wrong — fix the rule, don't copy the value.

## 25 — a snapshot that cannot speak about X is not evidence that X was deleted (2026-08-02)

**Issue.** Running the new watcher's differ against a genuinely older
`live.json` produced **593 "changes"**: 80 rows of `MFR U10 'ADI(亚德诺)' ->
None` because that snapshot predated the `mpn/mfr/footprint/value` fields, and
261 rows of `MARKER GONE` because it predated marker capture entirely. Every
one was false. Worse, `schgen`'s pre-wipe guard counts changes — so a stale
baseline would have made regeneration *impossible* while claiming the user had
edited 593 things.

This is the third appearance of one failure mode, after
`easyeda-verifier-needs-degenerate-guard` ("all 51 nets disconnected" from a
transient empty read) and `swap-strands-pins-two-hops-away`. **Absence of data
kept getting reported as deletion of data.**

**Suggested improvement.** Two guards, both in `schsync.changes_structured`:
a field that is `None` on *every* part of one side is a schema gap, not an
edit; a section **absent** from a snapshot is not an emptied section. The
second distinction is load-bearing — `"markers" not in snapshot` is silence,
`snapshot["markers"] == []` is a real and alarming change, and collapsing them
would hide a genuine wipe. 593 rows became 2 honest ones.

Then the mandatory second half: re-run the differ against a *simulated* edit
set to prove the guards suppress nothing real. 14/14 classes still detected,
0 SCHEMA rows. A guard added without that check just trades false positives
for false negatives, which are worse because they are silent.

**Principle.** When a comparison spans two versions of your own data format,
distinguish *"this side has nothing to say"* from *"this side says nothing is
there"*. Encode it as absence-of-key vs empty-collection, never as a single
falsy test. And every suppression rule owes you a test that it still lets the
real signal through.

## 26 — ship the check, not the assumption (2026-08-02)

**Issue.** The watcher rests entirely on one unproven claim: that EasyEDA's
document-source hash is *stable* when nobody is editing. If the serialiser
embedded a timestamp, the hash would move every poll and the watcher would
pull continuously. I could not test it: with no document open, the API cannot
open one (`openProject` throws, `openDocument` no-ops, `getAllProjectsUuid`
returns `[]` in local-projects mode, and synthetic pointer/dblclick events do
not drive the Recent-Design table). I burned several attempts trying to force
it, including a CDP relaunch that closed the user's app and failed to open the
debug port.

**Suggested improvement.** Stop trying to force the verification; convert it
into a product feature. `schwatch verify` samples the fingerprint N times and
reports STABLE/UNSTABLE — a 15-second check anyone can run once a sheet is
open. Then make the system safe *without* the assumption holding: a
`--min-sync` floor between full pulls, plus a noise counter that widens the
floor automatically whenever a sync finds no changes. If the hash turns out
noisy, the cost is bounded and self-limiting rather than a pull storm.

State it plainly in CLAUDE.md and SKILL.md as "**`verify` is unrun**" instead
of letting the reader infer it was tested along with everything else.

**Principle.** When an environment blocks a verification, the deliverable is
the verification *command* plus a design that degrades safely if the
assumption is wrong — not a confident claim, and not an unbounded loop resting
on an untested premise. Say which parts are verified and which are not; the
distinction is the useful information.

## 27 — the check I shipped instead of the assumption failed on first run (2026-08-02)

**Issue.** Observation 26 recorded that I could not verify fingerprint
stability, so I shipped `schwatch verify` plus a bounded-cost fallback rather
than a confident claim. The moment the user reopened the project, `verify`
returned **six different hashes for six polls of an untouched document**. The
assumption was simply wrong, and the entire watcher would have re-pulled the
whole sheet every four seconds forever.

Two details made it worth the diagnosis rather than a guess:
- The culprit was ONE record. `DOCHEAD` regenerates `client` (fresh 16-hex id)
  and `updateTime`/`version` (ms timestamps) on every serialise call.
- **All three are fixed-width**, so `src.length` was 1538508 on every single
  call. A length or size check — the obvious cheap sanity test — detects
  nothing. Only a content hash exposed it, and only a diff of two back-to-back
  reads *inside the app* localised it to line 0.

Excluding that record made two reads 4 s apart byte-identical.

Then the same run surfaced a second instance of the same species: markers
compared as raw float tuples reported "37 added, 37 removed" on an untouched
sheet, deltas ±0.000000 — API float noise. Quantising to `MOVE_TOL` fixed it,
and a three-case test (ULP / 0.4 unit / 10 unit) proved the fix does not
swallow a real move.

**Suggested improvement.** When a system's correctness rests on "X is stable",
write the stability probe *first* and run it before building on X. And probe
with a **content hash, never a size** — the failure modes that matter most are
the ones that keep the size constant.

**Principle.** Shipping the check instead of the assumption is not a
consolation prize for being unable to test; it is the thing that catches you.
Both defects here would have been invisible in normal use — the watcher would
have "worked", just pulled constantly and cried "37 edits" forever, and the
user would have learned to ignore it. A change detector that cries wolf is
worse than none, because it launders real signal into noise.

## 28 — "you created a short" was my sentence, and it was wrong (2026-08-03)

**Issue.** I reported a `SHORT: +3V3 touches TEMP1_ADC` from a regression run
on the *predicted* regeneration. The user read it as a defect on their board
and asked me to clear it. Their sheet had never had a short: 0 merges across
442 real segments, netlist PASS against expected, 63 nets / 314 nodes
unchanged. I had written "regenerating would create a short" in a paragraph
that also discussed their edits, and the distinction between *the sheet* and
*what a regenerate would draw* did not survive the reading.

Cost: the user went looking for damage in their own work that did not exist.

**Suggested improvement.** When a finding is about a HYPOTHETICAL artifact —
a predicted layout, a proposed patch, a dry run — the subject of the sentence
must be that artifact, never a bare verb. "A regenerate would draw a short"
is still ambiguous next to a paragraph about the user's edits; "your sheet is
clean; the *regenerated* layout would short" leads with the reassurance.
State the safety verdict on the real artifact FIRST, then the hypothetical.

**Principle.** Anything that sounds like "there is a short in your design"
will be read as being about the thing the user owns. Findings about
not-yet-existing artifacts need the subject stated in every sentence, and the
status of the real artifact stated before them.

## 29 — the user's "workaround" was the missing constraint (2026-08-03)

**Issue.** Absorbing the hand-packed floorplan captured 21 block origins and
flagged 4 parts that had moved *within* their blocks as "a template problem,
not a floorplan one" — correct, but I treated them as a residual to report
rather than information to use. Diagnosing the predicted short then showed
`C_FA`'s stub was collinear with `C_SD1`'s at the template position, and that
the user's 215-unit cap move was *precisely* what separated them. The four
"stray" moves were not sloppiness around my model; each was a fix for a
collision my model would otherwise create.

**Suggested improvement.** Two changes. First, `absorb_floorplan` now records
a per-part `nudge` instead of only warning — the template still lays the
block out and only the deliberate deviations replay on top. Regression went
FAIL(1 short + 1 marker-on-wire) -> PASS. Second, the justification for
storing a coordinate at all had to be earned, not assumed: measured 361/361
live pins against cache prediction at **0 units deviation**, so a stored
offset reproduces the sheet exactly rather than approximating it.

**Principle.** When a human's manual edit deviates from what your model would
produce, the deviation is a constraint your model is missing, not noise to be
filtered. Before dismissing it, check whether the model's own output at that
spot is defective — here it was, and the user had already solved it.

## 30 — the converter's own repair layer was the argument against it (2026-08-03)

**Issue.** Asked to learn datasheet reading from a local MinerU/marker/surya
PDF-to-Markdown pipeline, the obvious move was to adopt it. Reading its
`post_processor.py` inverted the conclusion: ~840 lines exist purely to undo
damage its own extractor caused — spaced decimals, false math, garbled URLs.
For prose that is a fair trade. For a datasheet, where the payload is
*numbers that set component values*, paying an ML transcription tax on data
that is already sitting in the PDF's embedded text layer is backwards.
Measuring the cache settled it: every multi-page datasheet here has a text
layer on essentially every page; the only OCR case is a 1-page mechanical
drawing. So OCR is a case to DETECT, not a pipeline to build.

**Suggested improvement.** Split extraction by artifact rather than by
document, because the failure modes are different in kind: figures must be
LOOKED at (crop + high DPI), numbers must come from the text layer
(`find_tables`, exact), curves must be digitized from their vector polylines
against a fitted axis. Built all three into `datasheet.py`. Validation was
available for free and worth taking: a MAX31865 PT100 curve has independent
ground truth in IEC 60751, and digitization landed 0.03–0.8% — roughly an
order of magnitude better than reading the plot by eye. The gate matters more
than the feature: when the axis fit fails, the tool prints the ticks it
actually read and refuses to emit numbers.

**Principle.** When evaluating a tool to adopt, read its repair layer first.
The bugs a codebase works around are a precise description of what it gets
wrong, and whether that error budget is survivable depends entirely on what
your payload is. Prose tolerates a mangled decimal; copper does not. And when
a technique's output can be checked against a physical standard, check it —
"the curve looks right" and "0.09% against IEC 60751" are not the same claim.
