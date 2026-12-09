// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { authHeader } from './types'
import { lireReponse } from './api'
import { devinerImage, formatOctets, tempsRestant, versionValide, type OsImage } from './televersementIso'
import { annulerEnvoi, effacerEnvoi, envoiActif, lancerEnvoi, useEnvoiIso } from './envoiIso'

const API_URL = import.meta.env.VITE_API_URL ?? ''

interface EnvoiEnSuspens { id: string; fichier: string; taille: number; recu: number; name: string; version: string; os: OsImage; wim_name: string }

/** Onglet Images : ajouter une image, depuis un fichier du poste (le cas
 *  courant : l'ISO téléchargée chez Microsoft) ou depuis une adresse web.
 *  L'envoi lui-même vit dans envoiIso.ts : il continue hors de cet écran. */
export function AjoutImage({ token, onAjoute }: { token: string; onAjoute: () => void }) {
  const [source, setSource] = useState<'poste' | 'web'>('poste')
  const [fichier, setFichier] = useState<File | null>(null)
  const [champs, setChamps] = useState({ name: '', version: '', os: 'windows' as OsImage, wim_name: '', iso_url: '' })
  const [suspens, setSuspens] = useState<EnvoiEnSuspens[]>([])
  const envoi = useEnvoiIso()
  const actif = envoiActif()
  const entree = useRef<HTMLInputElement>(null)

  const chargerSuspens = useCallback(() => {
    fetch(`${API_URL}/images/envois`, { headers: authHeader(token) })
      .then(r => lireReponse<EnvoiEnSuspens[]>(r, 'Lecture des envois refusée'))
      .then(setSuspens)
      .catch(() => setSuspens([]))
  }, [token])
  useEffect(() => { if (!actif) chargerSuspens() }, [actif, chargerSuspens])

  const choisir = (f: File | null) => {
    setFichier(f)
    if (!f) return
    // Le même fichier qu'un envoi interrompu : on reprend avec ses réglages.
    const s = suspens.find(x => x.fichier === f.name && x.taille === f.size)
    setChamps(c => s ? { ...c, name: s.name, version: s.version, os: s.os, wim_name: s.wim_name }
      : { ...c, name: '', version: '', wim_name: '', ...devinerImage(f.name) })
  }

  const versionOk = versionValide(champs.version)
  const reprise = fichier ? suspens.find(x => x.fichier === fichier.name && x.taille === fichier.size) : undefined

  const televerser = () => {
    if (!fichier) return
    void lancerEnvoi(fichier, { name: champs.name, version: champs.version, os: champs.os, wim_name: champs.wim_name }, token, () => {
      toast.success('ISO reçue : OSIRIS la prépare (suivi dans la liste ci-dessus)')
      onAjoute()
    })
    setFichier(null); if (entree.current) entree.current.value = ''
  }

  const abandonner = (s: EnvoiEnSuspens) => {
    if (!window.confirm(`Abandonner l'envoi de ${s.fichier} ? Les ${formatOctets(s.recu)} déjà reçus seront effacés.`)) return
    fetch(`${API_URL}/images/envois/${s.id}`, { method: 'DELETE', headers: authHeader(token) })
      .then(r => lireReponse(r, 'Abandon refusé'))
      .then(chargerSuspens)
      .catch((e: Error) => toast.error(e.message))
  }

  const depuisWeb = () => {
    fetch(`${API_URL}/images`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeader(token) },
      body: JSON.stringify({ name: champs.name, version: champs.version, os: champs.os, wim_name: champs.wim_name, iso_url: champs.iso_url }),
    })
      .then(r => lireReponse(r, 'Création refusée'))
      .then(() => { setChamps({ name: '', version: '', os: 'windows', wim_name: '', iso_url: '' }); onAjoute(); toast.success('Image ajoutée : téléchargement en cours') })
      .catch((e: Error) => toast.error(e.message))
  }

  const onglet = (v: 'poste' | 'web', libelle: string) => (
    <button type="button" onClick={() => setSource(v)} disabled={actif}
      className={`text-xs px-3 py-1.5 border-b-2 ${source === v ? 'border-blue-500 text-slate-200' : 'border-transparent text-slate-500 hover:text-slate-300'}`}>
      {libelle}
    </button>
  )

  if (envoi) return <SuiviEnvoi />

  const pret = champs.name.trim() && versionOk
  return (
    <div className="space-y-2 pt-3 border-t border-slate-800/50">
      {suspens.length > 0 && (
        <div className="space-y-1.5 pb-2">
          {suspens.map(s => (
            <div key={s.id} className="flex items-center justify-between gap-3 text-xs border border-amber-700/40 bg-amber-950/10 rounded px-3 py-2">
              <span className="text-amber-200">
                Envoi interrompu : <span className="font-mono">{s.fichier}</span>, {Math.floor(s.recu / s.taille * 100)} % reçu.
                {' '}Choisissez à nouveau ce fichier pour reprendre où il s'était arrêté.
              </span>
              <button type="button" onClick={() => abandonner(s)} className="osiris-btn-ghost text-xs px-2 py-1 border border-slate-700 rounded flex-shrink-0">Abandonner</button>
            </div>
          ))}
        </div>
      )}

      <div className="flex gap-1 border-b border-slate-800/60">
        {onglet('poste', 'Depuis mon poste')}
        {onglet('web', 'Depuis une adresse web')}
      </div>

      {source === 'poste' ? (
        <div className="flex items-center gap-3 flex-wrap">
          <input ref={entree} type="file" accept=".iso" className="hidden" onChange={e => choisir(e.target.files?.[0] ?? null)} />
          <button type="button" onClick={() => entree.current?.click()} className="osiris-btn-ghost text-xs px-3 py-1.5 border border-slate-700 rounded">
            Choisir une ISO…
          </button>
          <span className="text-xs text-slate-400 truncate">
            {fichier ? `${fichier.name} (${formatOctets(fichier.size)})${reprise ? ` : reprise à ${Math.floor(reprise.recu / reprise.taille * 100)} %` : ''}`
              : "Aucun fichier choisi. L'ISO Windows se télécharge sur le site de Microsoft."}
          </span>
        </div>
      ) : (
        <div className="space-y-1">
          <input placeholder="Adresse de l'ISO (https://…)" value={champs.iso_url} onChange={e => setChamps({ ...champs, iso_url: e.target.value })}
            className="osiris-input text-xs font-mono w-full" />
          <p className="text-[10px] text-slate-600">Utile avec une connexion lente : c'est le serveur qui télécharge l'ISO, sans passer par votre poste (le lien de téléchargement de Microsoft vaut 24 h).</p>
        </div>
      )}

      {(source === 'web' || fichier) && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <label className="sm:col-span-2 space-y-1">
              <span className="text-[10px] text-slate-500">Nom affiché</span>
              <input value={champs.name} onChange={e => setChamps({ ...champs, name: e.target.value })} placeholder="ex : Windows 11 25H2" className="osiris-input text-xs w-full" />
            </label>
            <label className="space-y-1">
              <span className="text-[10px] text-slate-500">Version</span>
              <input value={champs.version} onChange={e => setChamps({ ...champs, version: e.target.value })} placeholder="ex : 25H2" className="osiris-input text-xs font-mono w-full" />
            </label>
            <label className="space-y-1">
              <span className="text-[10px] text-slate-500">Système</span>
              <select value={champs.os} onChange={e => setChamps({ ...champs, os: e.target.value as OsImage })} className="osiris-input text-xs w-full">
                <option value="windows">Windows</option>
                <option value="ubuntu">Ubuntu</option>
                <option value="debian">Debian</option>
              </select>
            </label>
          </div>
          {champs.version && !versionOk && (
            <p role="alert" className="text-[11px] text-red-300">Version : lettres, chiffres, point, tiret ou souligné seulement (ex : 25H2).</p>
          )}
          {champs.os === 'windows' && (
            <label className="block space-y-1">
              <span className="text-[10px] text-slate-500">Nom de l'image sur le partage (facultatif : vide = install.wim ; à remplir pour garder Windows et Windows Server côte à côte)</span>
              <input value={champs.wim_name} onChange={e => setChamps({ ...champs, wim_name: e.target.value })} placeholder="ex : server2025.wim" className="osiris-input text-xs font-mono w-full" />
            </label>
          )}
          <div className="flex justify-end">
            {source === 'poste'
              ? <button type="button" onClick={televerser} disabled={!pret} className="osiris-btn text-xs disabled:opacity-50">{reprise ? '↑ Reprendre l’envoi' : '↑ Téléverser'}</button>
              : <button type="button" onClick={depuisWeb} disabled={!pret || !champs.iso_url.trim()} className="osiris-btn text-xs disabled:opacity-50">↓ Télécharger</button>}
          </div>
        </>
      )}
    </div>
  )
}

/** L'envoi en cours (ou son issue), dans l'écran Images. */
function SuiviEnvoi() {
  const envoi = useEnvoiIso()
  const [maintenant, setMaintenant] = useState(0)   // horloge, tenue hors du rendu
  useEffect(() => { const t = setInterval(() => setMaintenant(Date.now()), 1000); return () => clearInterval(t) }, [])
  if (!envoi) return null
  const pct = envoi.total ? Math.floor(envoi.envoye / envoi.total * 100) : 0
  const reste = envoi.phase === 'envoi' && maintenant
    ? tempsRestant(envoi.envoye - envoi.reprisA, envoi.total - envoi.reprisA, (maintenant - envoi.debut) / 1000) : ''
  const fini = envoi.phase === 'fini' || envoi.phase === 'erreur'
  return (
    <div className="space-y-2 pt-3 border-t border-slate-800/50">
      <div className="flex items-center justify-between gap-3 text-xs">
        <span className="text-slate-300 truncate">Envoi de {envoi.fichier}</span>
        {fini
          ? <button type="button" onClick={effacerEnvoi} className="osiris-btn-ghost text-xs px-3 py-1 border border-slate-700 rounded flex-shrink-0">Fermer</button>
          : <button type="button" onClick={() => { if (window.confirm("Annuler l'envoi ? Ce qui a déjà été reçu sera effacé.")) annulerEnvoi() }}
              className="osiris-btn-ghost text-xs px-3 py-1 border border-slate-700 rounded flex-shrink-0">Annuler</button>}
      </div>
      <div className="h-1.5 bg-slate-800 rounded-sm overflow-hidden">
        <div className={`h-full transition-all duration-500 ${envoi.phase === 'erreur' ? 'bg-red-500' : envoi.phase === 'attente' ? 'bg-amber-400' : 'bg-blue-500'}`} style={{ width: `${pct}%` }} />
      </div>
      <p className="text-[11px] text-slate-500">
        {pct} % · {formatOctets(envoi.envoye)} sur {formatOctets(envoi.total)}{reste && ` · encore ${reste} environ`}
      </p>
      {envoi.message && (
        <p role={envoi.phase === 'erreur' ? 'alert' : undefined}
          className={`text-[11px] ${envoi.phase === 'erreur' ? 'text-red-300' : envoi.phase === 'attente' ? 'text-amber-300' : 'text-slate-400'}`}>{envoi.message}</p>
      )}
      {!fini && <p className="text-[10px] text-slate-600">Vous pouvez aller sur les autres onglets d'OSIRIS : l'envoi continue, et l'en-tête affiche où il en est.</p>}
    </div>
  )
}
