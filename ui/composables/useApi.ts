import { inject, type InjectionKey, type Ref } from 'vue'
import type { Api } from '~/lib/api'
import type { Route, ViewId } from '~/lib/navigation'

export const API_KEY: InjectionKey<Api> = Symbol('api')

export interface Nav {
  route: Ref<Route>
  /** Change the screen (and the URL hash). */
  go: (view: ViewId, param?: string | null) => void
}

export const NAV_KEY: InjectionKey<Nav> = Symbol('nav')

export function useApi(): Api {
  const api = inject(API_KEY)
  if (!api) throw new Error('useApi() called outside the app provider')
  return api
}

export function useNav(): Nav {
  const nav = inject(NAV_KEY)
  if (!nav) throw new Error('useNav() called outside the app provider')
  return nav
}
