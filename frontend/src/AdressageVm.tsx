// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useState } from 'react'
import { toast } from 'sonner'
import type { Machine } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'
import { avecPrefixe } from './adresseMachine'

const API_URL = import.meta.env.VITE_API_URL ?? ''

/** Corriger l'adressage DÉCLARÉ d'une VM (renumérotée à la main, par exemple).
 *
 *  Il n'entre dans la VM qu'à sa création : le changer ici ne touche pas la VM,
 *  ni maintenant ni au redéploiement (vérifié le 03/12). Il sert à la fiche, à
 *  l'hôte Zabbix et aux adresses occupées du formulaire de création. Jusqu'au
 *  03/12, il ne se corrigeait qu'en base. */
export function AdressageVm({ machine, token, ecart, onModifie }: {
  machine: Machine
  token: string
  /** Adresse vue en direct qui contredit la fiche, ou null. */
  ecart: string | null
  onModifie: () => void
}) {
  const initial = () => ({
    ip_cidr: machine.ip_cidr ?? '', gateway: machine.gateway ?? '', dns_servers: machine.dns_servers ?? '',
  })
  const [ouvert, setOuvert] = useState(false)
  const [form, setForm] = useState(initial)
  const [envoi, setEnvoi] = useState(false)

  const ouvrir = (ip?: string) => {
    const f = initial()
    setForm(ip ? { ...f, ip_cidr: avecPrefixe(ip, f.ip_cidr) } : f)
    setOuvert(true)
  }

  const enregistrer = (e: React.FormEvent) => {
    e.preventDefault()
    setEnvoi(true)
    fetch(`${API_URL}/machines/${machine.mac}`, {
      method: 'PATCH',
      headers: { ...authHeader(token), 'Content-Type': 'application/json' },
      body: JSON.stringify(form),
    })
      .then(r => lireReponse(r, 'Adressage refusé'))
      .then(() => {
        toast.success(`Adressage de ${machine.hostname} mis à jour sur la fiche`)
        setOuvert(false)
        onModifie()
      })
      .catch((err: Error) => toast.error(err.message))
      .finally(() => setEnvoi(false))
  }

  if (!ouvert) return (
    <div className="space-y-1">
      {ecart && (
        <p className="text-[10px] text-amber-400">
          La fiche déclare {machine.ip_cidr?.split('/')[0]}, mais la VM porte {ecart}.{' '}
          <button type="button" onClick={() => ouvrir(ecart)} className="underline cursor-pointer hover:text-amber-300">
            Reprendre l'adresse constatée
          </button>
        </p>
      )}
      <button type="button" onClick={() => ouvrir()}
        title="Corriger l'adressage enregistré sur la fiche (ne modifie pas la VM)"
        className="osiris-btn-ghost text-[10px] px-2 py-1 border border-slate-700 rounded">
        Modifier l'adressage déclaré…
      </button>
    </div>
  )

  return (
    <form onSubmit={enregistrer} className="border border-slate-700 rounded p-3 space-y-2">
      <p className="text-[9px] uppercase tracking-widest text-slate-500">Adressage déclaré</p>
      <p className="text-[11px] text-amber-400/90 leading-relaxed">
        Met à jour la fiche OSIRIS seulement : la VM n'est pas modifiée, ni maintenant ni au redéploiement
        (son adresse ne lui est donnée qu'à la création). Pour changer l'adresse de la VM, faites-le dans la VM,
        puis reportez-la ici.
      </p>
      <input autoFocus placeholder="Adresse/préfixe (ex : 192.0.2.60/24) — vide = DHCP" value={form.ip_cidr}
        onChange={e => setForm({ ...form, ip_cidr: e.target.value })} className="osiris-input text-xs font-mono w-full" />
      <div className="flex gap-2">
        <input placeholder="Passerelle" value={form.gateway}
          onChange={e => setForm({ ...form, gateway: e.target.value })} className="osiris-input text-xs font-mono flex-1 min-w-0" />
        <input placeholder="DNS (séparés par ,)" value={form.dns_servers}
          onChange={e => setForm({ ...form, dns_servers: e.target.value })} className="osiris-input text-xs font-mono flex-1 min-w-0" />
      </div>
      <p className="text-[10px] text-slate-600">
        Si la VM est supervisée, la nouvelle adresse est aussi reportée sur son hôte Zabbix (résultat dans le journal).
      </p>
      <div className="flex justify-end gap-2">
        <button type="button" onClick={() => setOuvert(false)} className="osiris-btn-ghost text-xs">Annuler</button>
        <button type="submit" disabled={envoi} className="osiris-btn text-xs px-3 disabled:opacity-40">
          {envoi ? '…' : 'Enregistrer'}
        </button>
      </div>
    </form>
  )
}
