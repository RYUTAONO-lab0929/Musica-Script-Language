import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import ComposePanel from '~/components/ComposePanel.vue'
import DossierResultPanel from '~/components/DossierResultPanel.vue'
import { API_KEY } from '~/composables/useApi'
import { STUDIO_KEY } from '~/composables/useStudio'
import { ApiError, createApi, type Api } from '~/lib/api'
import { antiCopyView, citationHref, citationText, dossierResult, isDossierId, licenceNotes, licenceWarnings } from '~/lib/dossier'
import { createStudio } from '~/lib/studio'
import type { DossierDetail, Job } from '~/lib/types'

const DOS = 'dos-0123456789abcdef'
const ITEM = 'ref-' + 'a'.repeat(24)
const ITEM2 = 'ref-' + 'b'.repeat(24)
const XSS = '<img src=x onerror="window.__pwned=1">'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

function composeJob(result: Record<string, unknown>): Job {
  return {
    id: 'c'.repeat(32),
    kind: 'compose',
    status: 'completed',
    created_at: 0,
    started_at: 0,
    finished_at: 1,
    progress: null,
    provider: 'rule-based',
    iterations: 1,
    analysis_summary: null,
    result,
    error: null,
    files: null,
    url: '',
  }
}

function result(antiCopy: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  return {
    ok: true,
    dossier: {
      dossier_id: DOS,
      content_hash: 'f'.repeat(64),
      items_total: 2,
      items_shown: 2,
      items_cited: [ITEM, ITEM2],
      rejected_item_ids: [],
      licence: { non_commercial: true, share_alike: true, licences: ['CC-BY-NC-SA-4.0'] },
    },
    anti_copy: antiCopy,
    warnings: [],
    ...extra,
  }
}

const DETAIL: DossierDetail = {
  id: DOS,
  request: { composer: 'Test' },
  content_hash: 'f'.repeat(64),
  updated_at: '2026-12-09T12:00:00+00:00',
  items_total: 2,
  items: [
    {
      id: ITEM,
      kind: 'corpus_piece',
      title: XSS,
      composer: null,
      citation: { dataset: 'fake/scores', path: 'chorale.krn' },
      licence: { id: 'CC-BY-NC-SA-4.0', non_commercial: true, share_alike: true, no_derivatives: false },
    },
    {
      id: ITEM2,
      kind: 'web_fact',
      title: 'Cadences',
      composer: null,
      citation: { url: 'https://example.org/page', retrieved_at: '2026-12-09' },
      licence: { id: 'CC0-1.0', non_commercial: false, share_alike: false, no_derivatives: false },
    },
  ],
}

function apiWith(over: Partial<Api>): Api {
  const real = createApi('http://127.0.0.1:8765', async () => {
    throw new Error('unexpected network call')
  })
  return { ...real, ...over }
}

function mountResult(job: Job, dossier: Api['dossier'] = vi.fn(async () => DETAIL)) {
  const api = apiWith({ dossier })
  const studio = createStudio(api, { pollIntervalMs: 0 })
  studio.state.job = job
  const wrapper = mount(DossierResultPanel, {
    attachTo: document.body,
    global: { provide: { [STUDIO_KEY as symbol]: studio, [API_KEY as symbol]: api } },
  })
  return { wrapper, studio, api }
}

afterEach(() => {
  document.body.innerHTML = ''
  delete (window as unknown as Record<string, unknown>).__pwned
})

describe('dossier helpers', () => {
  it('validates ids like the API', () => {
    expect(isDossierId(DOS)).toBe(true)
    for (const bad of ['', 'dos-0123', 'dos-0123456789ABCDEF', ` ${DOS}`, `${DOS}0`, '../etc', 'dos-0123456789abcdeg'])
      expect(isDossierId(bad)).toBe(false)
  })

  it('only an unflagged checked status is a pass', () => {
    expect(antiCopyView({ status: 'checked', flagged: false }).tone).toBe('pass')
    for (const status of ['partial', 'not_measured', 'not_checked', 'weird', undefined]) {
      const v = antiCopyView({ status, flagged: false })
      expect(v.tone).toBe('incomplete')
      expect(v.label).toMatch(/not a pass/)
    }
    const f = antiCopyView({ status: 'partial', flagged: true, flagged_items: [ITEM] })
    expect(f.tone).toBe('flagged')
    expect(f.label).toMatch(/^Flagged/)
    expect(f.label).toMatch(/partial/)
  })

  describe('a checked status the payload contradicts is downgraded (#230)', () => {
    const ref = (status: string) => ({ item_id: ITEM, status, flagged: false })
    const cases: [string, Record<string, unknown>, RegExp][] = [
      ['a non-empty not_checked', { not_checked: [{ item_id: ITEM2, reason: 'no note data' }] }, /1 reference not checked/],
      ['a non-empty truncated', { truncated: [{ track: 'a', notes_dropped: 3 }, { track: 'b', notes_dropped: 1 }] }, /2 parts cut at the size caps/],
      ['a non-empty lines_not_measured', { generated: { lines_not_measured: ['b'] } }, /1 track too short to measure/],
      ['a non-empty lines_not_checked (more lines than the track cap)', { generated: { lines_not_checked: ['y', 'z'] } }, /2 tracks not checked \(track cap\)/],
      ['a reference that was not measured', { references: [ref('checked'), ref('not_measured')] }, /1 reference with status not_measured/],
      ['a reference without a status', { references: [{ item_id: ITEM }] }, /1 reference with status no status/],
    ]
    for (const [name, extra, why] of cases) {
      it(name, () => {
        const v = antiCopyView({ status: 'checked', flagged: false, ...extra })
        expect(v.rawStatus).toBe('checked')
        expect(v.status).toBe('partial')
        expect(v.tone).toBe('incomplete')
        expect(v.label).toBe('Reported as checked, but incomplete: not a pass')
        expect(v.contradictions).toHaveLength(1)
        expect(v.contradictions[0]).toMatch(why)
        expect(v.explanation).toMatch(/reported this check as complete/)
        expect(v.explanation).toMatch(why)
      })
    }

    it('lists every contradiction and keeps a flag a flag', () => {
      const v = antiCopyView({
        status: 'checked',
        flagged: true,
        flagged_items: [ITEM],
        not_checked: [{ item_id: ITEM2, reason: 'x' }],
        generated: { lines_not_measured: ['a', 'b'] },
      })
      expect(v.contradictions).toEqual(['1 reference not checked', '2 tracks too short to measure'])
      expect(v.tone).toBe('flagged')
      expect(v.label).toMatch(/^Flagged/)
      expect(v.label).toMatch(/not a pass/)
    })

    it('leaves a consistent checked alone, and other statuses unchanged', () => {
      const ok = antiCopyView({ status: 'checked', flagged: false, references: [ref('checked')], not_checked: [], truncated: [], generated: { lines_not_measured: [] } })
      expect(ok.tone).toBe('pass')
      expect(ok.contradictions).toEqual([])
      const partial = antiCopyView({ status: 'not_measured', references: [ref('not_measured')] })
      expect(partial.status).toBe('not_measured')
      expect(partial.contradictions).toEqual([])
    })

    it('renders the downgrade as incomplete with its reason', async () => {
      const { wrapper } = mountResult(composeJob(result({ status: 'checked', flagged: false, truncated: [{ track: 'a', notes_dropped: 2 }] })))
      await flushPromises()
      const st = wrapper.find('[data-testid="anti-copy-status"]')
      expect(st.attributes('data-tone')).toBe('incomplete')
      expect(st.classes()).toContain('warning-text')
      expect(st.classes()).not.toContain('ok-text')
      expect(st.text()).toMatch(/not a pass/)
      expect(wrapper.text()).toMatch(/1 part cut at the size caps/)
    })
  })

  it('words non-commercial and no-derivatives as warnings, the rest as notes', () => {
    expect(licenceWarnings({ non_commercial: true, no_derivatives: true, share_alike: true })).toEqual([
      'non-commercial: not for commercial use',
      'no derivatives: do not share changed or derived versions',
    ])
    expect(licenceWarnings({ share_alike: true, attribution_required: true })).toEqual([])
    expect(licenceWarnings(null)).toEqual([])
    expect(licenceNotes({ non_commercial: true, share_alike: true, attribution_required: true })).toEqual(['share-alike', 'attribution required'])
    expect(licenceNotes(undefined)).toEqual([])
  })

  it('reads truncation, skipped items and the revision', () => {
    const v = antiCopyView({
      status: 'partial',
      truncated: [{ track: 'a', notes_dropped: 10 }, { item_id: ITEM, notes_dropped: 5, lines_dropped: 2 }],
      not_checked: [{ item_id: ITEM2, reason: 'no note data' }],
      generated: { lines_not_measured: ['b'], lines_not_checked: ['z'] },
      revision: { requested: true, stopped: 'budget' },
    })
    expect(v.truncated).toEqual(['track a: 10 notes dropped', `${ITEM}: 5 notes dropped, 2 lines dropped`])
    expect(v.notChecked).toEqual([{ itemId: ITEM2, reason: 'no note data' }])
    expect(v.linesNotMeasured).toEqual(['b'])
    expect(v.linesNotChecked).toEqual(['z'])
    expect(v.revisionRequested).toBe(true)
    expect(v.revisionStopped).toBe('budget')
  })

  it('returns null for jobs without a dossier', () => {
    expect(dossierResult(null)).toBeNull()
    expect(dossierResult(composeJob({ ok: true }))).toBeNull()
    expect(dossierResult({ kind: 'render', result: result({ status: 'checked' }) })).toBeNull()
    expect(dossierResult(composeJob(result({ status: 'checked' })))?.dossierId).toBe(DOS)
  })

  it('links only http(s) URLs', () => {
    expect(citationHref({ url: 'https://example.org/a' })).toBe('https://example.org/a')
    expect(citationHref({ url: 'javascript:alert(1)' })).toBeNull()
    expect(citationHref({ url: 'data:text/html,x' })).toBeNull()
    expect(citationHref({ url: 'not a url' })).toBeNull()
    expect(citationHref({ dataset: 'x' })).toBeNull()
    expect(citationText({ dataset: 'd', path: 'p.krn' })).toBe('d: p.krn')
    expect(citationText({ user_file: 'a.mid' })).toBe('user file: a.mid')
  })
})

describe('api client: dossiers', () => {
  it('lists and gets dossiers by encoded id', async () => {
    const fetchImpl = vi.fn(async (url: string) =>
      url.endsWith('/dossiers') ? json({ total: 0, dossiers: [] }) : json(DETAIL),
    )
    const api = createApi('http://127.0.0.1:8765/', fetchImpl)
    expect(await api.dossiers()).toEqual({ total: 0, dossiers: [] })
    expect(await api.dossier('../x')).toEqual(DETAIL)
    expect(fetchImpl.mock.calls.map(c => c[0])).toEqual([
      'http://127.0.0.1:8765/dossiers',
      'http://127.0.0.1:8765/dossiers/..%2Fx',
    ])
  })

  it('reports a missing dossier as a 404 ApiError', async () => {
    const api = createApi('http://x', async () => json({ detail: 'unknown dossier id' }, 404))
    await expect(api.dossier(DOS)).rejects.toMatchObject({ status: 404, message: 'unknown dossier id' })
  })
})

describe('studio compose with a dossier', () => {
  it('sends a valid id, omits an empty one and refuses a malformed one', async () => {
    const compose = vi.fn(async () => {
      throw new ApiError('stop here', 500)
    })
    const s = createStudio(apiWith({ compose, jobs: vi.fn(async () => ({ total: 0, limit: 20, offset: 0, jobs: [] })), history: vi.fn(async () => ({ total: 0, limit: 20, offset: 0, jobs: [] })) }))
    s.state.compose.prompt = 'x'
    await s.compose()
    expect(compose).toHaveBeenLastCalledWith({ prompt: 'x', provider: 'rule-based', max_iters: 3, sample_rate: 48000 })
    s.state.compose.dossier = ` ${DOS} `
    await s.compose()
    expect(compose).toHaveBeenLastCalledWith({ prompt: 'x', provider: 'rule-based', max_iters: 3, sample_rate: 48000, dossier: DOS })
    s.state.compose.dossier = 'dos-nope'
    await s.compose()
    expect(compose).toHaveBeenCalledTimes(2)
    expect(s.state.jobError).toMatch(/dossier id/)
  })
})

describe('ComposePanel dossier field', () => {
  function mountPanel(dossiers: Api['dossiers']) {
    const api = apiWith({ dossiers })
    const studio = createStudio(api)
    studio.state.backend = {
      api_version: '1',
      versions: {},
      providers: [{ name: 'rule-based', available: true, enabled: true, is_ai: false, paid_api: false }],
      default_provider: 'rule-based',
      limits: { max_prompt_chars: 4000, max_compose_iters: 6, sample_rates: [48000], max_duration_s: 1200 },
    }
    studio.state.compose.prompt = 'a waltz'
    const wrapper = mount(ComposePanel, {
      attachTo: document.body,
      global: { provide: { [STUDIO_KEY as symbol]: studio, [API_KEY as symbol]: api } },
    })
    return { wrapper, studio }
  }

  it('suggests listed dossiers as text and blocks a malformed id', async () => {
    const { wrapper } = mountPanel(vi.fn(async () => ({
      total: 1,
      dossiers: [{ id: DOS, request: { composer: XSS }, items: 3, updated_at: '', content_hash: '', non_commercial: true, share_alike: false }],
    })))
    await flushPromises()
    const opt = wrapper.find('datalist option')
    expect(opt.attributes('value')).toBe(DOS)
    expect(opt.text()).toContain(XSS) // literal text, not markup
    expect(wrapper.find('datalist img').exists()).toBe(false)

    const input = wrapper.find('[data-testid="compose-dossier"]')
    const button = wrapper.find('[data-testid="compose-button"]')
    expect(button.attributes('disabled')).toBeUndefined()
    await input.setValue('dos-XYZ')
    expect(input.attributes('aria-invalid')).toBe('true')
    expect(wrapper.find('[data-testid="compose-dossier-hint"]').text()).toMatch(/Not a dossier id/)
    expect(button.attributes('disabled')).toBeDefined()
    await input.setValue(DOS)
    expect(input.attributes('aria-invalid')).toBe('false')
    expect(wrapper.find('[data-testid="compose-dossier-hint"]').text()).toContain('3 items')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(document.querySelector('img')).toBeNull()
  })

  it('labels no-derivatives and shows NC/ND as a warning for the chosen dossier (#230)', async () => {
    const { wrapper } = mountPanel(vi.fn(async () => ({
      total: 3,
      truncated: true,
      dossiers: [{ id: DOS, request: { composer: 'Test' }, items: 1, updated_at: '', content_hash: '', non_commercial: true, share_alike: true, no_derivatives: true }],
    })))
    await flushPromises()
    expect(wrapper.find('datalist option').text()).toBe('composer: Test · 1 items · non-commercial · no derivatives · share-alike')
    expect(wrapper.find('[data-testid="compose-dossier-hint"]').text()).toMatch(/1 in the store\s*\(more are not listed: type their id\)/)
    expect(wrapper.find('[data-testid="compose-dossier-licence-warning"]').exists()).toBe(false)
    await wrapper.find('[data-testid="compose-dossier"]').setValue(DOS)
    const warn = wrapper.find('[data-testid="compose-dossier-licence-warning"]')
    expect(warn.classes()).toContain('warning-text')
    expect(warn.text()).toBe('non-commercial: not for commercial use; no derivatives: do not share changed or derived versions')
  })

  it('still accepts a typed id when the server cannot list dossiers', async () => {
    const { wrapper } = mountPanel(vi.fn(async () => {
      throw new ApiError('Not Found', 404)
    }))
    await flushPromises()
    expect(wrapper.findAll('datalist option')).toHaveLength(0)
    await wrapper.find('[data-testid="compose-dossier"]').setValue(DOS)
    expect(wrapper.find('[data-testid="compose-button"]').attributes('disabled')).toBeUndefined()
  })
})

describe('DossierResultPanel', () => {
  it('is absent for a compose job without a dossier', () => {
    const { wrapper } = mountResult(composeJob({ ok: true }))
    expect(wrapper.find('[data-testid="dossier-result"]').exists()).toBe(false)
  })

  it('renders each anti-copy status distinctly; only an unflagged checked looks like a pass', async () => {
    const seen = new Map<string, { tone: string | undefined, cls: string | undefined, text: string }>()
    for (const [key, ac] of Object.entries({
      checked: { status: 'checked', flagged: false },
      flagged: { status: 'checked', flagged: true, flagged_items: [ITEM] },
      partial: { status: 'partial', flagged: false },
      not_measured: { status: 'not_measured', flagged: false, reason: 'every generated line is too short to measure' },
      not_checked: { status: 'not_checked', flagged: false, reason: 'no reference note data available' },
    })) {
      const { wrapper } = mountResult(composeJob(result(ac)))
      await flushPromises()
      const st = wrapper.find('[data-testid="anti-copy-status"]')
      expect(st.attributes('role')).toBe('status')
      seen.set(key, { tone: st.attributes('data-tone'), cls: st.attributes('class'), text: st.text() })
      wrapper.unmount()
    }
    expect(new Set([...seen.values()].map(v => v.text)).size).toBe(5)
    expect(seen.get('checked')).toMatchObject({ tone: 'pass' })
    expect(seen.get('checked')?.cls).toContain('ok-text')
    expect(seen.get('flagged')).toMatchObject({ tone: 'flagged' })
    expect(seen.get('flagged')?.cls).toContain('error-text')
    for (const k of ['partial', 'not_measured', 'not_checked']) {
      const v = seen.get(k)!
      expect(v.tone).toBe('incomplete')
      expect(v.cls).toContain('warning-text')
      expect(v.cls).not.toContain('ok-text')
      expect(v.text).toMatch(/not a pass/)
    }
  })

  it('shows cited items, flagged overlap, skipped items, truncation and warnings as text', async () => {
    const ac = {
      status: 'partial',
      flagged: true,
      flagged_items: [ITEM],
      references: [{
        item_id: ITEM,
        status: 'checked',
        melodic_ngram_containment: 0.8,
        rhythm_ngram_containment: null,
        longest_common_interval_run: 12,
        flags: ['melodic_ngram:a'],
        notices: [],
        flagged: true,
      }],
      not_checked: [{ item_id: ITEM2, reason: XSS }],
      truncated: [{ track: XSS, notes_dropped: 3 }],
      generated: { lines_not_measured: [], lines_not_checked: [] },
      revision: { requested: true },
    }
    const dossier = vi.fn(async () => DETAIL)
    const { wrapper } = mountResult(composeJob(result(ac, { warnings: [`anti-copy: ${XSS}`] })), dossier)
    await flushPromises()
    expect(dossier).toHaveBeenCalledWith(DOS)
    const text = wrapper.text()
    // title, source, licence, link
    expect(text).toContain(XSS)
    expect(text).toContain('fake/scores: chorale.krn')
    expect(text).toContain('CC-BY-NC-SA-4.0 (share-alike)')
    // non-commercial is a warning in plain words, on the item and on the piece
    const itemWarnings = wrapper.findAll('[data-testid="item-licence-warning"]')
    expect(itemWarnings.map(w => w.text())).toEqual(['non-commercial: not for commercial use'])
    expect(itemWarnings[0]!.classes()).toContain('warning-text')
    const pieceWarnings = wrapper.find('[data-testid="dossier-licence-warnings"]')
    expect(pieceWarnings.classes()).toContain('warning-text')
    expect(pieceWarnings.text()).toContain('non-commercial: not for commercial use')
    expect(wrapper.find('[data-testid="dossier-licence"]').text()).toContain('CC-BY-NC-SA-4.0, share-alike')
    const link = wrapper.find('[data-testid="dossier-items"] a')
    expect(link.attributes('href')).toBe('https://example.org/page')
    expect(link.attributes('rel')).toBe('noopener noreferrer')
    // anti-copy details
    expect(wrapper.find('[data-testid="anti-copy-references"]').text()).toContain('melodic 0.8, rhythm n/a, longest common run 12')
    expect(wrapper.find('[data-testid="anti-copy-not-checked"]').text()).toContain(XSS)
    expect(wrapper.find('[data-testid="anti-copy-truncated"]').text()).toContain(`track ${XSS}: 3 notes dropped`)
    expect(wrapper.find('[data-testid="dossier-warnings"]').text()).toContain(`anti-copy: ${XSS}`)
    expect(text).toMatch(/not legal guarantees/)
    expect(text).toMatch(/revision was requested/)
    // nothing was parsed as HTML
    expect(document.querySelector('img')).toBeNull()
    expect(wrapper.html()).not.toContain('<img')
    await nextTick()
    expect((window as unknown as Record<string, unknown>).__pwned).toBeUndefined()
  })

  it('falls back to ids when the dossier is gone', async () => {
    const { wrapper } = mountResult(
      composeJob(result({ status: 'not_checked', reason: 'x' })),
      vi.fn(async () => {
        throw new ApiError('unknown dossier id', 404)
      }),
    )
    await flushPromises()
    expect(wrapper.find('[data-testid="dossier-items-error"]').text()).toMatch(/no longer in the local reference store/)
    expect(wrapper.find('[data-testid="dossier-items"]').text()).toContain(ITEM)
  })

  it('says so when nothing was cited', async () => {
    const r = result({ status: 'not_checked' })
    ;(r.dossier as Record<string, unknown>).items_cited = []
    const { wrapper } = mountResult(composeJob(r))
    await flushPromises()
    expect(wrapper.text()).toContain('The composer cited no dossier items.')
  })
})
