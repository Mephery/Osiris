# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Envoi d'une ISO depuis le poste de l'administrateur (onglet Images)."""
from collections import namedtuple

import pytest
from sqlmodel import Session, select

import main
from main import engine
from models import AuditLog, OsImage


def _iso(taille=40_000) -> bytes:
    donnees = bytearray(taille)
    donnees[32769:32774] = b"CD001"
    return bytes(donnees)


class _FileArq:
    def __init__(self):
        self.jobs = []

    async def enqueue_job(self, nom, *args):
        self.jobs.append((nom, *args))


@pytest.fixture
def depot(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ISO_DIR", tmp_path / "isos")
    file = _FileArq()
    monkeypatch.setattr(main, "arq_pool", file)
    return tmp_path / "isos", file


PARAMS = {"name": "Windows 11 25H2", "version": "25H2", "os": "windows", "fichier": "Win11 25H2 (FR).iso"}


def test_l_iso_est_ecrite_puis_traitee_comme_une_iso_telechargee(client, admin_headers, depot):
    dossier, file = depot
    r = client.post("/images/televerser", params=PARAMS, content=_iso(), headers=admin_headers)
    assert r.status_code == 201, r.text
    fichiers = sorted(p.name for p in dossier.iterdir())
    assert fichiers == ["Win11_25H2_FR_.iso"]          # nom assaini, aucun reste .partiel
    with Session(engine) as s:
        img = s.exec(select(OsImage)).one()
        assert img.iso_url == f"file://{dossier / 'Win11_25H2_FR_.iso'}"
        assert img.os == "windows" and img.version == "25H2"
        assert s.exec(select(AuditLog).where(AuditLog.action == "upload_image")).first() is not None
    assert file.jobs == [("download_iso", img.id)]


def test_un_fichier_qui_n_est_pas_une_iso_est_refuse_sans_rien_laisser(client, admin_headers, depot):
    dossier, file = depot
    r = client.post("/images/televerser", params=PARAMS, content=b"pas une iso" * 5000, headers=admin_headers)
    assert r.status_code == 422 and "ISO" in r.json()["detail"]
    assert list(dossier.iterdir()) == []
    assert file.jobs == []


def test_un_nom_deja_pris_n_est_jamais_ecrase(client, admin_headers, depot):
    dossier, _ = depot
    for _ in range(2):
        assert client.post("/images/televerser", params=PARAMS, content=_iso(), headers=admin_headers).status_code == 201
    assert sorted(p.name for p in dossier.iterdir()) == ["Win11_25H2_FR_-2.iso", "Win11_25H2_FR_.iso"]


def test_place_insuffisante_refusee_avant_d_ecrire(client, admin_headers, depot, monkeypatch):
    dossier, _ = depot
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(main.shutil, "disk_usage", lambda _p: Usage(10, 10, 1000))
    r = client.post("/images/televerser", params=PARAMS, content=_iso(), headers=admin_headers)
    assert r.status_code == 507 and "Place insuffisante" in r.json()["detail"]
    assert list(dossier.iterdir()) == []


@pytest.mark.parametrize("champ,valeur", [
    ("version", "../../etc"), ("version", ""), ("os", "macos"), ("fichier", "image.exe"), ("name", "  "),
])
def test_saisie_invalide_refusee(client, admin_headers, depot, champ, valeur):
    r = client.post("/images/televerser", params={**PARAMS, champ: valeur}, content=_iso(), headers=admin_headers)
    assert r.status_code == 422


def test_reserve_aux_administrateurs(client, technician_headers, depot):
    r = client.post("/images/televerser", params=PARAMS, content=_iso(), headers=technician_headers)
    assert r.status_code == 403


def test_nom_libre():
    from pathlib import Path
    assert main._nom_iso_libre(Path("/inexistant"), "../../etc/passwd.ISO").name == "passwd.iso"
    assert main._nom_iso_libre(Path("/inexistant"), "...").name == "image.iso"


def test_un_envoi_coupe_ne_laisse_rien(client, admin_headers, depot):
    """Le navigateur s'en va au milieu : ni ISO tronquée, ni fichier partiel."""
    dossier, file = depot

    def morceaux():
        yield _iso()[:20_000]
        raise ConnectionResetError("onglet fermé")

    with pytest.raises(Exception):
        client.post("/images/televerser", params=PARAMS, content=morceaux(),
                    headers={**admin_headers, "Content-Length": "40000"})
    assert list(dossier.iterdir()) == []
    assert file.jobs == []


def test_supprimer_l_image_supprime_son_iso_mais_rien_d_autre(client, admin_headers, depot, tmp_path):
    dossier, _ = depot
    ident = client.post("/images/televerser", params=PARAMS, content=_iso(), headers=admin_headers).json()["id"]
    ailleurs = tmp_path / "ailleurs.iso"
    ailleurs.write_bytes(b"x")
    with Session(engine) as s:
        s.add(OsImage(name="Main", version="1", os="windows", iso_url=f"file://{ailleurs}"))
        s.commit()
        autre = s.exec(select(OsImage).where(OsImage.name == "Main")).one().id
    assert client.delete(f"/images/{ident}", headers=admin_headers).status_code == 204
    assert list(dossier.iterdir()) == []
    assert client.delete(f"/images/{autre}", headers=admin_headers).status_code == 204
    assert ailleurs.exists()            # hors du dossier des ISO : jamais touché


def test_une_iso_partagee_par_deux_images_reste(client, admin_headers, depot):
    dossier, _ = depot
    ident = client.post("/images/televerser", params=PARAMS, content=_iso(), headers=admin_headers).json()["id"]
    with Session(engine) as s:
        url = s.get(OsImage, ident).iso_url
        s.add(OsImage(name="Copie", version="2", os="windows", iso_url=url))
        s.commit()
    client.delete(f"/images/{ident}", headers=admin_headers)
    assert len(list(dossier.iterdir())) == 1


# ── Envoi par morceaux, reprenable ────────────────────────────────────────────

def _ouvrir(client, headers, contenu, **extra):
    corps = {"fichier": "Win11.iso", "taille": len(contenu), "modifie_le": 123,
             "name": "Windows 11", "version": "25H2", "os": "windows", **extra}
    return client.post("/images/envois", json=corps, headers=headers)


def test_envoi_par_morceaux_puis_terminer(client, admin_headers, depot):
    dossier, file = depot
    iso = _iso(50_000)
    e = _ouvrir(client, admin_headers, iso).json()
    assert e["recu"] == 0
    for debut in range(0, len(iso), 20_000):
        r = client.put(f"/images/envois/{e['id']}", params={"debut": debut}, content=iso[debut:debut + 20_000], headers=admin_headers)
        assert r.status_code == 200 and r.json()["recu"] == min(debut + 20_000, len(iso))
    r = client.post(f"/images/envois/{e['id']}/terminer", headers=admin_headers)
    assert r.status_code == 201
    assert [p.name for p in dossier.iterdir() if p.is_file()] == ["Win11.iso"]
    assert (dossier / "Win11.iso").read_bytes() == iso
    assert list((dossier / ".envois").iterdir()) == []
    assert file.jobs == [("download_iso", r.json()["id"])]


def test_rechoisir_le_meme_fichier_reprend_ou_on_en_etait(client, admin_headers, depot):
    iso = _iso(50_000)
    e = _ouvrir(client, admin_headers, iso).json()
    client.put(f"/images/envois/{e['id']}", params={"debut": 0}, content=iso[:30_000], headers=admin_headers)
    # onglet fermé, puis même fichier rechoisi : même envoi, déjà 30 000 octets
    e2 = _ouvrir(client, admin_headers, iso).json()
    assert e2["id"] == e["id"] and e2["recu"] == 30_000
    assert [x["id"] for x in client.get("/images/envois", headers=admin_headers).json()] == [e["id"]]
    # un morceau qui ne part pas d'où en est le serveur est refusé, avec la bonne position
    r = client.put(f"/images/envois/{e['id']}", params={"debut": 0}, content=iso[:10], headers=admin_headers)
    assert r.status_code == 409 and r.json()["detail"]["recu"] == 30_000
    client.put(f"/images/envois/{e['id']}", params={"debut": 30_000}, content=iso[30_000:], headers=admin_headers)
    assert client.post(f"/images/envois/{e['id']}/terminer", headers=admin_headers).status_code == 201


def test_terminer_trop_tot_ou_un_faux_fichier_est_refuse(client, admin_headers, depot):
    dossier, file = depot
    faux = b"pas une iso" * 5000
    e = _ouvrir(client, admin_headers, faux).json()
    client.put(f"/images/envois/{e['id']}", params={"debut": 0}, content=faux[:100], headers=admin_headers)
    assert client.post(f"/images/envois/{e['id']}/terminer", headers=admin_headers).status_code == 409
    client.put(f"/images/envois/{e['id']}", params={"debut": 100}, content=faux[100:], headers=admin_headers)
    assert client.post(f"/images/envois/{e['id']}/terminer", headers=admin_headers).status_code == 422
    assert [p for p in dossier.iterdir() if p.is_file()] == [] and file.jobs == []


def test_un_morceau_au_dela_de_la_taille_est_refuse_sans_rien_garder(client, admin_headers, depot):
    iso = _iso(50_000)
    e = _ouvrir(client, admin_headers, iso).json()
    r = client.put(f"/images/envois/{e['id']}", params={"debut": 0}, content=iso + b"de trop", headers=admin_headers)
    assert r.status_code == 413
    assert _ouvrir(client, admin_headers, iso).json()["recu"] == 0


def test_abandonner_efface_et_identifiant_piege_refuse(client, admin_headers, depot):
    dossier, _ = depot
    e = _ouvrir(client, admin_headers, _iso()).json()
    assert client.delete(f"/images/envois/{e['id']}", headers=admin_headers).status_code == 204
    assert list((dossier / ".envois").iterdir()) == []
    assert client.put("/images/envois/..%2F..%2Fetc", params={"debut": 0}, content=b"x", headers=admin_headers).status_code == 404


def test_envois_reserves_aux_administrateurs(client, technician_headers, depot):
    assert client.get("/images/envois", headers=technician_headers).status_code == 403
