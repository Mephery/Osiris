// SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
// Copyright (c) 2026 Coline Derycke. See LICENSE.
import { useState } from 'react'
import type { Application } from './types'
import { SOURCES_LINUX } from './sourcesLinux'

/** Réglages d'installation Linux d'une application du catalogue.
 *
 *  Enregistrés en UNE fois : la source et ses champs vont ensemble (un dépôt
 *  sans sa clé est refusé par OSIRIS), un enregistrement champ par champ
 *  serait refusé à mi-chemin. */
export function EditeurLinux({ app, onSave }: {
  app: Application
  onSave: (patch: Partial<Application>) => void
}) {
  const [source, setSource] = useState(app.linux_source || 'apt')
  const [paquets, setPaquets] = useState(app.apt_package ?? '')
  const [depot, setDepot] = useState(app.linux_repo ?? '')
  const [cle, setCle] = useState(app.linux_repo_key ?? '')
  const [classique, setClassique] = useState(!!app.snap_classic)
  const [scriptPerso, setScriptPerso] = useState(app.linux_user_script ?? '')
  const [postInstall, setPostInstall] = useState(app.linux_post_install ?? '')
  const aide = SOURCES_LINUX.find(s => s.valeur === source)?.aide

  const enregistrer = () => onSave({
    linux_source: source, apt_package: paquets.trim(), linux_repo: depot.trim(),
    linux_repo_key: cle.trim(), snap_classic: classique,
    linux_user_script: scriptPerso, linux_post_install: postInstall,
  })

  const nomPaquet = source === 'snap' ? 'Nom du snap (ex : obsidian)'
    : source === 'utilisateur' ? "Nom court de l'outil (ex : nvm)"
    : 'Paquet(s), séparés par des espaces (ex : python3 python3-pip)'

  return (
    <div className="space-y-1.5 pb-2">
      <div className="flex gap-2 items-center">
        <select value={source} onChange={e => setSource(e.target.value)} className="osiris-input text-xs w-48 flex-shrink-0">
          {SOURCES_LINUX.map(s => <option key={s.valeur} value={s.valeur}>{s.libelle}</option>)}
        </select>
        <p className="text-[10px] text-slate-600 leading-snug">{aide}</p>
      </div>
      <input placeholder={nomPaquet} value={paquets} onChange={e => setPaquets(e.target.value)}
        className="osiris-input text-xs w-full font-mono" />
      {source === 'depot' && (<>
        <input placeholder="deb [arch=amd64 signed-by={cle}] https://… stable main   — ou ppa:proprietaire/nom"
          value={depot} onChange={e => setDepot(e.target.value)} className="osiris-input text-[10px] w-full font-mono" />
        {!depot.startsWith('ppa:') && (
          <input placeholder="URL https de la clé de signature du dépôt" value={cle} onChange={e => setCle(e.target.value)}
            className="osiris-input text-[10px] w-full font-mono" />
        )}
        <p className="text-[10px] text-slate-600">
          <span className="font-mono">{'{cle}'}</span> : remplacé par le trousseau posé par OSIRIS ;
          <span className="font-mono"> {'{codename}'}</span> : nom de la version d'Ubuntu du poste.
        </p>
      </>)}
      {source === 'deb' && (
        <input placeholder="URL https du fichier .deb" value={depot} onChange={e => setDepot(e.target.value)}
          className="osiris-input text-[10px] w-full font-mono" />
      )}
      {source === 'snap' && (
        <label className="flex items-center gap-2 text-[10px] text-slate-500">
          <input type="checkbox" checked={classique} onChange={e => setClassique(e.target.checked)} />
          Confinement « classique » (exigé par certains snaps : IDE, éditeurs…)
        </label>
      )}
      {source === 'utilisateur' && (
        <textarea rows={3} value={scriptPerso} onChange={e => setScriptPerso(e.target.value)}
          placeholder={'# lancé une fois par personne, dans son dossier, SANS droit admin\ncurl -fsSL https://exemple/install.sh | bash'}
          className="osiris-input text-[10px] font-mono w-full" />
      )}
      {source !== 'utilisateur' && (<>
        <p className="text-[10px] text-slate-600">Script exécuté en root après l'installation (facultatif : configuration, activation de service…)</p>
        <textarea rows={3} value={postInstall} onChange={e => setPostInstall(e.target.value)}
          placeholder={"# ex :\nsystemctl enable --now exemple"}
          className="osiris-input text-[10px] font-mono w-full" />
      </>)}
      <button type="button" onClick={enregistrer} className="osiris-btn text-xs px-3">Enregistrer</button>
    </div>
  )
}
