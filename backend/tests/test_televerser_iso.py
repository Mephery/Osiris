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
