import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import SpectrogramPanel from '~/components/SpectrogramPanel.vue'
import { STUDIO_KEY } from '~/composables/useStudio'
import { ApiError, createApi, type Api } from '~/lib/api'
import { createStudio } from '~/lib/studio'
import type { Job } from '~/lib/types'

const ID = 'b'.repeat(32)
const SPEC = { sample_rate: 1, frame_times_s: [0], band_edges_hz: [1, 2], db: [[0]], db_floor: -120, method: 'm' }
const ANSWER = { job_id: ID, file: 'mix.wav', analysis: null, analysis_note: null, spectrogram: SPEC }

function mix(id = ID): Job {
  return {
    id,
    kind: 'render',
    status: 'completed',
    created_at: 0,
    started_at: 0,
    finished_at: 1,
    progress: null,
    provider: null,
    iterations: null,
    analysis_summary: { duration_s: 1 },
    result: {},
    error: null,
    files: { mix: `/jobs/${id}/files/mix.wav`, stems: {}, ir: null, source: null },
    url: '',
  }
}

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function setup(analyze: Api['analyze']) {
  const real = createApi('http://127.0.0.1:8765', async () => {
    throw new Error('unexpected network call')
  })
  const api: Api = { ...real, analyze }
  const studio = createStudio(api, { pollIntervalMs: 0 })
  const wrapper = mount(SpectrogramPanel, { attachTo: document.body, global: { provide: { [STUDIO_KEY as symbol]: studio } } })
  return { studio, wrapper }
}

describe('SpectrogramPanel retry button (#174)', () => {
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('is absent while nothing failed', async () => {
    const { studio, wrapper } = setup(vi.fn(async () => ANSWER))
    expect(wrapper.find('[data-testid="spectrogram-retry"]').exists()).toBe(false)
    await studio.loadJob(mix(), false)
    await nextTick()
    expect(wrapper.find('[data-testid="spectrogram-retry"]').exists()).toBe(false)
  })

  it('shows after a failed request as a labelled button and retries on click', async () => {
    let n = 0
    const analyze = vi.fn(async () => {
      if (++n <= 1) throw new ApiError('boom', 500)
      return ANSWER
    })
    const { studio, wrapper } = setup(analyze)
    await studio.loadJob(mix(), false)
    await nextTick()
    const btn = wrapper.get('[data-testid="spectrogram-retry"]')
    expect(btn.element.tagName).toBe('BUTTON')
    expect(btn.attributes('type')).toBe('button')
    expect(btn.text()).toBe('Retry spectrogram')
    expect(btn.attributes('onclick')).toBeUndefined() // no inline handler (CSP)
    expect(wrapper.get('[data-testid="spectrogram-error"]').text()).toBe('boom')
    await btn.trigger('click')
    await vi.waitFor(() => expect(studio.state.output?.spectrogram).toEqual(SPEC))
    await nextTick()
    expect(analyze).toHaveBeenCalledTimes(2)
    expect(analyze).toHaveBeenLastCalledWith(ID)
    expect(wrapper.find('[data-testid="spectrogram-retry"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="spectrogram"]').exists()).toBe(true)
  })

  it('keeps the error row with a disabled button and keyboard focus while retrying (#178)', async () => {
    const pending = deferred<typeof ANSWER>()
    let n = 0
    const analyze = vi.fn(() => (++n === 1 ? Promise.reject(new ApiError('boom', 500)) : pending.promise))
    const { studio, wrapper } = setup(analyze as unknown as Api['analyze'])
    await studio.loadJob(mix(), false)
    await nextTick()
    const btn = wrapper.get('[data-testid="spectrogram-retry"]')
    expect(btn.attributes('disabled')).toBeUndefined()
    ;(btn.element as HTMLButtonElement).focus()
    expect(document.activeElement).toBe(btn.element)
    await btn.trigger('click')
    await nextTick()
    const heading = wrapper.get('#spectrogram-heading')
    expect(heading.attributes('tabindex')).toBe('-1')
    expect(document.activeElement).toBe(heading.element) // not <body>
    expect(wrapper.get('[data-testid="spectrogram-retry"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="spectrogram-error"]').exists()).toBe(false) // re-inserted if the retry fails
    pending.resolve(ANSWER)
    await vi.waitFor(() => expect(wrapper.find('[data-testid="spectrogram-retry"]').exists()).toBe(false))
    expect(document.activeElement).toBe(heading.element)
  })

  it('enables the button for a new output while the old output is still retrying (#178)', async () => {
    const OTHER = 'c'.repeat(32)
    const oldPending = deferred<typeof ANSWER>()
    const analyze = vi.fn((id: string) => {
      if (id === ID) return analyze.mock.calls.filter(c => c[0] === ID).length === 1 ? Promise.reject(new ApiError('boom', 500)) : oldPending.promise
      return Promise.reject(new ApiError('other boom', 500))
    })
    const { studio, wrapper } = setup(analyze as unknown as Api['analyze'])
    await studio.loadJob(mix(), false)
    await nextTick()
    await wrapper.get('[data-testid="spectrogram-retry"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-testid="spectrogram-retry"]').attributes('disabled')).toBeDefined()
    await studio.loadJob(mix(OTHER), false)
    await nextTick()
    expect(wrapper.get('[data-testid="spectrogram-error"]').text()).toBe('other boom')
    expect(wrapper.get('[data-testid="spectrogram-retry"]').attributes('disabled')).toBeUndefined()
    oldPending.resolve(ANSWER)
  })

  it('shows Retrying… while gated, and no ancestor of the status line is aria-busy (#181)', async () => {
    const gate = deferred<typeof ANSWER>()
    let n = 0
    const analyze = vi.fn(() => (++n === 1 ? Promise.reject(new ApiError('boom', 500)) : gate.promise))
    const { studio, wrapper } = setup(analyze as unknown as Api['analyze'])
    await studio.loadJob(mix(), false)
    await nextTick()
    const status = wrapper.get('[data-testid="spectrogram-status"]')
    expect(status.attributes('role')).toBe('status')
    expect(status.text()).toBe('')
    await wrapper.get('[data-testid="spectrogram-retry"]').trigger('click')
    await nextTick()
    // the retry is paused at the gate
    expect(status.text()).toBe('Retrying…')
    expect(status.element.closest('[aria-busy="true"]')).toBeNull() // itself and every ancestor
    expect(wrapper.element.querySelector('[aria-busy="true"]')).not.toBeNull() // busy is still signalled, on the error row
    gate.resolve(ANSWER)
    await vi.waitFor(() => expect(status.text()).toBe(''))
    expect(wrapper.element.querySelector('[aria-busy="true"]')).toBeNull()
  })

  it('announces a failed retry again, with a prefix, even for the same message (#181)', async () => {
    const pending = [deferred<typeof ANSWER>(), deferred<typeof ANSWER>()]
    let n = 0
    const analyze = vi.fn(() => (++n === 1 ? Promise.reject(new ApiError('boom', 500)) : pending[n - 2]!.promise))
    const { studio, wrapper } = setup(analyze as unknown as Api['analyze'])
    await studio.loadJob(mix(), false)
    await nextTick()
    expect(wrapper.get('[data-testid="spectrogram-error"]').text()).toBe('boom')
    for (let i = 0; i < 2; i++) {
      const before = wrapper.get('[data-testid="spectrogram-error"]').element
      await wrapper.get('[data-testid="spectrogram-retry"]').trigger('click')
      await nextTick()
      expect(wrapper.find('[data-testid="spectrogram-error"]').exists()).toBe(false)
      pending[i]!.reject(new ApiError('boom', 500))
      await vi.waitFor(() => expect(wrapper.find('[data-testid="spectrogram-error"]').exists()).toBe(true))
      const alert = wrapper.get('[role="alert"]')
      expect(alert.text()).toBe('Retry failed: boom')
      expect(alert.element).not.toBe(before) // a new node: assistive technology announces it
      expect(wrapper.get('[data-testid="spectrogram-retry"]').attributes('disabled')).toBeUndefined()
    }
  })
})
