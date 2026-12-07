// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import {
  avertissementAvantEnregistrement, enLignes, libelleProvenance, libelleRetrait,
  modifications, saisieInitiale, type GroupeReglages, type Reglage,
} from './reglagesServeur'

const reglage = (r: Partial<Reglage>): Reglage => ({
  cle: 'X', libelle: 'X', aide: '', genre: 'texte', secret: false, avance: false,
  exemple: '', defaut: '', valeur: '', renseigne: false, provenance: 'vide',
  fichier_remplace: false, modifie_le: null, modifie_par: '', ...r,
})

const zabbix: GroupeReglages = {
  id: 'zabbix', titre: 'Supervision Zabbix', reglages: [
    reglage({ cle: 'ZABBIX_API_URL', valeur: 'https://zbx/api_jsonrpc.php', provenance: 'fichier' }),
    reglage({ cle: 'ZABBIX_API_TOKEN', secret: true, valeur: null, renseigne: true, provenance: 'fichier' }),
    reglage({ cle: 'ZABBIX_PROXY_MAP', genre: 'lignes', valeur: '192.0.2.10=proxy-a,192.0.2.20=proxy-b' }),
    reglage({ cle: 'ZABBIX_SUBGROUP_BY_ORG', genre: 'booleen', valeur: '' }),
  ],
}

describe('saisieInitiale', () => {
  it('le secret part vide, les proxys une ligne par site', () => {
    const s = saisieInitiale(zabbix)
    expect(s.ZABBIX_API_TOKEN).toBe('')
    expect(s.ZABBIX_PROXY_MAP).toBe('192.0.2.10 = proxy-a\n192.0.2.20 = proxy-b')
  })
})

describe('modifications', () => {
  it("rien touché : rien envoyé (le .env continue de s'appliquer)", () => {
    expect(modifications(zabbix, saisieInitiale(zabbix))).toEqual({})
  })
  it("un secret vide n'est pas envoyé, un secret saisi l'est", () => {
    const s = saisieInitiale(zabbix)
    expect(modifications(zabbix, { ...s, ZABBIX_API_TOKEN: '  ' })).toEqual({})
    expect(modifications(zabbix, { ...s, ZABBIX_API_TOKEN: 'neuf' })).toEqual({ ZABBIX_API_TOKEN: 'neuf' })
  })
  it('les proxys : espaces et lignes vides ne comptent pas comme un changement', () => {
    const s = saisieInitiale(zabbix)
    expect(modifications(zabbix, { ...s, ZABBIX_PROXY_MAP: '192.0.2.10=proxy-a\n\n 192.0.2.20 =proxy-b ' })).toEqual({})
    expect(Object.keys(modifications(zabbix, { ...s, ZABBIX_PROXY_MAP: '192.0.2.10=proxy-a' }))).toEqual(['ZABBIX_PROXY_MAP'])
  })
  it('une case cochée part en « 1 »', () => {
    const s = saisieInitiale(zabbix)
    expect(modifications(zabbix, { ...s, ZABBIX_SUBGROUP_BY_ORG: '1' })).toEqual({ ZABBIX_SUBGROUP_BY_ORG: '1' })
  })
  it('vider un champ est une modification (vider GLPI coupe l’agent)', () => {
    const s = saisieInitiale(zabbix)
    expect(modifications(zabbix, { ...s, ZABBIX_API_URL: '' })).toEqual({ ZABBIX_API_URL: '' })
  })
})

describe('provenance', () => {
  it('dit quand une saisie remplace une ligne du .env', () => {
    expect(libelleProvenance(reglage({ provenance: 'interface', fichier_remplace: true }))).toMatch(/remplace.*\.env/)
    expect(libelleProvenance(reglage({ provenance: 'fichier' }))).toMatch(/\.env/)
    expect(libelleProvenance(reglage({ provenance: 'vide', genre: 'booleen' }))).toBe('Valeur par défaut')
  })
  it('le lien de retrait dit où l’on revient', () => {
    expect(libelleRetrait(reglage({ provenance: 'fichier' }))).toBeNull()
    expect(libelleRetrait(reglage({ provenance: 'interface', fichier_remplace: true }))).toMatch(/\.env/)
    expect(libelleRetrait(reglage({ provenance: 'interface', defaut: 'X' }))).toMatch(/défaut/)
  })
})

describe('enLignes / avertissement', () => {
  it('vide reste vide', () => expect(enLignes('')).toBe(''))
  it('prévient du rescellement quand l’adresse HTTPS change, seulement elle', () => {
    const https: GroupeReglages = { id: 'https', titre: '', reglages: [] }
    expect(avertissementAvantEnregistrement(https, { OSIRIS_URL_HTTPS: 'https://a' })).toMatch(/rescell/)
    expect(avertissementAvantEnregistrement(https, {})).toBeNull()
    expect(avertissementAvantEnregistrement(zabbix, { ZABBIX_API_URL: 'x' })).toBeNull()
  })
})
