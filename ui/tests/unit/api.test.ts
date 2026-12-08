import { describe, expect, it, vi } from 'vitest'
import { ApiError, createApi, defaultApiBase, isFinal, pollJob } from '~/lib/api'
import type { Job } from '~/lib/types'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

describe('defaultApiBase', () => {
  it('keeps page and API on the same site', () => {
    expect(defaultApiBase('localhost')).toBe('http://localhost:8765')
    expect(defaultApiBase('127.0.0.1')).toBe('http://127.0.0.1:8765')
    expect(defaultApiBase('studio.example', 9000)).toBe('http://127.0.0.1:9000')
  })
})

describe('createApi', () => {
  it('posts JSON with the content type the backend requires', async () => {
    const fetchImpl = vi.fn(async () => json({ ok: true, diagnostics: [] }))
    const api = createApi('http://127.0.0.1:8765/', fetchImpl)
    await api.check('piece "x" {}')
    expect(fetchImpl).toHaveBeenCalledWith('http://127.0.0.1:8765/check', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ source: 'piece "x" {}' }),
    })
  })

  it('sends only the documented compose fields', async () => {
    const fetchImpl = vi.fn(async (_url: string, _init?: RequestInit) => json({ id: 'a' }, 202))
    const api = createApi('http://127.0.0.1:8765', fetchImpl)
    await api.compose({ prompt: 'waltz', provider: 'rule-based', max_iters: 1, sample_rate: 22050 })
    const body = JSON.parse(String(fetchImpl.mock.calls[0]![1]!.body))
    expect(Object.keys(body).sort()).toEqual(['max_iters', 'prompt', 'provider', 'sample_rate'])
  })

  it('turns FastAPI errors into readable ApiErrors', async () => {
    const api = createApi('http://x', async () =>
      json({ detail: [{ loc: ['body', 'max_iters'], msg: 'Input should be less than or equal to 6' }] }, 422),
    )
    await expect(api.compose({ prompt: 'p', provider: 'rule-based', max_iters: 9, sample_rate: 48000 }))
      .rejects.toMatchObject({ status: 422, message: 'max_iters: Input should be less than or equal to 6' })
    const api403 = createApi('http://x', async () => json({ detail: 'provider not enabled' }, 403))
    await expect(api403.health()).rejects.toThrow('provider not enabled')
  })

  it('reports an unreachable backend', async () => {
    const api = createApi('http://127.0.0.1:1', async () => {
      throw new TypeError('fetch failed')
    })
    const err = await api.health().catch(e => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(0)
    expect(err.message).toContain('musica serve')
  })

  it('builds absolute file URLs from job-relative ones', () => {
    const api = createApi('http://127.0.0.1:8765')
    expect(api.url('/jobs/abc/files/mix.wav')).toBe('http://127.0.0.1:8765/jobs/abc/files/mix.wav')
  })
})

describe('pollJob', () => {
  const job = (status: Job['status']) => ({ id: 'j', status }) as Job

  it('polls until a final state and reports every update', async () => {
    const states: Job['status'][] = ['queued', 'running', 'running', 'completed']
    const api = { job: vi.fn(async () => job(states.shift()!)) }
    const seen: string[] = []
    const res = await pollJob(api, 'j', { sleep: async () => {}, onUpdate: j => seen.push(j.status) })
    expect(res.status).toBe('completed')
    expect(seen).toEqual(['queued', 'running', 'running', 'completed'])
  })

  it('stops when aborted', async () => {
    const ctl = new AbortController()
    const api = {
      job: vi.fn(async () => {
        ctl.abort()
        return job('running')
      }),
    }
    await expect(pollJob(api, 'j', { signal: ctl.signal, sleep: async () => {} })).rejects.toThrow('aborted')
  })

  it('treats every terminal status as final', () => {
    for (const s of ['completed', 'failed', 'cancelled', 'timed_out', 'interrupted', 'expired'] as const) {
      expect(isFinal({ status: s })).toBe(true)
    }
    expect(isFinal({ status: 'running' })).toBe(false)
  })
})
