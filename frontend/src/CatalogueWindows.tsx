// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import type { Application } from './types'
import { authHeader } from './types'
import { lireReponse } from './api'

const API_URL = import.meta.env.VITE_API_URL ?? ''

type Installeur = { nom: string; taille: number; modifie_le: string; utilise_par: string[] }

const taille = (o: number) => o >= 1e9 ? `${(o / 1e9).toFixed(1)} Go` : o >= 1e6 ? `${(o / 1e6).toFixed(1)} Mo` : `${Math.ceil(o / 1e3)} ko`

/** Réglages d'installation Windows d'une application du catalogue : winget, ou
 *  installeur dédié (MSI/EXE) déposé sur OSIRIS. Avant le 02/12, une application
 *  MSI/EXE (WithSecure, Office) ne se créait et ne se corrigeait qu'en base.
 *
 *  Enregistrés en UNE fois, comme côté Linux : OSIRIS refuse un type MSI sans
 *  fichier, un fichier absent ou des arguments qui casseraient le script. */
export function EditeurWindows({ app, token, onSave }: {
  app: Application
  token: string
  onSave: (patch: Partial<Application>) => void
}) {
  const [type, setType] = useState(app.install_type || 'winget')
  const [wingetId, setWingetId] = useState(app.winget_id ?? '')
  const [fichier, setFichier] = useState(app.installer_file ?? '')
  const [compagnon, setCompagnon] = useState(app.installer_config_file ?? '')
  const [args, setArgs] = useState(app.install_args ?? '')
  const [detection, setDetection] = useState(app.detect_name ?? '')
  const [installeurs, setInstalleurs] = useState<Installeur[]>([])
  const [envoi, setEnvoi] = useState(false)
  const [remplacer, setRemplacer] = useState(false)

  const charger = useCallback(() => {
    fetch(`${API_URL}/apps/installeurs`, { headers: authHeader(token) })
      .then(r => lireReponse<Installeur[]>(r, 'Liste des installeurs indisponible'))
      .then(setInstalleurs)
      .catch((e: Error) => toast.error(e.message))
  }, [token])
  useEffect(() => { charger() }, [charger])

  const envoyer = (f: File, pour: 'installeur' | 'compagnon') => {
    setEnvoi(true)
    const corps = new FormData()
    corps.append('fichier', f)
    fetch(`${API_URL}/apps/installeurs${remplacer ? '?remplacer=true' : ''}`, {
      method: 'POST', headers: authHeader(token), body: corps,
    })
      .then(r => lireReponse<{ nom: string; remplace: boolean }>(r, 'Envoi refusé'))
      .then(res => {
        toast.success(`${res.nom} ${res.remplace ? 'remplacé' : 'déposé sur OSIRIS'}`)
        if (pour === 'installeur') setFichier(res.nom); else setCompagnon(res.nom)
        setRemplacer(false)
        charger()
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setEnvoi(false))
  }

  const enregistrer = () => onSave(type === 'winget'
    ? { install_type: 'winget', winget_id: wingetId.trim() }
    : {
        install_type: type, installer_file: fichier, installer_config_file: compagnon,
        install_args: args.trim(), detect_name: detection.trim(),
      })

  const extension = type === 'msi' ? '.msi' : '.exe'
  const principaux = installeurs.filter(i => i.nom.toLowerCase().endsWith(extension))
  const choisi = installeurs.find(i => i.nom === fichier)

  return (
    <div className="space-y-1.5 pb-2">
      <div className="flex gap-2 items-center">
        <select value={type} onChange={e => setType(e.target.value)} className="osiris-input text-xs w-48 flex-shrink-0">
          <option value="winget">winget (catalogue Microsoft)</option>
          <option value="msi">Installeur MSI déposé sur OSIRIS</option>
          <option value="exe">Installeur EXE déposé sur OSIRIS</option>
        </select>
        <p className="text-[10px] text-slate-600 leading-snug">
          {type === 'winget'
            ? 'Installé et mis à jour depuis le catalogue winget.'
            : 'Pour les logiciels à licence ou absents de winget : le poste télécharge le fichier depuis OSIRIS et le lance en silencieux.'}
        </p>
      </div>

      {type === 'winget' ? (
        <input placeholder="ID winget (ex : Google.Chrome)" value={wingetId} onChange={e => setWingetId(e.target.value)}
          className="osiris-input text-xs w-full font-mono" />
      ) : (<>
        <div className="flex gap-2 items-center">
          <select value={fichier} onChange={e => setFichier(e.target.value)} className="osiris-input text-xs flex-1 min-w-0 font-mono">
            <option value="">— fichier {extension} —</option>
            {principaux.map(i => (
              <option key={i.nom} value={i.nom}>{i.nom} ({taille(i.taille)})</option>
            ))}
          </select>
          <label className={`osiris-btn-ghost text-[10px] px-2 py-1 border border-slate-700 rounded cursor-pointer flex-shrink-0 ${envoi ? 'opacity-50 pointer-events-none' : ''}`}>
            {envoi ? 'Envoi…' : `Envoyer un ${extension}`}
            <input type="file" accept={extension} className="hidden" disabled={envoi}
              onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) envoyer(f, 'installeur') }} />
          </label>
        </div>
        {choisi && choisi.utilise_par.filter(n => n !== app.name).length > 0 && (
          <p className="text-[10px] text-slate-600">Aussi utilisé par : {choisi.utilise_par.filter(n => n !== app.name).join(', ')}</p>
        )}
        <label className="flex items-center gap-2 text-[10px] text-slate-500">
          <input type="checkbox" checked={remplacer} onChange={e => setRemplacer(e.target.checked)} />
          Remplacer un fichier du même nom déjà sur OSIRIS (tous les prochains déploiements qui l'utilisent recevront le nouveau)
        </label>
        <input placeholder={type === 'msi' ? 'Arguments silencieux (ex : /qn LANGUAGE=fr) — /norestart est ajouté seul' : 'Arguments silencieux (ex : /S, /quiet, /configure config.xml)'}
          value={args} onChange={e => setArgs(e.target.value)} className="osiris-input text-[10px] w-full font-mono" />
        <p className="text-[10px] text-slate-600">
          <span className="font-mono">%CLE_WITHSECURE%</span> et <span className="font-mono">%PROFIL_WITHSECURE%</span> :
          remplacés par la clé et le profil WithSecure de l'organisation de la machine. Pas d'apostrophe ni de retour à la ligne.
        </p>
        <div className="flex gap-2 items-center">
          <select value={compagnon} onChange={e => setCompagnon(e.target.value)} className="osiris-input text-[10px] flex-1 min-w-0 font-mono">
            <option value="">Aucun fichier compagnon</option>
            {installeurs.filter(i => !i.nom.toLowerCase().endsWith('.msi') && !i.nom.toLowerCase().endsWith('.exe')).map(i => (
              <option key={i.nom} value={i.nom}>{i.nom} ({taille(i.taille)})</option>
            ))}
          </select>
          <label className={`osiris-btn-ghost text-[10px] px-2 py-1 border border-slate-700 rounded cursor-pointer flex-shrink-0 ${envoi ? 'opacity-50 pointer-events-none' : ''}`}>
            Envoyer un compagnon
            <input type="file" accept=".xml,.ini,.cfg,.json,.zip,.mst" className="hidden" disabled={envoi}
              onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) envoyer(f, 'compagnon') }} />
          </label>
        </div>
        <p className="text-[10px] text-slate-600">Compagnon : posé à côté de l'installeur (ex : configuration.xml d'Office).</p>
        <input placeholder={`Nom dans « Programmes et fonctionnalités », s'il diffère de « ${app.name} » (contrôle de fin)`}
          value={detection} onChange={e => setDetection(e.target.value)} className="osiris-input text-[10px] w-full" />
      </>)}
      <button type="button" onClick={enregistrer} className="osiris-btn text-xs px-3">Enregistrer</button>
    </div>
  )
}
