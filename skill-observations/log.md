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

### Observation 19: Parallel research subagents are a single point of failure under a shared session quota

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Researching PCB layout methodologies (pours, routing algorithms, rules automation) to synthesize knowledge/pcb-layout-methodology.md
**Skill:** task-observer (workflow pattern; applies to any research fan-out)
**Type:** open-source
**Phase/Area:** Research delegation / agent fan-out

**Issue:** Three parallel web-research subagents were launched for independent research topics. All three terminated early with "session limit" API errors, returning zero findings — the burst of parallel API traffic exhausted a shared quota. The main loop still had budget: a lean inline pass (6 targeted WebSearch/WebFetch calls against primary sources) recovered all load-bearing facts at a fraction of the cost.

**Suggested improvement:** When fanning out research subagents, (a) treat the fan-out as best-effort and always have the inline-lean-pass fallback ready: a handful of primary-source fetches (official docs, repo README/source-doc files) verifying only the load-bearing claims, with everything else drawn from existing sourced knowledge and flagged by confidence; (b) prefer fewer, tightly-scoped agents over broad parallel sweeps when quota state is unknown.

**Principle:** Parallel delegation multiplies API burn against a shared quota, so it fails all-at-once rather than gracefully. Design research tasks so they degrade to a cheap inline verification pass — verify the few facts an automation will rely on, and label the rest by evidence tier instead of re-deriving it.

### Observation 20: Locked internal data can be substituted by a public sibling artifact plus fit-verification

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Adding real vendor symbol artwork to the Plan/Live schematic renderers (schartwork.py)
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Offline rendering / data acquisition

**Issue:** The needed data (EasyEDA Pro symbol graphics) was locked behind APIs that are permission-gated, hang headlessly, or sit in encrypted project storage. The working solution fetched a DIFFERENT but related artifact (the std-edition symbol from the vendor's public API) and verified it against measured ground truth (pin coordinates from the symbol-metrics cache) with an affine fit, accepting it only at near-zero residual. All 18 fits so far were exact, proving the two artifact families are 1:1.

**Suggested improvement:** schematic-generation skill: when a rendering/geometry data source is inaccessible, look for a public sibling artifact keyed by the same id (LCSC code) and gate its use on a deterministic fit against already-measured ground truth, falling back per-item when the fit fails. Also record dead-end API probes in a memory immediately - the probe cost is the expensive part.

**Principle:** A substitute data source is safe exactly when you can verify it against ground truth you already trust, item by item, with a quantitative gate - provenance matters less than a passing fit, and the fit doubles as the alignment calibration.

### Observation 21: A fallback identity key must be applied symmetrically or it fabricates edits

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Drawing the camera-trigger addition to the live Stratos-2 schematic (schgen), then re-syncing the change watcher
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Co-editing / change detection (schsync.changes_structured)

**Issue:** Immediately after a clean, fully verified schgen run, the watcher reported "202 LOCAL EDIT(S)" - every part as both PART ADDED and PART DELETED. Cause: the part identity key falls back from uniqueId to designator when uniqueId is missing, but it was applied per-record, so the baseline snapshot (uniqueId "") keyed as "@U10" while the live pull (real ids) keyed as "gge2". No key ever matched. A field-level guard for exactly this class already existed in the same file, but it tested for None and these were empty STRINGS, and it did not cover the identity key at all.

**Suggested improvement:** schematic-generation skill, co-editing section: state that identity keying must be decided once for BOTH sides (if either snapshot lacks usable ids, both fall back to designator), and that emptiness tests must cover "" as well as None. After changing any detector, re-run the simulated-edit battery to prove each class is still caught.

**Principle:** A per-record fallback in a comparison is a silent asymmetry: each side is individually reasonable while the comparison between them is meaningless. Any defaulting inside a differ must be resolved globally before comparing - and because a broken detector fails by reporting MORE, not less, "it produced output" is not evidence it works.

### Observation 22: Relaxing a validation gate needs a reject-battery, or it silently over-rejects instead

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Fixing the Raspberry Pi Pico 2 symbol artwork, rejected because the vendor's public symbol lacks 5 test-point pads the Pro symbol has
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Offline rendering / artwork verification (schartwork.fit_to_pins)

**Issue:** A strict "every pin must exist in the source symbol" rule rejected an otherwise exact 44-pin fit over 5 extra pads, so a 49-pin MCU rendered as a grey box. Relaxing it to fit on the pin INTERSECTION with a coverage floor needed two new constants; the minimum-pairs floor was set to 3 by reflex, which would have silently rejected EVERY 2-pin passive (resistors, capacitors, inductors) on their next fetch. This was caught only because a reject-battery was run over both directions - wrong-symbol pairs that must fail AND ordinary parts that must pass.

**Suggested improvement:** schematic-generation skill, verification section: when loosening or tightening any accept/reject gate, run a battery covering both must-accept and must-reject cases, including the smallest legitimate input. Also record WHAT the gate is actually for - here identity is already guaranteed by the LCSC key, so the fit is a variant check, which is what makes a 2-sample fit legitimate.

**Principle:** Every change to a validation threshold moves two boundaries, not one. Testing only the case that motivated the change proves the new pass and hides the new failures - and an over-strict gate degrades silently (a fallback renders, nothing errors), which is exactly the kind of failure no one reports.

### Observation 23: Two self-settling steps can still fail together; settle them against each other

**Status:** OPEN
**Date:** 2026-08-04
**Session context:** Re-drawing the Stratos-2 schematic after adding the camera-trigger block; net labels reappeared on the sheet twice
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Live draw finishing steps (schgen label hiding + designator assignment)

**Issue:** Two finishing steps each had a settle loop (apply -> re-read -> retry) and each reported success, yet the sheet still ended with 412 net labels painted. They interfere in OPPOSITE directions: assigning designators makes the app re-paint per-segment net names, while the app's annotation pass overwrites designators for seconds after a redraw, so neither can simply run last. Each loop converged against its own metric and then had its result undone by the other.

**Suggested improvement:** schematic-generation skill: replace "designators go LAST" with "the finishing steps are settled AGAINST EACH OTHER" - alternate hide -> designators, then RE-READ the labels after the designator step, repeating until a full pass leaves both clean (schgen.finish_sheet). Verify by independent read-back, never by the tool's own success line.

**Principle:** Per-step convergence does not compose. When two operations each perturb the other's postcondition, verifying them separately proves nothing about the final state - the loop has to close around the PAIR, and the acceptance test has to be re-run after the last write, not after each one.

### Observation 24: Check a fixed part's absolute maximums against every interface requirement before designing

**Date:** 2026-08-05
**Session context:** New N600 BLDC fan controller board. The requirements doc fixed the motor controller IC (Allegro A89307) and separately specified "PWM pin must support a 10V logic level".
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** Requirements intake / pre-plan gate, before any block-level plan is authored

**Issue:** The requirements named one fixed part and then stated interface requirements as if they were free
parameters. Pulling the A89307 Absolute Maximum Ratings table revealed `Logic Input Voltage Range (SPD, BRAKE,
DIR) = -0.3 to 6 V`, with V_IH specified 2 to 5.5 V. The requested 10 V logic level on the PWM/SPD input is
~1.7x the pin's absolute maximum — wiring the connector straight to SPD, which is the obvious reading of the
requirement, destroys the IC on first use. The conflict is invisible unless the abs-max table is read
specifically against each stated interface requirement; it does not surface from the pinout, the typical
application diagram, or the functional description, all of which were read first and looked fine. A second
instance in the same document: FG (also on the connector) has a 6 V output abs max, so it cannot be pulled
up to the same 10 V rail the PWM interface implies.

**Suggested improvement:** Add a requirements-intake gate to the schematic-generation skill, ahead of the
block-level plan: for every part the requirements FIX (rather than leave open), extract the Absolute Maximum
Ratings table and cross-check each externally-facing requirement (logic levels, drive currents, supply range,
connector-exposed pins) against it. Any requirement that exceeds an abs max becomes an explicit interface
block in the plan (level shifter, clamp, buffer) rather than a direct connection, and gets surfaced to the
user as a requirement conflict. Pair with the existing datasheet-layout skill's fetch->locate->extract loop:
abs-max is a `tables` extraction (exact numbers from the text layer), not a `figures` read.

**Principle:** A fixed part converts requirements into constraints. When a spec names a part AND states an
interface requirement, the two are claims about different things and can silently contradict — the spec
author reasoned about the system, not the die. The absolute maximum table is where that contradiction shows
up, and it must be read as a checklist against the stated requirements, not skimmed as background. Every
connector-exposed pin of a fixed part is a survivability question before it is a functional one.

### Observation 25: Distributor parametric fields cannot decide a gate-driver-limited MOSFET choice

**Date:** 2026-08-05
**Session context:** Selecting the 6 power MOSFETs for the N600 fan controller, driven by an A89307
whose gate drive is current-limited to 53.7 mA typ and whose dead time is 400 ns.
**Skill:** datasheet-layout
**Type:** open-source
**Phase/Area:** Part selection, between "search LCSC" and "commit the part to the plan"

**Issue:** The LCSC/EasyEDA `otherProperty` parametric fields carry `RDS(on)=x@10V` and
`Gate Charge(Qg)`, and I ranked five candidates on exactly those two fields. Both are the wrong
fields for this decision, and the ranking they produced was wrong:
(a) **R_DS(on) is quoted at V_GS = 10 V, but this driver outputs ~6.9-7.3 V.** The manufacturer
datasheet specifies the same part at 7.5 V and 6 V; for the SiR626DP that is 1.7 / 2.0 / 2.6 mohm.
Designing off the 10 V column understates conduction loss by ~50%.
(b) **Switching loss and shoot-through risk are set by Q_gd, not Qg, and no distributor field
carries Q_gd.** Ranking on total Qg picked the SiR870ADP (Qg 25.5 nC "better" than SiR626DP's 68 nC).
The real datasheet numbers invert it: Q_gd is 10.6 nC vs 8.2 nC, so the "worse" part actually
switches *faster*. The SiR626DP's larger Qg is nearly all Q_gs, which lengthens turn-on delay but
not the lossy V_DS transition. Correcting both errors moved total loss from 5.7 W to 3.1 W and
changed the selected part.
(c) The distributor's headline Qg and the datasheet's electrical-table Qg disagreed (25.5 vs
53.5 nC) because they are at different V_DS test conditions — a silent mismatch if only one is read.

**Suggested improvement:** Add a "parametric search narrows, datasheets decide" step to the
datasheet-layout skill: distributor fields may produce the *candidate list*, but any part whose
selection depends on switching behaviour must have Q_gd, Q_gs and the R_DS(on)-vs-V_GS table read
from the manufacturer datasheet before it enters the plan. Add the concrete gate-driver checklist:
(1) what voltage does the driver actually put on the gate — look it up, don't assume 10 V;
(2) t_transition = Q_gd / I_drive, and compare it against the controller's dead time;
(3) compute conduction from the R_DS(on) column nearest the real gate voltage, derated for T_J.
Note that `datasheet.py tables --pages 1-2` gets all of this in two calls.

**Principle:** Distributor parametric fields are a search index, not a spec. They flatten a
multi-condition device into one number chosen for comparability, and the condition they choose is
often not the one the design operates at. Whenever a part is selected against a *driver's*
limitation rather than its own rating, the deciding parameter is usually one the index does not
carry at all — which means a ranking built from the index will look complete and be wrong.

### Observation 26: A shared invariant implemented on only one of two code paths reads as an unfixable clash

**Date:** 2026-08-05
**Session context:** First preview compile of the N600 fan controller. The overlap lint reported
`label U1 covers DIR wire` and would not clear.
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** schpreview overlap lint / schgen wire builders

**Issue:** I widened the label-slide search in `part_label_candidates`, recompiled, and the lint
reported the identical clash — which looked like "the solver genuinely cannot place this label."
It was not. `schgen` has two wire builders, `build_routed_wires` and `build_wires`, selected by
`ir["auto_route"]`. `build_routed_wires` ends with `repair_markers()` + `repair_labels()`;
`build_wires` ended with neither. `part_label_box()` returns `pl["_label"]` when repair has run and
otherwise the *first, unrepaired* candidate — so on an unrouted board every designator kept the slot
guessed before any wire existed, and the previewer's lint faithfully reported the result as a clash
that no amount of candidate-widening could fix. Two fixes were needed and only one was visible:
call `repair_labels` from `build_wires` too, and scale the slide range with the part's pin-field
extent (a fixed +-60 cannot clear a 28-pin QFN's ~190-unit y span). The diagnostic that broke it
open was grepping which functions the previewer actually calls, not re-reading the placement code.

**Suggested improvement:** In the schematic-generation skill's "Debugging a clash" section, add a
first step before any solver edit: **confirm the code path under test is the one that runs.** Check
which builder the IR selects (`auto_route`), and grep the previewer for which shared geometry
function it calls. Add a note to the standing quality rules that rules 1-11 are invariants of the
DRAWN sheet and must hold on every builder path, not only the routed one — when adding a repair or
scoring pass, grep for sibling entry points and apply it to all of them.

**Principle:** When a fix provably lands and the symptom does not move, the first hypothesis should
be that the code under test is not the code being exercised — not that the problem is harder than it
looked. Systems with two entry points for the same job drift: the actively-developed path
accumulates the invariants, the quiet one silently keeps the old behaviour, and the difference
surfaces as a defect that appears unfixable because the fix is being applied to the wrong branch.

### Observation 27: The plan key that turns on wiring is absent from the documented plan schema

**Date:** 2026-08-05
**Session context:** Authoring the first plan.json for the N600 fan controller from the schema in
schlayout.py's docstring and the 555 example.
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** "Authoring the plan" / schlayout plan schema

**Issue:** My first plan compiled and passed schplan, but produced a sheet where every signal net was
a stub plus a net port and no in-block interconnect was drawn at all. The cause is
`plan["route"]` -> `ir["auto_route"]`, which selects the MST router and the whole repair chain. That
key appears nowhere in the plan-schema block of schlayout.py's docstring, nowhere in the skill's
"Authoring the plan" section, and not in `examples/555-astable.plan.json`. The only board that sets
it is Stratos-2, so the reference the skill points at ("the reference, 83 parts") has it while the
worked example a new board is most likely to copy does not. I found it by grepping for `auto_route`
after noticing the previewer chose a different builder. Turning it on changed the sheet
substantially -- unrouted MST edges and caption fallbacks both dropped, and in-block tees appeared.

**Suggested improvement:** Document `"route": true` in the plan schema block in schlayout.py's
docstring, add it to `examples/555-astable.plan.json`, and mention it in the skill's "Authoring the
plan" bullet list alongside templates and net classes. Better still, make it the DEFAULT (the
solver, the standing quality rules and every gate assume a routed sheet) and require an explicit
`"route": false` for the stub-only mode. Worth also having schlayout print which mode it compiled in,
so the choice is visible in the run output rather than inferred from the drawing.

**Principle:** A default that silently selects a materially different output is a documentation bug
even when every gate still passes -- the checks all ran green on a sheet that was missing the feature
I thought I had asked for. When a worked example and the production reference differ in a
behaviour-changing key, newcomers inherit the example's behaviour and the reference's expectations.

### Observation 28: The anti-wipe guard fires on every FIRST draw, training the --force habit it exists to prevent

**Date:** 2026-08-05
**Session context:** First live draw of a brand-new board (N600 fan controller, 47 parts) into an
empty EasyEDA sheet.
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** schsync guard / schgen pre-wipe refusal

**Issue:** `schgen` refused to draw with `REFUSING TO WIPE: 47 live edit(s) are not in the plan`,
listing all 47 planned parts under `PARTS REMOVED from the sheet (still in the plan)`. With no
`baseline.json` yet, the guard falls back to the live-vs-IR diff, where "in the IR, absent from the
sheet" is classified as a removal the user must have made. On a first draw that condition is
universal and unavoidable: the sheet is empty precisely because nothing has been drawn yet. The
sheet actually held one blank component and zero wires -- there was nothing to protect. So the very
first action on every new board is `--force`, which is the exact reflex the guard is built to
prevent; by the time a real edit needs protecting, `--force` is muscle memory.

**Suggested improvement:** Make the guard distinguish "the sheet has content that is not in the
plan" from "the sheet is empty". Concretely: when there is no baseline AND the live sheet has no
wires and no components carrying a designator or supplierId, report `first draw -- nothing to
protect` and proceed without `--force`. Removals should only count as protected edits when the
sheet also contains parts the plan does not know about, or when a baseline exists. Until that
lands, the skill's "Gates before touching the live sheet" should name the first-draw case
explicitly, so `--force` there reads as the documented path rather than as overriding a warning.

**Principle:** A safety interlock that fires on a routine, unavoidable action stops being a signal
and becomes a step to click through. The cost is not the false positive itself but the habit it
builds: every guard should be silent in the case it does not care about, or it erodes exactly the
caution it was added to enforce.

### Observation 29: A name-driven netlist check cannot see that every symbol is missing

**Date:** 2026-08-05
**Session context:** First live draw of the N600 fan controller. schgen finished with
`VERIFY PASS -- live netlist matches the IR`; the user looked at the sheet and said the labelling
was not done.
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** schgen bulk marker write / post-draw verification gates

**Issue:** schgen printed `bulk: +120 markers, 356027 -> 563150 bytes`, `bulk-wrote 120 markers
(55 ports + 65 flags)`, and then a clean netlist VERIFY PASS. The live document contained **zero**
marker glyphs -- no ground symbols, no power flags, no net ports anywhere on a 47-part sheet.
`schsource.add_markers` returned `write_source(...)`'s boolean and never read back; the byte figure
it printed was the length of the string it had BUILT, not of anything the app kept. The verification
could not catch it: a wire's `net` parameter is a global label, so connectivity is name-driven and
every net was electrically correct while being completely invisible. Every downstream gate agreed --
netlist PASS, and `schwatch` then reported "in sync with baseline" because schgen had saved the
baseline from the same unverified state. Root cause is the documented setDocumentSource refusing
state, in a variant that returns **True** rather than False. Confirmed by isolation: a single marker
also vanished; creating a flag through the API first (so the glyph symbol existed in the document)
did not help; `createNetFlag`/`createNetPort` worked fine at ~2.4-3.2 s each.

**Suggested improvement:** (1) `add_markers` must verify by read-back -- count `MARKER_PART`
occurrences before and after, retry when nothing landed, and refuse to retry on a partial write so
it cannot duplicate. (Done.) (2) schgen's post-draw gate should assert **marker count**, not only
the netlist: `drawn glyphs == len(ports) + len(flags)`, failing loudly otherwise. (3) The skill's
"Gates before touching the live sheet" should state that the netlist oracle is blind to symbol
presence, so a visual or count-based check is not optional. (4) Add an automatic fallback: when the
source write will not persist, fall back to the incremental API for markers -- ~3 s each was
affordable here (120 in ~6 min), and the skill's "does not scale" warning was measured on a much
more populated sheet, so the cost should be MEASURED at run time rather than assumed.

**Principle:** A checker can only fail on what it can observe. When connectivity is carried by names
rather than geometry, a netlist comparison stops being evidence about the drawing -- it will certify
a sheet that is electrically perfect and humanly unreadable. Every verification needs to be asked
what it is structurally incapable of seeing, and that gap covered by a different kind of check;
"all gates green" is a statement about the gates, not about the artifact.

### Observation 30: Relaxing a rule exposes the obstacle its rarity was hiding

**Date:** 2026-08-05
**Session context:** Changing the schematic solver so two-pin parts get wired directly instead of
being separated by net ports (user directive), then running the regression.
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** solver rules / _place_captions

**Issue:** The rule change itself was small and worked first time. What broke was somewhere else:
`schcheck` immediately failed with `MARKER-ON-WIRE: caption GNSS_RF covers GNSS_ANT`. Investigating,
`_place_captions` had **never included wires in its obstacle set** -- only ports, flags, part bodies
and part labels. That bug had existed all along and never fired, because captions were rare: only a
stub end the router could not connect took one. Wiring more groups produced more captions, and one
landed on a foreign wire, where it reads as that wire's name. I then wasted two cycles "fixing" it
in a NEW repair pass I had added, not noticing that the existing `_place_captions` ran afterwards
and unconditionally overwrote `ox`/`oy` -- my repair was real, correct, and discarded. The tell was
that the chosen offset (-24) was not a member of my own candidate set; that should have been the
first thing I checked, not the fourth.

**Suggested improvement:** Add to the skill's iteration law: when a rule change causes a failure
somewhere unrelated, suspect a **pre-existing latent defect the old rule's rarity was masking**,
and fix it at its source rather than adding a compensating pass. Add a concrete diagnostic to
"Debugging a clash": if a repaired value is not one your code could have produced, something
downstream is overwriting it -- grep for every writer of that field before touching scoring. Also:
before adding a new repair pass, grep for an existing one for that object class; ports, flags,
designators and captions each already have one, and a second pass on the same field is always wrong.

**Principle:** A guard's value is bounded by how often the guarded case occurs. Rules that suppress
a situation also suppress the bugs in the code that handles it, so relaxing a constraint does not
just change behaviour -- it audits every path the constraint used to keep cold. Budget for that:
the change is small, the fallout is where the work is.

### Observation 31: A UI that follows "whatever I selected first" silently shows stale work

**Date:** 2026-08-05
**Session context:** User reported the preview panel "was showing the old board until I refreshed
the page" after a new board (n600-fan-controller) was generated alongside an existing one.
**Skill:** New skill candidate: agent-preview-surface (or an addition to schematic-generation)
**Type:** open-source
**Phase/Area:** Preview/review surface for agent-generated artifacts

**Issue:** Three independent defects stacked into one symptom, and each looked reasonable alone:
(1) the panel initialised its board selection with `setPlanBoard(b => b || boards[0])` -- the `b ||`
is a sensible "don't clobber the user's choice" guard, but it also means a board created LATER in
the session can never be selected, because a value was already set; (2) the file watcher broadcast a
bare `plan-updated` with no board name, so the panel dutifully re-fetched the SVG for the board it
already had; (3) three routes defaulted to a hardcoded board name from months earlier. The user's
manual page refresh "fixed" it only by accident of alphabetical ordering. The failure mode is
particularly bad for an agent workflow: the panel showed a real, current-looking render of the WRONG
artifact, with no indication anything was stale -- the user reasonably concluded the agent had not
done the work.

**Suggested improvement:** For any review surface an agent writes to and a human reads: (a) the
default selection must be the MOST RECENTLY WRITTEN artifact, not the first-discovered or a
hardcoded one; (b) change events must name WHICH artifact changed, so the viewer can follow it
rather than merely re-fetching; (c) follow-vs-pin must be visible and user-controllable, because
both silent behaviours are confusing -- content changing under you, and content NOT changing when
you expected it. Serve mtimes from the listing endpoint so the client can rank without extra calls.

**Principle:** When an agent produces artifacts faster than a human navigates to them, "remember the
user's last choice" inverts from courtesy to concealment. Any viewer of agent output needs an
explicit follow mode, and needs to say which mode it is in -- a stale view that looks fresh is worse
than an empty one, because it reads as evidence that the work was not done.

### Observation 32: A checker built only from failing examples fires on correct work

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

The first cut of `schreview.py`'s rules was written by looking at the block
the user had cropped. Every rule described something wrong with *that* block.
Run over the whole sheet it flagged **16 of 17 blocks**, including a 29-pin IC
for "28 markers for 4 parts" and a 4-pin connector for "4 markers for 1 part"
— both of which are simply what those parts need.

The fix was not to raise the thresholds; it was to re-derive each rule from
the correct case as well as the failing one:

- `MARKER-SOUP` (markers per part) → `LOCAL-NET-UNWIRED` (a net wholly inside
  a block should be drawn, because nothing outside can explain it).
- `PARALLEL-INLINE` restricted to ≥3-pin parts — a row of parallel 2-pin
  parts between two rails is the correct decoupling-bank drawing.
- `DUPLICATE-MARKER` gated on the pins actually being collinear, so it never
  demands a bus bar that is geometrically impossible.
- `RAIL-DIRECTION` demoted to `info` when the pin direction is fixed by a big
  IC's symbol — a defect nobody can fix is not a work item.

**Generalisation:** a rule should be validated against work known to be GOOD
before it ships, not only against the defect that motivated it. Otherwise the
score is dominated by false positives and gets ignored — the same failure
mode as the float-noise marker diff in `schsync` (memory
`absorb-must-also-rebaseline`). Score went 60 → 46 on calibration alone,
before a single layout change.

### Observation 33: A flag only one module reads is a latent geometry bug

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

`mirror` was carried from plan → IR → `schgen` → EasyEDA and honoured
correctly at the draw. But `synth_placed`, `body_corners` and `grown` all
read `cache[p["lcsc"]]` raw, so the **entire offline pipeline** — router,
marker allocator, obstacle boxes, preview, `schcheck` — modelled mirrored
parts unmirrored. Measured error on the live sheet: 40 units on the gate, 20
on drain/source.

It survived because the offline layer and the drawing layer never had to
agree on anything checkable: connectivity is name-driven, so the netlist
verified regardless, and the overlap lint was "clean" against the wrong
geometry. The only evidence was visual — a wire drawn through two symbol
bodies — which is exactly what no automated gate was looking at.

**Generalisation:** when one field is consumed by a subset of the modules
that model the same object, the ones that ignore it don't error — they
quietly compute a different object. Worth an explicit test that the derived
geometry *changes* when the flag is set (`schcheck._mirror_guard`, verified
to fire by disabling `sym()`). Applies to any future placement attribute:
`mirror` today, per-part scale or alternate sub-part next.

### Observation 34: Rules that disagree need weights, not an order

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

Part orientation had accumulated three independent rules — face your column
neighbour (`_chain_orient`), lie horizontal if you feed the IC
(`_column_rot`), supply up / ground down (`_rail_orient`). Each was correct
in isolation. Nothing said what happens when two of them want opposite
rotations, and on R6 in the N600 FG tach buffer they did: "face R7 above you"
vs "VREG points up".

`_best_rot` counted satisfied wants and took the first strict improvement
while iterating 0, 90, 180, 270. Both candidates scored 1, so **rot 90 won by
being tried earlier than rot 270** — the tie was broken by loop order, an
implementation detail with no design intent behind it. It chose the
convention, and the FG net then wrapped around the entire block: down out of
R6, left to the frame edge, up, and back in. The user spotted it immediately
and said to rotate R6 by 180.

The fix was not to reorder the rules or special-case the block. It was to
stop treating them as rules at all: each is now a weighted **vote**
(PARTNER 10 > RAIL 3 > HOME 1 as tie-break) into one scorer over all eight
transforms. PARTNER outranks RAIL because a convention violation costs a
reader one glance, while a pin facing away from its partner costs a wire
across the block — and the convention still decides whenever there is no
wiring evidence, which is the case it exists for.

**Generalisation:** when several heuristics can bear on one decision, an
ordered chain hides the conflict — the earliest branch wins silently and the
resulting bug looks like a layout quirk rather than a missing policy. Scoring
makes the ranking explicit, reviewable and adjustable. The tell that a chain
has this problem: a defect that disappears when you reorder the branches.

Corollary, learned the same round: **a deliberate trade must be recorded.**
When PARTNER overrules RAIL, schlayout marks the part `orient_partner` and
schreview demotes the convention finding to `info` with the reason. Scoring a
correct trade as a defect is how a warning becomes permanent noise — the same
failure as Observation 32.

### Observation 35: A net class that means two different things

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

`class: "power"` / `"ground"` was treated as one thing — "draw a symbol at
every pin, never route it". That is right for GND (22 blocks, 106 pins on
Stratos-2) and absurd for VBAT_RAW, which has **two pins** (J1.1 -> L1.1) and
came out as two facing flags with a gap between them.

Measured across both boards the two populations are completely disjoint:

| local (point-to-point link) | distributed (network) |
|---|---|
| 1-2 blocks, 2-7 pins | 4-22 blocks, 11-106 pins |

So block span separates them with a wide margin and needs no annotation.
`RAIL_SPAN_BLOCKS = 2` now decides, replacing the per-block `rail_bus`
opt-in, which was a manual override wearing the costume of a rule — the
default was "never bus", so every board needed hand-annotation to get the
obvious drawing.

**Generalisation:** when a classification drives a hard behavioural switch,
check whether the class actually has one population in it. Plot the members
against the property the behaviour depends on; a bimodal distribution means
the class is two classes and the switch is wrong for one of them.

**Second-order effect, and the reason this took three attempts:** the same
locality test is needed in TWO places — schgen (should this net be routed?)
and schlayout (should these parts turn to face each other?) — and they must
agree. It also exposed that `compile_plan` builds its own 3-tuple `netinfo`
inline rather than calling `_netinfo()`, so a 4th element added to the latter
silently never reached the templates and every rail defaulted to
"distributed". The isolated function tested correct while the real compile
did nothing. **When a helper exists to build a structure, grep for hand-rolled
copies of it before extending the structure.**

### Observation 36: A guard that could not fire on its own motivating case

**Skill:** schematic-generation · **Status:** OPEN · **2026-08-05**

Writing `WIRED-NET-DOUBLE-NAMED` -- "a net drawn as a wire needs exactly one
name" -- I scoped it with `net not in flag_nets` to keep distributed rails
(GND, VBB) from firing. But `VBAT_RAW`, the two-pin power link whose two
overlapping labels prompted the rule, **is** a flag net. The guard could
never fire on the defect it was written for, and it looked correct because
it reported zero on a board that had the defect.

Two distinct errors compounded:

* the first draft was scoped only by "is it wired", which fired **44 times**
  on the correct Stratos-2 sheet -- the calibrate-against-correct-work
  failure of Observation 32, repeated in the same session it was recorded;
* the correction over-tightened into a condition that excluded the target.

Both were invisible without running the two checks that now open the
rule-change protocol: *does it fire when I break the fix?* and *is it silent
on boards that are right?* Neither takes more than one command, and the
answers were unambiguous -- 0 findings vs. exactly the two expected ones.

**Generalisation:** "reports nothing" is not evidence a gate works; it is
equally consistent with a gate that cannot fire. Every new gate needs a
DELIBERATE FAILURE run -- disable the fix, watch it complain -- before it is
trusted. That is already the standing rule for `schcheck` ("a gate that never
fails is decoration"); the lesson is that it applies to every rule at the
moment of writing, not only to the suite as a whole.

### Observation 37: A peer knowledge base is a claim set, not a knowledge transfer — one of its facts was false on our build

**Skill:** edabridge.py / knowledge base · **Status:** ACTIONED (partial) · **2026-08-05**

Reviewed a sibling toolkit for the same company
([Bhushanv2695/EDA-Agent](https://github.com/Bhushanv2695/EDA-Agent)) — same
target application, same bridge port, same fab, independently built. Its
`knowledge/easyeda_api.md` opens with exactly the right instruction ("note the
verification date on every claim; an unverified claim here is worse than no
claim"), which made it tempting to merge wholesale.

Tested four of its claims live before adopting any:

| Their claim | Result here |
|---|---|
| `sch_Document.save()` returns `false` even after a real edit — "the `false` is NOT a failure signal" | **FALSE on our build — returned `true`.** Adopting it would have taught us to ignore a genuine failure signal |
| No dirty-flag API exists on `sch_Document` | **Confirmed** — prototype scan returns `[]`. Reinforces read-back-only verification |
| `pcb_Drc.getAllNetClasses` "always returns undefined/empty — do NOT use" | **Not reproduced as stated**: it *throws* on a SCH tab ("no relevant subscription in the corresponding canvas"). That is our known tab-context rule, not a broken API — their conclusion may be a misattributed symptom |
| `create()` inverts Y vs pin reads (pass +360 to land at −360) | **Does not apply to our component path.** We pass `y` straight through and absorb reproduces the live sheet at 0/83 deviation, 361/361 pins at 0 units. Their symptom is most likely the rectangle/source-frame flip we already carry (`easyeda-rectangle-fields-and-tab-context`) |

**What did transfer, and what it cost.** One free win: `/health` has carried
`edaWindowCount` all along and nothing here ever read it. Their preflight warns
when >1 EasyEDA window is connected, because the gateway registers ONE window —
so writes land in that instance while a user's Ctrl+S in the other saves a
different one, and the edits read as vanished. The detector is free and now runs
in `edabridge.preflight()` (verified firing at n=2, silent at n=1 and under
`quiet=True`). The *consequence* stays labelled as reported-not-reproduced.

The claim worth the most if true — and untested — is that `overwriteNetRules`
is **session-only** (gone after an EasyEDA restart) while diff pairs persist.
That is a shipping-correctness risk, not a convenience: a board would go to fab
believing per-net rules were applied. Flagged in CLAUDE.md's netclass row as an
unverified claim with its test procedure rather than adopted or ignored.

Also absorbed: the house PCB rules (`knowledge/house-rules-fracktal.md`) — the
company standard this repo simply did not have — with three conflicts against
our existing SOPs flagged rather than merged. Their "keep orphan GND fills"
directly contradicts our stitch-or-delete pour gate; silently merging it would
have put floating copper on a board.

**Principle.** Another agent's verified-facts file is a *claim set about their
build, their document state, and their version*, however carefully dated. The
cost asymmetry is the whole argument: adopting a wrong claim installs a
confident error into the layer that is supposed to be ground truth, and the
error is invisible precisely because it lives where you stop checking. Test what
is cheap to test, label the rest as claims with their test procedure, and treat a
normative conflict (their rule vs ours) as a decision to make in the open — never
as a merge. The parts worth taking wholesale were the ones that cost nothing to
verify: a field already in a payload we were already fetching.

### Observation 38: The board↔document binding was the one piece of unregenerable state living in a deletable directory

**Skill:** schematic-generation / schwatch · **Status:** ACTIONED · **2026-08-05**

Adapting the sibling toolkit's UUID→board detection surfaced a defect neither
repo had noticed. `schwatch.claim()` binds a board to a live document uuid
first-come-first-served and stored that binding **only** in
`.tmp/schwatch/state.json` — a directory AGENTS.md declares "deletable at any
time, always regenerable". It is not regenerable: it is learned from whatever
tab happened to be active. Clear `.tmp/` with the wrong sheet open and the board
silently re-binds, after which `live.json` mirrors a foreign document — and
`live.json` feeds `--absorb`, which feeds the plan, which feeds a regenerate.

The state was already live-wrong in a smaller way when I looked: the watcher
reported `stratos2-avionics: in sync with baseline` while the open sheet was
n600-fan-controller's. True, useless, and easy to read as "you are covered".

Fixes: the binding is now pinned in tracked `boards/<board>/board.json` and is
authoritative over `.tmp/` (verified with a six-case battery — learns when
unpinned, accepts the pinned uuid, refuses a foreign one, **still refuses after
the state dir is wiped**, keeps sch/pcb slots independent, and survives an
unwritable board dir). `live.json` now carries `doc.uuid` so a mirror records
which document it came from; proved differ-neutral (0 changes before and after
the extra key) rather than assumed, because a new top-level key is exactly the
shape that produced 593 phantom edits in observation 25.

New `edacheck.py` walks the whole chain and resolves the active document to a
board. Its first version keyed the drift check on the string `"0 issue"` and so
**warned on the clean output** — a check firing on the good case, on day one,
which is the fastest way to teach someone to skip it. Rewritten as a pure
`drift_verdict()` tested against clean / drifted / crashed. Fixing the drift it
found turned out to matter too: the `pcb-part-swap` fork of `ex()` never
forwarded `timeoutMs`, so every long swap call had been silently capped at the
gateway's 30 s default.

**Principle.** Artifact-class policy is a claim about *regenerability*, and it
has to be checked per file rather than per directory. The moment a scratch
directory holds one value that cannot be recomputed, the whole directory's
"delete me freely" promise is false, and the failure is silent because deletion
succeeds and the damage appears later somewhere else. Ask of anything in a
scratch tree: if I delete this, is it recomputed — or merely re-guessed?

## 31 — the tool was not missing a feature, it was pointing at a dead domain (2026-08-07)

Asked to build a datasheet database for a board, I reached for the repo's own
`datasheet.py fetch C####`, which is exactly what it is for. It failed with
`URLError: getaddrinfo failed`. I read that as "no network in this environment",
routed around it via the jlcpcb-parts MCP, and spent ~39 `get_component_details`
calls — roughly 600 tokens each — to collect one URL field per part.

Two things were wrong with that. `curl https://www.lcsc.com` returned 200 thirty
seconds later, so the network diagnosis was refuted by evidence I already had.
And the real cause was narrower and fixable: `resolve_lcsc()` queried
`wwwapi.lcsc.com`, which **no longer resolves as a domain**. Because the failure
was DNS rather than HTTP, the function's own "no pdfUrl — ask the MCP" fallback
message never printed; the operator sees a traceback and invents a theory.

The workaround then became the discovery. The MCP that answered those 39 calls
keeps a ~2 GB SQLite mirror on this machine, keyed `C4153167` with a `datasheet`
column. The lookup I was paying an LLM round-trip for was a local SELECT. The
whole board now resolves in milliseconds with zero MCP calls, and `datasheet.py`
has been repaired to read the same mirror — verified by re-running the exact
command that failed at the start of the session.

The build I shipped in between carried its own version of the same error. I
deduped shared series datasheets by URL, which worked on the hand-collected
`datasheet.lcsc.com` links (one hash per document) and silently failed on the
mirror's `downloadByFileSystemAccessId/<id>` form, where **the id varies per LCSC
code even when the PDF is byte-identical**. One board pulled a 7.6 MB Samsung
datasheet three times and a resistor-series datasheet four times: 61 MB and about
four minutes of conversion for 12 distinct documents. Only running it on a
*second* board exposed it — the first board's URLs happened to be the shape my
assumption held for. Now deduped on sha256 after download, before conversion.

**Principle.** When a tool fails, localise the failure before designing around
it. An error's *class* is a claim about the cause, and a DNS failure, an HTTP
404, and an empty result mean three different repairs — only one of which is
"stop using the tool". And when the workaround turns out to be cheaper or more
reliable than the tool, that is not a reason to keep the workaround privately: it
is the fix the tool was waiting for.

**Corollary on identifiers.** A URL is a locator, not a content identity. Two
URLs that differ may name the same bytes, and any dedup, cache key, or "already
have it" check built on the locator is guessing. Hash the content. The version of
this that bites is the one where the assumption holds on your first sample.

## 32 — "no reference circuit found" was a statement about my regex (2026-08-07)

Building the reference-circuits folder, I searched every datasheet for captions
matching `typical application|connection diagram|schematic diagram|application
example|reference design`. For the Pico 2 it returned nothing, and I wrote that
down as a property of the document: no captioned application circuit, so the MCU
block stays CONTRACT-tier with no vendor reference. The user asked where the MCU
core reference was. It is §5.5 "Powering Pico 2", Figures 8 and 9, page 16.

The regex was fine. The inference was not. A keyword search that returns nothing
has told you about your keywords; it can only speak about the document once you
have checked that the document uses your vocabulary. Vendors do not: Raspberry Pi
writes "Powering Pico 2", Bosch "Connection diagram SPI", Maxim "Typical
Operating Circuit". Listing the section headings — one grep I did not run — would
have shown it immediately. The fix in the skill is now ordered: grep captions,
then *always* list headings before concluding absence.

The block was also mis-modelled, which is why the gap survived review. A module
absorbs the crystal, regulator and boot flash, so I reasoned there was "no typical
application schematic to copy" and stopped. But the block still has an electrical
reference — the supply. §5.5 is precisely a circuit reference for how to feed
VSYS, and reading it found a third defect: stack +5 V is hard-wired to VSYS with
neither the Schottky (Fig 8) nor the P-FET (Fig 9) the datasheet recommends, so
USB-flashing a mated stack back-feeds the whole +5 V rail.

Two of the three defects this pass found came from comparing a figure against the
netlist rather than from reading the spec. SN65HVD230 Figure 29 says 120 Ohm at
each *end* of the bus; checking that against a mid-stack board is what exposed
`dnp` being declared in `plan.json` and read by nothing — schlayout, schgen and
schcheck all had zero mentions of it, so a do-not-populate terminator would have
been fabricated. `schcheck.py` now asserts every plan-declared per-part flag
survives into the IR, verified in both directions: it fires on the real drop and
stays silent when the flag is carried.

**Principle.** A negative search result is evidence about the search, not the
corpus. Before reporting absence, establish that you and the source share a
vocabulary — check the table of contents, the headings, the index. This is sharper
than "search harder": the failure is that a bounded query got reported as an
unbounded fact.

**Corollary on abstractions.** "It is a module, so there is nothing to copy" was a
category error that made the missing reference feel explained. When a component
absorbs its own support circuitry, the design question moves rather than
disappearing — usually to the supply and the interface. Ask what is left for the
integrator to get wrong, and look for guidance *there*.

## 33 — I verified it; the reader could not (2026-08-07)

The reference-circuits folder shipped with tiers on every block: VERIFIED-FIG
meant "vendor figure archived, read visually, board netlist compared against it".
The user's response was a question I had no good answer to: *for me to validate, I
don't know where this image came from.*

Both statements were true at once. I had opened the DS3231 datasheet, found the
Typical Operating Circuit on page 1, and checked it against `U10`'s pins. The
folder contained the resulting PNG. Nothing in that folder let anyone else repeat
any of it — not the document, not the revision, not the page. "VERIFIED" was a
claim about my process, presented as a property of the artifact.

The tell was visible and I walked past it. Some figures carried their origin in
the filename (`ublox-UBX-15030289-fig26-...-p21.png` names document, figure and
page); others did not (`ds3231-typical-operating-circuit-p1.png` gives a page but
no revision, and revisions are exactly what moves figure numbers). Inconsistent
provenance across a set is a signal that provenance was incidental rather than
designed — it survived where the filename happened to be verbose.

Fixed by making the artifact self-supporting: `refcite.py` copies the source PDF
into each block folder beside its figure and writes `sources.json` (figure → pdf,
page, document revision, sha256, URL), and each README grew a table saying "open
this PDF at this page and check it yourself". `--check` fails on any figure with
no declared source; verified by dropping an undeclared PNG into `rtc/` and
confirming it was named and the run exited non-zero.

**Principle.** Evidence has to travel with what a reader needs to falsify it.
Verification *I* performed is not verification the reader can perform, and a
confidence label attached to an unreproducible artifact converts my diligence
into their trust — which is the opposite of what an evidence tier is for. Before
labelling anything verified, ask: what would a skeptic need in their hands, and is
it in their hands?

**Corollary.** Provenance is a property to design, not a by-product to notice.
When part of a set carries it and part does not, the part that does is an accident
of formatting, and the whole set should be treated as unsourced until the record
is explicit and mechanical.

## 34 — the data was already on the sheet, and so was the field (2026-08-07)

Asked to put LCSC datasheet links into EasyEDA's per-component Datasheet
property, the obvious shape was: read `plan.json` for the LCSC codes, look up
URLs, create a Datasheet attribute on each part, fill it. Two of those four steps
were wrong, and checking beat assuming on both.

`SCH_PrimitiveAttribute` has **no `create`** — only `get`/`getAll`/`modify`. Had I
assumed a create-then-fill shape I would have hit a missing method and concluded
the property was unwritable. Reading one live component instead showed the
`Datasheet` attribute already exists on all 101 parts with an empty value and a
stable primitiveId, so `modify` was always sufficient.

The same read showed `Supplier Part` = `C1525` sitting on the component. The LCSC
code did not need to come from `plan.json` at all. Sourcing it from the sheet
makes the operation self-describing: the thing being modified is also the thing
that says which part it holds, so the script cannot write a URL derived from a
plan that has drifted from the board.

The verification that mattered came after. `schwatch once` reported *in sync with
baseline* despite 89 attributes having just changed — schsync does not model this
attribute. That is convenient (no phantom co-editing edits, no blocked
regenerate) and it is also the hazard: `schgen` has zero mentions of Datasheet,
so a regenerate wipes the sheet and redraws it without the links, and **nothing
would report their loss**. A silent non-difference is not the same as a
non-change. Recorded on the script and in CLAUDE.md as "re-run after every
regenerate", and `--apply` was made idempotent so that instruction is cheap to
follow (second run: "already correct: 89, to set: 0").

**Principle.** Before adding a field, check whether the system already has one;
before importing a value, check whether the object already carries it. Systems
that look like they need extending often need reading. The corollary is sharper:
when a change does *not* show up in your differ, ask what else is blind to it —
invisibility to the tracker usually means invisibility to the regenerator too,
and that is where work goes missing without a single error.

### Observation 39: schreview WIRED-NET-DOUBLE-NAMED fires on nets no plan knob can fix

**Date:** 2026-08-05
**Session context:** Stratos-2 avionics drafting-quality pass driven by schreview findings
**Skill:** schematic-generation (schreview.py rule calibration)
**Type:** internal
**Phase/Area:** schreview rules / schgen marker planning

**Issue:** WIRED-NET-DOUBLE-NAMED flagged 3V3_GNSS (4 names in gnss) and VBAT (2 names in stack_if). Investigation proved no plan knob can collapse them: when one part carries >=2 pins of the net in the block (U4.VCC+V_IO, J1's paired VBAT pins), schgen's `railed` path (schgen.py:750-757) short-circuits before `rail_bus`/`bus_nets` are consulted. Setting rail_bus on the block was verified to change nothing. The only "fixes" (dropping a pin, splitting the block) make the sheet electrically or visually worse.

**Suggested improvement:** rule_wired_net_double_named should exempt (net, block) pairs that are in schgen's `railed` set - recompute the same condition (any part with >=2 pins of the net) and skip. Alternatively schgen could learn to merge a railed collector with the block's other markers, but that is a solver feature, not a lint fix.

**Principle:** A review rule must not fire on states the toolchain cannot produce differently. Every finding should name a knob that fixes it; if no knob exists, the rule is scoring the solver, not the sheet, and the finding is permanent noise that erodes trust in the gate.

### Observation 40: RAIL-DIRECTION on a two-pin far-apart rail: every candidate fix produced shorts

**Date:** 2026-08-05
**Session context:** Same session - tried to fix "VBAT_COIN bus bar runs below the parts it feeds" (gnss block)
**Skill:** schematic-generation (schreview.py rule calibration)
**Type:** internal
**Phase/Area:** schreview rule_rail_direction (pid-less branch)

**Issue:** VBAT_COIN in gnss has exactly two pins far apart (U4.6 at y=50, C_BCKP.1 at y=-180); the connecting wire's flag sits mid-wire, below the pin-cloud mean, so the rule warns. Every attempted fix collided: nudge [0,300] -> GND/VBAT_COIN short at (1275,120); [0,240] -> three shorts in C_GNSS2's zone; part reorder and side:below verified no-ops (explored earlier). The left column is fully booked; there is no legal position that satisfies the rule.

**Suggested improvement:** For the pid-less branch, when the net has exactly 2 pins in the block and their y-span is large (say > 150), the "bar" is really a connecting wire, not a bus bar - downgrade to info or skip. Matches the calibrate-against-correct-work principle: the original drawing read fine to a human.

**Principle:** When every reachable fix for a lint finding creates a strictly worse defect (a short beats a style warn every time), the finding is a calibration bug. Record the failed-fix evidence in the observation so the rule change is grounded in what was actually tried.

### Observation 41: committed IRs go stale when the solver improves - schreview scores the IR, not the plan

**Date:** 2026-08-05
**Session context:** Same session - schreview scored stratos2 at 37; recompiling the UNCHANGED plan with today's schlayout cleared 9 of the findings (27/101 parts moved)
**Skill:** schematic-generation (pipeline contract)
**Type:** internal
**Phase/Area:** schlayout/schreview/absorbed-geometry lifecycle

**Issue:** ir.json, absorbed frames, and absorbed at/nudge values are all coupled to the solver version that produced them. Five solver commits landed after the last generate; the committed IR then scored 37 while the plan's true score was 16. Worse, the recompile invalidated six absorbed frames (15 straddle lint items) and re-exposed a cross-block port-lane collision (i2c_pullups stubs reaching into test_points) that needed floorplan re-anchoring, plus one marker-on-wire regression schcheck caught that the old solver never produced. Reviewing the stale IR produced 9 findings that were already fixed and hid 4 that were new.

**Suggested improvement:** (a) schreview should warn when boards/<b>/ir.json is older than schlayout.py/schgen.py mtimes ("IR predates solver - recompile before trusting findings"); (b) after any solver change, recompile every board's plan and re-run schcheck/schpreview lint as part of schcheck's regression sweep, so absorbed-geometry breakage surfaces immediately, not at the next board session.

**Principle:** Generated artifacts carry an implicit solver-version dependency. Any gate that reads a generated artifact without checking its freshness against the generator reports on the past. Make staleness visible at the point of read, not discoverable by manual diff.

### Observation 42: block orientation is a first-class floorplan variable - rotating whole solved blocks cut ratsnest crossings 41%

**Date:** 2026-08-17
**Session context:** Relayout after a schematic pull (stratos2-avionics, 101 parts); user asked for a system that orients a multi-pin IC holistically so the overall rat's nest untangles
**Skill:** pcb placement pipeline (pcbfloor.py)
**Type:** internal
**Phase/Area:** pcbfloor orientation pass (stage 4)

**Issue:** The rigid-translation floorplan kept every block at its solved orientation, so an IC whose pins happened to face away from its partner blocks forced every external net to wrap around it - the user read this directly off the rat's nest as avoidable crossings.

**What worked:** Treat rotation as a per-block rigid variable (0/90/180/270 about the block centre; members rotate with it, so verified intra-block geometry survives byte-exact - the fitted math_ccw top-layer transform makes pad sets rotate as R(delta), no cache lookups needed, just rotate the snapshot pin coordinates). Greedy per-block search, largest pin count first, scoring EXTERNAL nets only: per-net MST length + 10 mm per proper edge crossing + a connector-inward penalty for edge-pinned blocks. Alternate orient<->legalize because 90/270 swap the block's w/h. On stratos2: 290 -> 170 external crossings (-41%), external MST 2986 -> 2741 mm, total-board crossings 519 -> 459, HPWL 8163 -> 4960 mm, still 0 courtyard overlaps.

**Traps:** (a) ties must prefer delta=0 or the search churns; (b) shared-endpoint edges are NOT crossings - count only proper X intersections or every star net drowns the signal; (c) internal (single-block) nets are rotation-invariant - scoring them wastes 80% of the eval; (d) a bottom-layer member must lock its block at 0 until the mirror composition is proven; (e) snap the rigid-motion OFFSET once per block, never per member - members are on-grid and R maps the square grid to itself, so one snapped offset keeps rigidity and grid both.

**Principle:** After intra-block solve, orientation freedom lives at the block level and is nearly free to exploit: whole-block rotation changes no verified internal relationship, so the search needs no re-solve, only a cheap external-ratsnest score. Any floorplanner that only translates rigid blocks leaves the largest untangling lever unused.

### Observation 43: holistic placement terms must not outrank the decoupler's one job - two calibration bugs found by measuring, not by the render

**Date:** 2026-08-17
**Session context:** Added crossing + escape-corridor terms and a fixed-point sweep to pcblayout (user: "orient the IC so the overall rat's nest cleans up")
**Skill:** pcb placement pipeline (pcblayout.py)
**Type:** internal
**Phase/Area:** pcblayout holistic cost terms

**Issue:** The upgrade worked at block level (intra-block crossings 213->194, board 459->362 after floorplan) but the decoupling gate regressed 8/27 -> 12/27, and the offenders were first-tier decouplers: C_VSYS ended 6.25 mm from U1.39. Two separate causes: (a) the escape-corridor penalty punishes exactly where a decoupler must stand - hugging its pin unavoidably blocks the neighbouring pins' corridors; (b) worse, the anchor-net term pulled toward the NEAREST same-net pad, so during the sweep a sibling cap on the same rail became the nearest partner and the decoupler drifted off its IC pin while scoring "close".

**Fix:** (a) parts directly serving the block anchor are exempt from the escape penalty - the SOP ranks mounting inductance above escape convenience, chained parts still yield; (b) the served net now pulls toward the SERVED PIN coordinate, never the nearest pad. After both: decoupling back to 8/27 (all remaining are cross-block structural), crossings kept (362), all five recovered caps re-verified <= 2.9 mm.

**Principle:** Every new solver objective competes with the domain rule the part exists to satisfy, and the gate that catches the conflict is a MEASURED domain check, not the picture - the v4 render looked fine while four decouplers sat 2x too far. Also: "nearest partner on the net" is not "the pin the plan says to serve"; under iteration the two diverge exactly when siblings share the rail.

### Observation 44: pcb_PrimitiveArc.create returns a full object then silently reverts; and the lock contract as the human/solver boundary

**Date:** 2026-08-17
**Session context:** Implementing the collaborative placement flow (human outline + locked connectors -> solver arranges the rest)
**Skill:** pcb placement pipeline (outlinegen.py, lock contract)
**Type:** external + internal
**Phase/Area:** EasyEDA Pro V3.2.149 API; pcbplace/pcblayout/pcbfloor contracts

**Issue:** `pcb_PrimitiveArc.create('',11,...)` returned `{ok:true, id:'da787...'}` with every field populated -- and `pcb_PrimitiveArc.get(id)` returned an empty object, `getAll()` count 0. The write silently reverts, same class as createNetClass. A board-outline generator that trusted the return value would ship rectangles believing they had radiused corners. Fallback: 8-segment polyline corners (lines persist and read back exactly); NPTH pad create with `['ROUND', d]` hole verified exact on position, hole size, metallization and lock.

**Lock contract (the collaboration boundary, now enforced in three places):** `primitiveLock` = human placement. pcbplace skips locked parts even when a plan asks; pcblayout keeps a locked satellite as a collision obstacle + ratsnest member and arranges the rest around it; pcbfloor pins any block containing a locked member (no translate/rotate), uses a drawn BOARD_OUTLINE as the real envelope, treats locked loose parts as keep-outs, and never "parks" a locked stray (a mounting hole is a datum, not a stray).

**Principle:** The severity ladder of EasyEDA write APIs is now three rungs: works, throws, and LIES (returns success + a populated object, then reverts). Only read-back distinguishes rung 1 from rung 3, so every creator must verify by re-query -- a returned primitiveId proves nothing.

### Observation 45: the ARC opcode's angle parsed as a coordinate -- a fabricated body that was wrong in BOTH axes, caught by the user's eye in-app

**Date:** 2026-08-17
**Session context:** User: "the component shape layer is actually much larger than the box we have drawn" (CR2032 holder)
**Skill:** pcb placement pipeline (pcbmetrics bodies parser)
**Type:** internal
**Phase/Area:** footprint-document path grammar

**Issue:** Layer-48 paths carry `"ARC", angle, endX, endY`. The parser treated "ARC" as a bare separator, so the ANGLE (-319.8) paired with the next x-coordinate (325.4) as a bogus point. For the CR2032 holder that fabricated a 19.6 x 12.1 mm "body" -- both dimensions produced by the angle value, neither real -- while the true shape is a -319.8 deg arc: a 21.6 x 22.2 mm ring (24.7 x 22.2 with the tab). The wrong body then hid two real courtyard overlaps (RP_SDA and D_RF sat under the holder) that scored 0 because the box lied. Only 2 of 31 footprints used ARC in paths, which is why every other check stayed green.

**Fix:** consume `(angle, endX, endY)`, reconstruct the arc from chord+angle (the preview renderer's construction), sample 33 points for the bbox, track the current point through the path. Re-extract, re-solve, re-floorplan: 0 overlaps at the TRUE body, crossings 362 -> 350.

**Principle:** In a mixed opcode/coordinate stream, skipping an unknown opcode without consuming its ARGUMENTS is worse than failing -- the arguments masquerade as geometry and produce a plausible wrong answer. Parse every opcode's arity or reject the path. And a human looking at the real artwork remains a gate no offline check replaces: the fabricated box was self-consistent across solver, scorer and preview, all reading the same wrong cache.

### Observation 46: silhouette masks + connectivity-ordered growth beat box packing by 3x -- and the two bugs a numeric check and a trace caught

**Date:** 2026-08-17
**Session context:** User: "you can't have just a box around the subsystem" -- bbox packing wasted the stack header's dead space and cost +100% crossings
**Skill:** pcb placement pipeline (pcbfloor mask_place)
**Type:** internal
**Phase/Area:** floorplan legalization/optimization

**What worked:** occupancy-grid placement at 0.5 mm: each block's mask is the union of its MEMBER outline boxes dilated by gap/2 (a bbox only where the parts actually are), board pre-painted with hole/corner/edge keep-outs, greedy placement in connectivity order (ties to already-placed first, area breaks ties), each block tried at 4 rotations x grid positions minimizing pull toward already-placed net centroids, one refinement pass, strays via the same mechanism. Same 85x85 board vs the box packer: HPWL 4667 -> 1803 mm (-61%), MST 3994 -> 1622 mm, crossings 709 -> 224 (-68%), still 0 overlaps / 0 outside / 0 edge violations. Blocks visibly interleave: small blocks nest in the Pico<->header gap.

**Two traps:** (a) np.rot90(m, 1) on [y,x] y-up masks is CLOCKWISE; math-CCW needs k=3 -- caught by a numeric L-shape check written BEFORE first use, the first guess was indeed wrong; (b) seeding growth at the board CENTRE clumps radially and slices the leftover area into strips -- rtc (4th largest, 900 mm2) found no fit at 65% free. Corner-seeded compactness (cost += 0.02*(x+y)) keeps free space contiguous, packer-style, while attractors still dominate. Also: blockframes' id-tracked deletion leaked 627 ghost lines after one crash-before-save; layer-wide clear replaced it (frames are the only thing drawn on layer 13).

**Principle:** For dense boards the packing representation IS the optimization headroom: boxes forfeit exactly the space a silhouette keeps, and at 77% box-occupancy that forfeit is the difference between "does not fit" and -61% wirelength. And any greedy spatial growth needs a corner/edge seed -- centre seeds fragment by construction.

### Observation 47: A detector without an enforcer ships the defect it documents

**Date:** 2026-08-18
**Session context:** Building the circuit-support-rules knowledge base + circuitcheck.py; schcheck's PLAN-FLAG-DROPPED gate had been failing on stratos2 since 2026-08-07
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** plan→IR→sheet flag pipeline

**Issue:** The dnp-flag drop was FOUND on 2026-08-07 and a schcheck gate was built to detect it — but the carry itself (schlayout emitting `dnp`, schgen acting on it) was never implemented. The gate then failed red for 11 days while the sheet kept the CAN terminators as ordinary BOM parts; the failure was even documented in CLAUDE.md as "the true state, not a regression", i.e. institutionalized. A permanently-red gate is indistinguishable from a broken gate and trains everyone to ignore the tool that carries it.

**Suggested improvement:** When a gate is added for a defect that cannot be fixed in the same session, file the fix as a tracked next action (spec.md open-items or a TODO the session-start check surfaces), and never write a knowingly-failing gate into the docs as an accepted state without a remove-by condition. Fixed today: schlayout carries dnp, schgen passes addIntoBom=false at create and read-back-settles it (enforce_dnp, also in --repair).

**Principle:** A red gate is a work item, not a status. If it stays red past one session, either the fix or the gate is missing its owner.

### Observation 48: Never "just recompile" a shipped IR to add a metadata flag

**Date:** 2026-08-18
**Session context:** Carrying the dnp flag into stratos2's ir.json after fixing schlayout
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** plan→IR compile reproducibility

**Issue:** To add 4 dnp flags to ir.json I recompiled plan.resolved.json (byte-identical to the committed input) with the current schlayout — and got ~30 parts moved/rotated (orient_partner-era solver changes) while the frames stayed identical. The committed IR predates the current solver; mtimes lied (they were git-pull checkout times, not compile times). Swapping in the recompile would have made every sheet↔IR comparison report phantom moves. The right move was surgical: restore the shipped IR and patch only the flag fields.

**Suggested improvement:** In schlayout/schgen docs: an IR regenerated with a newer solver is a REDRAW decision, not a metadata update; to change metadata on a shipped IR, patch the fields. Verify any "should be identical" recompile with a field-level diff before trusting it.

**Principle:** Generated artifacts are versioned by the generator that made them. A byte-identical input does not guarantee a byte-identical output across solver versions — diff before you swap.

### Observation 49: A review gate needs a rulebook with machine-checkable IDs, calibrated against correct work

**Date:** 2026-08-18
**Session context:** User asked for an internal knowledge base of industry-standard support circuits (CAN termination, I2C pull-ups, ESD, reverse polarity...) enforceable at execution time, then a review of stratos2
**Skill:** New skill candidate: schematic-review (or fold into schematic-generation)
**Type:** open-source
**Phase/Area:** design-completeness review

**Issue:** Interface support-set completeness ("does every I2C bus have exactly one pull-up pair at the right rail?") was previously prose knowledge spread across SOPs — not enforceable, so reviews were vibes. Built knowledge/circuit-support-rules.md (rule IDs + APPLIES-WHEN + severity + myth guards) with .claude/scripts/circuitcheck.py enforcing the auto subset from plan.json + the JLCPCB SQLite mirror. First calibration run on a board built to the SOPs produced only 5 false fires (classification order: "Battery Connector" matched connector before battery; CAN xcvr D/R pins matched the UART TX/RX regex; an IC power OUTPUT pin counted as a rail consumer) — all rule bugs, zero rule myths, fixed same session. MANUAL rows list instances instead of silently skipping unverifiable rules.

**Suggested improvement:** Pattern for any completeness checker: (1) rules as data with stable IDs mirroring a knowledge doc, (2) classify parts from a vendor DB not designator prefixes, (3) DNP = footprint present/electrically absent, (4) every non-auto rule still EMITS a manual row naming the instance, (5) calibrate on a known-good board and adjudicate every firing before first real use.

**Principle:** A checklist the executor cannot run is documentation; a checker that fires on good work is noise. The deliverable is the pair: rulebook with IDs + enforcer calibrated to silence on correct designs.

### Observation 50: A back-feed warning can invert into a bench-power requirement

**Date:** 2026-08-18
**Session context:** stratos2 support-circuit review follow-up; user: "USB should power the board alone during testing, never connected in production"
**Skill:** New skill candidate: schematic-review / circuit-support-rules
**Type:** open-source
**Phase/Area:** PWR-BACKFEED rule resolution

**Issue:** The reviewer's instinct for a dual-supply meet point (module USB + system rail) is to BLOCK the back-feed (Schottky into VSYS). The user's actual requirement was the inverse: USB must be a first-class bench supply. Blocking would have killed it, and merely accepting back-feed wouldn't achieve it either — the system 3V3 rail is generated on another board, so USB-alone left every sensor dead. The correct fix was a diode FROM the module regulator's output INTO the system 3V3 rail (reverse-biased in production, rail at ~VDD−Vf on bench), plus a min-voltage sweep of every load at the diode-dropped level (found the CAN transceiver at its exact 3.0 V minimum → "CAN tests need stack power" written into the spec). Also caught: the obvious designator D2 had been used and removed earlier — reuse would have poisoned design archaeology; renamed D_BENCH.

**Suggested improvement:** Applied to circuit-support-rules.md PWR-BACKFEED. General reviewer step for any dual-supply finding: ask which direction the requirement points (block, accept, or ENABLE), and when a diode-drop rail results, sweep every load's min operating voltage at the dropped level before calling it done. Never reuse a designator that appears in the design-decision ledger, even for a removed part.

**Principle:** A protection finding is a question, not an answer — the fix direction comes from the operational requirement, and any voltage-dropping fix must be re-verified against every load it feeds.

### Observation 51: Designator renames must be token-anchored, and the gate re-run is what catches the slip

**Date:** 2026-08-18
**Session context:** stratos2 support-circuit changes: renaming D2 to D_BENCH in plan.json nets, then the XH-6AW/SS54/TP-pad live regenerate
**Skill:** schematic-generation
**Type:** open-source
**Phase/Area:** plan editing hygiene

**Issue:** A rename done with substring replace ('D2.' -> 'D_BENCH.') silently mangled unrelated pin refs that CONTAIN the token (C_SD2.1 -> C_SD_BENCH.1, R_SDD2.2 -> R_SDD_BENCH.2). Nothing crashed - the plan stayed valid JSON with plausible-looking refs. It surfaced only because circuitcheck was re-run immediately after the edit (SD decap/pull-up rules went red on parts that had vanished from their nets). Same session, the pipeline's loud-failure design paid off twice more: resolve_pins refused J3.7/J3.8 (the old GH connector's shield pads do not exist on the 6-pin XH), and schcheck caught a port pennant landing on the I2C1_SCL wire after the TP symbol swap changed row geometry.

**Suggested improvement:** Rename via anchored match (pin.startswith(DES + '.')), then assert every net ref resolves against the declared part set - both now demonstrated in-session. More generally: after ANY scripted plan edit, re-run the full offline gate set before proceeding; the gates are the only thing standing between a plausible-looking edit and a fabricated defect.

**Principle:** String-level edits to structured data fail silently and plausibly; anchor edits to the token grammar and let the gates adjudicate every edit, not just the risky-looking ones.

### Observation 52: Two live-session traps: mutations after the label sweep repaint the sheet, and openDocument lies about focus

**Date:** 2026-08-18
**Session context:** stratos2 full regenerate + PCB rebuild staging
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** live-session orchestration

**Issue:** (1) Running schdatasheet --apply AFTER schgen's finish pass repainted 212 per-segment net labels - the user saw a crowded sheet and had to ask for cleanup. Any post-finish modify() burst re-triggers the app's annotation; the label sweep must be the LAST mutation, so every schdatasheet/bulk-modify run now ends with schgen --repair. (2) After pcbmetrics bodies left 32 footprint tabs open, dmt_EditorControl.openDocument(uuid) returned true and getCurrentDocumentInfo reported the schematic active, while the sch_* API failed ("get primitive IDs failed") because the FOCUSED tab was still a footprint doc. Closing tabs steals focus again. The reliable recipe: getSplitScreenTree -> find tab by doctype -> activateDocument(tabId) -> settle -> probe getAllPrimitiveId before any batch.

**Suggested improvement:** Applied to CLAUDE.md (schdatasheet row). Candidates for code: schdatasheet could invoke the hide loop itself; edabridge could grow an ensure_focused(doctype) helper that does the tree->activate->probe dance; pcbmetrics bodies should close its tabs and re-activate the original tab.

**Principle:** In a lying-writes environment, sequence mutations so the cosmetic-critical pass runs last, and never trust a "current document" answer that wasn't proven by a successful domain API call.

### Observation 53: V3 importChanges cannot express a device swap - the diff hides what it cannot do

**Date:** 2026-08-18
**Session context:** 4-pin umbilical change: schematic regenerated with XH-4AW J3 and R_SENSE deleted; PCB refused to follow
**Skill:** pcb-part-swap / easyeda-api
**Type:** open-source
**Phase/Area:** schematic->PCB sync

**Issue:** pcb_Document.importChanges() returned true five times while doing nothing visible. Root causes stacked: (1) on V3 it only OPENS a Confirm dialog - headless-apply was v2 behavior; (2) the first dialog was computed from the pre-save schematic (stale diff); (3) even the fresh dialog's change set contained only property updates - the J3 device change and R_SENSE deletion never entered the diff at all, because import matches by designator and treats an existing PCB part as the same part. Every failure mode LOOKED like success from the return value. The working path was the documented surgical recipe (delete + create + modify uniqueId to the schematic part's id + one reconciling import), proven by reading back the new J3's pad nets.

**Suggested improvement:** Recorded as memory easyeda-importchanges-v3-needs-dialog-and-cant-swap; pcb-part-swap skill remains the canonical flow for ANY device change - never expect Update-PCB to carry it. A future syncpcb.py could wrap: save sch -> importChanges -> find dialog -> Apply -> verify by outcome, falling back to the surgical recipe per changed part.

**Principle:** A sync API that cannot express a class of change will not error on it - it silently narrows your edit to what it CAN express. Verify sync by reading the intended end state, never by the sync's own report.

### Observation 54: A live redraw shares the app with a human - tab focus is a race, and a crashed run's chaos propagates to the PCB

**Date:** 2026-08-18
**Session context:** BD1.5 test-pad regenerate crashed mid-run when the user clicked to the PCB tab; the app then auto-synced the half-annotated sheet onto the PCB, wholesale-renaming 104 footprints (CN4/R18/CARD1...)
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** live-run orchestration + failure recovery

**Issue:** sch_* calls follow the FOCUSED tab, so a user clicking to the PCB mid-redraw kills the generator (the get-primitive-IDs error). Worse, the background task's log lost its buffered stdout, so the crash looked like it died at call 1 when it had actually redrawn the sheet and died during designator settling - the sheet was left auto-annotated, and the app propagated those generic names onto the PCB's entire component set. Recovery that worked, in order: (1) trust direct reads over the crash log (netlist diff revealed the true state); (2) schgen --repair fixed sheet designators/labels/dnp idempotently; (3) one importChanges+Apply re-flowed the corrected designators to the PCB (property updates are the one thing V3 import CAN do); (4) verify by outcome - every TP pad's net read back correct. The swap script's found-0-TPs guard prevented deleting mystery components mid-chaos.

**Suggested improvement:** Before any multi-minute live run: tell the user hands-off, and have schgen re-assert its tab (activateDocument by tabId from getSplitScreenTree) on every retry, not just at start - an ensure_focused(doctype) helper in edabridge. Run background Python with -u so crash logs keep their history. Guards that refuse to mutate when the pre-state is not the expected one are what kept this recoverable.

**Principle:** In a shared live app, every long run is a race against the human; write each stage to re-assert its context, log unbuffered, and gate every destructive step on the pre-state it expects - then a crash is an inconvenience instead of a loss.

### Observation 55: The user's example placement is a readable spec - and system-library parts needed a pseudo-id to flow through an LCSC-keyed pipeline

**Date:** 2026-08-19
**Session context:** User: "use the inbuilt test point placement of EasyEDA, like I have placed TP1" - the Place->Test Point menu part is far smaller than any LCSC test-point device we had tried
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** device sourcing + pipeline plumbing

**Issue:** Two unknowns resolved by reading the placed object instead of guessing: (1) Place->Test Point(T) looks like a special primitive (it sits among the flag/marker menu entries and interactively snaps onto a wire, inheriting its net) but what it drops is an ORDINARY component - system-library device 'Test-Point', footprint Test-Point-0.5mm, one pin, normal designator - so sch_PrimitiveComponent.get on the user's TP1 plus one lib_Device.search recovered everything needed to place it programmatically. (2) The whole pipeline (plan.json, symbol-metrics cache, schplan validation, schlayout --measure, schgen create) was keyed on LCSC 'C####' ids, and this device has none. Fix: a `SYS:<deviceUuid>@<libraryUuid>` pseudo-id that flows through every cache/IR key untouched; only the three resolution sites branch (lib_Device.get(uuid, lib) instead of getByLcscIds - both sch and pcb create() accept a raw {libraryUuid, uuid}).

**Suggested improvement:** When a user says "like I placed X", first read X's guts (subPartName, footprint, then search the library for the device uuid) - the example IS the spec, and one get() beats any amount of menu archaeology. The SYS: convention is now the standard route for any system-library part (net flags aside); schplan/schlayout/schgen all speak it.

**Principle:** An interactive placement mode and the object it places are different things - automate the object, not the mode; and when a pipeline is keyed on an external catalog id, give non-catalog parts a first-class pseudo-id instead of a parallel path.

### Observation 56: An open modal silently blocks EasyEDA's sync-class APIs - and edabridge reports every timeout as "bridge not running"

**Date:** 2026-08-19
**Session context:** Post-regenerate verification: getNetlistFile hung 240+s and importChanges hung 300s while `return 1+1` and every pcb_PrimitiveComponent call worked; two dialogs were later found STACKED (a hidden Device/Reuse Block panel over a Confirm-import dialog); closing both instantly cured every hang
**Skill:** easyeda-api / easyeda-ui-dom
**Type:** open-source
**Phase/Area:** live-run diagnosis

**Issue:** Manufacture/sync APIs (sch_ManufactureData.getNetlistFile, pcb_Document.importChanges) queue behind open modal dialogs, while primitive APIs keep answering - so the failure signature is "some calls hang forever, others fine", which reads as an app wedge or bridge death. Compounding it, edabridge.ex wraps EVERY URLError/OSError - including a client-side socket timeout on a call the app is still processing - as BridgeDisconnected("bridge server is not running"), so three different states (bridge dead, gateway dropped, call slow/blocked) print the same wrong fix. A second trap the same hour: `nohup node bridge &` from the sandboxed Bash tool dies with the shell; Start-Process (or the tool's run_in_background) is the way to detach on Windows - and the bridge itself refuses to double-bind, printing "already running" (the port was never free; the original instance had survived).

**Suggested improvement:** (1) When sync-class calls hang but simple executes answer: FIRST enumerate `document.querySelectorAll('.lc_modal_dialog_box_5wCN6')` including hidden ones and close strays - check ALL of them, the visible one may not be the blocker. (2) edabridge.ex should probe /health on URLError before choosing its message: distinguish timeout-while-connected ("call still running or blocked by a modal/dialog - check the app") from connection-refused ("start the bridge"). (3) The poll-for-dialog-then-click-Apply pattern (fire importChanges with a short client timeout, expect it, then poll the DOM) beats one long blocking call.

**Principle:** In a UI-hosted API, "hangs" are often a modal waiting for a human; diagnose by what still answers, enumerate dialogs before restarting anything, and never let an error wrapper collapse distinct failure states into one message.

### Observation 57: The Freerouting oracle is live - getDsnFile is dead on V3.2.149, and a one-image DSN sidesteps every transform

**Date:** 2026-08-19
**Session context:** First place->route->score run on stratos2: user approved routing-as-placement-judge over more ratsnest polishing
**Skill:** easyeda-api / pcb-layout-methodology
**Type:** open-source
**Phase/Area:** routing oracle bring-up

**Issue:** Three findings. (1) `pcb_ManufactureData.getDsnFile()` silently returns undefined on V3.2.149 while getBomFile works in the same call - the "EasyEDA Pro natively exports Specctra DSN" claim in auto-placement-research.md does not hold headlessly; add it to the liar ledger. (2) A DSN needs no component/rotation math at all: emit ONE image placed at the origin whose pins are every pad at ABSOLUTE canvas coords (mil x 0.0254 = mm exactly, same origin as component x/y) - dsngen.py builds a router-ready file in ~15 s from one chunked pcb_PrimitivePad scan + BOARD_OUTLINE lines. (3) Specctra pin references are <placed-instance>-<pin> (B1-P12), NOT <image-name>-<pin> - the wrong form parses fine and routes ZERO items ("347 netless pins"), a silent total failure; grep the log for "netless" before trusting any run. Modelling: GND omitted from the network (ships as plane/pour), NPTH holes as keepouts, drilled pads on both layers, rails in a 0.5 mm class. First real run (2 signal layers, 200um clearance): 84% completion, failures clustered at fine-pitch U4/U3 escapes - re-ran at 150um to split rule artifact from true congestion.

**Suggested improvement:** dsngen.py is now the permanent DSN path (.claude/scripts/). Freerouting 2.3.0 needs Java 25 (class file 69); portable Temurin JRE + jar live in %LOCALAPPDATA%\freerouting. The pad-pad "violations" count is noise from the mega-image (intra-footprint spacings); judge runs by completion % + via count, never the violation count.

**Principle:** When a vendor export API lies, check whether you already hold the data it would have given you - a file format is often easier to write than the API is to fix; and validate a generated interchange file by whether the consumer BINDS the data (netless pin count), not by whether it parses.

### Observation 58: The oracle loop converged to 100% - and every "placement problem" but one was the model lying

**Date:** 2026-08-19
**Session context:** Seven Freerouting runs on stratos2: 84% -> 88% -> 88% -> 92% -> 91% -> (radians fix) -> 99% -> 100%/0 violations in 27 s
**Skill:** pcb-layout-methodology / easyeda-api
**Type:** open-source
**Phase/Area:** place->route->score loop

**Issue:** The stubborn unroutable nets survived rule changes, stackup changes, and placement fixes because the model itself was wrong twice: (1) netless decoration pads stacked on real pads (Pico castellations, connector anchors) became foreign obstacles trapping their own pins - fixed by net inheritance; (2) the big one: pcb_PrimitivePad.rotation is ABSOLUTE and in RADIANS, so a degree-modulo never fired and every rotated part's pads lay 90 deg wrong - 97 phantom pad-pair violations that exactly equaled Freerouting's constant "violations" count. The diagnostic that cracked both: recompute pad-pair violations OFFLINE from the DSN and check whether unroutable nets have a pin inside one; when the count matches the router's report, the router is complaining about YOUR model, not the placement. After the fix the identical placement went from "14 impossible connections" to 100% complete, 0 violations, 71 vias, in 27 seconds - the only true placement defect all along was one hand-placed resistor (R_ARM) wedged against J1's TH wall.

**Suggested improvement:** dsngen.py now carries both fixes and a --planes flag (pour-intent modeling). Standing checks for any future oracle run: violations equal across runs = model artifact; grep "netless" after every DSN change; and the offline violation-attribution script is the first diagnostic, not the router log.

**Principle:** When an optimizer's failures are invariant under every knob you turn, stop turning knobs - the failures are baked into the input; validate the model against a truth you can compute independently before believing anything it says about your design.

### Observation 59: Multi-page schematics landed in one pass - because connectivity was never geometric

**Date:** 2026-08-19
**Session context:** User asked for page separation; the whole pipeline (plan->compile->validate->check->preview->generate->repair) went page-aware and the first live 4-page draw netlist-verified end to end
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** pipeline architecture

**Issue:** Splitting 22 blocks across 4 pages (power_mcu/sensors/gnss/io) needed no connectivity work at all: wires are cosmetic and nets are name-driven, so a net spanning pages simply carries its named port on each page - the PADS netlist export covers the whole schematic and PASSED unchanged. What DID need work: every geometric assumption. Pages restart at the sheet origin, so (a) schplan's duplicate-position check needed page-scoping, (b) schcheck must build and geometry-check wires PER PAGE or phantom cross-page collisions appear, (c) schpreview renders per page. Verified live: dmt_Schematic.createSchematicPage/modifySchematicPageName/deleteSchematicPage all work headlessly (create returns a BARE uuid string, not JSON); sch_* APIs are strictly active-page-scoped, so designators/labels/dnp settle per page. Two open gaps, printed loudly by the tools: schwatch/baseline still bind page 1 only (hand edits on pages 2-4 are invisible to the co-editing guard), and page 4's Datasheet-attribute writes silently revert (modify ok=17, read-back 0/17, survives save+round-trip - refusing-state family, retry later).

**Suggested improvement:** Pages are declared in plan.json ({"pages":[{key,title}], block.page: key}); schgen.ensure_pages() creates/renames live pages to match the manifest and both generate and --repair loop pages. Next: multi-page schwatch fingerprint (iterate getAllSchematicPagesInfo), and diagnose the per-page attribute-write revert.

**Principle:** A pipeline whose correctness lives in NAMES (nets, designators) and not coordinates can re-shard its geometry freely - the cost of a big structural feature concentrates exactly where hidden geometric assumptions live, so grep for every place a coordinate is treated as unique before assuming the feature is big.

### Observation 60: The hub grew page switching - and the baseline had to become per-page or the edit banner lies

**Date:** 2026-08-19
**Session context:** User: the plan/live/schematic hub shows only one sheet; make pages switchable
**Skill:** preview-panel / schematic-generation
**Type:** open-source
**Phase/Area:** co-editing surface

**Issue:** Three surfaces, three different fixes. Plan tab: trivial (per-page SVGs already existed; a page query param). Schematic tab: page buttons POST an activate endpoint that flips the live app's tab - acceptable ONLY because it is user-initiated. Live tab was the real work: (1) schwatch's board binding pins ONE page uuid, so sibling pages were refused as foreign documents - fixed with a sibling-page check against getCurrentSchematicInfo's page list (false on any doubt; a wrong True mirrors a foreign sheet); (2) first test showed 297 phantom "local edits" - the mirror of page 2 was being diffed against page 1's baseline. Baselines are now per page (baseline.json = bound page for compat, baseline-<uuid8>.json for siblings), selected by live.json's doc stamp, and rebaseline writes to the page the mirror came from.

**Suggested improvement:** The watcher DAEMON still fingerprints only the active page - background edit detection on non-active pages remains open (needs a page-iterating fingerprint). The page-4 Datasheet-attribute revert from obs 59 is still unexplained.

**Principle:** When a mirror becomes many mirrors, every comparison in the system must re-anchor to WHICH mirror - any diff that keeps a fixed reference file will confidently report the difference between two things that were never supposed to match.

### Observation 61: The knowledge base got a query layer - 317 rules compiled into an index because prose is write-optimised, not read-optimised

**Date:** 2026-08-19
**Session context:** User: "anneal the documentation... placement rules stored so they can be easily retrieved; a local database or graph if you want"; also pointed at vjvarada/coding-agent-setup
**Skill:** knowledge-base / edaapi-pattern
**Type:** open-source
**Phase/Area:** retrieval architecture

**Issue:** The SOPs hold every earned rule but retrieving one costs reading a 200-line file - the same problem edaapi.py already solved for the 125-class API corpus (compact query tool over a big reference, ~23x less text). Applied the identical pattern to DESIGN rules: a subagent swept all eight knowledge files into knowledge/rules-index.json (317 rules; id, one-sentence rule, APPLIES-WHEN, exact numbers verbatim, source anchor, enforcing gate or MANUAL, myth flag) and rules.py is the query front end (search/domain/--myths/--manual/--id/--stats). The 20 myth entries and the 134 MANUAL rules are the two highest-value filters: myths are what a checker must NOT fire on, and --manual is precisely the human reviewer's checklist (no tool covers them). From coding-agent-setup, the confirmed mappings: its PLAYBOOK.md pattern == this repo's skill-observations capture -> anneal loop; its graphify serves CODE retrieval while this index serves DOMAIN-RULE retrieval - different corpora, same compact-lookup philosophy.

**Suggested improvement:** The index is COMPILED - regenerate after any knowledge-file rule change (a staleness check comparing file mtimes vs "generated" would make drift visible). Candidate next step: circuitcheck/placescore could load their thresholds FROM the index so a rule lives in exactly one place.

**Principle:** Knowledge that cannot be queried in one line will be re-derived instead of retrieved; give every reference corpus a compact query front end, and index the DON'Ts (myths) with the same care as the DOs.

## 62 — 2026-08-19 — Sheet partition is a NET-CLASS decision, not a clutter decision (4 pages -> 1)

**Issue:** The 4-page split (built the previous day to fix clutter) was reverted by the user within 24 hours: "when I'm inspecting net classes, it's difficult to inspect net classes that are in different sheets... if this means only one or two sheets, so be it." The trigger was diagnostic: they asked whether SD/UART/SPI/I2C were "connected to anything" — every bus's driver (the Pico) sat on page 1 as bare ports while its loads sat on pages 2–4, so the buses could not be seen whole. Paging had solved MY problem (canvas clutter) while creating THEIR problem (bus inspection). The clutter fix that survived was never the pages — it was BLOCK_PAD 150 + FRAME-GAP + the wire-through-body gate, which work identically on one big canvas.

**Suggested improvement:** Rule captured as sop-schematic-style:sheets-net-class-closure (index + SOP §7 + memory): partition sheets by connected components of blocks-linked-by-signal-nets, power/GND exempt; hub-MCU boards collapse to one sheet. Also learned in the same arc: (a) per-page cosmetic nudges (C_SD1 [0,20]) are layout-context-bound — a repack invalidated one gate while satisfying another, so any nudge sweep must judge on schcheck AND preview lint together; (b) schgen's wipe guard fires on OUR OWN page deletions (they read as 58 live edits) — deleting pages before a merged redraw requires --force with a checkpoint, which is the designed escape, not a workaround.

**Principle:** A structural fix must be attributed correctly before it is generalized: pages LOOKED like the readability fix but the spacing gates were; when the user reverted the structure, the actual fix survived. And optimize the document for the reader's query pattern (inspect a bus end-to-end), not the writer's (fit blocks on a canvas).

## 63 — 2026-08-19 — schgen's guard-read failure fallback was "wipe blind"; wrong-tab is the usual cause

**Issue:** A redraw launched while the PCB tab was active died twice at once: schsync.pull() failed (sch_* APIs return []/nulls on a PCB doc), and schgen's fallback printed "proceeding WITHOUT the co-editing guard" — i.e., the one failure mode that most likely means *we cannot see the sheet at all* was answered by disabling the only protection against wiping unseen work. The warn itself then crashed with UnicodeEncodeError on the cp1252 console before it could even proceed (accidentally the safer outcome). Root cause of the wrong tab: an earlier PCB step in the same session left the PCB active, and schgen never checks documentType.

**Suggested improvement:** Both fixed in schgen: (a) utf-8 stdout/stderr reconfigure at import (same one-liner rules.py needed — any script that prints API error text or net names will eventually hit a non-cp1252 char on Windows); (b) on a guard-read failure, check getCurrentDocumentInfo().documentType and FAIL FAST if it isn't a schematic, with --force as the deliberate override. "Proceed without the guard" remains only for the case where the sheet is confirmed to be a schematic but the diff itself failed.

**Principle:** A safety guard's exception handler must fail CLOSED, not open — "the check errored" is evidence of the very condition the check exists for (here: the sheet is unreadable), not a license to skip it. And on Windows, every CLI that prints foreign text needs the utf-8 reconfigure at import, not after the first crash.

## 64 — 2026-08-20 — Update-PCB-from-Schematic after a full redraw silently re-placed 83/94 components off-board; caught a day late by a containment gate

**Issue:** A routine "arrange the test points" request ran placescore and found 130 hard violations: 83 of 94 components sat OUTSIDE the outline at pre-floorplan stack positions, and two of the user's locked parts (LED1, J5) had lost their locks. The damage dated to the J6-removal step a day earlier: schgen's full redraw regenerates every schematic uniqueId, so the subsequent Update-PCB-from-Schematic (importChanges) treated every part as new — delete + re-add at default off-board positions, locks lost (a re-added part is a fresh unlocked primitive). Locked U1/J1 survived untouched. A full day of PCB work (native-TP swap checks, TP deletion, saves, an app restart) happened on the blown-up board without noticing, because every check queried designators, counts, or specific nets — nothing asserted CONTAINMENT. The oracle certification predated the damage, so "the board is certified" was true of a state that no longer existed.

**Suggested improvement:** Recovery worked exactly as designed: the checkpoint ledger had "before J6 removal regenerate" (the last good state); restore + surgical delete of J6/9 TPs + re-apply of the new TP plan + placescore = certified numbers back (0 courtyard overlaps), locks intact. Rules to adopt: (1) NEVER run Update-PCB-from-Schematic after a schgen redraw — the redraw's new uniqueIds make the import destructive; PCB-side deltas after a regenerate are surgical (pcb_PrimitiveComponent.create/delete by designator), (2) placescore's containment gate (or the one-liner: count |x|,|y| > outline half-width) belongs in edacheck or any session-start touching a PCB — component count is NOT integrity, (3) a checkpoint note that names the operation it precedes ("before J6 removal regenerate") is what made the good state findable a day later.

**Principle:** An import that matches by uniqueId is destructive by construction after any operation that regenerates uniqueIds — treat redraw + import as a forbidden sequence, not a workflow. And integrity checks must assert the property you care about (inside the board, locked, connected), not a proxy (present, counted).

## 65 — 2026-08-20 — pcb_PrimitiveImage is the native silk-logo route; its horizonMirror read-back lies

**Issue:** Needed the company logo on the board silkscreen. The obvious plans were scanline line-segments (~1500 primitives) or the UI's Place->Image (not headless). The actual answer is `pcb_PrimitiveImage.create(x, y, complexPolygon[], layer, w?, h?, rot?, horizonMirror?)` — the primitive the UI's own image import produces. It accepts an ARRAY of closed polygon-source rings and renders them even-odd (holes work: globe interiors, letter counters), source coords are LOCAL mil with (x,y) as the CENTER and no implicit scaling. Pipeline that worked: traced SVG -> 99 closed contours -> Douglas-Peucker 0.04mm (3955->1723 pts) -> y-FLIP (SVG y-down vs PCB y-up) -> one create call (35KB payload). Two traps: (a) `horizonMirror` reads back FALSE from get() and modify() appears to no-op — but the UI property panel shows Mirror: Yes and the render is flipped; the WRITE works, the READ lies (window-capture was the only truthful verifier); (b) sizing floor measured, not guessed: at 80mm the logo's p5 stroke is 0.20mm, so ≥25mm width keeps everything above JLC's 0.15mm silk floor (placed at 40mm on the empty bottom side).

**Suggested improvement:** The preview panel's pcb renderer does not draw image primitives — the Live PCB tab silently omits the logo, so verification MUST be the in-app window capture (capture-window.ps1 directly; the /api/sch.png route force-activates the schematic and is wrong for PCB shots — and note the main PCB canvas is not reachable via querySelector('canvas'), so capture the full window). Candidate: teach preview/src/pcb-render about image primitives.

**Principle:** Before building a raster/scanline workaround, search the API for the primitive the UI feature itself produces — the native object is one call and stays editable. And a boolean that reads back false after a successful write is not proof of failure: verify through an independent channel (here, the rendered pixels) before "fixing" it.

## 66 — 2026-08-20 — the serves-plan derivation obeyed net adjacency and broke the ADC-cap placement rule the SOP already carried

**Issue:** Asked "is the placement actually per the researched rules?", placescore's domain check said 15/28 decoupling caps were >3 mm from their IC. Auditing each cap against the pin its serves-plan INTENDED (not the scorer's nearest-IC heuristic) split the list cleanly: 10 were scorer misclassifications (bulk caps attributed to LED1, the FB1 pi-filter pair attributed to U9, a coin-cell reservoir), but 5 were real — C_FA/C_FB/C_FC sat at the thermistor connectors 6–19 mm from the ADS1115 inputs, C_ADC (the ADS1115's own VDD bypass) 8 mm away, C_CAN 5 mm from U11. Root cause is upstream of every solver: gen_serves_plan.py assigns each satellite to "the most specific shared net with an already-placed block member", so on TEMP1_ADC (3 pins: R_FA.2, C_FA.1, U9.4) the cap chained to its series resistor in the connector block — geometrically satisfying the plan while violating `sop-interconnect:adc-rc-at-pin` ("the CAPACITOR at the ADC pin"), which rules.py had on file the whole time. Every downstream gate then validated the wrong intent faithfully.

**Suggested improvement:** Fixed live with a 5-cap mini serves-plan (pcblayout solved 1.9–3.3 mm slots; placescore 15→11 flagged, all remaining are misclassifications) and the master serves-plan patched so a re-run keeps the intent. Two durable items: (1) serves-derivation needs a class-rule override pass — a shunt C on an ADC input net serves the ADC pin, a VDD bypass serves its IC's power pin, regardless of which net partner is nearer in the block graph; run `rules.py` against each satellite class BEFORE accepting net adjacency. (2) placescore's decoupling gate needs the HF-vs-bulk tier split already on its backlog, plus rail-cap awareness (a pi-filter cap at its ferrite is correct AT the ferrite) — 10 false fires out of 15 is a checker that gets ignored.

**Principle:** A mechanical derivation heuristic is itself a design decision — audit it against the rule base the way you'd audit a hand placement, because every gate downstream will verify whatever intent it encodes, not the intent the SOP wanted. And distance-to-nearest-IC is attribution, not intent: score satellites against their declared serves pin.

## 67 — 2026-08-21 — the pour filler silently refuses overlapping same-net pours; tile bonds must be FILL primitives or traces

**Issue:** The 4-layer power design tiled INNER2 into same-net pour rectangles bonded by 0.4-0.5 mm overlaps (overlap = copper continuity, priority left equal). Three pours — the +5V south corridor, the +5V east riser, and the +3V3 top strip — stayed at ZERO fills through every rebuild, and the pattern matched the overlap graph exactly: in every same-net overlap pair, one pour fills and the overlapped one never does. Distinct priorities did not help. Nothing reports this: create() returns a healthy object, and the board looked complete because the DRC clearance categories were clean; only the Connection ledger knew — its "+5V: 3 rows / +3V3: 2 rows" were the orphaned tile groups, and I spent hours "disproving" rows that were correct.

**Suggested improvement:** Never bond pour tiles by overlap. Bond them with `pcb_PrimitiveFill` rectangles (unconditional copper, no filler involved) laid across each junction over both fills, or with fat inner/bottom-layer traces between existing same-net vias. The corridors themselves can BE fills when the strip is free of foreign through-copper (verify vias/TH in the band first). coppergen should grow a lint: any two same-net pours on one layer whose boundaries overlap = error, with the fill-bridge as the prescribed pattern.

**Principle:** A filler that can decline work turns geometric intent into silent absence — bond copper regions with primitives the tool CANNOT refuse, and audit fills by reading them back (fill count + biggest-fragment area), never by the create call succeeding.

## 68 — 2026-08-21 — rebuildCopperRegion() lies twice; getCopperRegion() reads truth; the only reliable rebuild is the UI Copper Manager

**Issue:** `IPCB_PrimitivePour.rebuildCopperRegion()` (a) returns SOME pour's poured object — two different pours returned byte-identical fills (the 3V3 island's), so every point-in-fill "proof" built on its return value was invalid, including a "TOP pour floods all 4 stranded pads" conclusion that was false; (b) for some pours it does not rebuild at all (a recreated pour stayed at 0 fills through repeated calls, including via the create-returned proxy). `getCopperRegion()` read per-pour truth every time. The fill fragments also mis-count if you treat every complexPolygon ring as a fragment — rings 2..n are HOLES; count fragments per path and judge health by biggest-fragment AREA (a healthy plane = one fragment covering ~100% of total area).

**Suggested improvement:** All fill verification goes through getCopperRegion() with hole-aware ring parsing (units are 10-mil; 'ARC' tokens = skip 2 then read the endpoint pair — chord approximation is fine at 0.1 mm scale). To actually rebuild: Tools → Copper Manager... → Rebuild All via the DOM (the dialog exists only under Tools; menu items need clickEl(el.parentElement); eda_ui.py's `menu` command closes the menu after listing, so drive open+click in ONE injected script). Budget ~15-18 s for the rebuild.

**Principle:** When a read-back channel is itself broken, every conclusion downstream of it inherits the break — validate the instrument (two different pours must return two different fills) before trusting a single measurement from it.

## 69 — 2026-08-21 — the DRC Connection ledger was right almost every time; its two real quirks are freshness and pad↔via overlap

**Issue:** Ten persistent "disconnected" rows survived rebuilds and an app restart while my geometric probes said everything was solid — so I built an ever-taller stack of evidence that the ledger was broken. Final score: the ledger was RIGHT about all ten (empty corridor pours + genuinely stranded pads); my probes were wrong (observation 68's aliased fills). Its two real quirks: (1) rows refresh reliably only through `check(strict, userInterface=TRUE, verbose)` — the headless path recomputes rule categories but serves stale Connection rows (151 stale vs 10 true in one call); (2) it does NOT credit a pad connected to a via by pure geometric overlap — two via-in-pad constructions read as disconnected until a 0.14 mm trace from pad center to via center was added, at which point the board went to zero instantly. Also: an unconnected-pad DRC marker is drawn as an X ACROSS the pad — easy to misread as DNP.

**Suggested improvement:** Trust order for connectivity: (1) UI-path DRC connection rows, (2) getCopperRegion-based audits, (3) never the headless check's Connection category. Every via-in-pad gets a nominal pad-center→via-center trace as part of the construct. And when a checker survives a restart, stop arguing with it — find which of YOUR instruments is lying instead.

**Principle:** "The tool is broken" and "my probe is broken" produce identical evidence; the tiebreaker is an independent channel, and a checker that persists across a cold restart has earned the presumption of truth.

## 70 — 2026-08-21 — pads were attributed to parts by coordinate folklore; hours of fixes landed on the wrong objects

**Issue:** In the congested IMU cluster I resolved DRC pad names (U2_7, C_IMU1_2, C_IMU2_2) to coordinates from memory of earlier scans and fixed THE WRONG PADS: "U2.7" was actually C_IMU1's ground pad (U2's four real grounds all sat connected on its east column), an "LGA column" I spent an hour routing around did not exist (it was C_IMU1's own two pads), and a cleanup sweep keyed on coordinates deleted a neighboring part's healthy stub (U2.3's, matched within its 0.05 tolerance). Each mis-identity produced a plausible fix that changed nothing, re-confirming the (correct) DRC rows and deepening the "ledger is broken" theory.

**Suggested improvement:** Any error row naming DESIGNATOR_PAD gets resolved through `getAllPinsByPrimitiveId(component)` FIRST — never through nearest-coordinate lookup in a stale scan. Coordinate-keyed delete sweeps must also match the NET and re-verify the survivor set against an expected list (the fanout plan) afterward — the f86c deletion was only caught because the Connection ledger grew a new 3V3_SENS row.

**Principle:** In dense geometry, identity comes from the object model, not from proximity — a fix aimed by coordinates can be a perfect solution to the wrong problem, and its failure then reads as evidence against the checker instead of against the aim.

## 71 — 2026-08-21 — pour polygons cannot be modified in place: modify() lies, create() demands the MathPolygon wrapper, and the swap window is dangerous

**Issue:** Rounding the pour corners to follow the board's radiused outline hit three stacked traps. (1) `pcb_PrimitivePour.modify({complexPolygon})` returns ok and the polygon is unchanged — read-back shows the old ring in both `{polygon:[...]}` and bare-array forms, so in-place editing does not exist. (2) `create()` rejects a hand-built ring object with a Chinese "incorrect parameters" error unless the ring is passed through `eda.pcb_MathPolygon.createComplexPolygon(src)` AND uses the single-"L" closed format (`[x0,y0,"L",x1,y1,...,x0,y0]` — one "L" after the first point, bare pairs after; per-segment "L" tokens also fail). (3) The only working path is therefore delete-then-create, and when the first create failed mid-script the board was left with BOT-GND-POUR deleted — the delete had already landed inside a JS block that then threw, and nothing in the return signalled partial completion.

**Suggested improvement:** Pour geometry changes are a swap, never an edit: capture every pour property into Python BEFORE any delete; do delete+create per pour with the create wrapped so its error comes back as data; verify by vertex count read-back; and route the ring through `pcb_MathPolygon.createComplexPolygon` exactly as coppergen already does (this was documented in coppergen's own source — the failure came from re-deriving the call instead of reading the existing implementation).

**Principle:** When a repo already contains a verified implementation of an operation, a new script must copy its call shape, not re-derive it — the difference between "obviously equivalent" and "verified" is exactly where this app's API bites.

## 72 — 2026-08-21 — 3D models bind at the DEVICE, not the footprint or the instance; lib_Device.modify propagates instantly

**Issue:** U1 (Raspberry Pi Pico 2) rendered as bare pads in 3D view. The binding location was non-obvious: the footprint document source carries NO model record (a C0402 with a working model is also record-free), the PCB component records carry none either, `IPCB_PrimitiveComponent` has `getState_Model3D` but no setter (and the getter THROWS "reading 'parent_tag'" on getAll objects — read the plain `.model3D` property instead), and `lib_Footprint.modify` only takes name/class/description. The real key: the association lives on the DEVICE item, and `lib_Device.modify(devUuid, projLibUuid, undefined, undefined, {model3D:{uuid, libraryUuid}})` bound the system-library model `comm-smd_l51.0-w21.0-p2.54_picow` (found via `lib_3DModel.search`) — the already-placed instance resolved it immediately, no re-place, no library update step, correct position with zero offsets since the model's native origin matches the footprint family.

**Suggested improvement:** For any "part has no 3D model" request: search `lib_3DModel` by the footprint's dimensional name fragments (searching by product name can miss — "raspberry" returned nothing, "l51.0-w21.0" found it), then bind via lib_Device.modify on the project-library device. Verify visually: the view switch is the toolbar element with `title="3D Preview"` — the bare "3D" BUTTON at the canvas's bottom-right is the layer-tab strip and does nothing useful.

**Principle:** In a layered library model (device → symbol/footprint/3D), an association that seems to belong to the artifact (footprint) may belong to the bundle (device) — probe a WORKING example at every layer before concluding where the data lives.

## 73. dsngen chokes on POLYGON pads (USB-C shell anchors) — 2026-08-21

`dsngen.py` assumed every pad shape is `[kind, w, h, ...]`; the rev B USB-C
(C165948) footprint carries 4 shell-anchor pads with
`["POLYGON", [x0,y0,'L',x1,y1,...], ...]` — a coordinate ring where w/h
should be — and the export died on `s[1] * MIL`. Fixed with a `shape3()`
normalizer: a POLYGON pad becomes a RECT of its ring's bbox, which is exact
enough for the routing oracle (shell pads are mechanical/GND). Any script
that reads `p.pad` positionally has this trap; grep for `pad[1] *`.

## 74. Silk designator pass is now pipeline stage P10 (silkname.py) — 2026-08-21

User directive: fixing designator size/placement is a STANDING step after
placement finalization + floorplan, before routing. Built
`.claude/scripts/silkname.py` (normalize 32 mil/6 mil/CENTER + greedy
placement: pads hard, label-label hard, bodies soft, ring fallback for
pad-ringed 0402s) and codified it as P10 in knowledge/pcb-placement-pipeline.md.
Verified live on stratos2 rev B: 134/134 labels, 0 pad hits, 0 label tangles.

Three traps earned here:
1. **The preview panel cannot verify silk.** renderer.ts draws designators
   synthetically — component center, its own clamped font size — so the
   panel PNG showed "U1" on the QFN thermal pad when the real silk was fine.
   Ground truth = `preview/scripts/capture-window.ps1` (-Out, not -OutFile)
   + PIL crop, then LOOK.
2. **EasyEDA stroke font advance ≈ 0.80 × fontSize per char** (measured
   C_VSYS = 3.9 mm at size 32 on the canvas). The 0.62 first guess made
   label boxes 25% narrow and spilled text past its predicted extent.
3. **`dmt_EditorControl.zoomToRegion` returns true without repainting
   immediately** — a capture right after can show the old view. Wait/retry
   before trusting the frame (same writes-lie family as obs 30).
Also: `pcb_PrimitiveAttribute` enumeration works on V3.2.149 (the v2 hang is
version-specific), attributes carry `parentPrimitiveId`, and alignMode
CENTER=5 + x/y/rotation all apply through modify() with clean read-back.

## 75. Background EasyEDA serves STALE frames to PrintWindow — 2026-08-21

Drew 6 silk lines + moved 2 strings over the bridge; read-back showed every
primitive at exact coordinates, but two successive window captures still
showed the pre-draw canvas — the unfocused WebGL window keeps presenting its
last swap-chain frame, and even zoomToRegion/zoomToAllPrimitives returning
true does not force a visible repaint. `SetForegroundWindow` + 2 s, THEN
capture, showed everything. So: a capture that contradicts a clean read-back
means the FRAME is stale, not the write — foreground the window before
trusting pixels (the ~3 s focus flip the Schematic tab already does).
Corollary: obs 74's zoomToRegion trap is the same staleness, not a zoom bug.

Also this session: the IMU axis fiducial contract — BMI088 axes must be read
from BOTH datasheet fig 8.3 and the gravity table (they cross-check each
other); at stratos2 U2 (rot 0, pin1 bottom-left) sensor +X = board WEST,
+Y = board SOUTH, +Z up. Recorded in placement-constraints.json `imu_axes`.

## 76. PrintWindow serves a DWM-cached composite when EasyEDA is occluded — 2026-08-21

Refines obs 75: three successive captures stayed byte-identical through a
document save, a silk-layer visibility toggle, and a selection nudge — while
get() read back every change exactly. That is not repaint lag; PrintWindow
(PW_RENDERFULLCONTENT) returns the last DWM composite when the window is
minimized/fully occluded, and SetForegroundWindow FAILS SILENTLY when the
caller lacks foreground rights, so the "foreground first" fix from obs 75 is
not reliable either. The tell: REPEATED IDENTICAL FRAMES across
state-changing operations. When that happens, trust the read-back and get a
human eyeball (or have the user un-minimize the app) instead of fighting the
compositor.

## 77. Checkpoint restore leaves a half-dead document model — 2026-08-21

After POST /api/checkpoint/restore (setDocumentSource), pcb_PrimitivePad and
pcb_PrimitiveLine getAllPrimitiveId enumerate ONLY free-standing primitives
(4 NPTH pads on a 510-pad board; 0 of 42 just-drawn lines) while creates and
per-component reads still work. Consequences chained: a "restore removed my
traces" verification read 0 lines from the SAME broken enumeration and
passed, so the next draw stacked a second copy on top (104 segments = 42
old + 62 new). Tab-switching does NOT heal it; closeDocument + openDocument
DOES (verified: 4 -> 510 pads). Rules: (a) after any restore, close/reopen
the tab before trusting enumeration; (b) never verify a wipe with the same
read path that might be broken — assert the EXPECTED count, not zero.

Also: dsngen's new fixed-wiring emission initially fed raw MIL into the
mm-expecting u() emitter (39x oversize); caught by grepping the emitted
file for a known coordinate before trusting the run. Sanity-read one value
out of any generated artifact in its own units.

## 78. 45-degree mitres near pad exits CAUSE clearance violations — 2026-08-21

Chamfering every corner made the board WORSE at fine pitch: the mitre
diagonal at a QFN/USB-C pad exit cuts toward the NEIGHBOR pad (XIN's exit
chamfer measured 4.65 mil to U1 pin 20; the USB bridge chamfer passed 0.96
mil from J6_A6 - pads there are 1.3 mm TALL, far bigger than assumed). A
square corner at the exit keeps the maximum possible neighbor distance.
Rule: suppress chamfers within ~1.2 mm of a polyline endpoint; 45s are for
the open field. Corollary of obs 74's lesson: measure pad geometry (w_mm/
h_mm from getAllPinsByPrimitiveId), never assume package-typical sizes.

Also learned this session, for the routing loop: the JLC DRC preset is a
TYPED clearance matrix (track-track 4 mil, track-PAD 6 mil, hole 6.9 mil,
zone 10 mil) - route the autorouter at 6.3 mil so one number dominates the
matrix; and a 0.4 mm-pitch QFN can never satisfy 6 mil track-to-pad at its
own entries (pad gap is 7.8 mil; any entering trace sits ~5.5-5.9 mil from
neighbors) - those flags are structural: waive them or lower the preset's
pad-track cell to JLC's real 0.127 mm capability in the UI.

## 79. Pad [w,h] is template-frame — apply p.rotation or the model lies — 2026-08-21

A pad's `pad` array [shape,w,h] is in the pad's OWN frame; `p.rotation`
(absolute, radians) must be applied to get board-frame extents (90/270
swap w/h). Proven on U13 (SOT-23-6, rot 90): pads are 1.072 mm wide in x,
not 0.531 — the v2 USB_DN drop at x 0.749 sat 0.063 mm INSIDE a foreign
pad while the plan claimed 8.1 mil of margin. U1 (rot 0) is the control:
its per-side pads carry orientation in their own w/h. Every geometric
model built from the pad table before this (v2 intent, sesimport dedupe
margins) inherited the error silently.

Consequence: plancheck.py is now the stage-5 gate — every planned
segment/via is checked offline against all 508 measured pads
(rotation-applied), plan-vs-plan, and the board edge, using the DRC
matrix numbers, BEFORE tracegen draws. On the USB+power intent it caught
26 real collisions pre-draw (wrong-size assumptions on U4's 1.8 mm LGA
pads, a via on the crystal's GND pad, L4-L4 trunk crossings), each of
which would have been live-DRC archaeology. A connectivity union-find over
plan+pads is the second gate: it found 5 stranded sub-trees (an unrouted
QFN power pin, J1's second row, two bridge-less sub-clusters) that
clearance checking can never see.

Also verified this pass: (a) planar L4 trunk trees WILL need deliberate
crossings — resolve with a short L1 hop over the other net (two vias),
never by nudging one trunk into a pad zone; (b) an unfiltered
pcb_PrimitiveLine wipe eats the BOARD_OUTLINE (locks don't stop API
deletes) — filter layer 1/2, assert 36 outline lines remain; (c) chamfer
programmatically with an end-guard plus a checker-fed skip list — two of
29 auto-mitres cut toward pads and only the checker knew.

## 80. Diff-pair length is a LEDGER across stages — user edits move it — 2026-08-21

The user hand-replaced one chamfered corner of USB_DP_R with a long 45°
diagonal (their preferred style; −0.56 mm) and EasyEDA's pair manager
immediately flagged the pair — because with series elements in the path,
pair matching is a ledger: stage-1's connector fanout is structurally
+2.6 mm on D− (flip-pad jumper topology), stage-2 carried the deliberate
compensation, and shortening it broke the balance end-to-end.
Learned/decided: (a) the series resistors are the electrical boundary —
match END-TO-END and per-electrical-segment, never per-net-name; EasyEDA's
manager measures per-net copper sums, so a "red" row can be the CORRECT
compensation (document it, don't serpentine the densest pocket of the
board to green a dialog — myth-impedance-fs-can-rs485 backs this for FS);
(b) absorb the user's copper VERBATIM into the generator (incl. their 29 µm
drag jog) and re-solve a single tunable — a 45° trombone on the DM inner-
layer run whose height h is the closed-form knob (extra = 2N·h·(√2−1)) —
live result 0.0 µm end-to-end; (c) the connectivity union-find only tested
segment ENDPOINTS against pads, so a trunk passing THROUGH a pad body read
as stranded — seg-rect contact, not endpoint proximity, is the correct test;
(d) tracegen --no-checkpoint still TAKES a checkpoint — by design the flag
only makes a checkpoint FAILURE non-fatal (tracegen.py:88-93); rename or
document it if the "skip" reading ever bites.

## 81. A DSN pin with no net assignment does NOT obstruct Freerouting — 2026-08-21

First corrected-model Freerouting run on rev B: plancheck (run on the
merged intent+import plan BEFORE apply) caught 31 violations, all two
patterns: (a) routes THROUGH GND copper — a via 0.3 mm inside U1's exposed
pad, traces across J1's GND pins — because dsngen dropped plane-net pads
from the (network) and an unassigned pin is apparently free space to the
router; (b) routes hard against my 46 existing vias, which dsngen never
exported. Fixes: every plane-net pad ships as its own single-pin
`PLANEPAD_i` net (nothing to route, first-class obstacle), and live vias
export as `(via V600 ... (type protect))`. Meta-lesson: an autorouter's
output is only as correct as the obstacle model you hand it, and the
offline gate (plancheck on the import BEFORE tracegen) is what turns a
silent model gap into a 30-second fix — the live board never saw the bad
copper. Also: FR reports protect-wired nets as "unrouted connections"
(it does not credit fixed wiring as connectivity) — ignore those rows,
judge completion by the union-find gate against pads.

## 82. Two geometry models disagree at pad corners and at the last micron — 2026-08-21

Round 2 of the Freerouting loop, both directions of the same lesson:
(a) dsngen collapsed every SQUARE pad to its inscribed circle (the dedupe
key read `abs(w-h)<1e-3 -> ROUND`), so the router legally hugged the
circle and cut the real square's corners — three vias 0.14-0.3 mm inside
U1's 3.4 mm EP. Squares now stay RECT; only ELLIPSE w==h collapses.
(b) plancheck modelled every pad as a RECT, so tangent 45-degree traces
past J1's genuinely ROUND TH pads flagged ~20 phantom corner FAILs —
shape-aware distance (circle for ELLIPSE w==h) killed them. And a
14-row family sat 0.5-1.3 um under the rule: both models quantize
coordinates at 0.1 um, so sub-2-um shortfalls are model noise, not
copper — EPS_QUANT=2 um reclassifies them as marginal (fab tolerance is
+/-25 um; 2 um cannot hide a real violation). Meta: when checker and
router disagree, diff their SHAPE MODELS before touching copper — the
pad table's `shape` field is the arbiter for who is right per pad.

## 83. Trapped-pin finishing is an ORDERING problem, not just a clearance one — 2026-08-22

Freerouting left 16 nets unrouted at 77-82% completion across four runs —
every one a 0.4 mm-QFN pin of U1. Built gridroute.py (0.05/0.1 mm two-layer
A*, matrix-exact clearances, shape-aware pads) to finish them. What it took:
(a) FR routes at class clearance 160 um; the only legal escape channels
live in the 8-50 um window between that and the matrix (102/152 um) —
a finisher must route at TRUE matrix numbers; (b) adjacent trapped pins
share ONE dive pocket: whoever routes first parks a via in the other's
pin mouth (0.4 mm pitch = one via blocks both) — greedy order decides
who lives. Fixes that worked: hardest-first ordering, a hand-fixed dive
placed SOUTH of both mouths reusing the router's own solved long diagonal,
deleting my own +1V1 feed trace that walled the east face (the router
re-homes it with via freedom), and a user-sanctioned 1.2 mm slide of the
C_DV3 bulk cap (bulk != HF decap; the per-pin 0402s carry the loop).
A virtual __KEEPOUT__ net in the field plan steers the router away from
a spot without touching real copper. Meta: at starved pockets, sequential
greedy needs the STARVED net first — measure who failed, reorder, rerun;
three reshuffles beat writing rip-up.

## 84. The trace-width rule is a min/default/max TRIPLE, and the config that holds it is UI-only — 2026-08-22

Asked to configure the built-in EasyEDA autorouter properly (widths per net,
power fat, signals >=8 mil), the whole answer turned on reading the live rule
schema instead of assuming it. `pcb_Drc.getNetRules()` returns one row per net
whose `Track` field is a *reference to a named rule item*, and
`getCurrentRuleConfiguration().config.Physics.Track` holds those items — each
one a `{minValue, defaultValue, maxValue}` triple, not a single width. **That
triple is the neck-down mechanism**: `min < default` is exactly what makes a fat
trunk tapering into a fine-pitch pin DRC-legal, which is the thing a user asking
for "thick power that branches thinner at the pins" actually needs. Nothing in
the API docs says this; the schema is typed `{[key:string]: any}`.

**I first concluded the tiers were UI-only, and told the user so. That was
wrong, and the reason is the transferable part.** `overwriteCurrentRuleConfiguration()`
really is a silent no-op (returns `undefined`, changes nothing, whether adding a
new named Track item or editing an existing one's numbers). But I had listed the
class with `edaapi.py PCB_Drc | head -40` and reasoned from what I saw — and the
list is alphabetical, so `saveRuleConfiguration` and `setAsDefaultRuleConfiguration`
sat just past the cut. **A truncated listing is not evidence of absence**; one
dead method does not mean the capability is missing, it means keep reading. The
user pushing back ("are you not able to set up the design rules for me?") is what
sent me back to the full list. Cost: a wrong instruction to go do it by hand.

The real write paths, all read-back verified:
`saveRuleConfiguration(cfg, name, true)` works **only if passed the INNER config
object** — hand it the `{name, config}` wrapper that `getCurrentRuleConfiguration()`
returns and it comes back `false`, which reads exactly like a permission refusal
and is actually an argument-shape bug. But that writes the STORED preset, and the
board **does not refresh from it**: the live ruleset is a document-local copy.
So the actual route is the document source — `['RULE','TRACK',<name>]` holds a
tier as `stroMin/stroDef/stroMax` in **MIL**, one `RULE_SELECTOR` per net binds
it, and `overwriteNetRules()` writes those selectors, which means per-net rules
**persist with the document** — retiring the long-standing "may be session-only"
caveat. Patch the 770 KB source in-app so only the patch crosses the bridge.

**The find that actually mattered was one record over: `['RULE','AUTO_ROUTER','Common']`**,
carrying `layers:[1,2,15,16]`. That is the whole explanation for the earlier run
burying 189 signal segments in Inner1/Inner2 — layer ids 15/16 are typed SIGNAL,
so nothing in the app knows they are meant to be solid GND. The stackup intent
lived only in our own docs. Setting `layers:[1,2]` is what makes SIG-GND-GND-SIG
real; `ignoreNets` then withholds the hand-routed intent nets (VREG_LX, GNSS_RF).
Meta: when a tool does something dumb, look for its config record before blaming
the tool — and treat "the design intent is written down somewhere the software
cannot read" as a defect in the setup, not in the software.

One more trap: the app stores record ids **unspaced**, so a default
`json.dumps(["RULE","TRACK",n])` (which inserts `", "`) never matches on re-run.
`--install` cheerfully re-added all four tiers before I caught it via a duplicate
scan — harmless only because the app dedupes by id and re-tickets on save.
Compact separators are mandatory anywhere a generated id is compared to a stored one.

The width question then answered itself from geometry, not preference. Measured
pads (`p.pad` array, mil) gave a per-net minimum; **55 of 89 nets terminate on a
pad under 12 mil, 44 on a 7.9 mil RP2350 QFN pad**. With 0.4 mm pitch (15.75
mil) and the matrix's 6 mil track-pad, a neighbouring pad's near edge sits 11.80
mil off centreline, so the widest centred trace that can enter is
`2*(11.80-6.0)` = **11.60 mil**. The user's "10 or 12 mil" therefore has one
answer: 10 fits with 6.80 mil to spare, **12 violates by 0.2 mil**. A preference
stated as a range collapses to a single value once you measure the pads — and
"use 12, it's safer" would have seeded a violation on 44 nets. Ampacity never
even binds here (12 mil = 1.01 A vs 1.0 A whole-board), so the constraint is
purely pad geometry.

Meta: `min < default` makes the taper *legal*, not *automatic* — the router lays
one width. The deterministic taper is pre-routed fine-pitch escapes at min
width, LOCKED, then autoroute the open field at the fat default. Same shape,
guaranteed, and it reuses the lock contract already in pcbplace.

## 85. Two gates that reported CLEAN while being wrong — 2026-08-22

Both found only by checking the LIVE app against the offline model, which is the
whole argument for doing that at all.

**(a) plancheck's via-track constant was 4 mil; the board's DRC wants 6.**
`netclasses.json` has no `via_track` key, so it had been assumed equal to
track-track (0.102 mm). The live matrix is TYPED — `['RULE','SAFE',...]` row Via
vs column Track reads 0.152 mm. Result: **375 real violations passed every
offline gate**, and only surfaced when a live `pcb_Drc.check(false,true,true)`
was finally run with all three arguments (argless returns a bare `false`, which
had itself been misread as "no violations"). Fixed to `R_VT = 0.1524`. The
general shape: **a clearance matrix is a matrix — never infer one cell from
another**, and a gate whose constants are guessed is worse than no gate, because
it converts "unverified" into "verified clean".

**(b) `pcb_PrimitivePour.create()` with `pourFillMethod: undefined` creates a
pour that can never fill.** It returns a primitiveId and looks successful; every
later `rebuildCopperRegion()` then throws "Cannot read properties of undefined
(reading 'length')" and `getCopperRegion()` reports 0 regions. Pass
`'solid'` and `preserveSilos: false` explicitly. Another instance of
[[easyeda-writes-need-readback-not-return-value]] — the create succeeded, the
object exists, and the thing you actually wanted (copper) does not.

Meta for both: the failure was not in the code that does the work, it was in the
code that *judges* the work. When a gate and the app disagree, diff the gate's
CONSTANTS against the app's own tables before touching the design — and prefer
reading a rule out of the live document over restating it in a config file,
because the restatement is what drifts.

## 86 — The board was never too dense; it was tangled (and the gates could not tell)

stratos2 rev B, 2026-08-23. Two autoroute runs had produced bad results and the
working theory was congestion. Building the width-aware gate
(`routability.py`) killed that theory in one number: the **cut-line** test —
sweep a line, every net with pads on both sides MUST cross it, so demand =
Σ(width+clearance) against supply = free length × routing layers — came back at
**0.16 of capacity at its worst cut**. Six times more room than the nets need.
What was actually wrong was **285 rat's-nest crossings over 186 MST edges**,
1.53 per connection where a well-placed board runs under 0.3.

The lesson is about which question the gate asks. `placescore.py` measured
courtyards, HPWL, crossings and RUDY, and RUDY (max 5.0) *looked* like a
congestion verdict — but RUDY is a density estimate, not a feasibility bound,
and it cannot distinguish "no room" from "badly ordered". A necessary-condition
test that can only ever say IMPOSSIBLE or NOT-IMPOSSIBLE turned out to be worth
more than a score, because it eliminated an entire class of fix (make the board
bigger / spread things out) in one measurement.

### Three ways a placement objective lies

All three were live, all three reported an improvement while making something
worse:

1. **A hard reject only guards the future.** `pcbopt` rejected any candidate
   move that *created* a courtyard overlap — and therefore never repaired one
   that already existed, because a part's base position is not a candidate. The
   user had dragged a locked connector 1.35 mm inboard, putting its courtyard
   over five parts (7 pairs, 5.905 mm²), and the optimiser walked straight past
   it. Overlap had to become a weighted PENALTY before those parts would move.
2. **A homegrown version of someone else's metric.** The decoupling rule was
   re-derived instead of copied from `placescore`; it paired 19 caps where
   placescore pairs 49, and the 30 it could not see were free for HPWL to drag
   across the board. `C_LEDB` went 4.79 → 13.31 mm from LED1 *while the run
   printed a decap improvement*. **If a gate downstream will grade you on a
   metric, optimise that metric's exact definition, not your reading of it.**
3. **A conservative check is still a wrong check.** The escape-perimeter test
   added track clearance on top of courtyards that already carried a 0.25 mm
   margin — double-counting — and reported 5 parts "WALLED IN" on a board where
   every one measured ≥ 0.507 mm of clear gap (one 8 mil trace + two
   clearances) on at least one side. Being conservative made it *wrong*, and
   the fix was to the test, not the board. Measure the thing itself before
   believing a proxy that says the work is bad.

### Two more, cheaper

**A gate that reports UNMEASURED reads as PASS.** `placescore` looks for the
outline as LINE primitives on layer 11; this board's outline is a single POLY
of `polyType: BOARD_OUTLINE`, so containment and edge clearance had been
skipped on *every run of this board's life* behind a polite note. Reading the
BOARD record as a fallback turned them on and they immediately found real
findings (2 parts outside, 5 under 0.5 mm) — all expected edge connectors, now
recorded as expected rather than rediscovered each run.

**Measure the lever before you pull it.** The intuition was that the RP2350 pin
map was the dominant source of tangle, since nearly every peripheral is
remappable. `pinswap.py` solved the optimal assignment: **9%** of pin-to-target
wirelength, because U1 sits centre-board with signals radiating outward, so the
pins were already on roughly the right sides. That 9% would have been paid for
with a destructive schematic regenerate over 35 unabsorbed hand edits. The
tool's value here was in saying *don't* — which is the outcome a
recommendation-only tool should be trusted to produce.

Net effect on the board: crossings 282 → 173, HPWL 1707 → 1596 mm, decoupling
excess 35.8 → 8.5 mm, courtyard overlap 5.905 → 0 mm², both gates PASS.

## 87 — The user's eye beat every gate, because the gate's input was wrong

stratos2 rev B, 2026-08-23. The user said the accelerometer looked too close to
the barometer. `placescore` said **0 courtyard overlaps**. DRC said `U5_5` was
**3.2 mil** from `U2_16` against a 6 mil rule. The user was right and the tool
was wrong, and the reason is worth keeping.

A pad's rotation is in **`p.rotation`**, not `pad[3]`. `pad[3]` is the shape's
own rotation and reads `0` on pads that are provably turned 90°:

```
U5_5  pad: ["RECT", 59.1, 23.6, 0]   rotation: 90    <- really 23.6 x 59.1
```

`pcbmetrics.py --measure` read `pad[3]`, so it cached template-frame w/h. Since
`outline_local()` is the single source of "how big is this part" for
`placescore`, `pcbopt` and `routability`, **every courtyard in the toolchain was
wrong wherever a footprint had rotated pads** — 4 of 38 on this board, by up to
0.90 mm. Fixing it turned "0 overlaps" into "4 overlaps, 1.93 mm²".

Three things generalise:

1. **A gate is only as good as its measurement layer, and gates share one.**
   The bug was in neither `placescore` nor `pcbopt`; it was one field in the
   cache they both read. Fixing three consumers would have fixed nothing.
2. **The lesson already existed and did not travel.** `plancheck.py` carries the
   comment "pad [w,h] is template-frame — p.rotation is applied, 90/270 swap the
   extents". It was learned there, in that script, and never propagated to the
   measurement layer. A verified fact recorded only inside the tool that
   discovered it is half-recorded.
3. **Cross-check a geometric gate against DRC at least once.** `placescore` had
   never been diffed against `pcb_Drc.check` on the same board. One comparison
   would have caught this immediately; instead it silently passed a real
   collision for the whole life of the board.

### A cache that refuses corrections

`cmd_measure` merges into the existing cache and keeps the old entry when pad
*positions* agree within `TOL_MM`. Only the w/h had changed, so re-running
`measure --all` **silently discarded the fix** and reported success. Deleting
`footprint-metrics.json` and re-measuring was the only way. Any cache keyed on a
subset of the data it stores will do this; the dedupe key must cover everything
the entry is trusted for.

### Some constraints cannot be expressed as a weight

Second user catch, same session: the USB pair's series resistors were **6.00 mm
apart in x and 4.60 in y**. A per-part placement objective scores each component
on its own net cost, so it has no term meaning "these two must be twins" — no
tuning would ever have fixed it. The answer was structural: declare
`placement_groups` and move each as ONE rigid body, deriving the travel axis
from the members' far endpoints and laying them out along the perpendicular.

Two sub-lessons from getting that wrong first:
- **Derive the geometry, do not declare it.** A hardcoded `separation_mm: 1.0`
  put two 0402 courtyards (≈2.0 × 1.15 mm) on top of each other, so the group
  carried a fixed overlap penalty wherever it went, its position stopped
  mattering, and board overlap went UP 1.93 → 2.57 mm². Separation is now the
  members' courtyard span projected on the perpendicular, plus a gap.
- **Translation-only leaves half the job.** The groups came out matched in
  position but `R_T1`/`R_T2` still sat at 0° vs 90°. A "matched pair" that does
  not include rotation is not matched.

Final: 0 courtyard overlaps, 0 pad-to-pad, 0 hole-to-hole, crossings 175 → 165,
U1's escape ring 55% → 100% open, worst cut-line 0.17.

---

## 88. A red box on the screen was my own tool reporting its own missing input

The user asked "what are the red squares?" about the preview panel. They were
courtyard outlines at `OUTLINE_CLASH_COLOR`, drawn *dotted* rather than dashed.
Both facts were diagnostic and neither was about the board: dotted means the
renderer fell back to `api_bbox` because the footprint had **no body outline**,
and red means those silk-inflated boxes overlapped each other.

The cause was mine. Fixing the pad-rotation bug required deleting
`cache/footprint-metrics.json`, and `measure --all` restores **pads only** —
the layer-48 package bodies are a separate `bodies` pass. So every courtyard
had silently downgraded to copper+IPC-margin with no plastic or metal package.

**The gates did not go quiet — they went WRONG, and stayed confident.**
placescore still printed `courtyard source: 132 measured, 0 unknown` and
`0 courtyard overlaps`, because "measured" describes the *pads*, not the body.
Restoring 37 bodies turned that into **2 real overlaps**: `D_BENCH`↔`U14`
0.63 mm² and a 0402 sitting 0.072 mm inside a **locked** 40-pin header's
plastic. Neither is visible in copper.

Generalises: **a cache that can be partially rebuilt must report which passes
populated it**, and a provenance label must name the field it vouches for.
"measured" that silently means "pads measured, body absent" is worse than
"unknown", because it buys the reader's confidence.

Second-order: my first coverage probe checked `v.get('body')` when the key is
`body_mm`, and reported 0/38 — the right answer for the wrong reason. What
actually settled it was that the *score changed* when `bodies` ran. Prefer the
behavioural check over the introspective one.

## 89. 84 findings collapsed to 12 once I asked "does anything need to cross here?"

User: *"There needs to be enough space between components to place vias."*
The ladder is arithmetic — `via = d_via + 2c` = 0.904 mm on this board, vs
`trace_min` 0.507 — so classifying gaps is easy: `HUG 17 / SEALED 4 / DEAD 80 /
CHANNEL 44`.

Reporting those 84 would have been actively harmful. Most of the tight gaps are
U1's decoupling ring, where tight **is the design** — widening them to via
width would lengthen every decoupling loop to buy routing space nobody asked
for. Intersecting narrow gaps with **channel demand** (how many *other* nets'
MST edges cross the gap window) left **12 blocked channels at 1–2 nets each**,
and showed all 4 SEALED pairs at **zero** demand.

The rule that came out of it: **a gap should be either tight or useful** — a
deliberate hug, or a via-capable channel, never the dead band that pays for
area and loop inductance and still cannot take a via.

And the tie-break, which matters more than the metric: **when a hug and a
channel conflict, the hug wins and the channel becomes a ROUTING constraint.**
Four nets wanted to thread through the crystal group; the band between U1 and
the crystal is U1's own decoupling ring, and decaps outrank crystal proximity.
The placement was already right. A placement metric must never overrule a
domain rule — hand it to the next stage as a constraint instead.

Corollary from the same session: a rotation the ranking scored as a clear win
(`U13`, crossings 11→3 *and* shorter wire) produced a **0.86 mm² overlap with a
locked connector**. The ranking optimises one axis and cannot see the hard
gates. Every suggested rotation must be applied-then-rescored, never trusted.
A 0.67 mm translation kept the gain and cleared the overlap.

## 90. Two definitions of "has a body" disagreed, and both were mine

Hardening the cache-completeness gate, I wrote the coverage rule twice —
`pcbmetrics.cache_coverage` and `placescore.courtyards` — because each needed
it in a slightly different shape. Then I taught only *one* of them that
`body_source == "none"` means "examined, genuinely nothing to find" (a bare
test-point pad).

Result: `edacheck` reported **bodies 38/38 ok** while `placescore`, on the same
cache in the same minute, reported **3 parts with NO package body**. A reviewer
seeing both would not know which to believe, and the natural resolution — trust
the one that says everything is fine — is the wrong one.

**A predicate that two gates both need is one function, not two implementations
that happen to agree today.** The repo already learned this for geometry
("Geometry comes from placescore/pcbmetrics — one implementation, not three")
and I re-introduced it for a boolean, which felt too small to share.

Related: the fix for the *first* half of this was making `bodies` write
`body_source: "none"` on the skip path at all. Before that, the gate could not
distinguish "never run" from "nothing to find" and warned forever on a correct
cache — the exact noise-generating pattern `edacheck`'s own `drift_verdict`
docstring warns about. **A gate that fires on correct work gets muted, and then
it is not a gate.**

## 91. The default I was about to "improve" turned out to be the standard

Auditing placement against professional practice, the flat `margin=0.25 mm` in
`outline_local()` looked like an arbitrary number someone had picked. IPC-7351B
says courtyard excess is **0.10 / 0.25 / 0.50 mm** for density Level C / B / A
(Least / Nominal / Most). Our 0.25 is **exactly Level B**, the general default.

Two lessons, opposite in direction:

- **Verify before "fixing" a default.** Had I raised it on instinct, the board
  would have reported 130 overlaps / 69 mm² (measured at 0.5 mm global) and I
  would have churned a correct placement to satisfy an invented rule. The
  finding is now recorded so the next agent does not repeat the impulse.
- **The real refinement was a level down.** The standard is per component
  *family*: grid arrays (BGA/LGA/QFN/DFN) carry extra excess for **rework
  equipment access**. And measuring it produced the useful result — on stratos2
  every grid-array part's nearest neighbour is **its own decoupling cap**
  (U3/`C_MAG2` 0.013 mm, U1/`C_DV2` 0.134 mm). Decoupling outranks rework, so
  this is a **property to disclose** — hot-air rework of those ICs will reflow
  the adjacent cap — not a defect to fix.

That is the same tie-break as the crystal in Obs 89, now seen twice: **when a
placement metric and a domain rule disagree, the domain rule wins and the
metric becomes a constraint handed to the next stage.** Worth promoting from
"observation" to a standing rule, which §1.3/§1.4 of the pipeline now do.

Also found by the same audit, all previously unchecked: no fiducials against a
0.40 mm-pitch QFN-60; a **linear** AMS1117-3.3 3.97 mm from the BMI088 IMU and
6.26 mm from the MS5611 barometer; a magnetometer 8.28 mm from the stack header
that carries all inter-board current; and **no Z-height check at all on a board
that is one of a stack**. Written up in `knowledge/placement-dfm-and-environment.md`.

## 92. The obstacle set the solver used was the obstacle set the gate used, so both were blind together

Relocating the LDO, I wrote a candidate search that scored positions on thermal
clearance and net cost, rejecting anything overlapping a component courtyard.
The winner sat **on an M3 mounting hole**.

The search was not wrong on its own terms. It used `placescore.courtyards()`,
which walks `snap["components"]` — and mounting holes are **standalone NPTH
pads** drawn by `outlinegen.py`, not components. So the hole was invisible to
the gate *and* to the search that was supposed to be checked by the gate. A
shared blind spot cannot be caught by running the two against each other.

Only noticing a 3.2 mm hole in an unrelated pad dump caught it. `placescore`
now captures `mounting_holes_mm` and gates on `hole/2 + 1.4 mm` — **the keep-out
is the screw HEAD, not the barrel**; a part clear of the hole can still be
crushed by an M3 head or fouled by a standoff. Verified both directions: 0 on
the real board, and `gap 0.0 mm, needs 3.0 mm` on a synthetic clash — where
`courtyard overlaps` still reads **0**, which is the blind spot in one line.

Generalises: **any obstacle class created outside the component list needs its
own explicit gate** — cut-outs, slots, keep-out regions, card-edge fingers. And:
when a solver and its verifier share a geometry source, they share its holes;
the verifier is only independent where the *inputs* differ.

## 93. The Pareto front was a cliff, and the first threshold I picked was the wrong question

"Move the LDO away from the sensors" looked like a tradeoff to tune. It was not
a curve: either **4.2 mm at +0.2 mm** of net length, or a jump straight to
**19.7 mm at +18.5 mm**. Nothing between was feasible once the spreader area,
mounting holes, RF chain and USB pair were all honoured.

The first "best" answer (+0.1 mm, 35.9 mm clearance) was junk — it put a heat
source and a copper pour on top of the USB differential pair I had just placed
as a rigid group, because my scoring model had no term for "do not crowd a diff
pair". The second (+18.5 mm) was junk for a different reason: I was minimising
distance to *any* heat-sensitive part, which included the GNSS module and the
coin cell, so moving away from the barometer moved toward them and the metric
never improved.

What unlocked it was **narrowing the objective to the part that actually
matters** — the precision cluster U2/U5/U8 that gets calibrated — which gave
3.47 → **24.4 mm for +0.62 mm**. Same board, same constraints, 30x cheaper,
purely because the question got sharper.

And the fact that settled the remaining trade was **electrical, not geometric**:
the stack feeds +3V3 directly on 4 pins of J1, and D_BENCH (SS54, ~0.4 V) can
never conduct against an AMS1117's 3.3 V. So U14 is hot **only on bench power** —
exactly when the barometer is calibrated, and never when GNSS accuracy matters.
That made 3.2 mm to the GNSS module an acceptable price and killed the +19.94 mm
alternative.

**Read the schematic before optimising the placement.** Two hours of geometry
could not have found what one netlist query did.

## 94. The pipeline had a build order and no run order

Part 7 of `pcb-placement-pipeline.md` listed what tooling to *write*, in
dependency order. It was written when the PCB side had one executor and nothing
else, and most of it now exists. What never got written down is what to **do**,
in the order the constraints actually bind — so every session re-derived the
sequence, and re-discovered the ordering defects.

They are all ordering defects, not logic defects:

- `measure` before `bodies`, **and both** — one without the other is a silently
  wrong courtyard, not an error.
- Read the **schematic** before optimising the placement — one netlist query
  ("does J1 carry +3V3?") set the severity of every thermal decision and
  replaced a +19.94 mm relocation with a +0.62 mm one.
- Widths and `placement-intent.json` **before** solving, because both are
  constraints the solver must satisfy, not scores it can trade away.
- Fiducials and thermal copper **after** the last move, because they anchor to
  component positions.
- `silkname` after **any** move; rebuild pours after **any** copper change.

Part 8 now states this, and each step carries the defect that earned it. The
lesson is not "write docs": it is that **a pipeline whose stages are all
individually correct can still be wrong as a sequence**, and the sequence is
the part nobody records because it feels obvious while you are holding it.

Corollary that made this session's work durable: the domain constraints that
drove the LDO decision were typed inline into a throwaway search, and produced
**two wrong answers** before a right one. They are now
`boards/<b>/placement-intent.json`, read by `placescore` as a gate. Anything a
solver needs to know that cannot be derived from the netlist or the geometry is
DATA — leave it in the prompt and the next session invents a different version
of it.

## 95. The margin was applied to half the courtyard, so "0 overlaps" meant "nothing literally interpenetrates"

The user: *"our RTC IC is slightly overlapping with the boundary of the battery."*
`placescore` said **0 courtyard overlaps**. Measured: U10 sat **+0.054 mm**
from BT1's plastic.

`outline_local()` builds the courtyard as `copper + IPC margin  ∪  body`. The
margin was added to the copper extent and the layer-48 body was then unioned in
**raw**. For any part whose body dominates its pads — a CR2032 holder, TH
connectors, USB-C, a shielded module — the union IS the body, so the courtyard
came back with **zero clearance on its dominant edge**. BT1's courtyard was
byte-identical to its body box, and I had printed both next to each other
earlier in the session without noticing.

Applying the margin to the body too turned 0 overlaps into **16 / 16.3 mm²**.
Thirteen were real and movable; three are an evenly spaced XH connector bank
(+0.247 mm body-to-body — physically clear, tighter than the IPC margin wants,
locked, accepted).

Three lessons, and the third is the one that keeps recurring:

- **A composite metric must be composed consistently.** Half-margined geometry
  is worse than un-margined geometry, because it looks conservative.
- **Only a MEASURED body earns the margin.** The api_bbox fallback already
  carries silkscreen, which is not a keep-out; inflating it again would
  re-create the 13 false overlaps that fallback exists to avoid.
- **This is the third gate-input defect this session** — pad rotation
  (Obs 87), missing bodies (Obs 88), now un-margined bodies. Every one made a
  gate confidently wrong rather than silent, and every one was caught by the
  user's eye, not by the gate. `placescore` reports its courtyard *source*; it
  should also report the courtyard *of a named part* on demand, so "is this
  number believable?" is answerable without writing a script.

## 96. Two threshold bugs from writing a rule in different units than the gate measures

Both new `placement-intent.json` rules were authored from **body-to-body**
measurements while `placescore` evaluates **courtyard-to-courtyard** (0.25 mm
margin per side). `J1-CONNECTOR-CLEARANCE` at 1.5 demanded 2.0 mm of real metal
and fired on a part already clear at 1.78; `THERM-GNSS` at 3.0 did the same.

Nothing was wrong with the board either time. The fix was the threshold, and
each rule now states its convention in its own `why`. **A constraint file is
only as good as its declared units** — and the file *did* declare them at the
top, which I then failed to apply when adding rules to it. A stated convention
is not a enforced one.

## 97. A bounding box is a claim about a part, and it is usually false

`pcbmetrics.py bodies` extracted each footprint's layer-48 outline and then
threw the outline away, keeping only its bounding box. For a rectangular
package that is lossless, which is why it survived so long. BT1's CR2032
holder is a Ø22.17 mm disc plus a 3.3 × 7.6 mm tab: **425.0 mm² of plastic
inside a 572.3 mm² box**. Twenty-six percent of the courtyard was empty air,
all of it in the four corners.

Unlike observation 95 — where the courtyard was too *small* and hid real
interference — this error never trips a gate. It quietly deletes usable
board, and every gate reports success while doing it.

What it cost, in order of increasing seriousness:

- `placescore` reported `BT1 ↔ R_PPS_STK` overlapping by 2.01 mm². True gap:
  **3.464 mm**.
- `routability.py` reported R_PPS_STK **WALLED IN, 0 % of its escape ring
  open** — it samples the ring against neighbours' *boxes*, and R_PPS_STK sits
  inside BT1's box and outside its disc.
- `viaspace.py` classified the pair **SEALED at −1.616 mm** — a negative gap
  on 2 mm of clear board.
- The preview drew a red **CLASH** ring around every part legitimately placed
  in the free corner. The user had asked about exactly these red rings two
  sessions earlier; I explained them as a *cache* problem, which was true of
  the instance in front of me and false of the mechanism.
- Worst: the false overlap had already been promoted into
  `placement-intent.json` as a **manual item awaiting a human decision**
  (`J1-RPPSSTK-WEDGED` — "wedged in a ~1.8 mm channel between J1 and the
  LOCKED BT1"), with three workarounds analysed and rejected, including
  "unlock the user's placement". **A measurement error had become a
  documented design constraint.** It would have shipped as one.

Four independent gates, one wrong polygon, four confident wrong answers. They
did not disagree with each other — they agreed, and the agreement read as
corroboration. *Independent gates sharing one geometry source are not
independent evidence.* The only thing that broke the tie was the user looking
at the screen and saying the shape is a circle.

**The fix, and its shape.** Store the real ring (`body_poly_mm`, arcs
sampled), then in every consumer split the test:

```
broad phase   AABB overlap           cheap, conservative, never misses
narrow phase  outline intersection   runs only on nominated pairs
```

Box to nominate, outline to convict. The O(n²) sweep stays on rectangles; the
polygon cost is paid only on pairs that actually touch. It is also what makes
the change safe: the narrow phase can only ever shrink a reported overlap
*toward* the truth, never invent clearance, and where no outline was measured
the box stands.

Two guard rails I would want on any similar refinement:

- **Prove the finer representation reproduces the coarser one** (±0.02 mm)
  before trusting it. That equality is the evidence that nothing was dropped
  by the path walker — a bare `LINE` record, an opcode it skips. A keep-out
  that silently *shrinks* is far worse than one that stays a rectangle, so a
  mismatch keeps the box and prints `poly REJECTED`.
- **Only a measured body earns it.** The `api_bbox` fallback is
  silk-inflated; hulling a guess is precision theatre.

Result on stratos2: `J1-RPPSSTK-WEDGED` closed as an artifact rather than
decided; R_PPS_STK moved 4.46 mm into the pocket the disc actually leaves
free (J1 gap 0.75 → 5.37 mm, and its net cost went *down* 4.49 mm); C_RTC1
followed it in at 2.44 mm from the U10 pin it decouples. Movable courtyard
overlap: zero.

## 98. Optimising the objective next to the one the gate scores

Placing those passives, I searched for the position minimising each part's
**net-centroid distance**. For a signal that is right. For a decoupling cap it
is wrong: `+3V3` spans the whole board, so its centroid says nothing about
where U10's VCC pin is. C_RTC1 scored a 3.74 mm "improvement" while moving
**4.55 mm away from the pin it decouples**, and placescore immediately
reported it as a new domain violation.

This is the same failure as the pcbopt decap bug from 2026-08-23 (a looser
homegrown rule paired 19 caps where placescore pairs 49) — which I had already
written down, in this log, and still reproduced within the hour. Writing a
lesson down does not install it.

The rule that would have caught it: **a search must optimise the metric the
gate scores, not a proxy for it.** If the gate measures cap-pad-to-IC-pin,
the search measures cap-pad-to-IC-pin. When the two differ, the search will
find the gap and walk straight into it — that is what search does.

Re-solved on the gate's own objective: 4.55 → **2.44 mm**, under the 3.0 mm
threshold, and the cap ended up hugging U10 at 0.035 mm — a hug the *bounding
box* had forbidden (it claimed a 0.31 mm² overlap). The two fixes compound:
the outline made the legal position reachable, and the right objective found
it.

## 99. The part was individually unroutable, and no gate can see inside a part

The user rejected the autoroute of the RP2350's oscillator by eye. My first
read was that the router had been lazy: `routability.py` had just reported the
worst cut line at **0.16** — six times spare capacity — so the board plainly
was not too dense.

The board was not the problem. The *part* was.

| | |
|---|---|
| CRYSTAL-SMD_4P, gap between any two adjacent pads | **0.498 mm** |
| `trace_min` = `w_min + 2c` | **0.507 mm** |

Nine microns. **No trace fits between any two pads of that crystal in any
orientation**, so all four pads have to be entered from outside the package —
and the signal pads are on a *diagonal* (pin 1 XIN, pin 3 X2), so the two nets
must come in from opposite corners. That is a hard constraint on the crystal's
neighbours, generated entirely by the crystal's own footprint.

All three approaches had been closed: X1's own GND pad sat directly north of
XIN at the same x, and the two load caps flanked X1 east and west. The router's
only remaining move was to leave the layer. XIN came out **10.82 mm with 2 vias
and 4.24 mm of it inside the INNER_1 ground plane**, for a 5.74 mm straight-line
hop.

**Every gate passed this placement**, and they were all telling the truth:
placescore measures courtyard overlaps *between* parts, routability measures cut
lines and escape rings *around* parts, viaspace classifies gaps *between* pairs.
Not one of them measures the distance between two pads of the same component.
The whole pipeline is built on inter-part geometry, so a part that is sealed
against itself is invisible to it.

Re-placed, the same five nets route in **13.85 mm on one layer with zero vias**
(was 17.23 mm and 4 vias).

Two things to carry forward:

- **The diagnosis rule.** A short net that routes long, with vias, on a board
  with proven spare capacity is not a lazy router. Ask *which pad could not be
  reached, and from which side*. The blocking geometry is often inside one part.
- **The gap ladder applies to a footprint's interior, not just to the space
  between footprints.** Classifying each footprint's internal gap against
  `trace_min` / `via` at `pcbmetrics measure` time would turn this from an
  eyeball catch into a property that ships with the cache. Not built yet.

There is also a correction owed to observation 89 and to §1.3 of the placement
pipeline. Both concluded that foreign nets threading the crystal group were a
*routing* constraint and that "the placement was already correct". The first
half was right; the second was an unearned inference. Deciding that a
complaining metric is not the authority tells you nothing about whether the
placement is sound — **rejecting a complaint is not a verification.**

## 100. Three ways to build a wrong obstacle set, all committed in one hour

Writing `xtalcheck.py` — a fifty-line "can this leg route on the top layer?"
check — I got the obstacle set wrong three separate times. Every failure
produced a confident, *false* `BLOCKED`. None produced a missed collision.
That asymmetry is why they survive review: an over-strict geometry check reads
as conservative, and "I couldn't find a route" is exactly what you expect a
verifier to say about a board you already suspect.

1. **Courtyard used as a copper obstacle.** Twice, in two different legs. A
   courtyard is an *assembly* keep-out — the 0.25 mm/side is an IPC
   pick-and-place allowance for other **components**. Copper is obstructed by
   *pads plus clearance*. Using the courtyard inflates every obstacle by half a
   millimetre of fiction.
2. **A body used as an obstacle covers its own pads.** Once the crystal's
   layer-48 ring was (correctly) added to block routing *under the can*, every
   leg *terminating* on a crystal pad was rejected — because its endpoint is
   inside the obstacle. An obstacle set has to exclude the owner of both
   endpoints.
3. **Clearance double-counted.** Buffering the segment by `w/2 + c` *and* the
   obstacle by `c` demands **0.417 mm** where the rule asks **0.265**. This one
   is written down. `routability.py` carries the warning in its own escape
   check, in a comment I had read that same day, and I reproduced it anyway —
   the same pattern as observation 98.

The generalisation is worth stating plainly, because "obstacle" feels like one
concept and is three:

| set | keeps out | not for |
|---|---|---|
| courtyard (copper ∪ body + IPC margin) | components | copper |
| pads + clearance | copper | components |
| measured body ring | copper under a conductive/lidded package | anything, without excluding the endpoints' owner |

And the meta-lesson, which is the one that would actually have saved the hour:
**when a geometry check reports the answer you were already expecting, that is
the moment to test it against a case you know is clear.** All three bugs died
instantly once I ran the check on a leg I could see was open. I only did that
after the third one.

## 101. The verifier confirmed the plan, having silently discarded a third of it

`pcbplace.py` took a plan whose entries used `"rot"` where the schema says
`"rotation"`. It applied the coordinates, ignored the angles, and then its
read-back verifier printed **"verified: all placements match the plan"**.

It was not lying. It re-read the board and compared against `prop` — the dict
built by the parser. The parser had never seen `"rot"`, so `prop` contained no
rotation, so there was no rotation to disagree about. Four parts landed at
exactly the right coordinates at exactly the wrong angles, and every gate
downstream agreed the placement was good, because the parts *were* where the
plan wanted them.

The structural point: **a read-back verifier derives its expectations from the
same parse as the writer, so it is constitutionally blind to a parse gap.** No
amount of verification strength fixes this — it is not a weak check, it is a
check of the wrong thing. Adding a second verifier downstream would not have
helped either; it would inherit the same parse.

This is observation 97's lesson on the write path. There, four gates shared one
geometry source and their agreement read as corroboration. Here, the writer and
the checker share one parse and the confirmation reads as verification.
*Shared upstream state converts independent-looking agreement into a single
point of failure.*

The fix is not a better verifier, it is **rejecting unknown input at the door**:

```python
KNOWN = {"designator", "at", "rotation", "layer", "relative_to", ...}
unknown = sorted(set(item) - KNOWN)
if unknown:
    sys.exit(f"placement[{i}]: unknown key(s) {unknown}. Did you mean 'rotation'?")
```

Any plan executor in this repo that quietly skips keys it does not recognise
has this defect. Silence on unknown input is never a safe default for a tool
that mutates a board.

## 102. A compiled directive re-argues itself back into place

AGENTS.md already carries the rule that a directive living only in `knowledge/`
is not enforced, and that the fix is to compile it into the tool's own config —
the worked example being exactly this board's stackup: *"SIG-GND-GND-SIG, the
inner pair is solid ground"* became `autorouter.layers = [1,2]` in
`netclasses.json`, which `netrules.py --install` writes into the document.

Today the user said: **"I'm going to be routing on all four layers."**

That reverses the compiled directive, and it exposes the hazard the compilation
pattern creates. Before compiling, an override that lived only in conversation
was merely *forgotten* by the next session. After compiling, it is **actively
reverted** — the next `netrules.py --install` would have quietly restored
`[1,2]`, and the user would have found their four-layer decision undone by a
tool run they had no reason to connect to it.

Worse, the compiled entry carried its own `_doc` rationale with the evidence
behind it (*"it shipped as [1,2,15,16] and buried 281 signal segments in the
intended GND planes"*). Recording the evidence is good practice and it is also
a trap: a future reader — me, next session — meets a persuasive, evidenced
argument for the opposite of what the user decided, with no record that a
decision was ever taken. The likely outcome is that I "fix" it back.

So the rule that pairs with AGENTS.md's:

> **An override of a compiled directive must land in the compiled artifact, and
> must rewrite the rationale, not just the value.** Changing the value alone
> leaves a live argument against itself sitting in the file.

What went in was the new value (`[1,2,15,16]`, plus `isKeep: 1`), the
attribution and date, the fact that it *supersedes* the earlier reasoning, and
the two consequences that are now accepted rather than defects: return-path
discontinuity wherever a top/bottom trace crosses an inner-layer trace, and the
fact that fragmenting the inner-layer ground makes the stitching-via pass and
the orphan-island audit **more** important, not less.

The last part generalises. A superseded rationale should not be deleted —
recording *why the old reading was reasonable* is what stops the next session
re-deriving it from scratch and re-litigating a settled decision.

---

## 103. The grouping decided the finding, twice, in the same tool

**Context.** The user asked for the board's passives to be aligned per-IC the
way they had hand-aligned U1's ring. Writing the auditor was easy; making it
tell the truth took two rewrites, both of the *grouping*, neither of the rules.

**v1 grouped by spatial proximity** (single-link, 4 mm). It reported U1's ring
as three groups with 1.2–1.8 mm "body spread" and U9's new layout as two messy
blobs. Both were wrong: U1's ring is deliberately radial and its groups were
per-EDGE, and U9 was a two-column plus two-row matrix whose every intended line
measured **0.0000 mm**. The blob-clusterer had merged structures that cross a
corner and then reported the merge as sloppiness.

**v2 grouped by collinear run** and got the rows right, then reported four runs
with "MIXED return direction". Three were U1 ring caps on opposite edges; the
fourth was `R_FC, C_FC` (west of U9) sharing a y-coordinate with `C_FA, R_FA`
(east of U9). Their return pads point opposite **because both point outboard** —
that is the rule being obeyed, reported as the rule being broken. Fixed by
splitting runs by side of the hub.

**The pattern.** Both defects were in how parts were collected, not in what was
checked. A grouping choice is a hidden claim about what "belongs together", and
when it is wrong the checker manufactures findings out of correct work. That is
the same failure as observation 100's obstacle sets — the input set decided the
answer — and it lands on the same rule already in the repo: *calibrate a new
rule against work that is RIGHT, not only against the defect that motivated it.*
Here the calibration target existed and was ignored twice, because the parts I
had just placed by construction were the obvious control and I checked the
numbers instead of the grouping.

**Generalises to:** any audit that clusters before it judges. State the grouping
as an assumption and test it against a case you know is correct. If the tool
cannot express "these two banks face opposite ways and that is right", it will
punish the best work on the board.

**Also worth keeping (not a defect, a method).** Iterating the layout was only
affordable because the plan was applied to a *snapshot* rather than the
document (`tryplace.py`). Six collision passes cost nothing, and the loop caught
a spec edit that set `start` where it meant `at` and threw a decap 33 mm across
the board — a mistake that would otherwise have been written, read back and
rolled back. Predicted vs live afterwards: **0.0024 mm at pad level**.

---

## 104. Four bugs in one solver, each of which reported success

Wrote `decappull.py` to pull each decoupling cap to the specific pin its
datasheet names. It shipped a wrong board state four times, and **every one of
those runs printed "OK" for the caps involved.**

1. **Net compatibility as a cost, not a constraint.** The assignment optimiser
   fell back to "any non-GND pad" when a cap had no pad on the target pin's net,
   so it paired a `+3V3` cap with a `+1V1` pin because the geometry was
   convenient. A cap cannot decouple a rail it is not connected to. Infeasible
   is not expensive.
2. **Pending assignees treated as fixed obstacles.** Two caps that must SWAP
   each sit on the other's target, so the permutation deadlocked at 3.24 and
   5.03 mm against a 2.0 target — and reported "closer, still over", which reads
   like a geometry limit rather than a solver defect.
3. **A comment that promised a check nobody wrote.** Fixing (2) by dropping
   pending assignees let two caps land on each other. My own comment said "the
   whole set is re-checked for overlap afterwards regardless" — it was not. Five
   fresh courtyard overlaps, every cap "OK".
4. **Checked ≠ emitted.** The search verified `origin + offset`; the plan wrote
   `snapg(origin + offset)`. For a part whose origin is itself off-grid those
   differ by up to half a 5 mil step — enough for two real 0.03–0.05 mm²
   overlaps out of a run that reported all clear. This is
   [[a-verifier-cannot-see-a-parse-gap]] in a new costume: not a parse gap, a
   *quantisation* gap, but the same shape — a transform applied after the check
   voids the check.

**The through-line.** Every one of the four produced output that looked like
success. (1) and (2) degraded silently into plausible-sounding verdicts; (3) and
(4) reported clean while writing overlaps. None was caught by reading the code
or the report — all four were caught by running an INDEPENDENT geometry check on
the emitted result (`tryplace` + `placescore`) rather than trusting the tool's
own verdict.

**Generalises to:** a solver's self-report is not evidence. Verify the emitted
artifact with a checker that shares no code with the writer. And when writing a
comment that asserts a safety property, either write the check in the same
commit or write the comment as a TODO — a comment claiming a guarantee is worse
than no comment, because the next reader stops looking.

**Also worth keeping:** the offline loop (`tryplace`) is what made four
iterations affordable. Each bug cost one snapshot rewrite instead of a write, a
read-back, a silkscreen pass and a pour rebuild on the live board.

---

## 105. A locked part silently absorbs every plan aimed at it, and the experiment still prints a table

2026-08-24, re-floorplanning stratos2 around the RP2350. The user released the
IMU so U1 could take the board centre, so I searched for a new home for it:
eight candidate positions for `U2` and `U5`, each compiled through `tryplace`
and scored by `placescore`. The run produced a clean comparison table —
different overlap counts, different HPWL, different crossings, a clear winner.

Every row was meaningless. `U2` had not moved in any of them.

`U2` was still `primitiveLock: true` in the snapshot I was iterating from, and
**the lock contract says a solver skips a locked part** — `pcbplace` and
`tryplace` both honour it, deliberately, because that is what protects human
placement. I had unlocked U2 in one branch of the snapshot tree (`g2`) and then
started the search from a different branch (`m1`). The tools did exactly the
right thing. The experiment was void.

What made it invisible: the candidates *did* differ, because `U5` moved. So the
table had spread in it, which is what a working search looks like. The tell was
there and I nearly missed it — `U1 <-> U2  8.794 mm2` and `U2 <-> X1
3.434 mm2` appeared with **identical areas to three decimals in all eight
rows**. An identical number across candidates is not a coincidence; it is the
signature of a variable that never varied.

**Generalises to:** when a search reports a spread, check that the spread comes
from the thing you were varying. Cheapest possible guard, and it would have
caught this immediately: assert that the part you intend to move actually has a
different position in the output than in the input. A skip that is *correct
behaviour* is far more dangerous than a bug, because nothing anywhere reports an
error — no exception, no warning, no failed gate.

Related: [[a-solvers-self-report-is-not-evidence]] — same family, but this one
is worse: there the tool's report was wrong, here every tool was right and the
*question* was malformed.

---

## 106. The floorplanner rotated a sensor whose orientation is a documented interface

Same session. `pcbfloor` arranges solved blocks as rigid bodies and is allowed
to rotate each one 0/90/180/270 to minimise external-net MST. Run on stratos2 it
rotated 13 blocks, including `imu+90`.

`U2` is the BMI088, and `boards/stratos2-avionics/placement-constraints.json`
records — verified against the datasheet figure *and* the gravity table — that
at rot 0 the sensor's +X is board −X, +Y is board −Y, +Z is board +Z. That
mapping is **drawn on the silkscreen as arrows and X/Y letters**, and flight
software consumes it to turn accelerometer counts into an attitude.

Rotating the part invalidates all three at once. Every geometric gate stayed
green: courtyards fine, containment fine, wirelength improved. The rotation is
not a geometry error, so no geometry gate can see it.

The deeper problem was the vocabulary. `placement-intent.json` could say
*keep-apart* (`separations`) and, since the last session, *keep-close*
(`proximities`). It had no way to say **"this part's rotation is an interface,
not a free variable."** So the constraint existed only in a JSON file no solver
reads and in my own memory of having read it.

Fixed by adding an `orientations` rule kind to `placement-intent.json` and to
`placescore`: `{part, rotation, layer, severity}`, checked against the live
rotation mod 360. Verified both ways per the six-check protocol — `ok` on the
board as the user built it (U2 at 0, U3 at 180), `FAIL` on the pcbfloor output
that turned it 90.

**Generalises to:** [[a-keep-apart-gate-cannot-express-the-hot-loop]] again, and
it is now twice in three sessions. Audit what a gate can SAY, not only what it
currently reports. The recurring shape: a constraint gets recorded in prose or
in a data file that nothing executes, the solver is free by default, and the
violation is invisible precisely because it is not a geometric defect. Anything
downstream of the board — silkscreen, firmware, a calibration document — is a
constraint surface that no placement gate will ever discover on its own.

---

## 107. A global re-floorplan is not automatically better than an incrementally-good board

Same session. The board had been placed incrementally over several sessions:
every peripheral block sat next to the connector it serves, because that is how
each was placed. Asked to move the MCU to the centre, I reached for `pcbfloor`
— the tool whose entire job is arranging blocks — and let it re-seed the whole
floorplan with its spectral placement and silhouette packer.

Measured against the board it replaced:

| | before | pcbfloor |
|---|---|---|
| HPWL | 1697 mm | **2055 mm** (+21%) |
| rat's-nest MST | 1646 mm | **1892 mm** (+15%) |
| MST crossings | 304 | **433** (+42%) |
| interpenetrating nets | 336 | **479** (+43%) |

It put the GNSS bias-T 55 mm from the antenna connector it must hug, and
scattered the three PT1000 filter chains across three different corners while
their connectors sat in a row on the east edge. Its own report showed it had
computed the connector affinity — the neighbour weights are printed per block —
and packed against it anyway.

The tool is not broken; it is doing what it says. But its objective is a
*seeded global* one, and it has no memory of *why* each block currently sits
where it does. An incrementally-placed board carries a lot of unstated,
correct structure. A from-scratch packer discards all of it and has to
rediscover it from a weighting that cannot see, for instance, that a bias-T is
useless anywhere but at the antenna.

What worked instead: keep the existing arrangement, move only the one block the
user asked to move, and relocate only the blocks that move displaces — two of
thirty-five. Measured at U1's optimum that is HPWL −5.5%, MST −5.7%,
crossings −4%, versus the packer's +21/+15/+42.

**Generalises to:** the right granularity for a change is the granularity of the
request. Reaching for the global tool because the change is "structural" throws
away every local decision that was already right, and you pay to re-derive the
ones the tool's objective happens to capture — and permanently lose the ones it
does not. Prefer the smallest intervention that satisfies the ask, and make the
global tool prove it beats the incumbent before adopting it.

**Corollary worth keeping:** the hub's best position is NOT the geometric
centre. Sweeping U1's target over the board and scoring each showed a broad
optimum at **(3, 4) mm** — offset toward the east edge, where six of the ten
connectors live. "Put the MCU in the middle" was directionally right and
literally wrong, and the difference was 12 crossings and 96 mm of wirelength.
It cost eleven measurements to find out and would have cost nothing to assume.

---

## 108. The eye found three defects that eleven gates were structurally unable to see

2026-08-24. After a full re-floorplan that passed every gate in the pipeline —
placescore, routability, viaspace, xtalcheck, dsrules, escape budget, decoupling
distance, intent rules, containment, mounting holes, silkscreen — the user
looked at the board and named three problems in one sentence. All three were
real. None was findable by anything then installed.

**1. "C_VSYS overlaps the heat spreader of the AMS1117."** It did:
0.41 mm² of a GND pad sitting on U14's 5.5 × 5.5 mm `BENCH_3V3` **Fill**. A
direct short. Every gate read clean because **every gate in this pipeline
reasons about components** — courtyards, pad extents, keep-outs, outlines — and
none of them knows a copper primitive exists. And a Fill is not a Pour: a pour
clears around foreign copper automatically, a Fill has **no auto-clearance**,
which is exactly why a heat spreader has to be one. I had introduced the short
myself, earlier the same session, while fixing an off-board part.

**2. "C_FLS appears randomly placed."** It was 4.24 mm from the flash pin it
decouples, parked 7 mm north of U6. It had been that way before the refloorplan
too, and the rigid block move faithfully carried the defect along — the block
was verified as *internally unchanged*, which is not the same as *correct*.

**3. "We need 1–1.5× the wire diameter around each IC for escapes."** A real,
standard rule with no gate. Three tools sat next to the question: placescore
judges courtyards (an assembly keep-out, which a trace may legally sit inside),
routability judges the **aggregate** open perimeter (a part passes at 64% open
with one pin walled in), viaspace judges a **pair** and asks about vias. Nobody
asked "how much room does *this IC's* ring leave, in traces".

**Then writing the fixes reproduced the same class of error twice.** A search
for a legal home for C_VSYS returned a spot **past the board edge** (no outline
in its obstacle set), then a spot **on the fill** (no fills). Both printed a
confident "best position". The obstacle set for this board is four classes —
courtyards, mounting-hole keep-outs, copper fills, outline — and every omission
fails silently, because a search cannot report a constraint it was never given.

**And the new gate needed the old gate's lesson.** `escapecheck`'s first run
called three U1 sectors SEALED: `L_VREG` at 0.211 mm, `C_VIN` at 0.480,
`C_IO4` at 0.486. All three are *required* — L_VREG is that close because
BUCK-SWITCH-NODE demands it. A gap to a part that **shares a net** is a hug, not
a seal. `viaspace` already encodes exactly this as its demand qualifier, and I
wrote the new tool without it and had to rediscover it from a false positive.

**What generalises.**

* **Gate coverage is a claim about the world model, not about the checks.**
  Eleven green gates meant "no component overlaps another component". It never
  meant "the board is right". Enumerate the *object classes* a pipeline can see
  — here it saw components and had never once looked at copper.
* **A rigid move preserves defects as faithfully as it preserves work.** Verifying
  that a block's internal geometry is byte-identical proves nothing about
  whether that geometry was ever good.
* **A new gate should be written against the existing gates' hard-won
  qualifiers.** The same/foreign-net distinction cost `viaspace` a rewrite once
  already; not carrying it forward cost a false alarm on the most carefully
  placed part on the board.
* **When a user names a defect, measure it before agreeing or disagreeing.** Two
  of the three were exactly as described; the third ("1–1.5× clearance") turned
  out to already hold at the 1× floor everywhere — which is only worth knowing
  because it was measured rather than assumed in either direction.

---

## 2026-08-27 — the manual list was the work list, and nothing was working it

**stratos2-avionics rev B.** The user asked a plain question — *"you are
confident about your schematic, right? that it will work?"* — and the honest
answer was no, because the thing standing between "every gate is green" and
"this will work" had never been looked at.

`circuitcheck.py` is a **blocking** gate in stage G. It had been reporting, for
weeks:

```
VERDICT: 0 error(s), 0 warning(s), 15 manual check(s) listed.
```

Exit 0. Gate green. Stage G passable. And the fifteen rows were unworked.
Working them took one session and found a real defect: MAX-M10S `TIMEPULSE` is
**the same pin as `SAFEBOOT_N`**, and the RP2350 GPIO on the other end of that
net comes out of reset **pulled low**. Against the module's internal pull-up at
its 72 kΩ maximum, the divider lands at **1.12 V — inside the undefined band**
(V_IL 0.63 / V_IH 2.24). Typical silicon boots; the datasheet-legal corner does
not promise to. The failure mode is a GNSS that comes up in a firmware-recovery
mode and never gets a fix — silent, board-to-board variable, unrecoverable once
a balloon payload is up. One 10 kΩ resistor moves every corner to ≥ 2.66 V.

**The false alarms outnumbered the real finding — three to one.** A CPL/BOM
mismatch that `mfgexport.py` already reconciles, deliberately, with the JLCPCB
rejection message named in a comment. "Missing CAN jumpers" that were a
**five-day-stale mirror**. "No SW nets on the PCB" produced by reading
`component.pads`, which is always empty. Each was reported with confidence
before being checked properly, and each had to be retracted.

**What generalises.**

* **A green exit code on a gate that prints a to-do list is not a pass.** The
  gate was not wrong — it says `manual` precisely because no automated check
  can close those rows. What was missing was anything that *forced the list to
  be read*. Any gate whose output includes work items needs its verdict stated
  as "N open", not as an exit code.
* **The MCU's power-up pin state is a circuit element.** Not a software detail:
  a resistor to ground on every net the MCU touches, present before any code
  runs, and it belongs in the divider you compute for every strap. Three
  classes had to combine before this defect was visible — shared-function pin,
  reset-state pull, corner arithmetic — and any one alone reads as fine.
* **Evaluate straps at the spec corners, never at typ.** A typical-value check
  passes and ships an intermittent. And the undefined band between V_IL and
  V_IH is a *failure*, not a pass.
* **Before calling raw tool output a defect, read the repo's own repair layer.**
  Extends `evaluate-a-tool-by-reading-its-repair-layer`: the workaround code is
  the precise statement of both what the problem is *and* whether you still
  have it. I had the answer in the repository and reported the bug anyway.
* **Check a mirror's timestamp before diffing it.** `live.json` only advances
  when `schwatch` runs; diffing a stale one invents defects in both directions.
  When the question is about the live document, read the live document.
* **A null return is a failed call, never a clean comparison.**
  `netlistComparison` returned `null` in both documented argument forms; the
  decisive check was one sharing no code with it (schematic PADS netlist vs the
  PCB pad-net map: 91 nets, 0 differences).
* **A reviewer who cannot tell a deliberate choice from an accident will "fix"
  the board.** Twelve of thirteen checks passed, several *because* of a
  decision that reads as arbitrary without the datasheet — the ADS1115 strapped
  to VDD purely to clear the TMP117's 0x48, both PS pins at GND, `R_RS` = 0 Ω.
  Passing checks deserve their citation as much as failing ones do.

Annealed into `knowledge/schematic-functional-review.md` (the seven check
classes no gate covers, the evidence contract, the traps), the stage-G trap
list in `boardstate.py`, and the CLAUDE.md knowledge table.

### 2026-08-27, later — "and firmware behaviour too", plus a coverage hole

The user extended the directive: verify datasheet requirements **for boot-up,
start-up and firmware behaviour**, for every component, **during initial design
as well as review**. Acting on it immediately found something the whole
pipeline had missed.

**The first check is coverage, and coverage had never been checked.** You
cannot verify a datasheet requirement for a part whose datasheet you do not
have. Enumerating every active part (`U* X* Q* D* SW* LED* BT*`) against the
board's `datasheets/` index found **eight with no entry at all — the QSPI boot
flash, the crystal, the LDO, both buttons, two diodes and the USB ESD array.**
The most boot-critical component on the board, the flash the RP2350 boots from,
had never been read. `dsdb.py build` fetched all eight in one run; they had
simply never been requested, and **no gate compares what dsdb built against
what the schematic contains** — the tool reports its own successes.

**What the new check class caught.** The W25Q32JV has `/WP` and `/HOLD` wired as
IO2/IO3 for quad mode, but *"When QE=0 (factory default), the pin is /HOLD"*,
and QE is **non-volatile**. So the part ships in a mode the copper does not
match. It is safe here only because *"the RP2350 bootrom performs a simple
best-effort XIP setup during flash scanning"* (rp2350.md:19497) — it boots
single-lane. Setting QE is a **firmware** step for quad-speed XIP, not a boot
requirement. The identical copper on a host without that bootrom never boots.

**What generalises.**

* **A part's mode can live in non-volatile config, not in copper.** Reviewing
  the schematic can never reveal it; only the datasheet's factory-default
  column can. Add it to the per-part questions: *is there a non-volatile
  setting the board's wiring assumes?*
* **Placement rules ask where a part goes; nobody was asking what it needs to
  come alive.** Both are datasheet questions, and only the first had tooling
  (`component-layout-rules.json`, `dsrules.py`). The second now has §2.7a.
* **A build tool reporting success is not coverage.** `dsdb.py build` prints
  what it fetched; nothing ever compared that set against the board's active
  parts. Any "did we do this for everything?" question needs a checker that
  starts from the *requirement* list, not the *completed* list.

Annealed as §2.7a of `knowledge/schematic-functional-review.md` (the five
per-part boot questions B1-B5, with coverage as the precondition), the CLAUDE.md
row, and memory `verify-the-boot-startup-firmware-contract-too`. Still open: a
real coverage gate that fails when an active part has no datasheet entry.

### Observation 62: Bringing up a SECOND board — four gaps that only appear when the pipeline is not being re-run on an existing board

**Date:** 2026-08-19
**Session context:** stratos2-comms first draw, from a plan-only scaffold to a verified sheet
**Skill:** schematic-generation / easyeda-api
**Type:** open-source
**Phase/Area:** new-board bring-up

**Issue:** Every step of the plan->sheet pipeline is documented and works, but four of them had only ever run against a board that already existed, so they silently assumed prior state. (1) `pinmap.json` had NO generator — avionics' was made ad hoc, so a name-ref plan on a new board was simply unbuildable; and cache entries written before pin-name capture carry `pinnames: {}`, which degrades to `name == number` and reports the baffling "have: 1=1, 2=2" instead of naming the real cause. (2) `dmt_Project.createProject` returns `undefined` in local-projects mode for every argument combination, including a directory that IS scanned; the UI route works, but its New Project path field is `readOnly` (native picker only), so the project is created in whatever directory the CURRENT project lives in — it landed in the avionics repo, untracked and NOT gitignored. (3) A fresh project already contains Board1; `createSchematic`+`createPcb`+`createBoard` makes a SECOND one, and after deleting the duplicate the ACTIVE document silently remained the deleted board's orphaned page — `edacheck`'s board-identity check caught it before anything destructive ran. (4) The JLC assembly mirror and the EasyEDA library are different catalogues in BOTH directions: the two consigned modules are absent from the mirror but present in the library (C7279189, C124276), while C3015765 is present in the mirror with no library device.

**Suggested improvement:** Applied: `.claude/scripts/pinmap.py` (cache -> pinmap, no bridge), stale entries re-measured. Candidates: `pinmap.py` should refuse to emit an entry whose `pinnames` is empty rather than emitting number==name; a `newboard.py` could script project->board->page->board.json in one gated command, asserting exactly one board and that the active page belongs to it; `schplan --live` should resolve against `lib_Device.getByLcscIds` in ONE batched call (28 sequential lookups exceeded 2 minutes; one array call is instant) and report library-vs-mirror gaps as a distinct class from "no such part".

**Principle:** A pipeline validated only by re-running it on an existing board has never been tested against the state it assumes. The second instance is where "already there" turns into "silently wrong" — and the failures surface as confusing data (number==name, a stale active tab, a part that exists in one catalogue), not as errors.
### Observation 63: `edaConnected:false` has two causes and the process count separates them in one command

**Date:** 2026-08-19
**Session context:** gateway dropped mid-draw during the 59-part comms generate
**Skill:** easyeda-api
**Type:** open-source
**Phase/Area:** live-session orchestration

**Issue:** schgen finished the draw, designators and DNP enforcement, then died at the final `zoomToAllPrimitives` because the gateway's socket dropped — so `baseline.json` was never written even though the sheet was complete (`--repair` later reported 0 designators and 0 labels needing work, confirming only the last call was lost). I restarted EasyEDA; the `Stop-Process`/`Start-Process` pair raced and left **zero** processes running, and I then spent several minutes polling for a reconnect from an app that did not exist. The health endpoint said `edaConnected:false, edaWindowCount:0` — identical to "app running, extension not connected", which is what I assumed. The distinguishing evidence was one `Get-Process` call away the whole time.

**Suggested improvement:** `edacheck` should report the easyeda-pro process count alongside the gateway check, so "not running" and "running but disconnected" are never the same line — they have completely different fixes (relaunch vs. reconnect/re-tick the permission). A restart helper should verify the process is up after launch rather than assuming `Start-Process` succeeded. Worth noting the work was never at risk: the `.eprj2` had already grown 372 KB -> 1.18 MB, so the draw was on disk before the disconnect.

**Principle:** When a status field has more than one cause, diagnose by the evidence that DISCRIMINATES between them, not by the most familiar cause. And after killing a process to restart it, prove it came back before interpreting anything downstream.
### Observation 64: Two classifier defects that made a correct board look wrong — and why the second hid behind the first

**Date:** 2026-08-20
**Session context:** stratos2-pdb netlist authoring; circuitcheck reported 3 errors on a board that was right
**Skill:** circuit-support-rules / circuitcheck
**Type:** open-source
**Phase/Area:** design-intent verification

**Issue:** `circuitcheck` classifies parts from the LCSC **subcategory**, and two subcategories are not component classes at all. (1) The TPS25942 eFuse is filed under **"Battery Management ICs"**, so all three PDB eFuses classified as `BAT`; `PWR-COIN-NOCHARGE` then read each one's 10 mOhm current-sense shunt as a charging resistor into a coin cell the board does not have — three confident ERRORs on correct work. (2) C138687, a plain 10 uF 1210 MLCC, is filed under **"Global Sourcing Parts"** — a *sourcing bucket* — so it fell through every subcategory branch to the `IC` catch-all with `value=None`, silently removing three 10 uF caps from the bulk check and raising "VBAT: no bulk cap >=4.7uF" on a rail carrying 30 uF. Its DESCRIPTION says "Multilayer Ceramic Capacitors MLCC" outright. Fixing (1) also exposed a latent trap: there were **two identical `elif "battery" in s` branches**, and the second was not dead code — guarding the first just dropped the part through to the unguarded one, so the fix appeared to do nothing until the duplicate was removed.

**Suggested improvement:** Applied — guard the BAT branch on management/charger/gauge/monitor/protection/IC tokens, delete the duplicate branch, and fall back to the description when the subcategory is a bucket ("sourcing", "uncategor", empty). Candidate: classify() should prefer the description generally and use subcategory only to disambiguate, since the description is written about the part and the subcategory is written about where to buy it. A regression fixture of (lcsc, expected cls) across the four boards would have caught both.

**Principle:** A vendor taxonomy describes commerce, not electronics — "Battery Management IC" and "Global Sourcing Parts" are answers to *where does this sit in the catalogue*, not *what is it*. Classify from the field that describes the part. And when a guard appears to have no effect, check for a second unguarded branch downstream before concluding the guard is wrong.
### Observation 65: Symbol native orientation is per-package and must be found empirically, not reasoned from the rule text

**Date:** 2026-08-20
**Session context:** driving schreview 71 -> 36 on stratos2-pdb after doing the same 18 -> 8 on stratos2-comms
**Skill:** schematic-generation / schreview
**Type:** open-source
**Phase/Area:** offline schematic review

**Issue:** `DECOUPLER-ON-ITS-SIDE` names its own remedy — "drop the `rot` — this symbol is natively vertical; 90 lays it down". That text is correct for the PDB's 1210/1206 bulk caps and **exactly wrong** for the comms board's 0402s, where 90 is what stands them up. On comms the fix was rot 90 (and 270 for one part in a central-ic below-row); on the PDB the same rule on the same class of part needed rot 180 — 90 left them horizontal, 0 made them vertical but inverted (rail below, ground above, which scored *worse*: 71 -> 95), 180 was right. Four rotations, three distinct outcomes, and the only reliable way through was to apply, recompile, re-score, and read.

**Suggested improvement:** The metrics cache already knows each symbol's pin geometry, so `schlayout` could derive the rotation that puts a 2-pin part's rail pin uppermost instead of applying a template default and leaving the author to discover it. Failing that, `schreview` should print the rotation it computed as correct rather than a generic hint — it has the pin coordinates to do so. Until then, treat the hint as "this part is mis-oriented", never as "apply 90".

**Principle:** A remedy embedded in a lint message is a hypothesis about the common case, not a fact about this instance. When the fix is a discrete parameter with few values, sweeping it and re-scoring is faster and more reliable than reasoning about the convention — and the score is the arbiter.
