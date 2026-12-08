import { inject, type InjectionKey } from 'vue'
import type { Studio } from '~/lib/studio'

export const STUDIO_KEY: InjectionKey<Studio> = Symbol('studio')

export function useStudio(): Studio {
  const studio = inject(STUDIO_KEY)
  if (!studio) throw new Error('useStudio() called outside the studio provider')
  return studio
}
