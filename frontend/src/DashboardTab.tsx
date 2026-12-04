// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
/**
 * Tableau de bord « En ce moment » (tour UX D1, 04/12). L'ancien répétait ce que
 * la liste dit mieux (compteurs, alertes) et personne n'y allait. Celui-ci est la
 * page qu'on garde ouverte pendant une série de déploiements : ce qui tourne,
 * à quelle étape, ce qui vient de finir, ce qui attend. Données calculées par
 * l'API sur tout le parc (GET /tableau/en-ce-moment).
 */
import { useCallback, useEffect, useState } from 'react'
import type { LiveEvent } from './types'
import { authHeader } from './types'

const API_URL = import.meta.env.VITE_API_URL ?? ''
const RAFRAICHIR_MS = 10_000
/** Au-delà, une machine en cours qui ne dit plus rien mérite un coup d'œil. */
const SILENCE_INQUIETANT_MIN = 10

interface Base { mac: string; hostname: string; os: string; client: string; profil: string }
interface EnCours extends Base {
  phase: 'winpe' | 'premier_demarrage'
  progression: number | null
  etape: string
  derniere_ligne: string
  derniere_nouvelle: string | null
}
interface Terminee extends Base {
  issue: 'deployee' | 'echec'
  tests_en_echec: string[]
  cause?: string
  le?: string
  le_utc?: string
}
interface Tableau { en_cours: EnCours[]; terminees: Terminee[]; en_attente: Base[] }

const minutesDepuis = (iso: string | null, maintenant: number) =>
  iso ? Math.max(0, Math.floor((maintenant - new Date(iso).getTime()) / 60_000)) : null
const ilYa = (min: number | null) =>
  min === null ? '' : min === 0 ? "à l'instant" : min < 60 ? `il y a ${min} min` : `il y a ${Math.floor(min / 60)} h ${min % 60} min`
const heure = (iso: string) => new Date(iso).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })

function Titre({ children, n }: { children: string; n: number }) {
  return <h3 className="text-sm font-semibold text-slate-200 mb-2">{children} <span className="text-slate-500 font-normal">{n}</span></h3>
}

export function DashboardTab({ token, liveEvents, onOuvrirFiche }: {
  token: string
  /** Changements de statut reçus en direct : déclenchent une relecture immédiate. */
  liveEvents: LiveEvent[]
  onOuvrirFiche: (mac: string) => void
}) {
  const [tableau, setTableau] = useState<Tableau | null>(null)
  const [erreur, setErreur] = useState(false)
  const [lu, setLu] = useState(() => Date.now())

  const lire = useCallback(() => {
    fetch(`${API_URL}/tableau/en-ce-moment`, { headers: authHeader(token) })
      .then(r => { if (!r.ok) throw new Error(); return r.json() })
      .then((t: Tableau) => { setTableau(t); setErreur(false); setLu(Date.now()) })
      .catch(() => setErreur(true))
  }, [token])

  const dernierEvenement = liveEvents[0]?.id
  useEffect(() => {
    lire()
    const t = setInterval(lire, RAFRAICHIR_MS)
    return () => clearInterval(t)
  }, [lire, dernierEvenement])

  if (!tableau) {
    return <p className="text-sm text-slate-500">{erreur ? 'Impossible de lire l’activité en cours.' : 'Lecture de l’activité…'}</p>
  }
  const { en_cours, terminees, en_attente } = tableau
  const ligneMachine = (m: Base) => (
    <span className="min-w-0">
      <button type="button" onClick={() => onOuvrirFiche(m.mac)} className="font-mono font-semibold text-white hover:underline cursor-pointer">{m.hostname}</button>
      <span className="block text-xs text-slate-500 truncate">{[m.client, m.profil].filter(Boolean).join(' · ')}</span>
    </span>
  )

  return (
    <div className="space-y-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-lg font-semibold text-white">En ce moment</h2>
        <p className="text-xs text-slate-500">
          {erreur ? <span className="text-amber-400">Dernière lecture échouée, nouvel essai dans 10 s · </span> : null}
          Mis à jour à {new Date(lu).toLocaleTimeString('fr-FR')}, toutes les 10 s et à chaque changement
        </p>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-5 gap-6 items-start">
        {/* ── En cours ── */}
        <section className="xl:col-span-3 osiris-table-wrap p-4">
          <Titre n={en_cours.length}>En cours</Titre>
          {en_cours.length === 0 ? (
            <p className="text-sm text-slate-500 py-6 text-center">Aucun déploiement en cours.</p>
          ) : (
            <ul className="divide-y divide-slate-800/60">
              {en_cours.map(m => {
                const silence = minutesDepuis(m.derniere_nouvelle, lu)
                const inquietant = silence !== null && silence >= SILENCE_INQUIETANT_MIN
                return (
                  <li key={m.mac} className="py-3 grid grid-cols-[minmax(0,12rem)_minmax(0,1fr)] gap-4 items-start">
                    {ligneMachine(m)}
                    <div className="min-w-0 space-y-1">
                      <p className="flex items-center gap-2 flex-wrap">
                        <span className="osiris-pastille osiris-pastille--encours">
                          {m.phase === 'winpe' ? 'Installation de Windows' : 'Premier démarrage'}
                          {m.progression ? ` · ${m.progression} %` : ''}
                        </span>
                        {m.etape && <span className="text-xs text-slate-300">{m.etape}</span>}
                      </p>
                      {m.progression ? (
                        <div className="w-full max-w-sm h-1 bg-slate-800 rounded-full overflow-hidden">
                          <div className="h-full bg-blue-500 rounded-full transition-all duration-500" style={{ width: `${m.progression}%` }} />
                        </div>
                      ) : null}
                      {m.derniere_ligne && <p className="text-xs font-mono text-slate-400 truncate" title={m.derniere_ligne}>{m.derniere_ligne}</p>}
                      <p className={`text-xs ${inquietant ? 'text-amber-400' : 'text-slate-500'}`}>
                        {silence === null ? 'Aucune nouvelle pour l’instant'
                          : inquietant ? `Aucune nouvelle depuis ${ilYa(silence).replace('il y a ', '')} : jetez un œil à l’écran du poste`
                          : `Dernière nouvelle ${ilYa(silence)}`}
                      </p>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </section>

        <div className="xl:col-span-2 space-y-6">
          {/* ── Terminées depuis 24 h ── */}
          <section className="osiris-table-wrap p-4">
            <Titre n={terminees.length}>Terminées depuis 24 h</Titre>
            {terminees.length === 0 ? (
              <p className="text-sm text-slate-500 py-4 text-center">Rien de terminé depuis hier.</p>
            ) : (
              <ul className="divide-y divide-slate-800/60">
                {terminees.map(m => {
                  const ton = m.issue === 'echec' ? 'echec' : m.tests_en_echec.length ? 'attention' : 'ok'
                  const quand = m.le ? heure(m.le) : m.le_utc ? heure(m.le_utc) : ''
                  return (
                    <li key={m.mac} className="py-2.5 flex items-start justify-between gap-3">
                      {ligneMachine(m)}
                      <span className="text-right shrink-0 max-w-[55%]">
                        <span className={`osiris-pastille osiris-pastille--${ton}`}>
                          {ton === 'echec' ? 'Échec' : ton === 'attention' ? 'À vérifier' : 'Déployée'}
                        </span>
                        <span className="block text-xs text-slate-500 mt-0.5 truncate" title={m.cause || m.tests_en_echec.join(', ')}>
                          {m.cause || m.tests_en_echec.map(t => t.replace(/^App : /, '')).join(', ')}{(m.cause || m.tests_en_echec.length) && quand ? ' · ' : ''}{quand}
                        </span>
                      </span>
                    </li>
                  )
                })}
              </ul>
            )}
          </section>

          {/* ── En attente ── */}
          <section className="osiris-table-wrap p-4">
            <Titre n={en_attente.length}>En attente</Titre>
            {en_attente.length === 0 ? (
              <p className="text-sm text-slate-500 py-4 text-center">Aucune machine en attente.</p>
            ) : (
              <>
                <p className="text-xs text-slate-500 mb-2">Prêtes : elles démarreront leur installation au prochain démarrage sur le réseau.</p>
                <ul className="divide-y divide-slate-800/60">
                  {en_attente.map(m => <li key={m.mac} className="py-2">{ligneMachine(m)}</li>)}
                </ul>
              </>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}
