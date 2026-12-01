# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""La fiche dit quand le mot de passe administrateur qu'elle montre est périmé.

Le 30/11, pendant un redéploiement de PCWS116, la fiche affichait le mot de passe
de l'installation PRÉCÉDENTE, sans réserve : il a été refusé six fois en console.
Le nouveau n'est envoyé qu'au premier démarrage du nouveau système.
"""
from datetime import datetime, timedelta, timezone

from sqlmodel import Session

from crypto import encrypt
from models import DeploymentEvent, Machine, engine

MAC = "aabbccddee88"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _machine(pose_il_y_a: timedelta, relance_il_y_a: timedelta | None):
    maintenant = datetime.now(timezone.utc)
    with Session(engine) as s:
        s.add(Machine(mac=MAC, hostname="PC-88", client="c", os="ubuntu", status="deploying",
                      password_hash="$6$x", laps_password=encrypt("Mdp-De-Secours"),
                      laps_rotated_at=maintenant - pose_il_y_a))
        if relance_il_y_a is not None:
            s.add(DeploymentEvent(mac=MAC, hostname="PC-88", status="pending",
                                  timestamp=maintenant - relance_il_y_a))
        s.commit()


def test_mot_de_passe_d_avant_le_redeploiement_signale_perime(client, admin_token, clean_db):
    _machine(pose_il_y_a=timedelta(hours=5), relance_il_y_a=timedelta(minutes=30))
    r = client.get(f"/machines/{MAC}/laps-password", headers=_h(admin_token))
    assert r.status_code == 200
    assert r.json()["perime"] is True
    assert r.json()["password"] == "Mdp-De-Secours"   # toujours montré : l'ancien système peut tourner encore


def test_mot_de_passe_pose_par_ce_deploiement_valable(client, admin_token, clean_db):
    _machine(pose_il_y_a=timedelta(minutes=5), relance_il_y_a=timedelta(minutes=30))
    assert client.get(f"/machines/{MAC}/laps-password", headers=_h(admin_token)).json()["perime"] is False


def test_sans_redeploiement_connu_rien_n_est_signale(client, admin_token, clean_db):
    _machine(pose_il_y_a=timedelta(days=40), relance_il_y_a=None)
    assert client.get(f"/machines/{MAC}/laps-password", headers=_h(admin_token)).json()["perime"] is False
