# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""L'onglet VPN dit quand les tunnels ne sont pas installés sur ce serveur."""
import vpn


def test_sans_scripts_ni_openvpn_les_tunnels_sont_annonces_absents(client, admin_headers, monkeypatch, tmp_path):
    for attr in ("VPN_APPLY_SCRIPT", "VPN_DISABLE_SCRIPT", "VPN_SESSION_SCRIPT"):
        monkeypatch.setattr(vpn, attr, str(tmp_path / attr))
    r = client.get("/vpn-tunnels/disponibilite", headers=admin_headers).json()
    assert r["installe"] is False
    assert "osiris-vpn-apply.sh" in r["manque"]


def test_reserve_aux_administrateurs(client, technician_headers):
    assert client.get("/vpn-tunnels/disponibilite", headers=technician_headers).status_code == 403
