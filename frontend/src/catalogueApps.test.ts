// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { correspondRecherche, grouperParCategorie, resumeWindows } from './catalogueApps'

const ws = { name: 'WithSecure', category: 'security', install_type: 'msi', installer_file: 'ElementsAgent.msi' }
const chrome = { name: 'Google Chrome', category: 'browser', install_type: 'winget', winget_id: 'Google.Chrome', apt_package: 'google-chrome-stable' }
const brave = { name: 'Brave', category: 'browser', install_type: 'winget', apt_package: 'brave-browser' }
const bizarre = { name: 'Zeta', category: 'inconnue' }

describe('correspondRecherche', () => {
  it('cherche dans le nom, sans casse ni accents', () => {
    expect(correspondRecherche({ name: 'Sécurité Pro', category: 'x' }, 'securite')).toBe(true)
    expect(correspondRecherche(ws, 'withs')).toBe(true)
  })
  it("cherche aussi l'ID winget, le fichier et le paquet Linux", () => {
    expect(correspondRecherche(chrome, 'google.chr')).toBe(true)
    expect(correspondRecherche(ws, 'elementsagent')).toBe(true)
    expect(correspondRecherche(brave, 'brave-browser')).toBe(true)
    expect(correspondRecherche(brave, 'chrome')).toBe(false)
  })
  it('une recherche vide garde tout', () => {
    expect(correspondRecherche(brave, '  ')).toBe(true)
  })
})

describe('grouperParCategorie', () => {
  it("suit l'ordre des catégories, trie par nom, met l'inconnu à la fin", () => {
    const g = grouperParCategorie([bizarre, ws, chrome, brave])
    expect(g.map(x => x.categorie)).toEqual(['browser', 'security', 'inconnue'])
    expect(g[0].apps.map(a => a.name)).toEqual(['Brave', 'Google Chrome'])
  })
})

describe('resumeWindows', () => {
  it('dit comment Windows installe, ou rien', () => {
    expect(resumeWindows(chrome)).toBe('Google.Chrome')
    expect(resumeWindows(ws)).toBe('MSI · ElementsAgent.msi')
    expect(resumeWindows(brave)).toBeNull()
  })
})
