<!-- Built from pcb-design-manual.html by build_manual.py. Edit the HTML, then run: python docs/build_manual.py -->

# Design a PCB with the EasyEDA harness

> **Reading this on GitHub?** This page is the full manual. The copy with fill-in prompts and saved checklists is `docs/pcb-design-manual.html` in the harness folder: double-click it to open it in your browser.

A beginner's manual. You describe a circuit board in plain English. An AI agent (Claude Code) draws the circuit, lays out the board in EasyEDA Pro and checks the work. You make the decisions, position the parts that must fit the real world, and place the order.

#### You need

- A Windows PC and a paid Claude account
- Basic electronics: voltage, current, what a resistor and a connector do

#### You do not need

- Experience with PCB software
- Any programming. Copy the prompts from this manual.

The prompts below use `my-board`. **Replace it with your board's name**, in lowercase letters and hyphens, such as `fan-controller`.

## Contents

- [The whole job on one page](#the-whole-job-on-one-page)
- [How the agent works](#how-the-agent-works)
- [Set up, once](#set-up-once)
- [Start each session](#start-each-session)
- [The ten steps](#the-ten-steps)
  - [1. Requirements](#1-requirements)
  - [2. Parts and stock](#2-parts-and-stock)
  - [3. Schematic](#3-schematic)
  - [4. Floor plan](#4-floor-plan)
  - [5. Adjust the circuit to fit](#5-adjust-the-circuit-to-fit)
  - [6. Wiring rules](#6-wiring-rules)
  - [7. Connect the parts](#7-connect-the-parts)
  - [8. Ground copper](#8-ground-copper)
  - [9. Final review](#9-final-review)
  - [10. Label and order](#10-label-and-order)
- [When the boards arrive](#when-the-boards-arrive)
- [When to get an engineer](#when-to-get-an-engineer)
- [Useful things to say](#useful-things-to-say)
- [When something goes wrong](#when-something-goes-wrong)
- [Where things are saved](#where-things-are-saved)
- [Words you will meet](#words-you-will-meet)

## The whole job on one page

Ten steps take a board from an idea to an order. The loops are normal: a missing part, a better pin or a wire that will not fit sends you back a step.

![The ten steps, with the loops that send you back](images/ten-steps.svg)

| Step | You | The agent | You end up with |
| --- | --- | --- | --- |
| **1 Requirements** | Answer questions and decide | Interviews you, spots contradictions | A written spec |
| **2 Parts and stock** | Approve the parts and swaps | Picks parts, checks stock, finds substitutes | A parts list you can buy |
| **3 Schematic** | Check the preview | Draws the circuit and tests it | The circuit drawing |
| **4 Floor plan** | Place and lock connectors, then fine-tune | Arranges everything else around them | Every part in position |
| **5 Adjust the circuit** | Approve each change | Suggests changes that shorten wires | A circuit that suits the layout |
| **6 Wiring rules** | Nothing | Sets wire widths and the wiring order | Rules loaded in EasyEDA |
| **7 Connect the parts** | Wire the critical connections, run the autorouter | Briefs you, checks, finishes the rest | Every connection made |
| **8 Ground copper** | Nothing | Fills the spare space with ground | A quieter, cooler board |
| **9 Final review** | Accept or fix each finding | Runs every check and reports | No open problems |
| **10 Label and order** | Check the files, place the order | Exports the files, checks the order form | Boards on the way |

**Parts come before the schematic.** The agent draws the schematic from real, buyable parts. If a part turns out to be unavailable after the layout, its replacement can have a different shape, and you redo the layout.

## How the agent works

#### Ask in plain English

You never have to learn a command. EasyEDA's menu names change between versions, so if you cannot find one from this manual, ask the agent where it is. Inside the harness, steps 3 to 10 are called stages A to H. Each step below shows its letter, so you can follow along when the agent says "stage B".

#### It stops for your decisions

Some steps contain a *handoff*: something only you can do, such as placing a connector. The agent should wait until you say it is done. If it says you approved something you did not, tell it no.

#### A passed check is not a finished board

The automatic checks catch broken rules. They do not catch poor judgement, and some print a to-do list and still report success. Look at the board yourself, and keep asking: **"What did you not check?"**

#### It cannot spend your money

The harness blocks the agent from placing orders, from changing shared part libraries and from deleting project history. If you see a message that `plan-guard` stopped something, it is working as intended. Ask the agent what it was trying to do.

## Set up, once

If you get stuck on any item, paste the error into Claude Code and ask it to help.

1. **Install the programs**

   - **VS Code** with the **Claude Code** extension
   - **Git**, **Node.js** 20.17 or newer, **Python** 3.11 or newer, and **uv** (it runs the parts search)
   - **EasyEDA Pro**, the desktop app. The browser version will not work with the agent.

   > **Ask which EasyEDA Pro version to install** before you download it. Whoever gave you the harness will know. It was proven on version 3.2.149. On 4.1.128 it can read a board, but drawing and placing parts was untested on 10 December 2026.

2. **Get the harness**

   The repository is private, so first ask its owner for access. Then open a terminal and run:

   `git clone https://github.com/vjvarada/agent-easyEDA-assistant.git`

3. **Open it**

   In VS Code, choose **File → Open Folder** and pick the harness folder. Say yes when asked to trust it. The first time, it installs what it needs. The live panel opens by itself; if not, go to `http://localhost:3838`.

   Start Claude Code. It asks about two add-ons: **approve** `jlcpcb-parts` (the parts search, whose database is about 2 GB) and **decline** `extension-dev-mcp-tools`, which you do not need.

4. **Add the EasyEDA skill and the bridge**

   **Say:**

   ```text
   Install the easyeda-api skill from https://github.com/easyeda/easyeda-api-skill into
   ~/.claude/skills/easyeda-api, install its dependencies, and start its bridge server.
   Then build this harness's EasyEDA extension and tell me where the .eext file is.
   ```

5. **Prepare EasyEDA Pro**

   - Open its settings (the gear icon) and set the operating mode to **half-offline**. Your projects then stay on your PC and you still get the full online parts library.
   - Open **Extensions Manager** and import the `.eext` file.
   - In that extension's **Config**, tick both **Allow interactive with external** and **Show at header menu**.
   - In the top menu, choose **Agent Assistant → Connect Bridge**.

   On EasyEDA 4.1, the extension that has been seen to connect is [run-api-gateway](https://jlc-ext.com/item/oshwhub/run-api-gateway). Install it instead if Agent Assistant will not load. Its menu is API Gateway → Reconnect.

6. **Test it**

   Open any project in EasyEDA, then:

   **Say:**

   ```text
   Run the full EasyEDA connection check and tell me in plain words whether anything is
   wrong and how to fix it.
   ```

## Start each session

1. Open your project in EasyEDA Pro. Keep **one** EasyEDA window, and keep it visible. If other windows cover it, the agent's commands can freeze.
2. Open the harness folder in VS Code. Run **one** Claude session at a time. Two would overwrite each other's work.
3. Ask where you are:

**Say:**

```text
Start the EasyEDA bridge if it is not running, and check that it is connected to the
right board. Then tell me which step my-board is at and whose turn it is.
```

When you finish, press <kbd>Ctrl</kbd>+<kbd>S</kbd> in EasyEDA and say **"Save a checkpoint and commit my board's files."**

## The ten steps

Each step shows who does what, the words to use, and how you know you are finished.

### 1. Requirements

*Before stage A*

Write down what the board must do before anyone picks a part.

1. **Agent:** Interviews you, one question at a time.
2. **You:** Answer. "I don't know" is a good answer: it becomes an open question instead of a hidden guess.
3. **Agent:** Writes the spec, and lists any requirements that contradict each other.
4. **You:** Read it and settle the contradictions.

**Say:**

```text
I want to design a new board called my-board. It should [describe what it does].
Before designing anything, interview me one question at a time about power, what
plugs into it, size and mounting, where it will be used, how many I need and the
budget, and how we will know it works. Then write boards/my-board/spec.md with my
decisions, the open questions, and any requirements that contradict each other.
```

#### Think about these first

| Question | Example: the fan controller that comes with the harness |
| --- | --- |
| **What does it do?** | Drives a 150 W, three-phase fan motor |
| **What powers it?** | A 12 V car supply that can swing from 9 to 16 V |
| **What plugs into it?** | 2-pin power, 3-pin motor and 4-pin signal connectors |
| **Is any part already chosen?** | Yes: the Allegro A89307 motor chip |
| **What size, and how is it mounted?** | Not decided yet. Needed before step 4. |
| **What must it survive?** | Voltage spikes from a car's electrical system |

> [!NOTE]
> **Why this step pays.** On that fan controller, the agent found that the 10 V control signal we asked for would destroy a pin rated for 6 V. Fixing it here took a paragraph. Fixing it after ordering takes a new batch of boards.

**Finished when**

- [ ] Every connector and power source is named in `spec.md`
- [ ] No two requirements contradict each other
- [ ] Each open question says which step it must be answered before

### 2. Parts and stock

*Before stage A*

Choose parts you can buy today. Doing it now is cheap, because nothing has been drawn.

1. **Agent:** Picks a part for each job and finds its LCSC number, the code JLCPCB uses to order it.
2. **Agent:** Checks live stock and proposes a substitute for anything missing or low.
3. **Agent:** Downloads the datasheets. Later steps check the board against them.
4. **You:** Approve the list and each substitute.

**Say:**

```text
Choose the parts for my-board. Prefer JLCPCB Basic parts. Check live JLCPCB stock
for 5 boards plus spares; do not rely on the local parts database. Save the list as
boards/my-board/bom.csv with the stock and today's date, and download every
datasheet. Show me anything out of stock, running low or unusual, with a substitute
for each.
```

#### When a part is not available

| What you find | What to do |
| --- | --- |
| **A resistor or capacitor is out of stock** | Use another brand with the same value, size, tolerance and voltage rating. This is safe. |
| **A chip is out, but a pin-for-pin match exists** | Ask the agent to compare the two datasheets line by line. Approve it only if every number you rely on still holds. |
| **The only alternative has a different shape or pins** | That is a redesign. Choose it now, while it costs nothing. |
| **There is no alternative** | Pre-order it through JLCPCB, or buy it yourself and send it to them. |

**Basic and Extended:** JLCPCB keeps Basic parts loaded on its machines. Each different Extended part adds a setup fee.

> [!NOTE]
> **Why "live" stock.** On one real board, 3 of 49 part types had no stock on the day we checked. A six-week-old local list still showed three million of one of them. You check again in step 10, on the day you order.

**Finished when**

- [ ] Every line has an LCSC number, or says that you will supply it
- [ ] Stock covers your quantity plus spares
- [ ] You approved each substitute
- [ ] Every chip has a datasheet in the board's folder

### 3. Schematic

*Stage A*

The schematic is the circuit drawing: which pin connects to which. It says nothing yet about where parts sit.

1. **You:** In EasyEDA, create a project with an empty schematic and an empty PCB. Leave the schematic open.
2. **Agent:** Plans the circuit in blocks and shows you a preview.
3. **You:** Check the preview and approve it.
4. **Agent:** Draws it in EasyEDA, proves that the drawing matches the plan, and checks each interface for missing support parts.

**Say:**

```text
Set up my-board in the harness and plan the schematic from its spec and parts list.
Show me the preview before you draw anything in EasyEDA.
```

![Part of a schematic preview: four dashed boxes labelled Soft-start gate network, Bus protection, A89307 controller and A89307 decoupling, each holding a few parts joined by green wires](images/schematic-preview.png)

*Part of the fan controller's preview. Each dashed box is one block with one job. Yours opens at `http://localhost:3737/plan?board=my-board`.*

#### What to look for in the preview

- Every connector in your spec is there, and its pins match what plugs in.
- Power comes in, passes through protection, and reaches every block.
- You can say what each block is for. If you cannot, ask: **"Walk me through this block. Which datasheet page is it based on?"**

**Then say:**

```text
The preview is right. Draw it in EasyEDA and run the stage A checks. Then list every
manual check that is still open, and what each chip does at power-up before any
software runs.
```

> [!WARNING]
> **Drawing wipes the sheet.** If you have edited the schematic by hand in EasyEDA, first say: "I edited the schematic myself. Absorb my changes before you draw anything."

**Finished when**

- [ ] You approved the preview and the drawing is in EasyEDA
- [ ] The stage A checks pass
- [ ] Every manual check is closed with a datasheet reference or a reason
- [ ] Someone experienced has looked at it, if your board is on [this list](#when-to-get-an-engineer)

### 4. Floor plan

*Stage B*

Decide where every part sits. You go first, because only you know where the cables, screws and case are.

1. **Agent:** Recommends how many layers, and draws the board outline and mounting holes.
2. **You:** Choose JLCPCB's rules in EasyEDA: **Design → Design Rules → Rule Configuration**, then the preset for your number of layers.
3. **You:** Bring the parts onto the board. Open the PCB tab and choose **Design → Import Changes from Schematic** (some versions call it **Update PCB**), then apply.
4. **Agent:** Groups the parts by block beside the empty board.
5. **You:** Drag into place everything that must fit the real world: connectors, buttons, lights, card slots, antennas. **Lock each one.**
6. **Agent:** Sets the wire widths, since thick wires need room, then arranges the other parts around yours.
7. **You:** Fine-tune by hand and lock anything you care about.
8. **Agent:** Measures again and reports what will be hard to connect.

**Say first:**

```text
Start the floor plan for my-board. Recommend how many layers it needs and why. Then
draw the outline and mounting holes from the spec.
```

**When you have brought the parts over, say:**

```text
The parts are on the PCB. Group them by block outside the outline, and leave the
board itself empty for me.
```

**When your parts are locked, say:**

```text
I have placed and locked the fixed parts. Settle the wire widths, then place
everything else around them. Do not move anything locked. Show me the result.
```

**After fine-tuning, say:**

```text
I have finished adjusting the placement. Check it again, and tell me in plain words
what overlaps, what is too far from the part it serves, and what will be hard to
connect.
```

**Finished when**

- [ ] Every connector faces the right edge and its plug has room
- [ ] Nothing overlaps, and everything that should be inside the outline is
- [ ] You told the agent you are happy with it

### 5. Adjust the circuit to fit

*Stage C*

Now that parts have positions, some wires are long only because the circuit uses an awkward pin. Many chips let you choose another one. This step is easy to skip and often saves hours in step 7.

1. **Agent:** Proposes pin changes, each with the millimetres of wire it saves.
2. **You:** Approve or refuse each one. Refusing them all is fine: on one board a full reshuffle would have saved only 9 % and was rejected.
3. **Agent:** Updates the schematic and the board together, and repeats the stage A checks.

**Say:**

```text
Now that my-board is placed, which pin changes would make it easier to connect? For
each, give me the saving in millimetres, and confirm the chip allows it. Do not
change anything until I approve.
```

> [!WARNING]
> **Do not import from the schematic again yourself.** Once parts are placed, Import Changes (or Update PCB) can throw every unlocked part off the board and undo your locks. If the circuit has to change, tell the agent what you want, and let it save a checkpoint first.

**Finished when**

- [ ] You accepted or refused every proposal
- [ ] The agent confirms the schematic and the board still match

### 6. Wiring rules

*Stage D*

The agent works alone here. It loads the final wire widths and spacing into EasyEDA, and ranks every connection from most to least critical. Step 7 follows that order.

**Say:**

```text
Set and verify the wiring rules for my-board, then write the routing order. Show me
the five most critical connections and why they matter.
```

**Finished when**

- [ ] The stage D checks pass
- [ ] The routing order lists every connection

### 7. Connect the parts

*Stage E*

Draw the copper wires, called traces. The order matters: the first wire takes the best path, and the last gets what is left.

1. **You:** Wire the critical connections by hand, exactly the ones the agent names. **Lock them.**
2. **Agent:** Lays the power copper, as wide areas instead of thin wires, and proves each supply reaches every part.
3. **Agent:** Saves a checkpoint and tells you the autorouter settings for the next group of wires.
4. **You:** Run EasyEDA's autorouter (**Route → Auto Routing**) with those settings. Repeat for each group.
5. **Agent:** Finishes what the autorouter could not, then checks everything.

**Say first:**

```text
Which connections on my-board should I route by hand, in what order, and what should
each one look like?
```

**When those are locked, say:**

```text
The critical connections are routed and locked. Check them, do the power copper, and
save a checkpoint. Then brief me for the autorouter, one group at a time.
```

**At the end, say:**

```text
Finish the connections the autorouter missed. Then run the stage E checks and tell
me what is still unconnected.
```

#### Two autorouter settings that protect your work

Check both **every time**, because the window resets itself when it opens.

| Setting | Choose | If you forget |
| --- | --- | --- |
| **Routing Nets** | **Selected Nets** | It can re-route the wires you drew by hand |
| **Existing tracks/vias** | **Keep** | It can delete them |

> [!WARNING]
> **Get help with hand-routing** if the agent names an antenna, a crystal, USB, or a switching power supply. Their shape matters as much as the connection, and the checks cannot see a poor shape.

**Finished when**

- [ ] Nothing is left unconnected
- [ ] EasyEDA's design rule check (DRC) shows 0 errors
- [ ] The power checks pass

### 8. Ground copper

*Stage F*

The agent fills the empty space on every layer with copper joined to ground, then ties the layers together with small plated holes. This cuts electrical noise and carries heat away. It comes after all the wiring, because moving a wire undoes it.

**Say:**

```text
All the wiring on my-board is final. Do the ground copper and the stitching vias.
Then check that nothing is shorted, cut off or left floating, and that the power
copper is still good.
```

**Finished when**

- [ ] The stage F checks pass
- [ ] DRC still shows 0 errors

### 9. Final review

*Stage G*

Never skip this. DRC proves that no spacing rule is broken. It does not know whether the circuit works.

1. **Agent:** Runs every check, then has a second, independent agent repeat them.
2. **Agent:** Reports each finding: how serious it is, and whether it blocks manufacturing.
3. **You:** Decide on each: fix it, or accept it with a written reason.

**Say:**

```text
Run the final review of my-board, then have the board-verifier agent check it
independently. For each finding tell me in plain words what it is, whether it could
spoil manufacturing, whether it could stop the board working, and what you
recommend.
```

**Then say:**

```text
List every manual check and how each one was closed. What did you not check? Will
this board work the first time, and what worries you most?
```

#### What the checks look for

| Check | The mistake it catches |
| --- | --- |
| **Circuit completeness** | A chip missing a support part it needs |
| **Schematic against board** | The board is wired differently from the drawing |
| **Unused pins** | A pin left loose that should be connected |
| **Design rules (DRC)** | Copper too thin or too close to manufacture |
| **Datasheet rules** | A part placed against its maker's instructions |
| **Connection and power copper** | A supply that is cut off, or too thin for its current |
| **Every way to power it** | Works on the main supply but not on USB |
| **Power-up behaviour** | A motor or heater that turns on before the software starts |

**Finished when**

- [ ] No finding that blocks manufacturing is open
- [ ] Every accepted finding has a written reason
- [ ] DRC shows 0 errors
- [ ] If this is your first board, an experienced person has reviewed it

### 10. Label and order

*Stage H*

1. **Agent:** Tidies the printed part names and adds the connector labels, board name and revision.
2. **You:** Read every label as if you were plugging in the cables. On one finished board, three were wrong.
3. **Agent:** Exports a release folder, checks it, and writes an order sheet.
4. **You:** Upload the files to jlcpcb.com and fill in the form. Send the agent a screenshot of each page.
5. **Agent:** Compares each field with the order sheet.
6. **You:** **Place and pay for the order.** The agent never does.

**Say first:**

```text
Tidy the part names on my-board. Add a label to every connector, plus the board name
and revision. Check each label against what the connector really carries, then show
me.
```

**When the labels are right, say:**

```text
Export my-board as a release for JLCPCB and check the files. Re-check live stock for
every part today. Then write an order sheet that says what to choose in every field
of the JLCPCB form, and why.
```

**With each screenshot, say:**

```text
Here is a page of the JLCPCB order form. Check every field against the order sheet
for my-board.
```

#### The three files

| File | What it tells the factory |
| --- | --- |
| **Gerber (.zip)** | The shape of the board, its copper and its holes |
| **BOM (.csv)** | Which parts to fit |
| **CPL (.csv)** | Where each part goes and which way round |

#### Always choose these on the form

- **Confirm Production File: Yes** and **Confirm Parts Placement: Yes.** Both start at No. They let you approve the job before it is built.
- **Assembly remark:** paste the text from the order sheet. Otherwise the assembler never sees it.

Never edit a release after it has been reviewed or ordered. For any fix, ask for a new release, so you always know which files you sent.

**Finished when**

- [ ] Every part is in stock today
- [ ] The agent has checked every page of the form
- [ ] You placed the order yourself

## When the boards arrive

Power up slowly. Most boards that die on the bench are killed in the first second.

**Say:**

```text
Write a bring-up checklist for my-board, in the order I should test it. For each
step tell me where to measure, what reading is good, and what to do if it is wrong.
```

1. **Look.** Check for parts that are missing, crooked or the wrong way round.
2. **Measure before power.** Check the resistance between each supply and ground. Near zero means a short: stop.
3. **Power it gently.** Use a bench supply with a low current limit and nothing else attached.
4. **Check each voltage,** then load the software, then add motors, heaters and expensive modules one at a time.

Give the agent your readings as you go. When you finish, say **"Record what we learned, for the next revision."**

## When to get an engineer

The harness is a strong helper, but it cannot take responsibility for safety. Have an experienced person review your board after steps 3, 4 and 9 if it has any of these:

- Mains voltage
- More than about 5 A, such as heaters and large motors
- Lithium battery charging
- A radio or an antenna
- Very fast signals, such as USB 3, HDMI, PCIe or cameras
- Chips with pins spaced 0.5 mm or closer
- Any way to hurt someone if it fails

The harness also has fixed safety rules. If the agent refuses to do something, ask it why before you insist.

## Useful things to say

| When | Say |
| --- | --- |
| **You are lost** | "Where are we on my-board, and what do you need from me?" |
| **It is too technical** | "Explain that as if I have never designed a board." |
| **You are unsure of a choice** | "What would you choose, and what happens if you are wrong?" |
| **Before anything risky** | "Save a checkpoint first." |
| **Something went wrong** | "Stop. Restore the last checkpoint." |
| **You edited in EasyEDA** | "I changed something by hand. Find it and absorb it before you continue." |
| **It says it is done** | "Show me how you verified that. What did you not check?" |

## When something goes wrong

| What you see | What to do |
| --- | --- |
| **The agent cannot reach EasyEDA** | Check that EasyEDA is open with one window. Say "Start the EasyEDA bridge server", then choose **Agent Assistant → Connect Bridge** (or **API Gateway → Reconnect**). If that fails, save and restart EasyEDA. |
| **Commands hang or return nothing** | Uncover the EasyEDA window, and check that the right document (schematic or PCB) is the open tab. |
| **Part searches find almost nothing** | EasyEDA is fully offline. Set it to **half-offline** in its settings. |
| **DRC shows hundreds of errors** | No rule preset is chosen. Pick the JLCPCB one under **Design → Design Rules**. |
| **Your hand edits vanished** | Say "Restore the last checkpoint." Next time, ask the agent to absorb your edits first. |
| **The agent is working on the wrong board** | Say "Stop", open the right project, and ask for the full connection check. |
| **The live panel is blank** | Say "Run the bootstrap script and restart the preview panel." |
| **The panel shows a board that is not yours** | Say "Set watchBoard in .claude/bootstrap.config.json to my-board." |
| **A stage will not advance** | A check failed, or a handoff is waiting for you. Ask which one. Do not tell it to force its way past. |

## Where things are saved

Your board lives in **two places**. Back up both.

- **The EasyEDA project** holds the schematic and board drawings. Save it with <kbd>Ctrl</kbd>+<kbd>S</kbd>.
- **`boards/my-board/`** in the harness holds the spec, parts list, plan, rules, datasheets and progress.

Files for the factory go to `outputs/` and to your desktop. For the fine detail, read `PROCESS.md` (how each part of the harness works) and `CLAUDE.md` (every tool). The harness can also drive KiCad; this manual covers EasyEDA only.

## Words you will meet

| Word | Meaning |
| --- | --- |
| **Autorouter** | The EasyEDA tool that draws wires for you. |
| **BOM** | Bill of materials: the parts list. |
| **Checkpoint** | A saved copy of the open drawing that you can go back to. |
| **DRC** | Design rule check: can the factory make this? |
| **Footprint** | The pattern of pads a part is soldered to. |
| **Gate** | An automatic check the agent must pass before the next stage. |
| **Ground** | The zero-volt reference that every circuit returns to. |
| **Handoff** | A point where the agent must stop and wait for you. |
| **Layer** | A sheet of copper in the board. Simple boards have two, busier ones four or six. |
| **LCSC number** | The order code for a part, such as C25804. |
| **Net** | A set of pins joined together, such as GND or +5V. |
| **Pour** | An area filled with copper. |
| **Routing** | Drawing the copper wires. |
| **Schematic** | The circuit drawing: what connects to what. |
| **Silkscreen** | The printed text on the board. |
| **Trace** | A copper wire on the board. |
| **Via** | A small plated hole that joins two layers. |

Written 10 December 2026. To print it or save a PDF, press <kbd>Ctrl</kbd>+<kbd>P</kbd>.
