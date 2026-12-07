# SPDX-License-Identifier: LicenseRef-OSIRIS-Fair-Source
# Copyright (c) 2026 Coline Derycke. See LICENSE.
"""Réglages du serveur dans l'interface (Zabbix, GLPI, adresse HTTPS).

Règle : une saisie de l'interface prime sur le .env, qui sert de repli ; l'écran
dit d'où vient chaque valeur. Les invariants verrouillés ici :
- une valeur saisie est CELLE QU'UTILISE le code (pas de champ décoratif) ;
- le jeton Zabbix n'est jamais renvoyé, ni écrit en clair (base, audit) ;
- une saisie refusée n'enregistre rien, même pas ses voisines valides ;
- « Tester » essaie la saisie en cours sans rien écrire.
"""
import json
import pathlib
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlmodel import Session, select

import main
import reglages
import zabbix
from models import AuditLog, Reglage, engine

GROUPES = ("zabbix", "glpi", "https")


@pytest.fixture(autouse=True)
def env_vierge(monkeypatch):
    """Ni le .env de la machine de dev, ni un test voisin : on part de rien."""
    for d in reglages.DEFINITIONS:
        monkeypatch.delenv(d.cle, raising=False)


def _reglage(client, h, groupe, cle):
    g = next(g for g in client.get("/reglages", headers=h).json() if g["id"] == groupe)
    return next(r for r in g["reglages"] if r["cle"] == cle)


# ── Provenance : interface > .env > défaut ────────────────────────────────────

def test_provenance_et_priorite(client, admin_headers, monkeypatch):
    h = admin_headers
    assert _reglage(client, h, "glpi", "GLPI_SERVER_URL")["provenance"] == "vide"
    assert _reglage(client, h, "zabbix", "ZABBIX_TEMPLATE_LINUX")["provenance"] == "defaut"

    monkeypatch.setenv("GLPI_SERVER_URL", "https://glpi-fichier.example.com")
    r = _reglage(client, h, "glpi", "GLPI_SERVER_URL")
    assert (r["provenance"], r["valeur"]) == ("fichier", "https://glpi-fichier.example.com")

    rep = client.put("/reglages/glpi", headers=h,
                     json={"valeurs": {"GLPI_SERVER_URL": "https://glpi.example.com"}})
    assert rep.status_code == 200
    r = next(x for x in rep.json()["reglages"] if x["cle"] == "GLPI_SERVER_URL")
    assert (r["provenance"], r["valeur"]) == ("interface", "https://glpi.example.com")
    assert r["fichier_remplace"] is True          # l'écran le signale
    assert r["modifie_par"] == "admin@test.local"

    # Rendre au .env
    rep = client.put("/reglages/glpi", headers=h, json={"retirer": ["GLPI_SERVER_URL"]})
    r = next(x for x in rep.json()["reglages"] if x["cle"] == "GLPI_SERVER_URL")
    assert (r["provenance"], r["valeur"]) == ("fichier", "https://glpi-fichier.example.com")


def test_une_saisie_vide_prime_aussi(client, admin_headers, monkeypatch):
    """Vider GLPI dans l'interface coupe l'agent, même si le .env a une adresse."""
    monkeypatch.setenv("GLPI_SERVER_URL", "https://glpi-fichier.example.com")
    client.put("/reglages/glpi", headers=admin_headers, json={"valeurs": {"GLPI_SERVER_URL": ""}})
    assert main._glpi_serveur() == ""


# ── Pas de champ décoratif : ce qui est saisi est ce qui sert ─────────────────

def test_les_valeurs_saisies_sont_celles_utilisees(client, admin_headers):
    h = admin_headers
    assert client.put("/reglages/zabbix", headers=h, json={"valeurs": {
        "ZABBIX_API_URL": "https://zbx.example.com",
        "ZABBIX_API_TOKEN": "jeton-secret",
        "ZABBIX_DEPLOYED_GROUP": "OSIRIS-deployes",
        "ZABBIX_PROXY_MAP": "192.0.2.10 = proxy-a\n192.0.2.20=proxy-b",
        "ZABBIX_TEMPLATE_LINUX": "Mon modele Linux",
        "ZABBIX_SUBGROUP_BY_ORG": "oui",
    }}).status_code == 200
    assert zabbix._url() == "https://zbx.example.com/api_jsonrpc.php"
    assert zabbix._jeton() == "jeton-secret"
    assert zabbix._groupe() == "OSIRIS-deployes"
    assert zabbix._proxys() == {"192.0.2.10": "proxy-a", "192.0.2.20": "proxy-b"}
    assert zabbix._modele("linux") == "Mon modele Linux"
    assert zabbix._modele("windows") == "Windows by Zabbix agent active"   # défaut
    assert zabbix._sous_groupe_par_org() is True
    assert zabbix.zabbix_configure()

    client.put("/reglages/glpi", headers=h, json={"valeurs": {"GLPI_SERVER_URL": "https://glpi.example.com"}})
    assert main._glpi_serveur() == "https://glpi.example.com"

    client.put("/reglages/https", headers=h, json={"valeurs": {"OSIRIS_URL_HTTPS": "https://osiris.example.com/"}})
    assert main._url_https() == "https://osiris.example.com"
    assert "https://osiris.example.com" in client.get("/bootstrap/linux").text


def test_chaque_reglage_est_lu_par_le_code():
    """Un réglage proposé à l'écran que personne ne lit serait décoratif."""
    code = "\n".join(p.read_text() for p in pathlib.Path(main.__file__).parent.glob("*.py")
                     if p.name != "reglages.py")
    for d in reglages.DEFINITIONS:
        assert re.search(rf'reglages\.valeur\(\s*(?:"{d.cle}"|[^)]*"{d.cle}")', code), d.cle


# ── Secret ────────────────────────────────────────────────────────────────────

def test_le_jeton_n_est_jamais_renvoye_ni_en_clair(client, admin_headers):
    h = admin_headers
    client.put("/reglages/zabbix", headers=h, json={"valeurs": {"ZABBIX_API_TOKEN": "jeton-secret"}})
    r = _reglage(client, h, "zabbix", "ZABBIX_API_TOKEN")
    assert r["valeur"] is None and r["renseigne"] is True
    assert "jeton-secret" not in json.dumps(client.get("/reglages", headers=h).json())
    with Session(engine) as s:
        assert "jeton-secret" not in s.get(Reglage, "ZABBIX_API_TOKEN").valeur
        audit = s.exec(select(AuditLog).where(AuditLog.action == "reglages")).all()
    assert audit and all("jeton-secret" not in (a.details or "") for a in audit)


def test_un_secret_omis_est_garde(client, admin_headers):
    h = admin_headers
    client.put("/reglages/zabbix", headers=h, json={"valeurs": {"ZABBIX_API_TOKEN": "jeton-secret"}})
    client.put("/reglages/zabbix", headers=h, json={"valeurs": {"ZABBIX_DEPLOYED_GROUP": "G"}})
    assert zabbix._jeton() == "jeton-secret"


# ── Refus ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("groupe,cle,valeur", [
    ("glpi", "GLPI_SERVER_URL", 'https://x/"; rm -rf /'),
    ("glpi", "GLPI_SERVER_URL", "glpi.example.com"),
    ("https", "OSIRIS_URL_HTTPS", "http://osiris.example.com"),
    ("https", "OSIRIS_URL_HTTPS", "https://192.0.2.1"),
    ("https", "OSIRIS_URL_HTTPS", "https://osiris.example.com/chemin"),
    ("zabbix", "ZABBIX_API_URL", "zabbix.example.com"),
    ("zabbix", "ZABBIX_API_TOKEN", "deux mots"),
    ("zabbix", "ZABBIX_PROXY_MAP", "192.0.2.10 proxy-a"),
    ("zabbix", "ZABBIX_DEPLOYED_GROUP", "a\nb"),
    ("zabbix", "ZABBIX_SUBGROUP_BY_ORG", "peut-être"),
])
def test_valeurs_refusees(client, admin_headers, groupe, cle, valeur):
    r = client.put(f"/reglages/{groupe}", headers=admin_headers, json={"valeurs": {cle: valeur}})
    assert r.status_code == 422
    assert reglages.PAR_CLE[cle].libelle in r.json()["detail"]     # dit QUEL champ


def test_un_refus_n_enregistre_rien(client, admin_headers):
    r = client.put("/reglages/zabbix", headers=admin_headers, json={"valeurs": {
        "ZABBIX_DEPLOYED_GROUP": "Bon groupe", "ZABBIX_API_URL": "pas une adresse"}})
    assert r.status_code == 422
    with Session(engine) as s:
        assert s.exec(select(Reglage)).all() == []


@pytest.mark.parametrize("corps", [
    {"valeurs": {"GLPI_SERVER_URL": "https://glpi.example.com"}},   # clé d'un autre groupe
    {"valeurs": {"INCONNU": "x"}},
    {"retirer": ["GLPI_SERVER_URL"]},
    {"valeurs": {}, "champ_en_trop": 1},                              # jamais ignoré en silence
])
def test_cles_hors_groupe_refusees(client, admin_headers, corps):
    assert client.put("/reglages/zabbix", headers=admin_headers, json=corps).status_code == 422


def test_reserve_aux_administrateurs(client, technician_headers):
    assert client.get("/reglages", headers=technician_headers).status_code == 403
    assert client.put("/reglages/glpi", headers=technician_headers,
                      json={"valeurs": {"GLPI_SERVER_URL": ""}}).status_code == 403
    assert client.post("/reglages/glpi/tester", headers=technician_headers, json={}).status_code == 403
    assert client.get("/reglages").status_code == 401


def test_groupe_inconnu(client, admin_headers):
    assert client.put("/reglages/autre", headers=admin_headers, json={}).status_code == 404


# ── Tester ────────────────────────────────────────────────────────────────────

class FauxZabbix:
    """Répond comme un Zabbix 8 ; note l'adresse et le jeton de chaque appel."""
    def __init__(self, groupes=("G",), modeles=("Linux by Zabbix agent active",),
                 proxys=("proxy-a",), jeton_valide="bon"):
        self.groupes, self.modeles, self.proxys = groupes, modeles, proxys
        self.jeton_valide, self.appels = jeton_valide, []

    def __call__(self, methode, params, auth=True, *, url=None, jeton=None):
        self.appels.append((methode, url, jeton))
        if methode == "apiinfo.version":
            return "8.0.1"
        if jeton != self.jeton_valide:
            raise RuntimeError("Not authorised.")
        if methode.endswith(".create") or methode.endswith(".update") or methode.endswith(".delete"):
            raise AssertionError("Tester ne doit rien écrire dans Zabbix")
        if methode == "hostgroup.get":
            return [{"groupid": "1"}] if params["filter"]["name"][0] in self.groupes else []
        if methode == "template.get":
            nom = next(iter(params["filter"].values()))[0]
            return [{"templateid": "9"}] if nom in self.modeles else []
        if methode == "proxy.get":
            return [{"proxyid": "5", "name": n} for n in self.proxys]
        raise AssertionError(methode)


def _tester(client, h, groupe, valeurs):
    r = client.post(f"/reglages/{groupe}/tester", headers=h, json={"valeurs": valeurs})
    assert r.status_code == 200, r.text
    return r.json()


def test_tester_zabbix_essaie_la_saisie_sans_l_enregistrer(client, admin_headers, monkeypatch):
    faux = FauxZabbix()
    monkeypatch.setattr(zabbix, "_call", faux)
    res = _tester(client, admin_headers, "zabbix", {
        "ZABBIX_API_URL": "https://zbx.example.com", "ZABBIX_API_TOKEN": "bon",
        "ZABBIX_DEPLOYED_GROUP": "G", "ZABBIX_PROXY_MAP": "192.0.2.10=proxy-a"})
    assert res["reussi"], res
    assert {u for _, u, _ in faux.appels} == {"https://zbx.example.com/api_jsonrpc.php"}
    etats = {v["libelle"]: v["etat"] for v in res["verifications"]}
    assert etats["Jeton accepté"] == "ok" and etats["Proxy « proxy-a » (192.0.2.10)"] == "ok"
    assert etats["Modèle Windows « Windows by Zabbix agent active »"] == "attention"
    with Session(engine) as s:
        assert s.exec(select(Reglage)).all() == []


def test_tester_zabbix_garde_le_jeton_enregistre_si_champ_vide(client, admin_headers, monkeypatch):
    client.put("/reglages/zabbix", headers=admin_headers, json={"valeurs": {"ZABBIX_API_TOKEN": "bon"}})
    faux = FauxZabbix()
    monkeypatch.setattr(zabbix, "_call", faux)
    res = _tester(client, admin_headers, "zabbix", {
        "ZABBIX_API_URL": "https://zbx.example.com", "ZABBIX_API_TOKEN": "",
        "ZABBIX_DEPLOYED_GROUP": "G"})
    assert any(j == "bon" for _, _, j in faux.appels)
    assert res["reussi"]


def test_tester_zabbix_jeton_refuse_et_proxy_absent(client, admin_headers, monkeypatch):
    monkeypatch.setattr(zabbix, "_call", FauxZabbix())
    base = {"ZABBIX_API_URL": "https://zbx.example.com", "ZABBIX_DEPLOYED_GROUP": "G"}
    res = _tester(client, admin_headers, "zabbix", {**base, "ZABBIX_API_TOKEN": "mauvais"})
    assert not res["reussi"] and res["verifications"][-1]["libelle"] == "Jeton accepté"
    res = _tester(client, admin_headers, "zabbix", {**base, "ZABBIX_API_TOKEN": "bon",
                                                    "ZABBIX_PROXY_MAP": "192.0.2.10=inconnu"})
    assert not res["reussi"]


def test_tester_zabbix_incomplet(client, admin_headers):
    res = _tester(client, admin_headers, "zabbix", {})
    assert not res["reussi"] and "jeton" in res["verifications"][0]["detail"]


def test_tester_une_saisie_invalide_est_refusee(client, admin_headers):
    r = client.post("/reglages/glpi/tester", headers=admin_headers,
                    json={"valeurs": {"GLPI_SERVER_URL": "pas une adresse"}})
    assert r.status_code == 422


@pytest.fixture
def serveur_http():
    """Un petit serveur local qui répond 405 au GET, comme GLPI sans inventaire."""
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(405)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_tester_glpi(serveur_http):
    res = reglages.tester_glpi({"GLPI_SERVER_URL": serveur_http})
    assert res[0]["etat"] == "ok" and "405" in res[0]["detail"]
    assert res[1]["etat"] == "attention"          # HTTP : en clair
    res = reglages.tester_glpi({"GLPI_SERVER_URL": "http://127.0.0.1:1"}, delai=2)
    assert res[0]["etat"] == "echec"
    assert reglages.tester_glpi({"GLPI_SERVER_URL": ""})[0]["etat"] == "attention"


def test_tester_https_sans_serveur():
    res = reglages.tester_https({"OSIRIS_URL_HTTPS": "https://osiris.example.com:1"}, "127.0.0.1", delai=2)
    assert res[0]["etat"] == "echec" and "127.0.0.1:1" in res[0]["detail"]
    assert reglages.tester_https({"OSIRIS_URL_HTTPS": ""}, "127.0.0.1")[0]["etat"] == "attention"


def test_changer_l_adresse_zabbix_oublie_la_version(client, admin_headers, monkeypatch):
    monkeypatch.setattr(zabbix, "_version_serveur", 6)
    client.put("/reglages/zabbix", headers=admin_headers,
               json={"valeurs": {"ZABBIX_API_URL": "https://autre.example.com"}})
    assert zabbix._version_serveur is None


def test_base_illisible_repli_sur_le_fichier(monkeypatch):
    """Table absente (API pas encore migrée) ou base injoignable : le .env
    s'applique, au lieu de faire tomber le rendu d'un script de firstboot."""
    class Panne:
        def __init__(self, *a, **k):
            raise RuntimeError("base injoignable")
    monkeypatch.setattr(reglages, "Session", Panne)
    reglages.vider_cache()
    monkeypatch.setenv("GLPI_SERVER_URL", "https://glpi-fichier.example.com")
    assert reglages.valeur("GLPI_SERVER_URL") == "https://glpi-fichier.example.com"
