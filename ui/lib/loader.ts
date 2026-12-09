/**
 * Latest-wins async loading for the read-only screens: when a newer request starts (a new
 * search, another profile), the answer of an older one is dropped instead of overwriting it.
 */
import { markRaw, reactive } from 'vue'
import { ApiError } from './api'

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

export interface Loader<A extends unknown[], T> {
  readonly state: { data: T | null, error: string | null, loading: boolean }
  /** Resolves true when this call's result was applied, false when a newer call superseded it. */
  load: (...args: A) => Promise<boolean>
  /** Forget the data and drop any in-flight answer. */
  reset: () => void
}

export function createLoader<A extends unknown[], T>(fn: (...args: A) => Promise<T>): Loader<A, T> {
  const state = reactive({ data: null as T | null, error: null as string | null, loading: false })
  let seq = 0
  async function load(...args: A): Promise<boolean> {
    const mine = ++seq
    state.loading = true
    try {
      const data = await fn(...args)
      if (mine !== seq) return false
      // large read-only payloads (profiles, analysis) need no deep reactivity
      state.data = (data !== null && typeof data === 'object' ? markRaw(data as object) : data) as never
      state.error = null
      return true
    }
    catch (e) {
      if (mine !== seq) return false
      state.error = errorMessage(e)
      return true
    }
    finally {
      if (mine === seq) state.loading = false
    }
  }
  function reset() {
    seq++
    state.data = null
    state.error = null
    state.loading = false
  }
  return { state: state as Loader<A, T>['state'], load, reset }
}
