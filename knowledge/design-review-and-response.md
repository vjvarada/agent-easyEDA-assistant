# Design reviews: running an adversarial review, and answering an independent one

Read this at stage G when the owner asks "will it work first time?", and whenever an independent
reviewer's findings arrive. Derived from stratos2-comms-v2 (2026-10-05..07): one five-area
adversarial review of rev A2, then three rounds with an independent reviewer (pre-fab handoff,
round 2, the A4 follow-up). The board changed three times; the documents changed more often, and
the reviewer's sharpest findings were about **what we claimed**, not about copper.

Related: knowledge/schematic-functional-review.md (is the circuit correct),
knowledge/board-creation-workflow.md stage G, knowledge/fab-release-and-order.md (the files).

## 1. Running an adversarial review of our own board

**Split by area, run in parallel, keep the reviewers off the live board.** Five reviewers, one area
each: stage-G gates; circuit function; RF and interference; power integrity and thermal; placement,
assembly and DFM. Inputs are the RELEASED artifacts — Gerbers rendered to geometry (`gbr2shp`),
BOM/CPL, `expected.json`, the copper snapshot, datasheets read as rendered figures. Only the gates
reviewer reads the live board, read-only. Reviewing the release rather than the document is what
found the CPL device-name defect and C36's via landing on an isolated Inner2 pad.

**Re-verify every finding against the files before acting on it.** A reviewer's finding is a
hypothesis. Each one that drives a change gets one measurement by the design agent first (the void
width on G1, the Hirose keep-out text and the via coordinates, the copper between L1 and C1, the
silk dot position against the datasheet figure). List those verifications in the review record.

**Record every finding with a disposition**, in one table: `# | area | finding | severity |
disposition`. Severity is Major / Minor / Info, with the qualifier saying whose problem it is
(`Major (documents)`, `Major (firmware)`, `Major (owner decision)`, `Major (emissions, unverified)`).
Disposition is one of: fixed in rev X (with the measured effect), fixed in documents, rule added
(file §), bench test added, accepted (with the number that makes it acceptable), owner decision.
Also keep a "checked and found correct" list — it stops the next reviewer re-raising them.

**Review your own fix batch before calling it done.** An agent's edits are unreviewed changes like
any other. The A3/A4 fixes were followed by `gbrdiff` against the previous release (every copper
change inside the intended windows, "0.002 mm² elsewhere, renderer noise") and the full gate set.

## 2. Answering an independent reviewer

The reviewer is right more often than it feels. Default to **accept, correct, and say what is still
outstanding**; rebut only with a measurement or a quoted source.

**Structure of a response** (`hardware/design/<board>/response-<date>-<topic>.md`):

1. Header: date, to, regarding (the reviewer's title, **the commit and package they reviewed**), and
   the baseline of the response ("Baseline: A4. Any later revision is named explicitly").
2. A summary table: `# | item | disposition | status`. Status is a separate column because
   "accepted" and "done" are different facts.
3. One section per item: the correction (what was wrong in our words), the rule or change now, the
   files touched, and what remains outstanding.
4. A closing statement of scope: nothing in the response asks for fabrication approval (that is the
   owner's), and which checks have been run only by the designer.

**Status vocabulary — say exactly what is established:**

| say | when |
|---|---|
| **implemented** | the change is in copper / files, and measured there |
| **geometric mitigation implemented** | the layout change exists, but the outcome it aims at (desense, radiated emission) is not shown by it |
| **documents corrected** | text changed; nothing built or tested |
| **positive under stated assumptions** | a calculation with named inputs — list them |
| **design / operational restriction pending measurement** | a limit we impose because of a reference design's result, not this board's |
| **retained pending <test>** | a bench / radiated test still owns the question |
| **outstanding** | not done; name who does it |

The words to avoid are "fixed" and "validated" for anything a bench test owns. The reviewer rejected
"Fixed" for 75 stitching vias along an Inner1 slot (the slot remains; receiver desense is B7/B9/T3's
question) and "above +20 dBm its harmonics would exceed the limit" (that was TI's board, AN094
Fig. 4.17, not ours).

**Label the basis of every input to a worst case.** In a margin calculation each input is one of:
**G**uaranteed (datasheet min/max), **T**ypical, **A**ssumption (no published bound), **X**
extrapolation (a guaranteed figure applied outside its stated condition), or an **interpretation** of
an ambiguous table. Put the label beside the value in the script (`nreset_wc.py` does) and in the
response table. Then state the conclusion as conditional on the A/X/interpretation rows, and say what
would confirm them (module revision on receipt, the corner measurement in B11).

**Do not silently replace what the reviewer reviewed.** A correction goes into a new release
(`fabrelease.py supersede`), and the response names both. When a correction is made somewhere other
than where the reviewer asked (A4.1 corrected the exported CPL cell, not the library device), say so
under "deviation from your request" with the reason and the check that proves the result.

**Give links pinned to the commit** (`/blob/<sha>/...`) and push before sending them.

## 3. Rules written for firmware are design artifacts too

A hardware review hands firmware a list of rules (power-up order, pin defaults, CS timing, power
limits). Write each so that firmware **cannot satisfy the words and violate the intent**:

- **Never express a limit as an inequality on a register code unless the code is monotonic in the
  quantity.** CC1101 PATABLE codes are not ordered by output power (AN094 Table 4.6: 0x54 → +20,
  0x55 → +19, 0x57 → +18, 0x36 → +17, 0x28 → +16, 0x27 → +15 dBm). "PATABLE ≤ 0x57" permitted the
  +20 dBm code; "never above 0x54" rejected lower-power ones. The rule became an explicit
  permitted-settings TABLE, in stages (bench bring-up codes; released codes filled from the
  measurement), enforced in firmware by index into a compiled table, unknown index → lowest entry.
- State one rule in one place and point to it from every other document (firmware interface §,
  spec, rf-plan, bench-gate table, release README). Restating it is how "≤ 0x57" survived in four
  files after it was corrected in one (memory one-quantity-stated-twice-always-drifts).
- Mark each rule's status: "firmware not yet written" is a fact the reviewer will otherwise ask for.

## 4. What stays open by design

A response is finished when every item is either done or owned. Keep a short list at the end:
firmware implementation, the bench gates (B-numbers) and radiated tests (T-numbers) that own each
retained claim, confirmations that depend on parts arriving (module revision), independent DRC,
sourcing, and the order itself (the owner's). Do not let "accepted" in the summary table stand in for
any of them.
