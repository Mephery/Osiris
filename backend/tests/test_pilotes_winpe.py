# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Pilotes réseau de WinPE déposés depuis l'interface (Administration > Drivers)."""
import io
import zipfile

import pytest

import main


@pytest.fixture
def depot(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "WINPE_DRIVERS_PATH", str(tmp_path))
    return tmp_path / "net"


def _zip(fichiers: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in fichiers.items():
            z.writestr(n, d)
    return b.getvalue()


PILOTE = {"Intel/Win11/e1d.inf": b"inf", "Intel/Win11/e1d.sys": b"sys", "Intel/Win11/e1d.cat": b"cat",
          "Intel/LISEZMOI.txt": b"x", "Intel/setup.exe": b"MZ"}


def test_un_zip_de_pilote_est_range_a_plat_sans_le_reste(client, admin_headers, depot):
    r = client.post("/winpe-pilotes", files=[("fichiers", ("Intel-I219.zip", _zip(PILOTE)))], headers=admin_headers)
    assert r.status_code == 201, r.text
    assert sorted(p.name for p in (depot / "Intel-I219").iterdir()) == ["e1d.cat", "e1d.inf", "e1d.sys"]
    liste = client.get("/winpe-pilotes", headers=admin_headers).json()
    assert [p["nom"] for p in liste] == ["Intel-I219"]


def test_des_fichiers_envoyes_un_par_un_sont_acceptes(client, admin_headers, depot):
    r = client.post("/winpe-pilotes", data={"nom": "Realtek"},
                    files=[("fichiers", ("rt.inf", b"i")), ("fichiers", ("rt.sys", b"s"))], headers=admin_headers)
    assert r.status_code == 201 and (depot / "Realtek" / "rt.sys").exists()


def test_sans_inf_ou_sans_sys_refuse(client, admin_headers, depot):
    assert client.post("/winpe-pilotes", files=[("fichiers", ("a.zip", _zip({"x.sys": b"s"})))], headers=admin_headers).status_code == 422
    assert client.post("/winpe-pilotes", files=[("fichiers", ("a.zip", _zip({"x.inf": b"i"})))], headers=admin_headers).status_code == 422
    assert not depot.exists() or list(depot.iterdir()) == []


def test_un_fichier_homonyme_d_un_autre_pilote_est_refuse(client, admin_headers, depot):
    client.post("/winpe-pilotes", files=[("fichiers", ("A.zip", _zip(PILOTE)))], headers=admin_headers)
    r = client.post("/winpe-pilotes", files=[("fichiers", ("B.zip", _zip(PILOTE)))], headers=admin_headers)
    assert r.status_code == 409 and "e1d.inf" in r.json()["detail"]


def test_supprimer_et_nom_piege(client, admin_headers, depot):
    client.post("/winpe-pilotes", files=[("fichiers", ("A.zip", _zip(PILOTE)))], headers=admin_headers)
    assert client.delete("/winpe-pilotes/A", headers=admin_headers).status_code == 204
    assert not (depot / "A").exists()
    assert client.delete("/winpe-pilotes/..", headers=admin_headers).status_code in (404, 405)


def test_reserve_aux_administrateurs(client, technician_headers, depot):
    assert client.get("/winpe-pilotes", headers=technician_headers).status_code == 403
