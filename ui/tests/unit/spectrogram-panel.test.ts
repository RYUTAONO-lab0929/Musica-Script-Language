import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import SpectrogramPanel from '~/components/SpectrogramPanel.vue'
import { STUDIO_KEY } from '~/composables/useStudio'
import { ApiError, createApi, type Api } from '~/lib/api'
import { createStudio } from '~/lib/studio'
import type { Job } from '~/lib/types'

const ID = 'b'.repeat(32)
const SPEC = { sample_rate: 1, frame_times_s: [0], band_edges_hz: [1, 2], db: [[0]], db_floor: -120, method: 'm' }
const ANSWER = { job_id: ID, file: 'mix.wav', analysis: null, analysis_note: null, spectrogram: SPEC }

function mix(): Job {
  return {
    id: ID,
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
    files: { mix: `/jobs/${ID}/files/mix.wav`, stems: {}, ir: null, source: null },
    url: '',
  }
}

function setup(analyze: Api['analyze']) {
  const real = createApi('http://127.0.0.1:8765', async () => {
    throw new Error('unexpected network call')
  })
  const api: Api = { ...real, analyze }
  const studio = createStudio(api, { pollIntervalMs: 0 })
  const wrapper = mount(SpectrogramPanel, { global: { provide: { [STUDIO_KEY as symbol]: studio } } })
  return { studio, wrapper }
}

describe('SpectrogramPanel retry button (#174)', () => {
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
})
