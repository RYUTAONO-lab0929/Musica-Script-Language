import { describe, expect, it, vi } from 'vitest'
import { analyzableFiles, composeSteps, metricGroups, metricLabel } from '~/lib/analysis'
import { createApi, queryString } from '~/lib/api'
import { formatBytes, formatDuration, formatValue } from '~/lib/format'
import { historyQuery, pageInfo, PAGE_SIZE } from '~/lib/history'
import { axisTicks, buildTimeline, periodText, claimsByDimension, flattenData, profileMatches, profileTags, yearToX } from '~/lib/library'
import { createLoader } from '~/lib/loader'
import { parseHash, toHash, VIEWS } from '~/lib/navigation'
import type { ProfileSummary } from '~/lib/types-library'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

function profile(id: string, over: Partial<ProfileSummary> = {}, period: [number | null, number | null] | null = null): ProfileSummary {
  return {
    id,
    kind: 'composer',
    name: id,
    summary: null,
    parent: null,
    origin: { kind: 'builtin', name: 'musicascript' },
    scope: {
      tunings: [],
      styles: [],
      cultures: [],
      period: period ? { start: period[0], end: period[1], label: null } : null,
    },
    claims: 1,
    dimensions: [],
    sources: 1,
    measured: false,
    ...over,
  }
}

describe('navigation', () => {
  it('parses every view and an id parameter', () => {
    for (const v of VIEWS) expect(parseHash(toHash({ view: v.id, param: null })).view).toBe(v.id)
    expect(parseHash('#/library/composer.bach.chorales')).toEqual({ view: 'library', param: 'composer.bach.chorales' })
    expect(parseHash(toHash({ view: 'analysis', param: 'ab'.repeat(16) }))).toEqual({ view: 'analysis', param: 'ab'.repeat(16) })
  })

  it('falls back to the studio and drops unsafe parameters', () => {
    expect(parseHash('')).toEqual({ view: 'studio', param: null })
    expect(parseHash('#editor-heading')).toEqual({ view: 'studio', param: null })
    expect(parseHash('#/nope/x')).toEqual({ view: 'studio', param: null })
    expect(parseHash('#/library/..%2F..%2Fetc')).toEqual({ view: 'library', param: null })
    expect(parseHash('#/library/<script>')).toEqual({ view: 'library', param: null })
    expect(parseHash('#/library/a/b')).toEqual({ view: 'library', param: null })
    expect(parseHash('#/library/%E0%A4%A')).toEqual({ view: 'library', param: null })
  })
})

describe('api additions', () => {
  it('builds query strings with repeated keys and no empty values', () => {
    expect(queryString({ q: '', kind: null, limit: 5 })).toBe('?limit=5')
    expect(queryString({ status: ['completed', 'failed'], kind: undefined })).toBe('?status=completed&status=failed')
    expect(queryString({ q: 'a b&c' })).toBe('?q=a+b%26c')
    expect(queryString({})).toBe('')
  })

  it('calls the read-only endpoints with encoded ids', async () => {
    const fetchImpl = vi.fn(async (_u: string, _i?: RequestInit) => json({}))
    const api = createApi('http://127.0.0.1:8765', fetchImpl)
    await api.profiles('bach', 'composer')
    await api.profile('composer.bach')
    await api.evidence('19-hindustani-raga')
    await api.assets('', 'audio', 10)
    await api.asset('audio_0123')
    await api.jobs({ status: ['completed'], kind: ['render'], limit: 20, offset: 40 })
    await api.systemDiagnostics()
    const urls = fetchImpl.mock.calls.map(c => c[0])
    expect(urls).toEqual([
      'http://127.0.0.1:8765/profiles?q=bach&kind=composer',
      'http://127.0.0.1:8765/profiles/composer.bach',
      'http://127.0.0.1:8765/evidence/19-hindustani-raga',
      'http://127.0.0.1:8765/assets?kind=audio&limit=10',
      'http://127.0.0.1:8765/assets/audio_0123',
      'http://127.0.0.1:8765/jobs?status=completed&kind=render&limit=20&offset=40',
      'http://127.0.0.1:8765/diagnostics/system',
    ])
    expect(fetchImpl.mock.calls.every(c => (c[1]?.method ?? 'GET') === 'GET')).toBe(true)
  })

  it('analyses a stem only when one is given', async () => {
    const fetchImpl = vi.fn(async (_u: string, _i?: RequestInit) => json({}))
    const api = createApi('http://x', fetchImpl)
    await api.analyzeFile('a'.repeat(32), null)
    await api.analyzeFile('a'.repeat(32), 'stems/bass.wav')
    const bodies = fetchImpl.mock.calls.map(c => JSON.parse(String(c[1]!.body)))
    expect(bodies[0]).not.toHaveProperty('file')
    expect(bodies[1].file).toBe('stems/bass.wav')
  })
})

describe('library', () => {
  it('flattens nested measured data into rows, bounded', () => {
    const { rows, truncated } = flattenData({ counts: { a: 1, b: 2.123456 }, list: [1, 2], deep: [{ x: true }], empty: {} })
    expect(rows).toEqual([
      { path: 'counts.a', value: '1' },
      { path: 'counts.b', value: '2.123' },
      { path: 'list', value: '1, 2' },
      { path: 'deep.0.x', value: 'yes' },
      { path: 'empty', value: '{}' },
    ])
    expect(truncated).toBe(false)
    const big = flattenData(Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`k${i}`, i])), 3)
    expect(big.rows).toHaveLength(3)
    expect(big.truncated).toBe(true)
    expect(flattenData(5).rows).toEqual([{ path: '(value)', value: '5' }])
  })

  it('groups claims by dimension, skipping empty ones', () => {
    const claim = { id: 'c', statement: 's', sources: [{ id: 'SRC-X' }], status: 'supported' as const, confidence: 'low' as const }
    const g = claimsByDimension({ profile: { id: 'p', limitations: ['l'], dimensions: { voice_leading: [claim], melody: [] } } })
    expect(g).toEqual([{ dimension: 'voice_leading', label: 'Voice leading', claims: [claim] }])
  })

  it('lays out stated periods only, work groups under their parent', () => {
    const ps = [
      profile('composer.bach', {}, [1685, 1750]),
      profile('composer.bach.fugue', { kind: 'work-group', parent: 'composer.bach' }, [1685, 1750]),
      profile('composer.machaut', {}, [1300, 1377]),
      profile('culture.x.raga', { kind: 'work-group', parent: 'culture.x' }),
      profile('composer.late', {}, [2017, null]),
    ]
    const t = buildTimeline(ps)
    expect(t.rows.map(r => [r.id, r.depth])).toEqual([
      ['composer.machaut', 0],
      ['composer.bach', 0],
      ['composer.bach.fugue', 1],
      ['composer.late', 0],
    ])
    expect(t.rows.at(-1)).toMatchObject({ start: 2017, end: 2017, text: 'from 2017' })
    expect(t.rows[0]!.text).toBe('1300–1377')
    expect(t.undated.map(p => p.id)).toEqual(['culture.x.raga'])
    expect(t.domain).toEqual([1300, 2050])
    expect(yearToX(1300, t.domain, 1000)).toBe(0)
    expect(yearToX(2050, t.domain, 1000)).toBe(1000)
    const ticks = axisTicks(t.domain)
    expect(ticks[0]).toBe(1300)
    expect(ticks.at(-1)).toBe(2050)
    expect(ticks.length).toBeLessThanOrEqual(17)
    const steps = new Set(ticks.slice(1).map((y, i) => y - ticks[i]!))
    expect(steps.size).toBe(1)
    expect(buildTimeline([]).rows).toEqual([])
  })

  it('states one-sided periods as from / until', () => {
    expect(periodText({ start: 1950, end: null })).toBe('from 1950')
    expect(periodText({ start: null, end: 1950 })).toBe('until 1950')
    expect(periodText({ start: 1685, end: 1750 })).toBe('1685–1750')
    expect(periodText({ start: null, end: null })).toBe('')
    expect(periodText(null)).toBe('')
  })

  it('filters by kind and style/culture tag', () => {
    const a = profile('a', { kind: 'culture', scope: { tunings: [], styles: ['khayal'], cultures: ['north_indian'], period: null } })
    expect(profileMatches(a, 'culture', 'north_indian')).toBe(true)
    expect(profileMatches(a, 'composer', '')).toBe(false)
    expect(profileMatches(a, '', 'baroque')).toBe(false)
    expect(profileTags([a, profile('b', { scope: { tunings: [], styles: ['baroque'], cultures: [], period: null } })]))
      .toEqual(['baroque', 'khayal', 'north_indian'])
  })
})

describe('analysis', () => {
  it('groups measurements with labels and units, keeping unknown keys', () => {
    const g = metricGroups({ peak_dbfs: -3.51234, onset_count: 9, new_metric: 1.5, loudness: { integrated_lufs: -20 }, dominant_frequencies_hz: [329.73, 391.97] })
    expect(g.map(x => x.label)).toEqual(['Measurements', 'Loudness'])
    expect(g[0]!.rows).toContainEqual({ key: 'peak_dbfs', label: 'Peak', value: '-3.512', unit: 'dBFS' })
    expect(g[0]!.rows).toContainEqual({ key: 'new_metric', label: 'New metric', value: '1.5', unit: '' })
    expect(g[0]!.rows).toContainEqual({ key: 'dominant_frequencies_hz', label: 'Dominant frequencies', value: '329.73, 391.97', unit: 'Hz' })
    expect(g[1]!.rows).toEqual([{ key: 'loudness.integrated_lufs', label: 'Integrated lufs', value: '-20', unit: '' }])
    expect(metricGroups(null)).toEqual([])
    expect(metricLabel('safety_gain_db')).toBe('Safety gain')
  })

  it('summarises each compose iteration from the loop history', () => {
    const steps = composeSteps({
      history: [
        { iteration: 1, compile_errors: [{}, {}] },
        { iteration: 2, render_error: 'too long' },
        { iteration: 3, audio_problems: ['too quiet'], objective_deficit: { deficit: 0.25 }, stop_decision: { stop: false, reason: 'continue' }, seconds: 1.2 },
        { iteration: 4, audio_problems: [], objective_deficit: { deficit: 0 }, stop_decision: { stop: true, reason: 'objective_met' }, seconds: 0.9 },
        { iteration: 5, provider_error: 'quota' },
      ],
    })
    expect(steps.map(s => s.outcome)).toEqual(['compile errors', 'render error', 'rendered', 'rendered', 'provider error'])
    expect(steps[0]!.detail).toBe('2 diagnostic(s)')
    expect(steps[2]).toMatchObject({ detail: 'too quiet', deficit: 0.25, stop: null, seconds: 1.2 })
    expect(steps[3]).toMatchObject({ detail: 'no audio problems found', stop: 'objective_met' })
    expect(composeSteps(null)).toEqual([])
    expect(composeSteps({ history: 'x' })).toEqual([])
  })

  it('lists the mix and the job’s own stems as analysable files', () => {
    const id = 'f'.repeat(32)
    const files = analyzableFiles({
      id,
      files: { mix: `/jobs/${id}/files/mix.wav`, stems: { bass: `/jobs/${id}/files/stems/bass.wav`, evil: '/jobs/other/files/stems/x.wav' } },
    })
    expect(files).toEqual([{ label: 'mix', file: null }, { label: 'stem bass', file: 'stems/bass.wav' }])
    expect(analyzableFiles({ id, files: null })).toEqual([])
  })
})

describe('history paging', () => {
  it('builds the /jobs query', () => {
    expect(historyQuery('', '', 0)).toEqual({ status: undefined, kind: undefined, limit: PAGE_SIZE, offset: 0 })
    expect(historyQuery('failed', 'render', -5)).toEqual({ status: ['failed'], kind: ['render'], limit: PAGE_SIZE, offset: 0 })
  })

  it('computes ranges and neighbours', () => {
    const jobs = Array.from({ length: 20 })
    expect(pageInfo({ total: 45, limit: 20, offset: 20, jobs })).toEqual({
      total: 45, from: 21, to: 40, hasPrev: true, hasNext: true, prevOffset: 0, nextOffset: 40,
    })
    expect(pageInfo({ total: 45, limit: 20, offset: 40, jobs: jobs.slice(0, 5) })).toMatchObject({ to: 45, hasNext: false })
    expect(pageInfo({ total: 0, limit: 20, offset: 0, jobs: [] })).toMatchObject({ from: 0, to: 0, hasPrev: false, hasNext: false })
  })
})

describe('format', () => {
  it('formats bytes, durations and values', () => {
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(1536)).toBe('1.5 KiB')
    expect(formatBytes(4 * 1024 ** 3)).toBe('4.0 GiB')
    expect(formatBytes(null)).toBe('—')
    expect(formatDuration(660)).toBe('11 min 0 s')
    expect(formatDuration(1.234)).toBe('1.23 s')
    expect(formatValue(null)).toBe('—')
    expect(formatValue(false)).toBe('no')
    expect(formatValue({ a: 1 })).toBe('{"a":1}')
  })
})

describe('createLoader', () => {
  it('keeps only the latest answer', async () => {
    const resolvers: ((v: string) => void)[] = []
    const loader = createLoader((_x: string) => new Promise<string>((r) => {
      resolvers.push(r)
    }))
    const first = loader.load('a')
    const second = loader.load('b')
    resolvers[1]!('B')
    expect(await second).toBe(true)
    resolvers[0]!('A')
    expect(await first).toBe(false)
    expect(loader.state.data).toBe('B')
    expect(loader.state.loading).toBe(false)
  })

  it('records errors and resets', async () => {
    const loader = createLoader(async () => {
      throw new Error('boom')
    })
    await loader.load()
    expect(loader.state.error).toBe('boom')
    loader.reset()
    expect(loader.state).toMatchObject({ data: null, error: null, loading: false })
  })
})
