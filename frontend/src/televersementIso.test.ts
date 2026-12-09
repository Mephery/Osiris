// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { describe, expect, it } from 'vitest'
import { devinerImage, formatOctets, tempsRestant, versionValide } from './televersementIso'

describe('devinerImage', () => {
  it('reconnaît les ISO de Microsoft, Ubuntu et Debian', () => {
    expect(devinerImage('Win11_25H2_French_x64.iso')).toEqual({ os: 'windows', name: 'Windows 11 25H2', version: '25H2', wim_name: '' })
    expect(devinerImage('Windows_Server_2025_eval_x64.iso')).toMatchObject({ os: 'windows', version: '2025', wim_name: 'server2025.wim' })
    expect(devinerImage('ubuntu-24.04.4-desktop-amd64.iso')).toMatchObject({ os: 'ubuntu', version: '24.04.4' })
    expect(devinerImage('debian-12.8.0-amd64-netinst.iso')).toMatchObject({ os: 'debian', version: '12.8.0' })
  })
  it('un nom inconnu ne devine rien', () => {
    expect(devinerImage('image-client.iso')).toEqual({})
  })
  it('les versions devinées passent la règle du serveur', () => {
    for (const f of ['Win11_25H2_French_x64.iso', 'ubuntu-24.04.4-desktop-amd64.iso', 'Windows_Server_2025_eval_x64.iso']) {
      expect(versionValide(devinerImage(f).version!)).toBe(true)
    }
    expect(versionValide('../etc')).toBe(false)
  })
})

describe('affichage de l’envoi', () => {
  it('tailles lisibles', () => {
    expect(formatOctets(7746467840)).toBe('7,2 Go')
    expect(formatOctets(5 * 1024 ** 2)).toBe('5 Mo')
  })
  it('temps restant au débit mesuré', () => {
    expect(tempsRestant(1000, 4000, 10)).toBe('30 s')
    expect(tempsRestant(100, 10000, 10)).toBe('16 min 30 s')
    expect(tempsRestant(100, 10000, 1)).toBe('')
  })
})
