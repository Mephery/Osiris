import { describe, expect, it } from 'vitest'
import { libelleSourceLinux, SOURCES_LINUX } from './sourcesLinux'

describe('sources Linux du catalogue', () => {
  it('connaît les cinq sources acceptées par OSIRIS', () => {
    expect(SOURCES_LINUX.map(s => s.valeur)).toEqual(['apt', 'depot', 'deb', 'snap', 'utilisateur'])
  })
  it("une entrée sans source est un paquet Ubuntu (catalogue d'avant la migration)", () => {
    expect(libelleSourceLinux(undefined)).toBe('Ubuntu')
    expect(libelleSourceLinux('snap')).toBe('Snap')
  })
})
