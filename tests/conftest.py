"""Fixtures partagées.

`data_manager` : DataManager branché sur une base SQLite TEMPORAIRE (base
vierge à chaque test), avec le chargement des certifications neutralisé
(il importerait les CSV SNEP réels de data/ — lent et non hermétique).

Ces tests de comportement serviront de filet de sécurité pour la migration
SQLAlchemy 2.0 + Alembic : ils ne testent que l'API publique (save/get),
jamais le SQL.

`load_fixture` / `load_fixture_json` : chargement des pages réelles
enregistrées dans tests/fixtures/ (capture : scripts/capture_fixtures.py).
Skip propre si la fixture n'a pas encore été capturée — la suite reste verte
sur un clone frais.
"""

import json
import os
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# Tests PyQt6 (pytest-qt) : jamais de fenêtre à l'écran, en local comme en CI.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def src_d_ailleurs(fichier_src: str | None, racine: Path) -> str | None:
    """PUR. Pourquoi le paquet `src` importé (`src.__file__`) n'est pas celui
    de `racine` (le dossier où tourne pytest), ou None s'il l'est."""
    if not fichier_src:
        return "le paquet `src` importé n'a pas de fichier (paquet d'espace de noms ?)"
    dossier = Path(fichier_src).resolve().parent
    attendu = (racine / "src").resolve()
    if os.path.normcase(str(dossier)) == os.path.normcase(str(attendu)):
        return None
    return f"`src` importé depuis {dossier}, et non {attendu}"


def pytest_configure(config):
    """Les tests jugent le code du dossier où tourne pytest, ou ne tournent pas.

    Cas d'origine (2026-10-30) : un agent lancé dans un worktree importait le
    `src` du checkout principal (installation `pip install -e .`), et ses mesures
    portaient sur le mauvais code sans que rien ne le dise. → arrêt immédiat.
    """
    import src

    raison = src_d_ailleurs(getattr(src, "__file__", None), Path(config.rootpath))
    if raison:
        pytest.exit(
            f"Mauvais code sous test : {raison}. Mettre le dossier testé en tête de "
            f'PYTHONPATH (PowerShell : $env:PYTHONPATH = "{config.rootpath}") puis '
            'relancer ; vérifier par `python -c "import src; print(src.__file__)"`.',
            returncode=pytest.ExitCode.USAGE_ERROR,
        )


def load_fixture(relpath: str) -> str:
    """Contenu texte d'une fixture enregistrée (skip si absente)."""
    path = FIXTURES_DIR / relpath
    if not path.exists():
        pytest.skip(f"fixture manquante: {relpath} — lancer scripts/capture_fixtures.py")
    return path.read_text(encoding="utf-8")


def load_fixture_json(relpath: str) -> dict:
    """Fixture JSON parsée (skip si absente)."""
    return json.loads(load_fixture(relpath))


@pytest.fixture(autouse=True)
def _oracle_spotify_hors_ligne(monkeypatch):
    """AUCUN test ne parle à Spotify.

    Le garde-fou de justesse d'un `spotify_id` (2026-09-08) interroge la page
    `/embed/` quand aucun lecteur ne lui est injecté. Branché tel quel, il rendait
    la suite NON HERMÉTIQUE — exactement le défaut relevé sur le repli LLM, où un
    test partait soit en timeout de 34 s, soit en vraie inférence.

    Le lecteur rend `None`, ce qui signifie « on ne conclut pas » : un ID non
    vérifiable n'est pas un ID fautif, donc le comportement par défaut des tests
    est inchangé. Un test qui veut EXERCER le garde-fou injecte son propre
    lecteur (ou appelle `identite_concorde`, qui est pur).
    """
    monkeypatch.setattr("src.utils.spotify_identity.lire_identite_http", lambda spotify_id: None)
    # La page titre (disque d'un titre générique) ouvrirait un navigateur.
    monkeypatch.setattr("src.utils.spotify_identity.lire_album_page", lambda spotify_id: None)
    # Même règle pour l'oracle Deezer de l'audit des ids (2026-09-22) et de
    # l'audit des ISRC hérités (2026-09-23).
    monkeypatch.setattr("src.utils.deezer_identity.lire_piste_http", lambda deezer_id: None)
    monkeypatch.setattr("src.utils.deezer_identity.lire_pistes_album_http", lambda album_id: None)
    monkeypatch.setattr("src.utils.deezer_identity.lire_piste_isrc_http", lambda isrc: None)


@pytest.fixture(autouse=True)
def _aucune_boite_de_dialogue(monkeypatch):
    """AUCUN test n'ouvre de boîte de dialogue Tk.

    Même famille que les oracles hors ligne : un `messagebox` réel ATTEND un
    clic — un test de la vue morceaux a laissé une popup « Erreur de tri » à
    l'écran bien après la fin du run, et mis 82 s à rendre la main
    (2026-09-22). Les réponses par défaut sont neutres : « non » à une
    question, rien à afficher. Un test qui veut EXERCER un dialogue
    monkeypatche sa propre réponse par-dessus.
    """
    from tkinter import messagebox

    for nom, reponse in (
        ("showinfo", None),
        ("showwarning", None),
        ("showerror", None),
        ("askyesno", False),
        ("askokcancel", False),
        ("askretrycancel", False),
        ("askquestion", "no"),
    ):
        monkeypatch.setattr(messagebox, nom, lambda *a, _r=reponse, **k: _r, raising=False)


@pytest.fixture(autouse=True)
def _gate_spotify_sans_fournisseur(monkeypatch):
    """Le fournisseur de titres du gate Spotify est posé par `DataManager` : sans
    ce cran, il survivrait d'un test à l'autre en pointant une base détruite."""
    from src.utils import spotify_identity

    monkeypatch.setattr(spotify_identity, "fournisseur_titres", None)
    monkeypatch.setattr(spotify_identity, "fournisseur_propres", None)
    monkeypatch.setattr(spotify_identity, "fournisseur_ids_artiste", None)
    monkeypatch.setattr(spotify_identity, "fournisseur_ids_du_disque", None)
    from src.utils import deezer_identity

    monkeypatch.setattr(deezer_identity, "fournisseur_albums_live", None)
    from src.utils import titre_annee

    monkeypatch.setattr(titre_annee, "fournisseur_durees", None)


@pytest.fixture(autouse=True)
def _brut_isole(tmp_path, monkeypatch):
    """AUCUN test n'écrit le brut réel des sources (`data/brut/brut.db`)."""
    from src.persistence import brut

    brut.fermer()
    monkeypatch.setattr(brut, "CHEMIN", tmp_path / "brut" / "brut.db")
    yield
    brut.fermer()


@pytest.fixture(autouse=True)
def _images_isolees(tmp_path, monkeypatch):
    """AUCUN test ne lit `data/images/` réel : l'audit y juge les photos
    (`audit.photos_par_defaut`, ~1 min sur le vrai dossier, 2026-11-10)."""
    from src.services.familles_audit import images

    monkeypatch.setattr(images, "DOSSIER_IMAGES", tmp_path / "images")


@pytest.fixture(autouse=True)
def _magasin_des_certifs_vide(monkeypatch):
    """AUCUN audit de test ne lit les CSV de certifs réels (`data/certifications/`,
    ~20 s de chargement) : la famille `certif_non_reliee` reçoit un magasin
    absent. Un test qui l'exerce injecte le sien."""
    from src.services.familles_audit import assemblage

    monkeypatch.setattr(assemblage, "magasin_des_certifs", lambda: None)


@pytest.fixture(autouse=True)
def _caches_des_sources_isoles(tmp_path, monkeypatch):
    """AUCUN test ne lit ni ne purge les vrais caches des sources : onze le
    faisaient (rejets d'ID Spotify, `oublier_identifiant`), sans bruit tant que le
    fichier vivait à la racine du code, hors de la garde de `data/` (2026-12-23)."""
    from src.api import getsongbpm_api, reccobeats_api
    from src.scrapers import spotify_id_scraper_v2
    from src.utils import ytm_disques

    for module in (getsongbpm_api, reccobeats_api, spotify_id_scraper_v2, ytm_disques):
        monkeypatch.setattr(module, "CACHES_DIR", tmp_path / "caches")


@pytest.fixture(autouse=True)
def _corpus_de_certifs_vide(tmp_path_factory, monkeypatch):
    """AUCUN test ne charge le corpus de certifs réel par `get_cert_matcher` : ses
    CSV sont versionnés, la garde de `data/` les laisse donc passer, et une fin de
    discographie en test coûtait 14 s et dépendait du corpus du jour (2026-12-23).
    Un test du matcher pose ses propres CSV et son `DATA_PATH`."""
    from src.utils import cert_matcher

    monkeypatch.setattr(cert_matcher, "DATA_PATH", str(tmp_path_factory.getbasetemp() / "vide"))
    monkeypatch.setattr(cert_matcher, "_instance", None)
    monkeypatch.setattr(cert_matcher, "_etat_charge", None)
    monkeypatch.setattr(cert_matcher, "_a_verifier", False)


@pytest.fixture(autouse=True)
def _pages_desactivees_isolees(tmp_path, monkeypatch):
    """AUCUN test ne lit `data/disabled_tracks/` réel : le panneau les relit
    (`revue.fiches_actives`, 2026-10-31)."""
    from src.utils import deleted_tracks_manager, disabled_tracks_manager

    monkeypatch.setattr(disabled_tracks_manager, "DATA_DIR", tmp_path)
    # Ni `data/deleted_tracks/` : une règle du panneau y écrit (pages
    # « Non-Music » supprimées, 2026-11-02).
    monkeypatch.setattr(deleted_tracks_manager, "DATA_DIR", tmp_path)


@pytest.fixture(autouse=True)
def _corrections_de_fiches_isolees(tmp_path, monkeypatch):
    """AUCUN test ne lit `data/corrections/fiches.json` réel : il est relu par le
    gate Spotify, `save_track` et l'import discographie (2026-09-24)."""
    from src.utils import corrections_fiches

    monkeypatch.setattr(corrections_fiches, "FICHIER", tmp_path / "corrections_fiches.json")
    # Les profils Genius réunis (`data/corrections/profils_genius.json`, versionné)
    # changeraient les clés de personne des tests : un fichier vide à part.
    from src.utils import profils_genius

    monkeypatch.setattr(profils_genius, "FICHIER", tmp_path / "profils_genius.json")
    profils_genius.recharger()
    from src.utils import photos_personnes

    monkeypatch.setattr(photos_personnes, "REFUS", tmp_path / "photos_refusees.json")
    # Le moteur est posé par chaque `DataManager` construit : sans remise à
    # zéro, un test SANS base lirait et écrirait la base d'un test précédent.
    monkeypatch.setattr(corrections_fiches, "moteur", None)
    from src.utils import kworb_links_manager

    monkeypatch.setattr(kworb_links_manager, "moteur", None)
    # Sans base, les décisions Kworb se lisent dans `data/kworb_links/` réel
    # (`test_fenetre_se_construit` lisait celles d'A2H, 2026-11-19).
    monkeypatch.setattr(kworb_links_manager, "DATA_DIR", tmp_path)


@pytest.fixture(autouse=True)
def _cache_des_tracklists_isole(tmp_path, monkeypatch):
    """AUCUN test n'écrit `data/tracklists_genius.json` réel (run discographie)."""
    from src.services import tracklists_genius

    monkeypatch.setattr(tracklists_genius, "FICHIER", tmp_path / "tracklists_genius.json")


@pytest.fixture(autouse=True)
def _cache_des_nouveautes_isole(tmp_path, monkeypatch):
    """AUCUN test n'écrit le cache du badge « nouveautés » réel.

    Un run discographie l'OUBLIE pour l'artiste traité (2026-09-24) : sans ce
    cran, un test de `discographie.run` retirait l'entrée de l'artiste d'id 1
    dans `data/nouveautes_cache.json`.
    """
    from src.utils import nouveautes_cache

    monkeypatch.setattr(nouveautes_cache, "FICHIER", tmp_path / "nouveautes_cache.json")


@pytest.fixture(autouse=True)
def _aucun_chrome_de_debug(monkeypatch):
    """AUCUN test ne lance Chrome.

    `ultratop_fetch.preparer_route_cdp` (2026-09-17) lance un Chrome de debug
    quand `GENIUS_CDP_URL` manque — c'est son rôle, et tout ce qui scrape
    Ultratop y passe (`update_brma.main`, la sonde complète, la capture de
    fixtures). Sans ce cran, un test qui traverse `main()` ouvrirait un vrai
    navigateur sur la machine du développeur et échouerait sur le CI, qui n'en a
    pas. Le neutraliser rend « Chrome introuvable », le cas le plus proche du
    CI ; un test qui veut EXERCER la route pose la variable ou remplace
    `ensure_cdp_chrome` lui-même. `GENIUS_CDP_URL` est retirée pour que le `.env`
    du développeur ne fasse pas passer un test qui échoue ailleurs.
    """
    monkeypatch.delenv("GENIUS_CDP_URL", raising=False)
    monkeypatch.setattr("src.scrapers.cdp_chrome.ensure_cdp_chrome", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _aucun_export_de_decisions(monkeypatch):
    """AUCUN test n'écrit dans le dossier versionné des décisions.

    `cli.main` exporte les décisions en fin de run vers `DECISIONS_DIR`
    (2026-10-19) — sur la machine du développeur, un dépôt git réel. Un test qui
    veut l'export pose lui-même `config.DECISIONS_DIR`.
    """
    monkeypatch.setattr("src.config.DECISIONS_DIR", None)


@pytest.fixture(autouse=True)
def _aucune_copie_du_brut(monkeypatch):
    """AUCUN test ne copie de brut vers `BRUT_BACKUP_DIR` (le dossier réel du
    développeur, souvent un autre disque). Un test qui veut la copie pose
    lui-même `config.BRUT_BACKUP_DIR`."""
    monkeypatch.setattr("src.config.BRUT_BACKUP_DIR", None)
    monkeypatch.setattr("src.config.BASE_BACKUP_EXTERNE_DIR", None)


def chemin_sous(chemin, dossier: str) -> bool:
    """PUR. `chemin` (str, Path, octets ; un descripteur entier n'est pas un
    chemin) est-il sous `dossier` (absolu, normalisé par `os.path.normcase`) ?"""
    if isinstance(chemin, int):
        return False
    try:
        brut = os.fsdecode(os.fspath(chemin))
    except TypeError:
        return False
    absolu = os.path.normcase(os.path.abspath(brut))
    return absolu == dossier or absolu.startswith(dossier + os.sep)


@pytest.fixture(scope="session")
def _versionnes_de_data():
    """Les fichiers de `data/` VERSIONNÉS (icônes, corpus de certifs,
    `corrections/fiches.json`) : identiques sur le CI, un test peut les lire.
    Sans git, aucun : la garde est alors stricte."""
    import subprocess

    from src import config

    racine = os.path.dirname(os.path.abspath(config.DATA_DIR))
    try:
        sortie = subprocess.run(
            ["git", "-C", racine, "ls-files", "-z", "data"],
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return frozenset()
    return frozenset(
        os.path.normcase(os.path.abspath(os.path.join(racine, os.fsdecode(f))))
        for f in sortie.split(b"\0")
        if f
    )


@pytest.fixture(autouse=True)
def _aucune_lecture_de_data_reel(monkeypatch, request, _versionnes_de_data):
    """AUCUN test n'ouvre un fichier sous le `data/` réel (`config.DATA_DIR`) :
    ni `open` (donc `Path.read_text`, pandas…), ni `sqlite3.connect` — sauf les
    fichiers versionnés (`_versionnes_de_data`), les mêmes partout.

    Les crans précédents isolent chaque fichier CONNU ; celui-ci attrape les
    autres. Récidive du 2026-11-18 : `test_certifs_update` chargeait tout le
    corpus de certifs réel (98 s), vu à sa seule lenteur. L'ouverture lève
    `PermissionError` ET la faute est notée : un `except OSError` du code testé
    qui l'avalerait n'empêche pas le test d'échouer.
    """
    import builtins
    import io
    import sqlite3

    from src import config

    dossier = os.path.normcase(os.path.abspath(config.DATA_DIR))
    fautes: list[str] = []

    def garde(reel):
        def ouvrir(chemin, *a, **k):
            if chemin_sous(chemin, dossier) and (
                os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(chemin))))
                not in _versionnes_de_data
            ):
                fautes.append(os.fsdecode(os.fspath(chemin)))
                raise PermissionError(f"test : lecture du data/ réel interdite ({chemin})")
            return reel(chemin, *a, **k)

        return ouvrir

    ouvrir = garde(io.open)
    monkeypatch.setattr(builtins, "open", ouvrir)
    monkeypatch.setattr(io, "open", ouvrir)
    monkeypatch.setattr(sqlite3, "connect", garde(sqlite3.connect))
    # SQLAlchemy (pysqlite) passe par `sqlite3.dbapi2.connect`.
    monkeypatch.setattr(sqlite3.dbapi2, "connect", garde(sqlite3.dbapi2.connect))
    yield fautes  # un test de la garde vide la liste
    if fautes:
        pytest.fail(f"{request.node.nodeid} ouvre le data/ réel : {sorted(set(fautes))[:5]}")


def adresse_locale(hote) -> bool:
    """PUR. Un hôte de la machine même (`socketpair` d'asyncio sous Windows,
    serveur de test) ; tout autre nom ou adresse est le réseau."""
    if isinstance(hote, bytes):
        hote = hote.decode("ascii", "replace")
    if hote is None or hote == "":
        return True
    texte = str(hote).lower()
    return texte in ("localhost", "::1") or texte.startswith("127.")


@pytest.fixture(autouse=True)
def _aucun_reseau(monkeypatch, request):
    """AUCUN test ne parle au réseau : ni résolution de nom, ni connexion hors de
    la machine. Les crans plus haut neutralisent chaque source CONNUE ; celui-ci
    attrape les autres (règle restée « leçon seule » jusqu'au 2026-12-23, H10 de
    la revue).

    Comme pour `data/`, l'appel lève ET la faute est notée : un `except OSError`
    du code testé ne la cache pas. Hors de portée : les clients natifs (`wreq`,
    un navigateur), qui n'utilisent pas `socket` de Python.
    """
    import socket

    fautes: list[str] = []

    def refuser(hote):
        fautes.append(str(hote))
        raise OSError(f"test : réseau interdit ({hote})")

    def garde_connexion(reelle):
        def connecter(self, adresse, *a, **k):
            # Une adresse qui n'est pas un couple (hôte, port) est un socket local.
            if isinstance(adresse, tuple) and not adresse_locale(adresse[0]):
                refuser(adresse[0])
            return reelle(self, adresse, *a, **k)

        return connecter

    resoudre = socket.getaddrinfo

    def getaddrinfo(hote, *a, **k):
        if not adresse_locale(hote):
            refuser(hote)
        return resoudre(hote, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", garde_connexion(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", garde_connexion(socket.socket.connect_ex))
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield fautes  # un test de la garde vide la liste
    if fautes:
        pytest.fail(f"{request.node.nodeid} parle au réseau : {sorted(set(fautes))[:5]}")


@pytest.fixture(scope="session")
def _gabarit_base_migree(tmp_path_factory):
    """UNE base migrée jusqu'à `head` pour toute la session, copiée par test.

    Chaque `DataManager()` sur un fichier neuf rejoue toutes les révisions
    Alembic : 1,1 s par base, ~600 bases par suite, soit ~11 des 14 minutes
    (mesuré 2026-10-11). Sur une copie déjà à `head`, `_ensure_schema` ne fait
    plus rien : 0,03 s. La migration elle-même reste testée là où c'est son
    sujet (`test_alembic_*`, qui construisent leurs propres bases).
    """
    import src.utils.data_manager as dm_mod

    gabarit = tmp_path_factory.mktemp("gabarit") / "gabarit.db"
    origine = dm_mod.DATABASE_URL
    dm_mod.DATABASE_URL = f"sqlite:///{gabarit.as_posix()}"
    try:
        dm_mod.DataManager()
    finally:
        dm_mod.DATABASE_URL = origine
    return gabarit


@pytest.fixture
def data_manager(tmp_path, monkeypatch, _gabarit_base_migree):
    # DataManager n'importe plus les certifications au démarrage (elles vivent
    # dans certif_snep.csv) : seule la base à isoler reste à monkeypatcher.
    import sqlite3
    from contextlib import closing

    import src.utils.data_manager as dm_mod

    db_file = tmp_path / "test_music_credits.db"
    # Par l'API de sauvegarde, pas fichier par fichier : en WAL (2026-10-20),
    # des écritures peuvent n'être que dans le `-wal` du gabarit.
    with (
        closing(sqlite3.connect(_gabarit_base_migree)) as src,
        closing(sqlite3.connect(db_file)) as dest,
    ):
        src.backup(dest)
    monkeypatch.setattr(dm_mod, "DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    return dm_mod.DataManager()


@pytest.fixture(scope="session")
def racine_tk():
    """UNE racine Tk pour TOUTE la session. Recréer Tk après `destroy()` dans le
    même process rate sous Windows (« Can't find a usable init.tcl ») : chaque
    fichier qui créait la sienne faisait tomber les suivants en « aucun
    affichage disponible » — des tests GUI ignorés en silence dès qu'ils ne
    tournaient pas seuls (mesuré 2026-09-26 : `test_snep_slugs` 19/19 seul,
    ignoré en lot)."""
    ctk = pytest.importorskip("customtkinter")
    try:
        root = ctk.CTk()
    except Exception as exc:  # noqa: BLE001 — pas d'affichage (CI headless)
        pytest.skip(f"aucun affichage disponible : {exc!r}")
    root.withdraw()
    yield root
    root.destroy()


def pytest_runtest_teardown(item):
    """Après un test qui a touché Tk, le ramasse-miettes passe SUR LE FIL
    PRINCIPAL. Sinon les variables Tk de ses widgets restent en cycles et sont
    collectées plus tard par n'importe quel fil : un fil de fond qui détruit un
    objet Tk attend ~1 s la boucle principale puis lève « main thread is not
    in main loop » — 5 objets, 5 s, et `test_en_fond_signale_l_echec` dépassait
    son délai en CI (2026-10-11)."""
    if "racine_tk" in getattr(item, "fixturenames", ()):
        import gc

        gc.collect()
