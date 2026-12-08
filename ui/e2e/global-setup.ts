/**
 * Starts the real MusicaScript API (`uv run musica serve`) on a fresh temporary
 * MUSICASCRIPT_HOME and returns a teardown that stops it and deletes the home.
 * LLM provider keys are removed from the environment and no provider is enabled
 * server-side, so only the offline rule-based compose path and the standalone renderer run.
 */
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const REPO_ROOT = resolve(fileURLToPath(new URL('.', import.meta.url)), '..', '..')

async function waitForHealth(url: string, proc: ChildProcess, timeoutMs: number): Promise<void> {
  const t0 = Date.now()
  while (Date.now() - t0 < timeoutMs) {
    if (proc.exitCode !== null) throw new Error(`musica serve exited with code ${proc.exitCode}`)
    try {
      const res = await fetch(url)
      if (res.ok) return
    }
    catch {
      // not up yet
    }
    await new Promise(r => setTimeout(r, 250))
  }
  throw new Error(`backend did not become healthy at ${url}`)
}

export default async function globalSetup() {
  const port = process.env.E2E_API_PORT ?? '8766'
  const home = mkdtempSync(join(tmpdir(), 'musicascript-e2e-'))
  const { ANTHROPIC_API_KEY: _a, OPENAI_API_KEY: _o, ...rest } = process.env
  const env: NodeJS.ProcessEnv = { ...rest, MUSICASCRIPT_HOME: home }

  const proc = spawn('uv', ['run', 'musica', 'serve', '--host', '127.0.0.1', '--port', port], {
    cwd: REPO_ROOT,
    env,
    stdio: ['ignore', 'inherit', 'inherit'],
  })
  try {
    await waitForHealth(`http://127.0.0.1:${port}/health`, proc, 120_000)
  }
  catch (e) {
    proc.kill('SIGTERM')
    rmSync(home, { recursive: true, force: true })
    throw e
  }

  return async () => {
    if (proc.exitCode === null) {
      const exited = new Promise(r => proc.once('exit', r))
      proc.kill('SIGTERM')
      await Promise.race([exited, new Promise(r => setTimeout(r, 10_000))])
      if (proc.exitCode === null) proc.kill('SIGKILL')
    }
    rmSync(home, { recursive: true, force: true })
  }
}
