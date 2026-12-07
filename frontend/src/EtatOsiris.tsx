// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { authHeader } from './types'
import { lireReponse } from './api'
import {
  aTraiter, estCommande, marque, parRubrique, phraseResume,
  type EtatOsiris as Etat, type PointEtat,
} from './etatOsiris'

const API_URL = import.meta.env.VITE_API_URL ?? ''

const heure = (iso: string) =>
  new Date(iso).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })

/** Administration → OSIRIS → État.
 *
 *  Le serveur se contrôle lui-même : services, déploiement, sauvegardes, disque,
 *  certificat. Ce qu'on vient chercher : « est-ce OSIRIS qui ne va pas, et que
 *  faire ? ». Ce qui demande une action vient donc en tête, avec la commande ou
 *  le geste ; le détail complet suit, rubrique par rubrique. */
export function EtatOsiris({ token, onLu }: { token: string; onLu?: () => void }) {
  const [etat, setEtat] = useState<Etat | null>(null)
  const [erreur, setErreur] = useState<string | null>(null)
  const [enCours, setEnCours] = useState(false)
  const [export_, setExport] = useState(false)

  const charger = useCallback((actualiser = false) => {
    fetch(`${API_URL}/etat${actualiser ? '?actualiser=true' : ''}`, { headers: authHeader(token) })
      .then(r => lireReponse<Etat>(r, 'Lecture de l’état refusée'))
      .then(e => { setEtat(e); setErreur(null); onLu?.() })
      .catch((e: Error) => setErreur(e.message))
      .finally(() => setEnCours(false))
  }, [token, onLu])

  useEffect(() => { charger() }, [charger])

  const exporter = () => {
    setExport(true)
    fetch(`${API_URL}/etat/diagnostic`, { headers: authHeader(token) })
      .then(async r => {
        if (!r.ok) await lireReponse(r, 'Export refusé')
        // Le nom est fait ici : l'en-tête qui le porte est masqué au navigateur
        // quand l'interface et l'API ne sont pas à la même adresse.
        const d = new Date(), n2 = (x: number) => String(x).padStart(2, '0')
        const nom = `osiris-diagnostic-${d.getFullYear()}${n2(d.getMonth() + 1)}${n2(d.getDate())}-${n2(d.getHours())}${n2(d.getMinutes())}.json`
        const url = URL.createObjectURL(await r.blob())
        const a = document.createElement('a')
        a.href = url
        a.download = nom
        a.click()
        URL.revokeObjectURL(url)
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setExport(false))
  }

  if (erreur && !etat) {
    return (
      <div className="space-y-2 max-w-3xl">
        <p role="alert" className="text-xs text-red-300">{erreur}</p>
        <button type="button" onClick={() => charger()} className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded">Réessayer</button>
      </div>
    )
  }
  if (!etat) return <p className="text-slate-600 text-xs">Contrôle du serveur…</p>

  const urgents = aTraiter(etat.points)
  const bilan = phraseResume(etat.resume)

  return (
    <div className="space-y-4 max-w-3xl">
      {/* ── Bilan ─────────────────────────────────────────────────────── */}
      <div className="osiris-table-wrap p-5 space-y-3">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div className="space-y-1">
            <h2 className={`text-base font-semibold ${etat.resume.echec ? 'text-red-300' : etat.resume.attention ? 'text-amber-300' : 'text-emerald-300'}`}>
              {bilan ? bilan.charAt(0).toUpperCase() + bilan.slice(1) : 'Tout est en ordre'}
            </h2>
            <p className="text-[11px] text-slate-500">
              Version {etat.version} · contrôlé à {heure(etat.genere_le)}
              {erreur && <span className="text-amber-400"> · nouvelle lecture échouée</span>}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => { setEnCours(true); charger(true) }} disabled={enCours}
              className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded disabled:opacity-50">
              {enCours ? 'Contrôle…' : 'Contrôler maintenant'}
            </button>
            <button type="button" onClick={exporter} disabled={export_}
              title="Un fichier à envoyer au support : l'état, les réglages (jamais les secrets) et le journal des machines en échec"
              className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded disabled:opacity-50">
              {export_ ? 'Export…' : 'Exporter un diagnostic'}
            </button>
          </div>
        </div>

        {urgents.length > 0 && (
          <ul className="space-y-3 border-t border-slate-800/60 pt-3">
            {urgents.map((p, i) => <LignePoint key={i} p={p} avecRubrique />)}
          </ul>
        )}
      </div>

      {/* ── Détail ────────────────────────────────────────────────────── */}
      {parRubrique(etat.points).map(([rubrique, points]) => (
        <section key={rubrique} className="osiris-table-wrap p-5 space-y-2">
          <h3 className="text-sm font-semibold text-slate-300">{rubrique}</h3>
          <ul className="space-y-2">
            {points.map((p, i) => <LignePoint key={i} p={p} compact />)}
          </ul>
        </section>
      ))}

      <p className="text-[10px] text-slate-600 leading-relaxed">
        Les journaux système ne sont pas lisibles depuis l'interface. Pour les joindre au diagnostic :{' '}
        <span className="font-mono text-slate-500 select-all">sudo /opt/osiris/deploy/manager/installer-manager.sh diagnostic</span>
      </p>
    </div>
  )
}

function LignePoint({ p, avecRubrique, compact }: { p: PointEtat; avecRubrique?: boolean; compact?: boolean }) {
  const m = marque(p.etat)
  // Dans le détail, un point « à faire » répète son conseil : il y est cherché aussi.
  const montrerConseil = p.conseil && (!compact || p.etat !== 'ok')
  return (
    <li className="flex items-start gap-2.5">
      <span className={`mt-1.5 w-2 h-2 rounded-[2px] flex-shrink-0 ${m.classe}`} title={m.texte} aria-label={m.texte} />
      <div className="min-w-0 space-y-0.5">
        <p className="text-xs">
          {avecRubrique && <span className="text-slate-500">{p.rubrique} · </span>}
          <span className="text-slate-200">{p.libelle}</span>
          {p.detail && <span className="text-slate-400"> — {p.detail}</span>}
        </p>
        {montrerConseil && (
          estCommande(p.conseil)
            ? <p className="text-[11px] font-mono text-slate-300 bg-slate-950/60 border border-slate-800 rounded px-2 py-1 select-all break-all">{p.conseil}</p>
            : <p className="text-[11px] text-slate-500">{p.conseil}</p>
        )}
      </div>
    </li>
  )
}
