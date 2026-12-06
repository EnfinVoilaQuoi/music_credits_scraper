"""Ce que nos navigateurs annoncent suit la version RÉELLE du moteur (2026-12-05).

Un UA figé (Chrome 120 sur un Chromium 156, Chrome installé en 158) contredisait
les marques `sec-ch-ua` du moteur ; sans fenêtre, la coquille « headless shell »
annonçait `HeadlessChrome` jusque dans ses marques. Mesures et choix :
`src/scrapers/empreinte_navigateur.py` ; vérification en vrai :
`scripts/verifier_empreinte_navigateur.py`.
"""

import ast
import re
from pathlib import Path

import pytest

from src.scrapers import empreinte_navigateur as e
from src.utils.versions_navigateur import ChromiumDuCrawl, chromium_de

RACINE = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _cache_vide():
    e.majeure_du_navigateur.cache_clear()
    e.ua_pour_requetes.cache_clear()
    yield
    e.majeure_du_navigateur.cache_clear()
    e.ua_pour_requetes.cache_clear()


@pytest.fixture
def versions(monkeypatch):
    """patchright en 156, Playwright en 159, Chrome installé en 158."""
    par_bibliotheque = {"patchright": "156.0.8078.4", "playwright": "159.0.8154.6"}

    def faux_chromium_de(bibliotheque, *a, **k):
        return ChromiumDuCrawl(par_bibliotheque[bibliotheque], "1", True)

    monkeypatch.setattr(e, "chromium_de", faux_chromium_de)
    monkeypatch.setattr(e, "version_majeure_de_chrome", lambda chrome: 158)
    monkeypatch.setattr("src.scrapers.cdp_chrome.find_chrome", lambda: "chrome.exe")


def test_ua_de_chrome_au_format_reduit():
    assert e.ua_de_chrome(156) == (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
    )


def test_en_fenetre_rien_n_est_impose(versions):
    assert e.options_de_lancement(False) == {}
    assert e.options_de_lancement(False, bibliotheque="playwright") == {}
    assert e.options_de_lancement(False, canal="chrome") == {"channel": "chrome"}


def test_sans_fenetre_le_chromium_complet_a_sa_version(versions):
    """Jamais la coquille headless (marque HeadlessChrome) ; la version est celle
    du binaire que la bibliothèque lance, pas une autre."""
    assert e.options_de_lancement(True) == {
        "channel": "chromium",
        "user_agent": e.ua_de_chrome(156),
    }
    assert e.options_de_lancement(True, bibliotheque="playwright") == {
        "channel": "chromium",
        "user_agent": e.ua_de_chrome(159),
    }


def test_canal_chrome_a_la_version_du_chrome_installe(versions):
    assert e.options_de_lancement(True, canal="chrome") == {
        "channel": "chrome",
        "user_agent": e.ua_de_chrome(158),
    }


def test_un_autre_moteur_garde_son_ua(versions):
    assert e.options_de_lancement(True, canal="msedge") == {"channel": "msedge"}


def test_version_illisible_aucun_ua_invente(monkeypatch):
    """Ni UA inventé, ni `channel="chromium"` : sans Chromium complet lisible, le
    lancement d'avant (coquille headless) plutôt qu'un lancement qui échoue."""
    monkeypatch.setattr(e, "chromium_de", lambda *a, **k: None)
    assert e.options_de_lancement(True) == {}


def test_chromium_complet_absent_garde_la_coquille(monkeypatch):
    """`install --only-shell` : la coquille est là, pas le Chromium complet."""
    monkeypatch.setattr(e, "chromium_de", lambda *a, **k: ChromiumDuCrawl("156.0.1.2", "1", False))
    assert e.options_de_lancement(True) == {}
    assert e.options_de_lancement(True, bibliotheque="playwright") == {}


def test_requetes_a_la_version_du_chrome_installe(versions):
    assert e.ua_pour_requetes() == e.ua_de_chrome(158)


def test_requetes_sans_chrome_installe(monkeypatch, versions):
    monkeypatch.setattr(e, "version_majeure_de_chrome", lambda chrome: None)
    assert e.ua_pour_requetes() == e.ua_de_chrome(156)
    e.ua_pour_requetes.cache_clear()
    e.majeure_du_navigateur.cache_clear()
    monkeypatch.setattr(e, "chromium_de", lambda *a, **k: None)
    assert e.ua_pour_requetes() == e.ua_de_chrome(e.MAJEURE_DE_REPLI)


@pytest.mark.parametrize("bibliotheque", ["patchright", "playwright"])
def test_l_ua_suit_la_bibliotheque_installee(bibliotheque):
    """Sur le venv réel : l'UA sans fenêtre porte la version que la bibliothèque
    installée lance. Mettre à jour patchright ou Playwright met l'en-tête à jour."""
    chromium = chromium_de(bibliotheque)
    if chromium is None or not chromium.installe:
        pytest.skip(f"Chromium de {bibliotheque} non installé")
    ua = e.options_de_lancement(True, bibliotheque=bibliotheque)["user_agent"]
    assert f"Chrome/{chromium.majeure}.0.0.0 " in ua


# ── Cribles ─────────────────────────────────────────────────────────────────────

_CHROME_EN_DUR = re.compile(r"(Headless)?Chrome/\d{2,3}\.")
_LANCEURS = {"launch", "launch_persistent_context"}
_FOURNISSEURS = {"options_de_lancement", "_launch_kwargs"}
#: Liste FERMÉE des lancements qui n'en passent pas par `options_de_lancement`.
_EXCEPTIONS = {
    # Fenêtre visible seulement (on y résout le défi à la main) : rien à imposer.
    ("scripts/warm_cf_profile.py", "main"),
}


def _fichiers_python():
    for dossier in ("src", "scripts"):
        yield from (RACINE / dossier).rglob("*.py")


def test_aucune_version_de_chrome_ecrite_en_dur():
    """Un UA en dur vieillit en silence (Chrome 120 resté un an) : il se forme
    par `empreinte_navigateur`, à la version lue."""
    fautifs = []
    for f in _fichiers_python():
        for n, ligne in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if _CHROME_EN_DUR.search(ligne):
                fautifs.append(f"{f.relative_to(RACINE).as_posix()}:{n}")
    assert not fautifs, fautifs


def test_tout_lancement_de_navigateur_passe_par_l_empreinte():
    fautifs = []
    for f in _fichiers_python():
        chemin = f.relative_to(RACINE).as_posix()
        arbre = ast.parse(f.read_text(encoding="utf-8"))
        for fonction in ast.walk(arbre):
            if not isinstance(fonction, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            appels = [n for n in ast.walk(fonction) if isinstance(n, ast.Call)]
            noms = {
                a.func.attr if isinstance(a.func, ast.Attribute) else getattr(a.func, "id", "")
                for a in appels
            }
            lance = any(
                isinstance(a.func, ast.Attribute)
                and a.func.attr in _LANCEURS
                and isinstance(a.func.value, ast.Attribute)
                and a.func.value.attr == "chromium"
                for a in appels
            )
            if lance and not noms & _FOURNISSEURS and (chemin, fonction.name) not in _EXCEPTIONS:
                fautifs.append(f"{chemin}:{fonction.lineno} {fonction.name}")
    assert not fautifs, fautifs


def test_les_exceptions_existent_encore():
    for chemin, fonction in _EXCEPTIONS:
        source = (RACINE / chemin).read_text(encoding="utf-8")
        assert re.search(rf"def {fonction}\(", source), (chemin, fonction)
