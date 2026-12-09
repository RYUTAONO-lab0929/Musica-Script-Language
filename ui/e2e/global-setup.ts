/**
 * Starts the real MusicaScript API (`uv run musica serve`) on a fresh temporary
 * MUSICASCRIPT_HOME and returns a teardown that stops it and deletes the home.
 * LLM provider keys are removed from the environment and no provider is enabled
 * server-side, so only the offline rule-based compose path and the standalone renderer run.
 */
import { execFileSync, spawn, type ChildProcess } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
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

/** A short 16-bit mono sine WAV, generated here (no sample content in the repository). */
function sineWav(seconds: number, freq: number, rate = 22050): Buffer {
  const n = Math.round(seconds * rate)
  const buf = Buffer.alloc(44 + n * 2)
  buf.write('RIFF', 0, 'latin1')
  buf.writeUInt32LE(36 + n * 2, 4)
  buf.write('WAVEfmt ', 8, 'latin1')
  buf.writeUInt32LE(16, 16)
  buf.writeUInt16LE(1, 20) // PCM
  buf.writeUInt16LE(1, 22) // mono
  buf.writeUInt32LE(rate, 24)
  buf.writeUInt32LE(rate * 2, 28)
  buf.writeUInt16LE(2, 32)
  buf.writeUInt16LE(16, 34)
  buf.write('data', 36, 'latin1')
  buf.writeUInt32LE(n * 2, 40)
  for (let i = 0; i < n; i++) buf.writeInt16LE(Math.round(0.4 * 32767 * Math.sin((2 * Math.PI * freq * i) / rate)), 44 + i * 2)
  return buf
}

/** A local asset registry for the Asset Browser test: two generated samples under an
 *  allow-listed root inside the temporary home, scanned with the real `musica assets scan`. */
function seedAssets(home: string, env: NodeJS.ProcessEnv) {
  const root = join(home, 'e2e-samples')
  mkdirSync(join(root, 'drums'), { recursive: true })
  writeFileSync(join(root, 'drums', 'E2E Kick.wav'), sineWav(0.3, 60))
  writeFileSync(join(root, 'E2E Pad.wav'), sineWav(0.5, 220))
  writeFileSync(join(home, 'config.toml'), `[[roots]]\nlabel = "e2e"\npath = ${JSON.stringify(root)}\n`)
  execFileSync('uv', ['run', 'musica', 'assets', 'scan'], { cwd: REPO_ROOT, env, stdio: 'inherit' })
}

export default async function globalSetup() {
  const port = process.env.E2E_API_PORT ?? '8766'
  // the built UI runs on its own port, so the API must allow that exact origin (#192 L1)
  const uiOrigin = `http://127.0.0.1:${process.env.E2E_UI_PORT ?? '3123'}`
  const home = mkdtempSync(join(tmpdir(), 'musicascript-e2e-'))
  const { ANTHROPIC_API_KEY: _a, OPENAI_API_KEY: _o, ...rest } = process.env
  const env: NodeJS.ProcessEnv = { ...rest, MUSICASCRIPT_HOME: home }
  // the tests check that no page shows this directory
  process.env.E2E_HOME = home
  try {
    seedAssets(home, env)
  }
  catch (e) {
    rmSync(home, { recursive: true, force: true })
    throw e
  }

  const args = ['run', 'musica', 'serve', '--host', '127.0.0.1', '--port', port, '--allow-origin', uiOrigin]
  const proc = spawn('uv', args, {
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
