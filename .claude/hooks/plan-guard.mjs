#!/usr/bin/env node
/**
 * plan-guard -- deterministic owner-gate enforcement for the PCB co-pilot.
 *
 * CLAUDE.md reserves a handful of actions for the human: placing a JLCPCB order,
 * mutating a shared library, rewriting history, destroying a measured cache, writing
 * the EasyEDA project file. Instructions degrade over a long session; a hook does
 * not. Gates are DATA in .claude/plan-guard.config.json so they are reviewable and
 * testable: node .claude/hooks/plan-guard.test.mjs
 *
 * Contract: Claude Code PreToolUse hook. The tool call arrives as JSON on stdin.
 *   exit 0 -> allow      exit 2 -> block; stderr is fed back to the agent as the reason
 *
 * FAILS CLOSED. If this script crashes or cannot read its config it blocks rather than
 * allows: a guard that silently stops guarding is worse than none, because it is still
 * believed. Every block says how to proceed; the escape hatch is removing the hook from
 * .claude/settings.json deliberately, or editing the gate in the config.
 *
 * Adapted from vjvarada/coding-agent-setup (templates/claude/hooks/plan-guard.mjs); this
 * copy adds the "no branch switch while EasyEDA Pro is open" check (the .eprj2 truncates
 * to 0 bytes -- memory never-switch-branches-with-the-eda-project-open).
 */

import { execFileSync } from 'node:child_process'
import { readFileSync, existsSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

process.on('uncaughtException', (err) => {
  process.stderr.write(
    `BLOCKED by plan-guard: the guard itself crashed (${err.message}).\n\n` +
      'Failing closed on purpose -- an unevaluated call is not a safe call. Fix the guard\n' +
      'before continuing: node .claude/hooks/plan-guard.test.mjs\n',
  )
  process.exit(2)
})

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PROJECT_DIR = process.env.CLAUDE_PROJECT_DIR || path.resolve(HERE, '..', '..')
const CONFIG_PATH = path.join(PROJECT_DIR, '.claude', 'plan-guard.config.json')

function loadConfig() {
  if (!existsSync(CONFIG_PATH)) throw new Error(`no gate config at ${CONFIG_PATH}`)
  const cfg = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
  const compile = (list = []) => list.map((g) => ({ ...g, re: new RegExp(g.pattern, 'i') }))
  return {
    protectedBranches: cfg.protectedBranches || [],
    commandGates: compile(cfg.commandGates),
    pathGates: compile(cfg.pathGates),
  }
}

function block(reason) {
  process.stderr.write(
    `BLOCKED by plan-guard: ${reason}\n\n` +
      'This is an OWNER-GATE action -- reserved for the user by CLAUDE.md. Do not look for\n' +
      'another route to the same effect and do not delegate it to a subagent. Stop, state\n' +
      'exactly what the user needs to do (or confirm), and continue with everything else.\n',
  )
  process.exit(2)
}

function git(dir, ...args) {
  try {
    return execFileSync('git', args, { encoding: 'utf8', cwd: dir, stdio: ['ignore', 'pipe', 'ignore'] }).trim()
  } catch {
    return null
  }
}

function effectiveCwd(cmd, payloadCwd) {
  const m = cmd.match(/^\s*cd\s+(?:"([^"]+)"|'([^']+)'|([^\s;&|]+))\s*(?:&&|;)/)
  const target = m ? m[1] || m[2] || m[3] : null
  if (!target) return payloadCwd || PROJECT_DIR
  return path.isAbsolute(target) ? target : path.resolve(payloadCwd || PROJECT_DIR, target)
}

const samePath = (a, b) => a && b && path.resolve(a).toLowerCase() === path.resolve(b).toLowerCase()

function governsRepoAt(dir) {
  const here = git(dir, 'rev-parse', '--show-toplevel')
  const ours = git(PROJECT_DIR, 'rev-parse', '--show-toplevel')
  if (!here || !ours) return true // cannot tell -- fail closed
  return samePath(here, ours)
}

/** Is EasyEDA Pro running? Windows only; elsewhere we cannot tell and do not guess. */
function easyedaOpen() {
  if (process.platform !== 'win32') return false
  try {
    const out = execFileSync('tasklist', ['/FO', 'CSV', '/NH'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
    return /easyeda/i.test(out)
  } catch {
    return false
  }
}

let raw = ''
process.stdin.setEncoding('utf8')
for await (const chunk of process.stdin) raw += chunk

const payload = JSON.parse(raw) // unparseable payload -> uncaughtException -> block
const config = loadConfig()
const tool = payload.tool_name || ''
const input = payload.tool_input || {}

// ---------------------------------------------------------------- commands --
if (tool === 'Bash' || tool === 'PowerShell' || tool === 'Shell') {
  const cmd = String(input.command || '')
  for (const gate of config.commandGates) {
    if (gate.re.test(cmd)) block(`${gate.id} -- ${gate.why}`)
  }
  if (/\bgit\s+(commit|push|merge|rebase)\b/.test(cmd)) {
    const dir = effectiveCwd(cmd, payload.cwd)
    if (governsRepoAt(dir)) {
      const branch = git(dir, 'rev-parse', '--abbrev-ref', 'HEAD')
      if (branch && config.protectedBranches.includes(branch)) {
        block(`committing or pushing directly on protected branch "${branch}"; cut a branch first`)
      }
    }
  }
  if (/\bgit\s+(checkout|switch|stash|reset\s+--hard|clean)\b/.test(cmd) && governsRepoAt(effectiveCwd(cmd, payload.cwd)) && easyedaOpen()) {
    block(
      'BRANCH-SWITCH-WITH-EASYEDA-OPEN -- EasyEDA Pro is running. Changing the checked-out tree while the ' +
        '.eprj2 is open truncates the project file to 0 bytes (verified). Ask the user to close EasyEDA Pro first.',
    )
  }
}

// ------------------------------------------------------------------- writes --
if (['Edit', 'Write', 'MultiEdit', 'NotebookEdit'].includes(tool)) {
  const file = String(input.file_path || input.notebook_path || '')
  for (const gate of config.pathGates) {
    if (gate.re.test(file)) block(`writing to ${file} -- ${gate.id}: ${gate.why}`)
  }
  const body = String(input.content || input.new_string || '')
  if (body) {
    for (const gate of config.commandGates) {
      if (gate.scanContent && gate.re.test(body)) block(`${gate.id} in the content being written to ${file} -- ${gate.why}`)
    }
  }
}

process.exit(0)
