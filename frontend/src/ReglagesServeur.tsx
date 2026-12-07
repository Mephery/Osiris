// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { authHeader } from './types'
import { lireReponse } from './api'
import {
  avertissementAvantEnregistrement, libelleProvenance, libelleRetrait, marqueVerification,
  modifications, saisieInitiale,
  type GroupeReglages, type Reglage, type ResultatTest, type Saisie,
} from './reglagesServeur'

const API_URL = import.meta.env.VITE_API_URL ?? ''

/** Administration → OSIRIS → Réglages.
 *
 *  Ce qui change d'un client à l'autre (Zabbix, GLPI, adresse HTTPS) se règle
 *  ici au lieu du fichier .env du serveur. Une saisie ici prime ; sinon le .env
 *  s'applique, et chaque champ dit d'où vient sa valeur. « Tester » essaie ce
 *  qui est tapé AVANT de l'enregistrer : on peut corriger sans rien casser. */
export function ReglagesServeur({ token }: { token: string }) {
  const [groupes, setGroupes] = useState<GroupeReglages[] | null>(null)
  const [erreurLecture, setErreurLecture] = useState<string | null>(null)

  const charger = useCallback(() => {
    fetch(`${API_URL}/reglages`, { headers: authHeader(token) })
      .then(r => lireReponse<GroupeReglages[]>(r, 'Lecture des réglages refusée'))
      .then(g => { setGroupes(g); setErreurLecture(null) })
      .catch((e: Error) => setErreurLecture(e.message))
  }, [token])

  useEffect(() => { charger() }, [charger])

  // Une lecture refusée ne doit pas laisser « Chargement… » pour toujours.
  if (erreurLecture) {
    return (
      <div className="space-y-2 max-w-3xl">
        <p role="alert" className="text-xs text-red-300">{erreurLecture}</p>
        <button type="button" onClick={charger} className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded">Réessayer</button>
      </div>
    )
  }
  if (groupes === null) return <p className="text-slate-600 text-xs">Chargement…</p>

  return (
    <div className="space-y-4 max-w-3xl">
      <p className="text-[11px] text-slate-500 leading-relaxed">
        Les réglages propres à ce serveur. Une valeur saisie ici remplace celle du fichier <span className="font-mono">.env</span> ;
        elle s'applique tout de suite, sans redémarrage.
      </p>
      {groupes.map(g => (
        <CarteGroupe key={g.id} token={token} groupe={g}
          onEnregistre={ng => setGroupes(gs => gs && gs.map(x => x.id === ng.id ? ng : x))} />
      ))}
    </div>
  )
}

function CarteGroupe({ token, groupe, onEnregistre }: {
  token: string
  groupe: GroupeReglages
  onEnregistre: (g: GroupeReglages) => void
}) {
  const [saisie, setSaisie] = useState<Saisie>(() => saisieInitiale(groupe))
  const [envoi, setEnvoi] = useState(false)
  const [test, setTest] = useState<ResultatTest | null>(null)
  const [enTest, setEnTest] = useState(false)
  // Le refus du serveur reste dans la carte, à côté du champ : un toast s'efface
  // avant qu'on ait lu quel champ il visait.
  const [erreur, setErreur] = useState<string | null>(null)

  // Nouvelle description du serveur (après enregistrement) : on repart d'elle.
  const [base, setBase] = useState(groupe)
  if (base !== groupe) {
    setBase(groupe)
    setSaisie(saisieInitiale(groupe))
  }

  const modifs = modifications(groupe, saisie)
  const aChange = Object.keys(modifs).length > 0
  const changer = (cle: string, v: string) => { setSaisie(s => ({ ...s, [cle]: v })); setTest(null); setErreur(null) }

  const envoyer = (corps: { valeurs?: Saisie; retirer?: string[] }, succes: string) => {
    setEnvoi(true)
    setErreur(null)
    fetch(`${API_URL}/reglages/${groupe.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify({ valeurs: corps.valeurs ?? {}, retirer: corps.retirer ?? [] }),
    })
      .then(r => lireReponse<GroupeReglages>(r, 'Enregistrement refusé'))
      .then(g => { onEnregistre(g); toast.success(succes) })
      .catch((e: Error) => setErreur(e.message))
      .finally(() => setEnvoi(false))
  }

  const enregistrer = (e: React.FormEvent) => {
    e.preventDefault()
    const avert = avertissementAvantEnregistrement(groupe, modifs)
    if (avert && !window.confirm(avert)) return
    envoyer({ valeurs: modifs }, `${groupe.titre} : enregistré`)
  }

  const retirer = (r: Reglage) => envoyer({ retirer: [r.cle] }, `${r.libelle} : ${libelleRetrait(r)?.toLowerCase()}`)

  const tester = () => {
    setEnTest(true)
    setTest(null)
    setErreur(null)
    fetch(`${API_URL}/reglages/${groupe.id}/tester`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify({ valeurs: modifs }),
    })
      .then(r => lireReponse<ResultatTest>(r, 'Test refusé'))
      .then(setTest)
      .catch((e: Error) => setErreur(e.message))
      .finally(() => setEnTest(false))
  }

  const essentiels = groupe.reglages.filter(r => !r.avance)
  const avances = groupe.reglages.filter(r => r.avance)

  return (
    <form onSubmit={enregistrer} className="osiris-table-wrap p-5 space-y-4">
      <h2 className="text-sm font-semibold text-slate-300">{groupe.titre}</h2>

      <div className="space-y-4">
        {essentiels.map(r => (
          <Champ key={r.cle} r={r} valeur={saisie[r.cle] ?? ''} onChange={v => changer(r.cle, v)}
            onRetirer={() => retirer(r)} desactive={envoi} />
        ))}
      </div>

      {avances.length > 0 && (
        <details className="group">
          <summary className="text-[11px] text-slate-500 hover:text-slate-300 cursor-pointer select-none">
            Avancé ({avances.length})
          </summary>
          <div className="space-y-4 pt-3">
            {avances.map(r => (
              <Champ key={r.cle} r={r} valeur={saisie[r.cle] ?? ''} onChange={v => changer(r.cle, v)}
                onRetirer={() => retirer(r)} desactive={envoi} />
            ))}
          </div>
        </details>
      )}

      {test && (
        <div className="border-t border-slate-800/60 pt-3 space-y-1.5" aria-live="polite">
          <p className={`text-xs font-medium ${test.reussi ? 'text-emerald-300' : 'text-red-300'}`}>
            {test.reussi
              ? (aChange ? 'Test réussi : cette saisie fonctionne. Elle n\'est pas encore enregistrée.' : 'Test réussi.')
              : 'Le test a échoué : voir ci-dessous.'}
          </p>
          <ul className="space-y-1">
            {test.verifications.map((v, i) => {
              const m = marqueVerification(v.etat)
              return (
                <li key={i} className="flex items-start gap-2 text-[11px]">
                  <span className={`mt-1 w-2 h-2 rounded-[2px] flex-shrink-0 ${m.classe}`} title={m.texte} aria-label={m.texte} />
                  <span>
                    <span className="text-slate-200">{v.libelle}</span>
                    {v.detail && <span className="text-slate-500"> — {v.detail}</span>}
                  </span>
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {erreur && (
        <p role="alert" className="text-xs text-red-300 border-t border-slate-800/60 pt-3">{erreur}</p>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        <button type="button" onClick={tester} disabled={enTest || envoi}
          className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded disabled:opacity-50">
          {enTest ? 'Test en cours…' : aChange ? 'Tester la saisie' : 'Tester'}
        </button>
        <button type="submit" disabled={!aChange || envoi} className="osiris-btn text-xs px-4 disabled:opacity-50">
          {envoi ? 'Enregistrement…' : 'Enregistrer'}
        </button>
      </div>
    </form>
  )
}

function Champ({ r, valeur, onChange, onRetirer, desactive }: {
  r: Reglage
  valeur: string
  onChange: (v: string) => void
  onRetirer: () => void
  desactive: boolean
}) {
  const id = `reglage-${r.cle}`
  const retrait = libelleRetrait(r)
  const placeholder = r.secret
    ? (r.renseigne ? 'Enregistré — laisser vide pour le garder' : 'Non renseigné')
    : r.exemple ? `ex : ${r.exemple}` : r.defaut ? `par défaut : ${r.defaut}` : ''

  return (
    <div className="space-y-1">
      {r.genre === 'booleen' ? (
        <label htmlFor={id} className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
          <input id={id} type="checkbox" checked={valeur === '1'} onChange={e => onChange(e.target.checked ? '1' : '')} />
          {r.libelle}
        </label>
      ) : (
        <>
          <label htmlFor={id} className="block text-xs text-slate-200">{r.libelle}</label>
          {r.genre === 'lignes' ? (
            <textarea id={id} rows={Math.max(3, valeur.split('\n').length + 1)} value={valeur}
              placeholder={placeholder} onChange={e => onChange(e.target.value)}
              className="osiris-input text-xs w-full font-mono" spellCheck={false} />
          ) : (
            <input id={id} type={r.secret ? 'password' : 'text'} value={valeur} placeholder={placeholder}
              autoComplete={r.secret ? 'new-password' : 'off'} spellCheck={false}
              onChange={e => onChange(e.target.value)} className="osiris-input text-xs w-full" />
          )}
        </>
      )}
      {r.aide && <p className="text-[10px] text-slate-500 leading-relaxed">{r.aide}</p>}
      <p className="text-[10px] text-slate-600 flex items-center gap-2 flex-wrap">
        <span>{libelleProvenance(r)}{r.provenance === 'interface' && r.modifie_par && <> · par {r.modifie_par}</>}</span>
        {retrait && (
          <button type="button" onClick={onRetirer} disabled={desactive}
            className="text-slate-500 hover:text-slate-200 underline-offset-2 hover:underline disabled:opacity-50">
            {retrait}
          </button>
        )}
      </p>
    </div>
  )
}
