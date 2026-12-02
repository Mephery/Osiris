# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Une fiche mise à jour par la machine se voit sans rafraîchir (02/12).

Seuls le statut, l'avancement et les tests étaient diffusés : la clé BitLocker,
le mot de passe LAPS ou l'inventaire n'apparaissaient qu'après avoir rafraîchi.
Le signal ne porte JAMAIS la valeur : l'écran relit la fiche, les secrets
restent derrière leur bouton.
"""
import pytest
from sqlmodel import Session

from models import Machine, engine

MAC = "aabbccddee61"


@pytest.fixture
def diffusions(monkeypatch):
    import main
    envoyes = []

    async def capter(data):
        envoyes.append(data)
    monkeypatch.setattr(main.manager, "broadcast", capter)
    return envoyes


def _machine():
    with Session(engine) as s:
        s.add(Machine(mac=MAC, hostname="PC-61", client="c", os="windows", status="deploying"))
        s.commit()


@pytest.mark.parametrize("route,corps", [
    ("bitlocker-key", {"key": "111111-222222", "pin": "123456"}),
    ("laps-password", {"password": "Nouveau-mdp-12"}),
    ("hardware", {"serial": "SN1", "model": "EliteBook"}),
])
def test_la_fiche_est_signalee_sans_sa_valeur(client, clean_db, diffusions, route, corps):
    _machine()
    assert client.post(f"/machines/{MAC}/{route}", json=corps).status_code == 200
    assert {"type": "fiche", "mac": MAC} in diffusions
    for valeur in corps.values():
        assert valeur not in str(diffusions)


def test_un_refus_ne_signale_rien(client, clean_db, diffusions):
    assert client.post(f"/machines/{MAC}/bitlocker-key", json={"key": "x"}).status_code == 404
    assert diffusions == []
