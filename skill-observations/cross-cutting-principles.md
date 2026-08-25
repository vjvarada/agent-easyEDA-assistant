# Cross-Cutting Principles

Principles that apply to all skills. This file is read as a mandatory
checklist during any skill creation or regeneration.

Ordered roughly by when they bite: what you conclude from a search, what you
conclude from a failure, what you treat as identity, what you claim as verified,
and what you assume is running.

---

## Active Principles

### P1 — A negative search result is evidence about the search

A keyword query that returns nothing has told you about your keywords. Before
reporting absence as a fact about the corpus, establish that you and the source
share a vocabulary — check the table of contents, the headings, the index.

The failure mode is reporting a *bounded* query as an *unbounded* fact:
"no captioned application circuit in this datasheet" when the truth was "the
vendor calls it Powering Pico 2, not Typical Application". (Observation 32.)

Corollary: when a component absorbs its own support circuitry — a module with its
own regulator and crystal — the design question moves rather than disappearing,
usually to the supply and the interfaces. "There's nothing to copy" is a category
error that makes a missing reference feel explained.

### P2 — Localise a failure before designing around it

An error's *class* is a claim about its cause. DNS failure, HTTP 404, and an empty
result mean three different repairs, and only one of them is "stop using this
tool". Read the actual exception, and check the cheap refutation before adopting a
theory — "no network here" is refuted by one `curl`.

When the workaround turns out cheaper or more reliable than the tool, that is the
fix the tool was waiting for: fold it back in rather than keeping it private.
(Observation 31: `datasheet.py`'s LCSC resolver had been pointing at a domain that
no longer exists; the MCP workaround revealed a local SQLite mirror that made the
lookup free, and the tool now uses it.)

### P3 — A locator is not a content identity

Two URLs, paths, or ids that differ may name the same bytes. Any dedup, cache key,
or "already have it" check built on the locator is guessing. Hash the content.

This fails in the worst way: the assumption usually holds on the first sample and
breaks on the second. (Observation 31: series datasheets deduped fine by URL on
one board and pulled the same 7.6 MB file three times on the next, because the
vendor id varies per part code for byte-identical documents.)

### P4 — Evidence must travel with what a reader needs to falsify it

Verification *you* performed is not verification the reader can perform. A
confidence label on an unreproducible artifact converts your diligence into their
trust, which is the opposite of what the label is for.

Before marking anything verified, ask: what would a skeptic need in their hands to
check this, and is it in their hands? For a cited figure that means the source
document, its revision, and the page — in the same place as the figure, not in
your head and not only in the prose. (Observation 33: a folder of "VERIFIED"
reference figures that nobody else could trace to a datasheet.)

Corollary: provenance is designed, not noticed. When part of a set carries it and
part does not, the part that does is an accident of formatting — treat the whole
set as unsourced until the record is explicit and machine-checkable.

### P5 — A flag nothing reads is worse than no flag

A field the schema accepts and no tool consumes reads as handled, so nobody looks
again. Either implement it end to end or reject it at the door; in between is the
dangerous state.

Assert the round trip, not the intent: check that the declaration survives into
whatever actually drives the output. (Observation 33 / `schcheck.py`: `plan.json`
accepted `dnp` on four parts, `ir.json` carried it on none, and the CAN split
terminator a designer had marked do-not-populate would have been fabricated onto
a mid-stack bus.)

### P6 — Read the system before extending it

Before adding a field, check whether one already exists; before importing a value,
check whether the object already carries it. Systems that look like they need
extending often need reading. (Observation 34: every EasyEDA component already had
an empty `Datasheet` attribute and its own `Supplier Part` LCSC code — the API has
no `create`, so assuming a create-then-fill shape would have read as "the property
is unwritable".)

Corollary, and the sharper half: **when a change does not show up in your differ,
ask what else is blind to it.** Invisibility to the tracker usually means
invisibility to the regenerator, and that is where work disappears without a
single error. The 89 datasheet links do not register as edits — and would be
silently wiped by the next regenerate.

### P7 — A long-lived process is a snapshot of the code that started it

A server, watcher, or daemon does not pick up a `git pull`. When behaviour
contradicts the source you just read, verify *what is running* before debugging
what is written — a response missing fields the current code emits is the tell.
Corollary: never delete or rebuild a directory a running process is watching.
(Verified 2026-08-06: a pre-pull preview server silently served a different
board's schematic, which read as a data bug rather than a stale process.)

### P8 — Shared upstream state turns agreement into a single point of failure

Independent-looking checks that read the same source are not independent
evidence, and their agreement reads as corroboration precisely when it is
worthless. Before treating concurrence as confirmation, ask **what input do
these checks share** — and go find one whose inputs differ.

Two shapes, both verified 2026-08-23:

- **Many readers, one source.** Four placement gates and the preview renderer
  all reported a clearance violation that did not exist, because all five read
  the same wrong bounding box. Nothing disagreed; the false result had already
  been promoted into a design-constraint file as a decision awaiting a human.
  The tie was broken by the user looking at the screen. (Observation 97.)
- **Writer and checker, one parse.** A plan executor silently dropped every
  key it did not recognise, then its read-back verifier reported "all
  placements match the plan" — it compares the world against the dict the
  *parser* built, so a key the parser never saw cannot generate a mismatch.
  This is not a weak check; it is a check of the wrong thing, and a second
  verifier downstream inherits the same blindness. (Observation 101.)

Corollary, and the actionable half: **reject unknown input at the door.**
Where a tool cannot be given an independent oracle, the next best thing is
refusing to proceed on input it does not fully understand. Silence on an
unrecognised key is never a safe default for anything that mutates state.

### P9 — Rejecting a complaint is not a verification

Overruling a check establishes only that *that check* is not the authority
here. It says nothing about the underlying property the check was gesturing
at. The gap is easy to miss because the result *feels* like a resolution:
the warning is gone and the reasoning that removed it was sound.

Verified 2026-08-23: a via-space gate complained that four nets wanted to
thread a crystal group. Refusing it was correct — the band is the MCU's own
decoupling ring, and decoupling outranks crystal proximity. The conclusion
written down was "the placement was already correct". Nothing had ever checked
whether the crystal's own pads could be entered at all; they could not, and the
next autoroute buried the oscillator in a ground plane. (Observations 89, 99.)

So when overruling a gate, write down **what would count as positive evidence**
for the property in question, and go get it. If no check exists, say that
explicitly — an absence of complaints is not a pass, especially when you
silenced the last one yourself.

