import { describe, expect, it } from 'vitest'
import { avecPrefixe, commandeSsh, ecartAvecLaFiche, provenanceAdresse, type AdresseMachine } from './adresseMachine'

const base: AdresseMachine = { ip: '192.0.2.10', ips: ['192.0.2.10'], source: 'constatee', le: null, compte: 'humans' }

describe('adresse de la machine', () => {
  it('seule une adresse lue en direct est présentée comme sûre', () => {
    expect(provenanceAdresse(base).sure).toBe(true)
    expect(provenanceAdresse({ ...base, source: 'remontee' }).sure).toBe(false)
    expect(provenanceAdresse({ ...base, source: 'declaree' }).sure).toBe(false)
  })

  it('une adresse remontée dit de quand elle date', () => {
    const p = provenanceAdresse({ ...base, source: 'remontee', le: '2026-10-09T08:12:00+00:00' })
    expect(p.texte).toMatch(/09\/10/)
    expect(p.texte).toMatch(/DHCP/)
  })

  it('la commande SSH vise le compte du profil', () => {
    expect(commandeSsh(base)).toBe('ssh humans@192.0.2.10')
    expect(commandeSsh({ ...base, compte: '' })).toBe('')
    expect(commandeSsh({ ...base, ip: '' })).toBe('')
  })
})

describe('ecartAvecLaFiche', () => {
  const base: AdresseMachine = { ip: '192.0.2.99', ips: ['192.0.2.99'], source: 'constatee', le: null, compte: '', declaree: '192.0.2.50' }
  it("signale l'adresse vue en direct quand la fiche en déclare une autre", () => {
    expect(ecartAvecLaFiche(base)).toBe('192.0.2.99')
  })
  it('se tait si la carte porte aussi la déclarée, sans direct, ou sans déclarée', () => {
    expect(ecartAvecLaFiche({ ...base, ips: ['192.0.2.99', '192.0.2.50'] })).toBeNull()
    expect(ecartAvecLaFiche({ ...base, source: 'remontee' })).toBeNull()
    expect(ecartAvecLaFiche({ ...base, declaree: '' })).toBeNull()
  })
})

describe('avecPrefixe', () => {
  it("reprend le préfixe de l'ancienne déclaration", () => {
    expect(avecPrefixe('192.0.2.99', '192.0.2.50/24')).toBe('192.0.2.99/24')
    expect(avecPrefixe('192.0.2.99', '')).toBe('192.0.2.99')
  })
})
