// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useState } from 'react'
import type { AuditLogEntry } from './types'
import { ACTION_META, authHeader, formatMac, formatDetails } from './types'
import { IcoSearch, IcoRefresh } from './icons'
import { SkeletonRows } from './Skeleton'

const API_URL = import.meta.env.VITE_API_URL ?? ''

export function JournalTab({ token, onUnauthorized, nomDe, onOuvrirFiche }: {
  token: string
  onUnauthorized: () => void
  /** Nom d'hôte d'une MAC encore en base (tour UX J1 : on cherche des noms, pas des MAC). */
  nomDe?: (mac: string) => string | undefined
  onOuvrirFiche?: (mac: string) => void
}) {
  const [auditLogs, setAuditLogs]         = useState<AuditLogEntry[]>([])
  // Vrai dès le premier rendu : l'effet de montage n'a alors plus besoin de
  // basculer l'état de manière synchrone, ce que React 19 signale comme un
  // rendu en cascade. Filtrer et réinitialiser le basculent eux-mêmes.
  const [auditLoading, setAuditLoading]   = useState(true)
  const [auditFilterAction, setAuditFilterAction] = useState('')
  const [auditFilterEmail, setAuditFilterEmail]   = useState('')
  const [auditFilterMac, setAuditFilterMac]       = useState('')

  // Défauts fixes plutôt qu'un repli sur l'état des filtres : les boutons
  // « Filtrer » et « Reset » passent toujours les valeurs courantes en argument,
  // donc seul l'effet de montage (appel sans argument) utilise ces défauts, et
  // toujours avant toute saisie. Fermer sur l'état des filtres aurait obligé à
  // les lister en dépendance, et l'effet aurait alors tourné à chaque frappe.
  const fetchAuditLogs = useCallback((action = '', email = '', mac = '') => {
    const params = new URLSearchParams({ limit: '100' })
    if (action)  params.set('action', action)
    if (email)   params.set('user_email', email)
    if (mac)     params.set('mac', mac)
    fetch(`${API_URL}/audit-logs?${params}`, { headers: authHeader(token) })
      .then((res) => { if (res.status === 401) onUnauthorized(); return res.ok ? res.json() : [] })
      .then((data) => { setAuditLogs(Array.isArray(data) ? data : []); setAuditLoading(false) })
      .catch(() => setAuditLoading(false))
  }, [token, onUnauthorized])

  useEffect(() => { fetchAuditLogs() }, [token, fetchAuditLogs])

  return (
    <div className="osiris-table-wrap overflow-x-auto">
      <div className="flex flex-wrap items-center gap-2 px-5 py-3 border-b border-slate-800/80">
        <h2 className="text-xs font-bold uppercase tracking-widest text-slate-500 mr-auto">Journal d'activité</h2>
        <select value={auditFilterAction} onChange={e => setAuditFilterAction(e.target.value)}
          className="osiris-input text-[10px] py-1 w-40">
          <option value="">Toutes les actions</option>
          {Object.entries(ACTION_META).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
        </select>
        <input value={auditFilterEmail} onChange={e => setAuditFilterEmail(e.target.value)}
          placeholder="Utilisateur…" className="osiris-input text-[10px] py-1 w-36" />
        <input value={auditFilterMac} onChange={e => setAuditFilterMac(e.target.value)}
          placeholder="MAC…" className="osiris-input text-[10px] py-1 w-32 font-mono" />
        <button onClick={() => { setAuditLoading(true); fetchAuditLogs(auditFilterAction, auditFilterEmail, auditFilterMac) }}
          className="osiris-btn text-[10px]">
          {auditLoading ? '…' : <><IcoSearch cls="w-3 h-3 inline" /> Filtrer</>}
        </button>
        <button onClick={() => { setAuditFilterAction(''); setAuditFilterEmail(''); setAuditFilterMac(''); setAuditLoading(true); fetchAuditLogs('', '', '') }}
          className="osiris-btn-ghost text-[10px]">
          <IcoRefresh cls="w-3 h-3 inline" /> Reset
        </button>
      </div>
      {auditLoading ? (
        <SkeletonRows count={6} cols={5} />
      ) : auditLogs.length === 0 ? (
        <p className="text-slate-700 font-mono text-xs p-5">Aucune entrée de journal</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-800/80">
              {['Horodatage', 'Utilisateur', 'Action', 'Machine', 'Détails'].map(h => (
                <th key={h} className="text-left px-4 py-2.5 text-[10px] font-semibold uppercase tracking-widest text-slate-600 whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {auditLogs.map((entry) => {
              const meta = ACTION_META[entry.action] ?? { label: entry.action, cls: 'text-slate-500 border-slate-700' }
              return (
                <tr key={entry.id} className="osiris-row">
                  <td className="px-4 py-2.5 font-mono text-xs text-slate-500 whitespace-nowrap">
                    {new Date(entry.timestamp).toLocaleDateString('fr-FR', {
                      day: '2-digit', month: '2-digit', year: '2-digit',
                      hour: '2-digit', minute: '2-digit', second: '2-digit'
                    })}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-slate-400 whitespace-nowrap">{entry.user_email}</td>
                  <td className="px-4 py-2.5 whitespace-nowrap">
                    <span className={`inline-block border rounded px-2 py-0.5 text-[10px] font-mono uppercase tracking-wider ${meta.cls}`}>
                      {meta.label}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-xs whitespace-nowrap">
                    {(() => {
                      if (!entry.target_mac) return <span className="text-slate-600">—</span>
                      const nom = nomDe?.(entry.target_mac) ?? (typeof entry.details?.hostname === 'string' ? entry.details.hostname : undefined)
                      const existe = !!nomDe?.(entry.target_mac)
                      return (
                        <span className="flex flex-col leading-tight">
                          {nom && (existe && onOuvrirFiche
                            ? <button type="button" onClick={() => onOuvrirFiche(entry.target_mac!)} className="text-left font-semibold text-slate-200 hover:underline cursor-pointer" title="Ouvrir la fiche">{nom}</button>
                            : <span className="font-semibold text-slate-400" title="Machine supprimée depuis">{nom}</span>)}
                          <span className="font-mono text-[11px] text-slate-600">{formatMac(entry.target_mac)}</span>
                        </span>
                      )
                    })()}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-xs text-slate-600 max-w-xs truncate" title={formatDetails(entry.details)}>
                    {formatDetails(entry.details)}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
