#!/usr/bin/env node
/**
 * Self-test for plan-guard.mjs.   Run: node .claude/hooks/plan-guard.test.mjs
 *
 * One case per gate in plan-guard.config.json, plus the ordinary work each gate must NOT
 * block: a regex silently over- and under-matches, and both failures cost (over-matching
 * teaches people to disable the guard; under-matching means the boundary does not exist).
 * Gated strings are assembled by concatenation so this file can be written past the guard.
 */
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const GUARD = path.join(path.dirname(fileURLToPath(import.meta.url)), 'plan-guard.mjs')
const bash = (command) => ({ tool_name: 'Bash', tool_input: { command } })
const ps = (command) => ({ tool_name: 'PowerShell', tool_input: { command } })
const write = (file_path, content) => ({ tool_name: 'Write', tool_input: { file_path, content } })
const edit = (file_path, new_string) => ({ tool_name: 'Edit', tool_input: { file_path, old_string: 'x', new_string } })

const ORDER = 'placePcb' + 'Order('
const SMT = 'placeSmtComponents' + 'Order('
const LIBMOD = 'lib_Device.' + 'modify('

const CASES = [
  // --- must block -----------------------------------------------------------
  ['order via curl', bash(`curl -s -X POST http://localhost:49620/execute -d '{"code":"return await eda.dmt_Manufacture.${ORDER});"}'`), true],
  ['smt order via curl', bash(`curl -X POST localhost:49620/execute -d "{\\"code\\":\\"await eda.x.${SMT})\\"}"`), true],
  ['order in a written script', write('.tmp/order.js', `await eda.dmt_Manufacture.${ORDER}{})`), true],
  ['library mutation', bash(`curl -s -X POST localhost:49620/execute -d '{"code":"await eda.${LIBMOD}uuid,{model3D:x})"}'`), true],
  ['force push', bash('git push --' + 'force origin kicad'), true],
  ['push -f', bash('git push -f origin kicad'), true],
  ['filter-branch', bash('git filter-' + 'branch --tree-filter rm x'), true],
  ['delete remote branch', bash('git push origin --' + 'delete kicad'), true],
  ['delete footprint cache (bash)', bash('rm .claude/scripts/cache/footprint-' + 'metrics.json'), true],
  ['delete footprint cache (pwsh)', ps('Remove-Item .claude\\scripts\\cache\\footprint-' + 'metrics.json'), true],
  ['write eprj2', write('C:/x/hardware/easyeda/Stratos 2 Avionics.eprj2', 'PK'), true],
  ['write board.json', write('boards/n600/board.json', '{}'), true],
  ['write board.json (windows path)', write('C:\\repo\\boards\\n600\\board.json', '{}'), true],
  ['type a cache (windows path)', edit('c:\\Users\\x\\repo\\.claude\\scripts\\cache\\footprint-metrics.json', '{}'), true],
  ['rules index (windows path)', edit('c:\\Users\\x\\repo\\knowledge\\rules-index.json', '{}'), true],
  ['edit .kicad_pcb by hand', edit('boards/n600-kicad/n600-kicad.kicad_pcb', '(segment ...)'), true],
  ['edit .kicad_sch by hand', edit('C:/repo/boards/555-astable-kicad/555-astable-kicad.kicad_sch', '(wire ...)'), true],
  ['edit compiled rules index', write('knowledge/rules-index.json', '{}'), true],
  ['type a measured cache', write('.claude/scripts/cache-kicad/footprint-metrics.json', '{}'), true],
  ['type the EasyEDA cache', write('.claude/scripts/cache/symbol-metrics.json', '{}'), true],
  ['write KiCad global lib', write('C:/Users/x/AppData/Local/Programs/KiCad/10.0/share/kicad/footprints/Resistor_SMD.pretty/R_0402.kicad_mod', '(footprint)'), true],
  ['write KiCad global lib table', write('C:/Users/x/AppData/Roaming/kicad/10.0/fp-lib-table', '(fp_lib_table)'), true],

  // --- must allow -----------------------------------------------------------
  ['read-only export call', bash(`curl -s -X POST localhost:49620/execute -d '{"code":"return await eda.dmt_Manufacture.getGerberFile();"}'`), false],
  ['library READ', bash(`curl -s -X POST localhost:49620/execute -d '{"code":"return await eda.lib_Device.getByLcscIds([\\"C1234\\"]);"}'`), false],
  ['mfgexport', bash('python .claude/scripts/mfgexport_k.py --board n600-kicad'), false],
  ['schgen_k writes the sheet', bash('python .claude/scripts/schgen_k.py --board 555-astable-kicad'), false],
  ['plain push', bash('git push origin kicad'), false],
  ['commit', bash('git commit -m "streamline"'), false],
  ['git status', bash('git status --short'), false],
  ['grep the docs for the order rule', bash('grep -rn "per-order confirmation" CLAUDE.md'), false],
  ['edit CLAUDE.md mentioning the order API', write('CLAUDE.md', '**`' + 'placePcbOrder()`/`placeSmtComponentsOrder()` spend real money**'), false],
  ['edit a knowledge doc', write('knowledge/kicad-semantics.md', '## E10'), false],
  ['edit a plan', write('boards/n600-kicad/plan.json', '{}'), false],
  ['edit netclasses', write('boards/n600-kicad/netclasses.json', '{}'), false],
  ['write a project-local footprint', write('boards/n600-kicad/lib/jlc.pretty/R_0402.kicad_mod', '(footprint)'), false],
  ['write a kicad_pro', write('boards/n600-kicad/n600-kicad.kicad_pro', '{}'), false],
  ['write a scratch json', write('.tmp/foo.json', '{}'), false],
  ['re-measure the cache the right way', bash('python .claude/scripts/pcbmetrics.py measure --all && python .claude/scripts/pcbmetrics.py bodies'), false],
  ['write a python script', write('.claude/scripts/kicadboard.py', 'import sys'), false],
  ['delete a tmp file', bash('rm .tmp/n600.dsn'), false],
]

let failed = 0
for (const [name, payload, expectBlocked] of CASES) {
  const res = spawnSync(process.execPath, [GUARD], { input: JSON.stringify(payload), encoding: 'utf8' })
  const blocked = res.status === 2
  const ok = blocked === expectBlocked
  if (!ok) failed++
  console.log(`${ok ? 'ok  ' : 'FAIL'}  ${name.padEnd(36)} expected=${expectBlocked ? 'block' : 'allow'} got=${blocked ? 'block' : 'allow'}`)
  if (!ok && res.stderr) console.log(`        ${res.stderr.split('\n')[0]}`)
}

// fail-closed: an unparseable payload and a missing config both block
const junk = spawnSync(process.execPath, [GUARD], { input: '{not json', encoding: 'utf8' })
const junkOk = junk.status === 2
if (!junkOk) failed++
console.log(`${junkOk ? 'ok  ' : 'FAIL'}  ${'unparseable payload blocks'.padEnd(36)} expected=block got=${junk.status === 2 ? 'block' : 'allow'}`)
const nocfg = spawnSync(process.execPath, [GUARD], { input: JSON.stringify(bash('ls')), encoding: 'utf8', env: { ...process.env, CLAUDE_PROJECT_DIR: path.join(path.dirname(GUARD), 'nowhere') } })
const nocfgOk = nocfg.status === 2
if (!nocfgOk) failed++
console.log(`${nocfgOk ? 'ok  ' : 'FAIL'}  ${'missing config blocks'.padEnd(36)} expected=block got=${nocfg.status === 2 ? 'block' : 'allow'}`)

console.log(failed ? `\n${failed} FAILED` : '\nall plan-guard cases pass')
process.exit(failed ? 1 : 0)
