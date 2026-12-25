"""La GUI PyQt6 (`src/gui_qt`) — pytest-qt, hors écran (`QT_QPA_PLATFORM`).

Ce qui est gelé : aucun worker ne touche un widget (tout passe par signal),
un run coupé est PARTIEL, la sélection porte des identifiants et survit au
tri, au filtre et au rafraîchissement, et les préférences ne sortent jamais
d'un fichier temporaire.
"""

import time
from datetime import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import QSettings, Qt  # noqa: E402

from src.concurrency import lifecycle  # noqa: E402
from src.gui_qt import pont  # noqa: E402
from src.gui_qt.file_taches import FileTaches  # noqa: E402
from src.gui_qt.modele import ModeleMorceaux, ProxyMorceaux  # noqa: E402
from src.gui_qt.pont import Etat, Taches, etat_final  # noqa: E402
from src.models import Artist, Track  # noqa: E402
from src.models.track import Credit, CreditRole  # noqa: E402
from src.presentation import filtres, table  # noqa: E402
from src.taches import modele as taches_modele  # noqa: E402
from src.taches.stockage import Stockage  # noqa: E402
from src.utils.database_backup import SauvegardeImpossible  # noqa: E402
from src.utils.track_validation import Contexte  # noqa: E402


@pytest.fixture(autouse=True)
def _drapeau_d_arret_rearme():
    lifecycle.reset()
    yield
    lifecycle.reset()


def morceau(id_, titre="Titre", sp=1000, yt=500, bpm=142, credits=True):
    t = Track(title=titre, artist=Artist(name="Isha"), release_date="2021-06-15", duration=200)
    t.id = id_
    t.album = "La vie augmente"
    t.lyrics.text, t.lyrics.present = "des paroles", True
    t.lyrics.synced = "[00:01.00] des paroles"
    t.audio.bpm, t.audio.musical_key = bpm, "Do mineur"
    t.spotify_id = f"{id_:022d}"
    t.streams.spotify_streams, t.streams.ytm_streams = sp, yt
    if credits:
        t.add_credit(Credit(name="Ponko", role=CreditRole.PRODUCER))
        t.add_credit(Credit(name="Isha", role=CreditRole.WRITER))
    return t


def lignes(*tracks, desactives=()):
    ctx = Contexte(types_par_album={"la vie augmente": "album"}, desactives=frozenset(desactives))
    return table.construire_lignes(tracks, ctx, ("Isha",))


# ── état final d'un run (pur) ────────────────────────────────────────────────


class TestEtatFinal:
    def test_bilan_complet(self):
        bilan = SimpleNamespace(complete=True, resume=lambda: "12 morceaux")
        assert etat_final(bilan, None, False) == (Etat.COMPLET, "12 morceaux")

    def test_bilan_coupe_est_partiel_meme_apres_des_ecritures(self):
        bilan = SimpleNamespace(complete=False, motif="délai dépassé", resume=lambda: "")
        assert etat_final(bilan, None, False) == (Etat.PARTIEL, "délai dépassé")

    def test_arret_demande(self):
        bilan = SimpleNamespace(complete=False, motif="", resume=lambda: "")
        assert etat_final(bilan, None, True)[0] is Etat.ARRETE

    def test_erreur(self):
        assert etat_final(None, "boum", False) == (Etat.ERREUR, "boum")

    def test_resultat_sans_bilan_est_complet(self):
        assert etat_final(42, None, False)[0] is Etat.COMPLET


def test_un_vrai_bilan_de_cycle_a_un_compte_rendu():
    """Qt attendait un `resume()` qu'aucun bilan n'a : rien ne s'affichait
    (G1, 2026-12-22)."""
    from src.models import Artist
    from src.services import cycle
    from src.services.runtime import Bilan

    bilan = cycle.BilanCycle(artist_name="Isha")
    bilan.etapes["credits"] = Bilan(complete=False, motif="coupure réseau")
    bilan.interrompu("étape(s) incomplète(s) : credits")
    rendu = cycle.compte_rendu(bilan, cycle.OptionsCycle(), Artist(name="Isha"))
    etat, message = etat_final(rendu, None, False)
    assert etat is Etat.PARTIEL
    assert "Cycle — Isha" in message and "coupure réseau" in message and not rendu.details

    bilan.etapes["streams"] = Bilan(complete=False, motif="autre")
    rendu = cycle.compte_rendu(bilan, cycle.OptionsCycle(), Artist(name="Isha"))
    assert "autre" in rendu.details and "Cycle — Isha" in rendu.resume()


# ── centre des tâches ────────────────────────────────────────────────────────


class TestTaches:
    def test_progression_puis_fin_par_signaux(self, qtbot):
        taches = Taches()

        def corps(hooks):
            hooks.progress(3, 10, "Morceau", "Crédits")
            return SimpleNamespace(complete=False, motif="coupé", resume=lambda: "")

        with qtbot.waitSignal(taches.terminee, timeout=10_000):
            assert taches.lancer("credits", "Crédits — Isha", corps)
        t = taches.tache("credits")
        assert t.etat is Etat.PARTIEL and t.message == "coupé"
        assert t.total == 10 and not t.active
        taches.fermer()

    def test_un_seul_run_a_la_fois(self, qtbot):
        taches = Taches()
        import threading

        libere = threading.Event()
        with qtbot.waitSignal(taches.terminee, timeout=10_000):
            assert taches.lancer("a", "A", lambda hooks: libere.wait(5))
            assert not taches.lancer("b", "B", lambda hooks: None)
            assert taches.tache("b") is None
            libere.set()
        taches.fermer()

    def test_arret_demande_vu_par_should_stop(self, qtbot):
        taches = Taches()
        import threading

        vu = threading.Event()

        def corps(hooks):
            for _ in range(500):
                if hooks.should_stop():
                    vu.set()
                    return SimpleNamespace(complete=False, motif="", resume=lambda: "")
                time.sleep(0.01)
            return None

        with qtbot.waitSignal(taches.terminee, timeout=10_000):
            taches.lancer("x", "X", corps)
            taches.demander_arret("x")
        assert vu.is_set()
        assert taches.tache("x").etat is Etat.ARRETE
        taches.fermer()

    def test_exception_du_corps(self, qtbot):
        taches = Taches()

        def corps(hooks):
            raise ValueError("page illisible")

        with qtbot.waitSignal(taches.terminee, timeout=10_000):
            taches.lancer("x", "X", corps)
        t = taches.tache("x")
        assert t.etat is Etat.ERREUR and "page illisible" in t.message
        taches.fermer()

    def test_recit_va_au_journal_du_run(self, qtbot):
        from src.utils.logger import RECIT, get_logger

        taches = Taches()

        def corps(hooks):
            get_logger(RECIT).info("▶ Crédits — Isha")
            return None

        with qtbot.waitSignal(taches.terminee, timeout=10_000):
            taches.lancer("x", "X", corps)
        qtbot.waitUntil(lambda: any("Crédits" in ligne for ligne in taches.tache("x").journal))
        taches.fermer()

    def test_en_fond_rappelle_sur_le_fil_de_l_interface(self, qtbot):
        import threading

        principal = threading.get_ident()
        recu = {}

        def rappel(valeur):
            recu["valeur"], recu["fil"] = valeur, threading.get_ident()

        pont.en_fond(lambda: 7 * 6, rappel)
        qtbot.waitUntil(lambda: "valeur" in recu, timeout=5_000)
        assert recu == {"valeur": 42, "fil": principal}

    def test_en_fond_signale_l_echec(self, qtbot):
        echecs = []
        pont.en_fond(lambda: 1 / 0, lambda _: None, echecs.append)
        qtbot.waitUntil(lambda: bool(echecs), timeout=5_000)
        assert "ZeroDivisionError" in echecs[0]


# ── modèle et proxy ──────────────────────────────────────────────────────────


@pytest.fixture
def modele_proxy(qapp):
    modele = ModeleMorceaux()
    proxy = ProxyMorceaux()
    proxy.setSourceModel(modele)
    modele.charger(
        lignes(morceau(1, "A", sp=10), morceau(2, "B", sp=1000), morceau(3, "C", sp=5, bpm=None))
    )
    return modele, proxy


class TestModele:
    def test_coche_par_identifiant_survit_au_tri(self, modele_proxy):
        modele, proxy = modele_proxy
        modele.setData(
            modele.index(0, 0), Qt.CheckState.Checked.value, Qt.ItemDataRole.CheckStateRole
        )
        assert modele.selection == {1}
        proxy.sort(
            table.COLONNES.index(table.COLONNES_PAR_ID["streams"]) + 1, Qt.SortOrder.DescendingOrder
        )
        assert [ligne.id for ligne in proxy.lignes_visibles()] == [2, 1, 3]
        assert modele.selection == {1}

    def test_tri_par_valeur_metier_pas_par_texte(self, modele_proxy):
        modele, proxy = modele_proxy
        colonne = table.COLONNES.index(table.COLONNES_PAR_ID["streams"]) + 1
        proxy.sort(colonne, Qt.SortOrder.AscendingOrder)
        # « 1 500 » < « 505 » en texte ; en nombre, 505 et 510 passent avant.
        assert [ligne.id for ligne in proxy.lignes_visibles()] == [3, 1, 2]

    def test_filtre_manque(self, modele_proxy):
        _, proxy = modele_proxy
        proxy.definir_filtre(filtres.Filtre(manque=filtres.ChampPied.AUDIO))
        assert [ligne.id for ligne in proxy.lignes_visibles()] == [3]

    def test_remplacer_garde_la_selection(self, modele_proxy):
        modele, _ = modele_proxy
        modele.cocher([1, 2])
        modele.remplacer(lignes(morceau(2, "B bis"), morceau(4, "Nouveau")))
        assert modele.selection == {1, 2}
        assert [ligne.id for ligne in modele.lignes] == [1, 2, 3, 4]
        assert modele.lignes[1].valeurs["titre"] == "B bis"

    def test_desactive_incochable(self, qapp):
        modele = ModeleMorceaux()
        modele.charger(lignes(morceau(1), morceau(2), desactives={2}))
        modele.cocher([1, 2])
        assert modele.selection == {1}
        assert modele.data(modele.index(1, 0), Qt.ItemDataRole.CheckStateRole) is None


# ── fiche ────────────────────────────────────────────────────────────────────


def test_fiche_sept_onglets(qtbot):
    from src.gui_qt.fiche import VueFiche

    vue = VueFiche()
    qtbot.addWidget(vue)
    (ligne,) = lignes(morceau(1, "Ailleurs"))
    vue.afficher(ligne)
    assert vue.titre.text() == "Ailleurs"
    assert [vue.onglets.tabText(i) for i in range(vue.onglets.count())] == [
        "Crédits",
        "Paroles",
        "Samples",
        "Versions",
        "Certifs",
        "Streams",
        "Technique",
    ]
    vue.onglets.setCurrentIndex(5)
    vue.afficher(ligne)  # l'onglet choisi survit au changement de morceau
    assert vue.onglets.currentIndex() == 5
    vue.afficher(None)
    assert vue.vide.isVisibleTo(vue) and not vue.onglets.isVisibleTo(vue)


# ── fenêtre principale ───────────────────────────────────────────────────────


@pytest.fixture
def fenetre(qtbot, data_manager, tmp_path, monkeypatch):
    from src.gui_qt.fenetre import FenetrePrincipale
    from src.gui_qt.panneaux import Panneaux
    from src.services.panneau.detecteurs import analyse
    from src.utils.deleted_tracks_manager import DeletedTracksManager
    from src.utils.disabled_tracks_manager import DisabledTracksManager

    # Le panneau Décisions lit les pages désactivées du dossier RÉEL : jamais
    # dans un test.
    monkeypatch.setattr(analyse, "fiches_actives", lambda artiste: list(artiste.tracks or []))
    # Ni les bases de certifs réelles (pastille au démarrage).
    monkeypatch.setattr(Panneaux, "compter_certifs", lambda self: None)
    # Ni la vraie file des tâches : une file à part, sans superviseur (cliente).
    monkeypatch.setattr(FileTaches, "ouvrir", classmethod(_file_de_test(tmp_path)))

    desactives = DisabledTracksManager()
    desactives.disabled_tracks_dir = tmp_path
    supprimes = DeletedTracksManager()
    supprimes.deleted_tracks_dir = tmp_path
    runtime = SimpleNamespace(data_manager=data_manager, disabled=desactives, deleted=supprimes)
    artiste = Artist(name="Isha")
    data_manager.save_artist(artiste)
    # Les crédits se sauvent tels quels (le BPM, lui, vit dans les observations).
    for i, titre in enumerate(("Ailleurs", "J.000.$", "Sans crédits"), start=1):
        t = morceau(i, titre, credits=titre != "Sans crédits")
        t.id, t.artist = None, artiste
        data_manager.save_track(t)
    reglages = QSettings(str(tmp_path / "reglages.ini"), QSettings.Format.IniFormat)
    f = FenetrePrincipale(runtime, reglages)
    qtbot.addWidget(f)
    return f


def _file_de_test(tmp_path):
    stockage = Stockage(tmp_path / "taches.db")

    def ouvrir(cls, *a, parent=None, **k):
        return cls(stockage, None, externe="(test) aucun superviseur", parent=parent)

    return ouvrir


def _charger(qtbot, f, nom="Isha"):
    f.charger(nom)
    qtbot.waitUntil(
        lambda: f.chargement is not None and f.barre.recherche.isEnabled(), timeout=10_000
    )


def test_fenetre_charge_un_artiste(qtbot, fenetre):
    _charger(qtbot, fenetre)
    assert len(fenetre.modele.lignes) == 3
    assert fenetre.cartouche.titres.text().startswith("3 titres")
    assert fenetre.pied.compteurs[filtres.ChampPied.CREDITS].text() == "Crédits (2/3)"
    assert fenetre.pied.selection.text() == "0 titre sélectionné (0/3)"
    assert all(b.isEnabled() for b in fenetre.flux.boutons.values())
    assert fenetre.reglages.value("artiste") == "Isha"


def test_options_de_discographie_memorisees(qtbot, fenetre, monkeypatch):
    from src.gui_qt.fenetre import FenetrePrincipale

    _charger(qtbot, fenetre)
    _repondre_oui(monkeypatch)
    fenetre.runs.demander_flux("disco", "Discographie")
    actions = fenetre.flux.actions_portee["disco"]
    actions["maj"].setChecked(True)
    actions["images"].setChecked(False)
    assert "mise à jour rapide" in fenetre.flux.boutons["disco"].toolTip()
    fenetre.runs.demander_flux("disco", "Discographie")
    assert [t.args for t in fenetre.file.sections()["attente"]] == [
        ("disco", "Isha"),
        ("disco", "Isha", "--maj", "--no-images"),
    ]
    autre = FenetrePrincipale(fenetre.runtime, fenetre.reglages)
    qtbot.addWidget(autre)
    assert autre.flux.options_disco["maj"] and not autre.flux.options_disco["images"]
    assert autre.flux.options_disco["features"]


# ── gestes sur un morceau (G10 de la revue du 2026-12-22) ────────────────────


def _carres(vue, action: str) -> list:
    """Les carrés ✓ / ✖ de l'onglet Technique dont l'infobulle commence par `action`."""
    from PyQt6.QtWidgets import QToolButton

    page = vue.onglets.widget(vue.onglets.count() - 1)
    return [b for b in page.findChildren(QToolButton) if b.toolTip().startswith(action)]


def _attendre_relecture(qtbot, f, geste) -> None:
    """Fait `geste` et attend que l'artiste soit relu."""
    avant = f.chargement
    geste()
    qtbot.waitUntil(lambda: f.chargement is not avant, timeout=10_000)


def _ligne(f, titre):
    return next(x for x in f.modele.lignes if x.track.title == titre)


def test_refuser_un_id_depuis_la_fiche(qtbot, fenetre):
    _charger(qtbot, fenetre)
    fenetre.fiche.afficher(_ligne(fenetre, "Ailleurs"))
    sid = _ligne(fenetre, "Ailleurs").track.spotify_id
    assert len(_carres(fenetre.fiche, "C'est le bon")) == 1  # l'ID Spotify
    (non,) = _carres(fenetre.fiche, "Ce n'est pas")
    _attendre_relecture(qtbot, fenetre, non.click)
    assert _ligne(fenetre, "Ailleurs").track.spotify_id is None
    # La fiche ouverte suit : l'ID refusé reste montré, et se lève d'un clic.
    (refuse,) = _carres(fenetre.fiche, "Refusé")
    assert not _carres(fenetre.fiche, "C'est le bon")
    _attendre_relecture(qtbot, fenetre, refuse.click)
    assert not _carres(fenetre.fiche, "Refusé")
    assert sid not in str(_ligne(fenetre, "Ailleurs").track.spotify_id)


def test_accepter_un_id_est_une_decision(qtbot, fenetre):
    _charger(qtbot, fenetre)
    fenetre.fiche.afficher(_ligne(fenetre, "Ailleurs"))
    (oui,) = _carres(fenetre.fiche, "C'est le bon")
    _attendre_relecture(qtbot, fenetre, oui.click)
    assert len(_carres(fenetre.fiche, "Confirmé")) == 1
    assert not _carres(fenetre.fiche, "Ce n'est pas"), "décidé : le seul carré choisi"


def test_un_run_en_cours_retient_le_geste(qtbot, fenetre, monkeypatch):
    from src.persistence.ecrivain import BaseOccupee

    def occupee(*_):
        raise BaseOccupee("un run écrit")

    dits = []
    monkeypatch.setattr("src.gui_qt.ecriture.geste", occupee)
    monkeypatch.setattr("src.gui_qt.ecriture.QMessageBox.information", lambda *a: dits.append(a))
    _charger(qtbot, fenetre)
    fenetre.fiche.afficher(_ligne(fenetre, "Ailleurs"))
    _carres(fenetre.fiche, "Ce n'est pas")[0].click()
    assert dits and _ligne(fenetre, "Ailleurs").track.spotify_id


def test_le_crayon_saisit(qtbot, fenetre, monkeypatch):
    from src.gui_qt.gestes import DialogueSaisie

    _charger(qtbot, fenetre)

    def remplir(d):
        d.champs["bpm"].setText("vite")
        d.accept()
        assert "BPM invalide" in d.erreur.text() and d.result() != d.DialogCode.Accepted
        d.champs["bpm"].setText("96")
        d.champs["titre"].setText("Ailleurs (bis)")
        d.accept()
        return d.result()

    monkeypatch.setattr(DialogueSaisie, "exec", remplir)
    ligne = _ligne(fenetre, "Ailleurs")
    _attendre_relecture(qtbot, fenetre, lambda: fenetre.fiche.saisie_demandee.emit(ligne))
    assert _ligne(fenetre, "Ailleurs (bis)").track.audio.bpm == 96


def test_un_champ_inchange_ne_s_ecrit_pas(qtbot):
    """Rouvrir et valider ne doit pas figer en `manual` ce qu'une source a mesuré."""
    from src.gui_qt.gestes import DialogueSaisie

    d = DialogueSaisie(morceau(1, "Ailleurs"))
    qtbot.addWidget(d)
    d.accept()
    assert d.titre == "" and not d.mesures


def _entrees(f, titre) -> dict:
    from PyQt6.QtWidgets import QMenu

    menu = QMenu()
    ligne = _ligne(f, titre)
    f.gestes.completer_le_menu(
        menu, ligne.track, f.runtime.data_manager.get_track_releases(ligne.id)
    )
    return {a.text(): a for a in menu.actions() if a.text()} | {"": menu}


def test_le_clic_droit_grise_ce_qui_n_a_pas_d_objet(qtbot, fenetre):
    from src.services import gestes_fiche

    _charger(qtbot, fenetre)
    t = _ligne(fenetre, "Ailleurs").track
    avant = _entrees(fenetre, "Ailleurs")
    assert not avant["Confirmer une parution proposée…"].isEnabled()
    gestes_fiche.rattacher_parution(fenetre.runtime.data_manager, t, "Compile", tiers=True)
    apres = _entrees(fenetre, "Ailleurs")
    assert apres["Retirer d'une parution…"].isEnabled()
    assert apres["Rattacher à une parution…"].isEnabled()


def test_retirer_d_une_parution(qtbot, fenetre, monkeypatch):
    from src.services import gestes_fiche

    _charger(qtbot, fenetre)
    dm = fenetre.runtime.data_manager
    t = _ligne(fenetre, "Ailleurs").track
    gestes_fiche.rattacher_parution(dm, t, "Compile", tiers=True, credite="Booska-P")
    vus = []

    def choisir(_parent, _titre, _texte, libelles, *_):
        vus.extend(libelles)
        return next(x for x in libelles if x.startswith("Compile")), True

    monkeypatch.setattr("src.gui_qt.gestes.QInputDialog.getItem", choisir)
    _attendre_relecture(
        qtbot, fenetre, lambda: fenetre.gestes.retirer(t, dm.get_track_releases(t.id))
    )
    assert "Compile (Booska-P)" in vus
    assert "Compile" not in {p["title"] for p in dm.get_track_releases(t.id)}


def test_supprimer_sauvegarde_d_abord_et_ferme_la_fiche(qtbot, fenetre, monkeypatch):
    from src.gui_qt.gestes import QMessageBox

    _charger(qtbot, fenetre)
    ligne = _ligne(fenetre, "J.000.$")
    fenetre.fiche.afficher(ligne)
    reponses = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr("src.gui_qt.gestes.QMessageBox.warning", lambda *a, **k: reponses.pop(0))
    sauvees = []
    fenetre.gestes.sauvegarder = sauvees.append
    fenetre.gestes.supprimer(ligne.track)
    assert not sauvees and len(fenetre.modele.lignes) == 3
    _attendre_relecture(qtbot, fenetre, lambda: fenetre.gestes.supprimer(ligne.track))
    assert sauvees == ["suppression_morceau"]
    assert {x.track.title for x in fenetre.modele.lignes} == {"Ailleurs", "Sans crédits"}
    assert fenetre.fiche.ligne is None


def test_le_lien_youtube_propose_puis_enregistre(qtbot, fenetre, monkeypatch):
    from src.services import gestes_fiche

    _charger(qtbot, fenetre)
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    monkeypatch.setattr(gestes_fiche, "lien_propose", lambda track, nom: url)
    monkeypatch.setattr(
        "src.gui_qt.gestes.QInputDialog.getText",
        lambda _p, _t, _texte, _echo, propose: (propose, True),
    )
    t = _ligne(fenetre, "Ailleurs").track
    _attendre_relecture(qtbot, fenetre, lambda: fenetre.gestes.lien_youtube(t))
    relu = _ligne(fenetre, "Ailleurs").track
    assert (relu.youtube_url, relu.youtube_url_source) == (url, "manual")


def test_clic_sur_un_compteur_filtre_les_manquants(qtbot, fenetre):
    _charger(qtbot, fenetre)
    fenetre.pied.compteurs[filtres.ChampPied.CREDITS].click()
    assert [ligne.track.title for ligne in fenetre.proxy.lignes_visibles()] == ["Sans crédits"]
    fenetre.pied.compteurs[filtres.ChampPied.CREDITS].click()
    assert fenetre.proxy.rowCount() == 3


def test_recherche_et_categories(qtbot, fenetre):
    _charger(qtbot, fenetre)
    fenetre.flux.recherche_table.setText("ailleurs")
    assert fenetre.proxy.rowCount() == 1
    fenetre.flux.recherche_table.clear()
    fenetre.flux.menu_filtre.cases["principal"].setChecked(False)
    assert fenetre.proxy.rowCount() == 0


def test_desactiver_rafraichit_ligne_cartouche_et_memoire(qtbot, fenetre):
    _charger(qtbot, fenetre)
    ligne = fenetre.modele.lignes[0]
    fenetre._desactiver([ligne.id], True)
    assert fenetre.modele.lignes[0].desactive
    assert "1 titre désactivé" in fenetre.cartouche.titres.text()
    assert fenetre.runtime.disabled.load_disabled_tracks("Isha") == {ligne.id}
    fenetre._desactiver([ligne.id], False)
    assert not fenetre.modele.lignes[0].desactive


def test_artiste_absent_propose_l_ajout(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    demandes = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: demandes.append(a) or QMessageBox.StandardButton.No
    )
    fenetre.charger("Inconnu")
    qtbot.waitUntil(lambda: bool(demandes), timeout=10_000)
    assert fenetre.chargement is None


def test_auto_completion_insere_le_nom_seul(qtbot, fenetre):
    from src.gui_qt.barre_artiste import ROLE_NOM

    qtbot.waitUntil(lambda: bool(fenetre.barre.artistes), timeout=10_000)
    fenetre.barre.completer("is")
    item = fenetre.barre._modele_completion.item(0)
    assert item.data(ROLE_NOM) == "Isha"
    assert item.text().startswith("Isha") and "titre" in item.text()
    assert fenetre.barre.completion.completionRole() == ROLE_NOM


# ── barres des maquettes du 2026-11-21 ───────────────────────────────────────


def test_barre_des_flux_sans_bouton_certifs(fenetre):
    assert list(fenetre.flux.boutons) == [
        "cycle",
        "disco",
        "identite",
        "credits",
        "enrich",
        "streams",
    ]
    assert all(b.menu() is not None for b in fenetre.flux.boutons.values())


def test_titres_uniques_retire_les_versions(qtbot, fenetre):
    _charger(qtbot, fenetre)
    a = fenetre.flux.menu_filtre.cases["version_alt"]
    assert a.text() == "Titres uniques" and not a.isChecked()
    a.setChecked(True)
    assert fenetre.proxy.filtre.version_alt is False
    a.setChecked(False)
    assert fenetre.proxy.filtre.version_alt is True


def test_titres_studio_retire_les_lives(qtbot, fenetre):
    _charger(qtbot, fenetre)
    a = fenetre.flux.menu_filtre.cases["hors_studio"]
    assert a.text() == "Titres studio" and not a.isChecked()
    a.setChecked(True)
    assert fenetre.proxy.filtre.hors_studio is False
    a.setChecked(False)
    assert fenetre.proxy.filtre.hors_studio is True


def test_portee_memorisee(fenetre):
    from src.gui_qt.fenetre import FenetrePrincipale

    fenetre.flux.actions_portee["credits"]["selection"].setChecked(True)
    fenetre.flux.actions_portee["credits"]["tout"].setChecked(True)
    assert not fenetre.flux.actions_portee["credits"]["manquants"].isChecked()
    autre = FenetrePrincipale(fenetre.runtime, fenetre.reglages)
    assert autre.flux.portees["credits"].selection and autre.flux.portees["credits"].tout
    autre.close()


def test_titres_selectionnes_sans_coche_ne_lance_rien(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    _charger(qtbot, fenetre)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: messages.append(a[2]))
    fenetre.flux.actions_portee["credits"]["selection"].setChecked(True)
    fenetre.flux.boutons["credits"].click()
    assert messages and "Aucun titre sélectionné" in messages[0]
    assert not fenetre.taches.occupe


def test_pastille(qtbot):
    from src.gui_qt.widgets import BoutonPastille

    b = BoutonPastille("alert-triangle", "Décisions")
    qtbot.addWidget(b)
    b.poser_pastille("!")
    assert b.pastille == "!"
    b.poser_pastille(0)
    assert b.pastille == ""


def test_vue_album(qtbot, fenetre):
    _charger(qtbot, fenetre)
    fenetre.flux.b_album.click()
    assert (
        fenetre.en_vue_album
        and fenetre.flux.b_album.isChecked()
        and not fenetre.flux.b_titre.isChecked()
    )
    qtbot.waitUntil(lambda: fenetre.projets is not None, timeout=10_000)
    titres = [a.titre for a in fenetre.vue_albums.albums]
    assert titres  # les 3 titres de test, sans parution : dans « Singles »
    assert fenetre.reglages.value("vue") == "album"
    fenetre.flux.b_titre.click()
    assert not fenetre.en_vue_album


# ── Alias • Formations ───────────────────────────────────────────────────────


@pytest.fixture
def formations(qtbot, fenetre):
    from src.models.artist import ArtistRelation

    _charger(qtbot, fenetre)
    dm = fenetre.runtime.data_manager
    aid = fenetre.chargement.artist.id
    dm.propose_artist_relations(
        aid,
        [
            ArtistRelation(related_name="PsMaker", kind="alias", source="discogs"),
            ArtistRelation(related_name="L'Animalerie", kind="member_of", source="musicbrainz"),
        ],
    )
    return fenetre


def test_pastille_formations(qtbot, formations):
    formations.panneaux.compter_formations()
    qtbot.waitUntil(lambda: formations.barre.b_formations.pastille == "!", timeout=10_000)


def test_confirmer_refuser_retablir(qtbot, formations):
    from src.gui_qt.formations import FenetreFormations
    from src.presentation import formations as pf

    d = FenetreFormations(formations.runtime, formations.chargement.artist)
    qtbot.addWidget(d)
    cartes = pf.cartes(d.candidats)
    (alias,) = cartes[pf.CARTE_ALIAS]
    (groupe,) = cartes[pf.CARTE_FORMATIONS]
    assert alias.decision is pf.Decision.A_DECIDER
    d.confirmer(alias)
    d.choisir_nature(groupe, "collectif")  # attend le ✓
    d.confirmer(pf.cartes(d.candidats)[pf.CARTE_FORMATIONS][0])
    cartes = pf.cartes(d.candidats)
    assert cartes[pf.CARTE_ALIAS][0].decision is pf.Decision.CONFIRME
    assert cartes[pf.CARTE_FORMATIONS][0].decision is pf.Decision.CONFIRME
    assert cartes[pf.CARTE_FORMATIONS][0].nature == "collectif"
    d.choisir_nature(cartes[pf.CARTE_FORMATIONS][0], "groupe")  # écrit tout de suite
    assert pf.cartes(d.candidats)[pf.CARTE_FORMATIONS][0].nature == "groupe"
    d.retablir(pf.cartes(d.candidats)[pf.CARTE_ALIAS][0])
    assert pf.cartes(d.candidats)[pf.CARTE_ALIAS][0].decision is pf.Decision.A_DECIDER
    d.refuser(pf.cartes(d.candidats)[pf.CARTE_ALIAS][0])
    assert pf.cartes(d.candidats)[pf.CARTE_ALIAS][0].decision is pf.Decision.REFUSE


# ── Base de données • Artistes ───────────────────────────────────────────────


def test_lettre_d_index():
    from src.presentation.artistes import lettre_d_index

    assert [lettre_d_index(n) for n in ("Écorchée", "isha", "1507", "¥$")] == ["E", "I", "#", "#"]


def test_cle_de_reglage_d_un_nom():
    from src.gui_qt.fenetre import _cle_de_nom, _nom_de_cle

    for nom in ("AC/DC", r"A\B", "100%"):
        assert "/" not in _cle_de_nom(nom) and _nom_de_cle(_cle_de_nom(nom)) == nom


def test_fenetre_artistes_supprime_apres_sauvegarde(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from src.gui_qt.artistes import FenetreArtistes

    _charger(qtbot, fenetre)
    qtbot.waitUntil(lambda: bool(fenetre.barre.artistes), timeout=10_000)
    assert fenetre._pourcentages()["Isha"].endswith("%")
    sauvegardes = []
    d = FenetreArtistes(
        fenetre.runtime,
        fenetre.barre.artistes,
        fenetre._pourcentages(),
        lambda nom: sauvegardes.append(nom) or "copie.db",
    )
    qtbot.addWidget(d)
    assert list(d.cartes) == ["Isha"]
    assert d.lettres["I"].isEnabled() and not d.lettres["A"].isEnabled()
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    d._supprimer("Isha")
    assert sauvegardes == ["Isha"]
    assert d.cartes == {}
    assert fenetre.runtime.data_manager.get_artist_by_name("Isha") is None


@pytest.mark.parametrize("ratee", ["rien", "leve"])
def test_suppression_sans_sauvegarde_ne_fait_rien(qtbot, fenetre, monkeypatch, ratee):
    from PyQt6.QtWidgets import QMessageBox

    from src.gui_qt.artistes import FenetreArtistes

    qtbot.waitUntil(lambda: bool(fenetre.barre.artistes), timeout=10_000)

    def sauvegarder(nom):
        if ratee == "leve":
            raise SauvegardeImpossible("disque plein")

    d = FenetreArtistes(fenetre.runtime, fenetre.barre.artistes, {}, sauvegarder)
    qtbot.addWidget(d)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    d._supprimer("Isha")
    assert list(d.cartes) == ["Isha"]


def test_aucun_artiste_supprime_pendant_un_run(qtbot, fenetre, monkeypatch):
    """Le run réenregistrerait les fiches de l'artiste supprimé (G4)."""
    from PyQt6.QtWidgets import QMessageBox

    from src.gui_qt.artistes import FenetreArtistes

    sauvegardes = []
    qtbot.waitUntil(lambda: bool(fenetre.barre.artistes), timeout=10_000)
    d = FenetreArtistes(
        fenetre.runtime, fenetre.barre.artistes, {}, sauvegardes.append, occupe=lambda: True
    )
    qtbot.addWidget(d)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    d._supprimer("Isha")
    assert sauvegardes == [] and list(d.cartes) == ["Isha"]


# ── Ajout d'artiste ──────────────────────────────────────────────────────────


def test_ajout_liste_la_base_puis_filtre(qtbot, fenetre):
    from src.gui_qt.dialogues import DialogueAjout
    from src.presentation.artistes import ResumeArtiste

    base = [ResumeArtiste(n) for n in ("ISHA", "Jazzy Bazz", "JeanJass", "Josman")]
    d = DialogueAjout(fenetre.runtime, base)
    qtbot.addWidget(d)
    assert d.en_base.count() == 4
    d._suggerer("jean")
    assert [d.en_base.item(i).text() for i in range(d.en_base.count())] == ["JeanJass"]


def test_ajout_homonymes_choix_obligatoire(qtbot, fenetre, monkeypatch):
    from src.gui_qt.dialogues import DialogueAjout
    from src.services import artiste as artiste_service

    candidats = [Artist(name="Sniper", genius_id=1), Artist(name="Sniper", genius_id=2)]

    def ambigu(runtime, nom):
        raise artiste_service.ArtisteAmbigu(nom, candidats)

    monkeypatch.setattr(artiste_service, "resoudre", ambigu)
    d = DialogueAjout(fenetre.runtime, [])
    qtbot.addWidget(d)
    ajoutes = []
    d.ajoute.connect(ajoutes.append)
    d.saisie.setText("Sniper")
    d._chercher()
    qtbot.waitUntil(lambda: d.proposes.count() == 2, timeout=10_000)
    assert not d.bouton_ajouter.isEnabled()  # jamais un homonyme choisi à notre place
    d.proposes.setCurrentRow(1)
    d.bouton_ajouter.click()
    assert ajoutes == ["Sniper"]
    assert fenetre.runtime.data_manager.get_artist_by_name("Sniper").genius_id == 2


# ── liste de tâches (hub) ────────────────────────────────────────────────────


def test_temps_restant_estime():
    from src.gui_qt.pont import Tache

    t = Tache("x", "X", debut=time.monotonic() - 100, courant=25, total=100)
    assert 290 < t.restant < 310  # 25 % en 100 s : ~300 s restantes
    assert Tache("y", "Y", courant=0, total=100).restant is None


def _repondre_oui(monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    boites = []
    monkeypatch.setattr(QMessageBox, "show", lambda self: boites.append(self.windowTitle()))
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a[2]))
    return boites, infos


def test_les_boutons_mettent_en_file_et_suivent_le_run(qtbot, fenetre, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QMessageBox

    _charger(qtbot, fenetre)
    boites, infos = _repondre_oui(monkeypatch)
    details = []
    monkeypatch.setattr(QMessageBox, "setDetailedText", lambda self, texte: details.append(texte))
    relus = []
    monkeypatch.setattr(fenetre.chargeur, "recharger", relus.append)
    fenetre.flux.boutons["enrich"].click()
    fenetre.flux.boutons["streams"].click()
    stockage = fenetre.file.stockage
    enrich, streams = stockage.lister()
    assert enrich.args == ("enrich", "Isha", "--artiste-entier")
    assert enrich.titre == "Données Tech. — Isha"
    assert streams.args == ("streams", "Isha", "--artiste-entier")
    assert fenetre.barre.b_file.pastille == "2"
    fenetre.flux.boutons["enrich"].click()  # même demande : pas de doublon
    assert len(stockage.lister()) == 2 and "déjà en file" in infos[0]

    fenetre.runs.ouvrir_centre()
    textes = fenetre.runs.centre.textes()
    assert any("EN ATTENTE" in t for t in textes) and any(
        "Données Tech. — Isha" in t for t in textes
    )
    assert "aucun superviseur" in fenetre.runs.centre.statut.text()

    # Le superviseur (simulé) lance le run, qui publie sa progression.
    stockage.changer_etat(enrich.id, taches_modele.Etat.EN_COURS, debut=datetime.now())
    stockage.noter_progression(enrich.id, 5, 10, "Morceau 5", "ReccoBeats")
    fenetre.file.relire()
    b = fenetre.flux.boutons["enrich"]
    assert b.en_cours and b.isEnabled() and "ReccoBeats" in b.toolTip()
    stockage.noter_progression(enrich.id, 6, 10, "Morceau 6", "SongBPM")
    fenetre.file.relire()  # étape suivante : la table se relit pendant le run
    assert relus == ["Isha"]
    journal = tmp_path / "run.txt"
    journal.write_text(
        "récit\n\n──── enrich ────\nBPM : 3 remplis\nTonalité : 2\n\nautre récit\n"
        "\n──── Audit des données ────\nrien de neuf\n\n",
        encoding="utf-8",
    )
    stockage.changer_etat(
        enrich.id, taches_modele.Etat.OK, code=0, fin=datetime.now(), journal=str(journal)
    )
    fenetre.file.relire()
    assert not b.en_cours
    assert relus == ["Isha", "Isha"]
    assert boites == ["Données Tech. — Isha — terminé"]
    # Le compte rendu du run, comme une étape lancée dans l'app (G1, 2026-12-22).
    assert details == [
        "──── enrich ────\nBPM : 3 remplis\nTonalité : 2\n\n"
        "──── Audit des données ────\nrien de neuf"
    ]
    assert fenetre.barre.b_file.pastille == "1"
    fenetre.runs.centre.close()


def test_un_bouton_annule_ne_met_rien_en_file(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    _charger(qtbot, fenetre)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    fenetre.flux.boutons["cycle"].click()
    assert fenetre.file.stockage.lister() == []


def test_centre_deplace_annule_et_remet_en_file(qtbot, fenetre, monkeypatch):
    from src.gui_qt.centre_taches import CentreTaches

    stockage = fenetre.file.stockage
    a, b_, c = (
        fenetre.file.mettre_en_file(("streams", n, "--fiches", "1"), f"Streams {n}")
        for n in ("A", "B", "C")
    )
    centre = CentreTaches(fenetre.file)
    qtbot.addWidget(centre)
    centre.show()
    centre.selectionner(c.id)
    centre.en_tete.click()
    attente = [t.id for t in fenetre.file.sections()["attente"]]
    assert attente == [c.id, a.id, b_.id]
    assert centre.id_courant() == c.id
    centre.descendre.click()
    assert [t.id for t in fenetre.file.sections()["attente"]] == [a.id, c.id, b_.id]
    centre.annuler.click()
    assert stockage.tache(c.id).etat is taches_modele.Etat.ANNULEE
    assert any("TERMINÉES  (1)" in t for t in centre.textes())
    centre.selectionner(c.id)
    assert centre.remettre.isEnabled() and not centre.arreter.isEnabled()
    centre.remettre.click()
    assert [t.titre for t in fenetre.file.sections()["attente"]] == [
        "Streams A",
        "Streams B",
        "Streams C",
    ]
    stockage.changer_etat(a.id, taches_modele.Etat.EN_COURS, debut=datetime.now())
    fenetre.file.relire()
    centre.selectionner(a.id)
    centre.arreter.click()
    assert stockage.tache(a.id).etat is taches_modele.Etat.ARRET_DEMANDE


def test_centre_replie_une_categorie_et_garde_le_separateur(qtbot, fenetre, tmp_path):
    from src.gui_qt.centre_taches import CentreTaches

    reglages = QSettings(str(tmp_path / "taches.ini"), QSettings.Format.IniFormat)
    a = fenetre.file.mettre_en_file(("streams", "A", "--fiches", "1"), "Streams A")
    centre = CentreTaches(fenetre.file, None, reglages)
    qtbot.addWidget(centre)
    centre.show()
    attente = centre.liste.topLevelItem(1)
    assert attente.text(0) == "▾  EN ATTENTE  (1)"
    centre.liste.itemClicked.emit(attente, 0)
    assert attente.text(0) == "▸  EN ATTENTE  (1)"
    assert centre.id_courant() == a.id  # la tâche choisie le reste
    # Une tâche de plus refait la liste : la catégorie reste repliée, le compte suit.
    fenetre.file.mettre_en_file(("streams", "B", "--fiches", "1"), "Streams B")
    centre._rafraichir()
    attente = centre.liste.topLevelItem(1)
    assert not attente.isExpanded() and attente.text(0) == "▸  EN ATTENTE  (2)"
    centre.separateur.setSizes([150, 400])
    centre.separateur.splitterMoved.emit(150, 1)
    tailles = centre.separateur.sizes()
    # Retrouvés à la prochaine ouverture.
    autre = CentreTaches(fenetre.file, None, reglages)
    qtbot.addWidget(autre)
    autre.show()
    assert not autre.liste.topLevelItem(1).isExpanded()
    assert autre.separateur.sizes() == tailles


def test_bandeau_de_rattrapage(qtbot, data_manager, tmp_path, monkeypatch):
    from src.gui_qt.fenetre import FenetrePrincipale
    from src.gui_qt.file_taches import Rattrapage
    from src.gui_qt.panneaux import Panneaux

    monkeypatch.setattr(Panneaux, "compter_certifs", lambda self: None)
    stockage = Stockage(tmp_path / "taches.db")
    attendue = stockage.ajouter(
        taches_modele.Tache(args=("streams", "X", "--fiches", "1"), titre="Streams X")
    )
    coupee = stockage.ajouter(
        taches_modele.Tache(args=("credits", "Y", "--fiches", "2"), titre="Crédits Y")
    )
    stockage.changer_etat(coupee.id, taches_modele.Etat.INTERROMPUE)
    file = FileTaches(stockage, None, rattrapage=Rattrapage(1, (stockage.tache(coupee.id),)))
    reglages = QSettings(str(tmp_path / "reglages.ini"), QSettings.Format.IniFormat)
    runtime = SimpleNamespace(data_manager=data_manager, disabled=None)
    f = FenetrePrincipale(runtime, reglages, file)
    qtbot.addWidget(f)
    assert f.runs.bandeau.isVisibleTo(f)
    assert f.barre.b_file.pastille == "1"  # dès l'ouverture
    assert "1 tâche en file" in f.runs.bandeau.texte.text()
    assert "1 interrompue" in f.runs.bandeau.texte.text()
    f.runs.bandeau.b_rattraper.click()
    assert not f.runs.bandeau.isVisibleTo(f)
    titres = [t.titre for t in file.sections()["attente"]]
    assert titres == ["Crédits Y", "Streams X"]  # l'interrompue remise EN TÊTE
    assert attendue.id in {t.id for t in file.sections()["attente"]}


class _FauxHote:
    def __init__(self) -> None:
        import threading

        self.fini = threading.Event()
        self.fermetures = []
        self.sup = SimpleNamespace(retenue=False, refus=None, message="", session=None)

    def fermer(self, mode) -> None:
        self.fermetures.append(mode)

    def reveiller(self) -> None:
        pass


def test_fermer_pendant_un_run_attend_la_fin(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from src.taches.superviseur import Fermeture

    hote = _FauxHote()
    fenetre.file.hote = hote
    t = fenetre.file.mettre_en_file(("streams", "Isha", "--fiches", "1"), "Streams — Isha")
    fenetre.file.stockage.changer_etat(t.id, taches_modele.Etat.EN_COURS, debut=datetime.now())
    fenetre.file.relire()
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(
        QMessageBox,
        "clickedButton",
        lambda self: next(b for b in self.buttons() if b.text().startswith("Fermer après")),
    )
    fenetre.show()
    assert not fenetre.close()  # la fermeture attend
    assert hote.fermetures == [Fermeture.APRES_COURANTE]
    assert not fenetre.isVisible() and fenetre.fermeture.attente.isVisible()
    hote.fini.set()
    qtbot.waitUntil(lambda: fenetre.fermeture.prete, timeout=5_000)
    assert not fenetre.fermeture.attente.isVisible()


def test_fermer_sans_run_ne_demande_rien(qtbot, fenetre):
    hote = _FauxHote()
    fenetre.file.hote = hote
    fenetre.show()
    assert fenetre.close()
    assert [m.value for m in hote.fermetures] == ["apres_courante"]


# ── Décisions • Erreurs ──────────────────────────────────────────────────────


def test_panneau_decisions(qtbot, fenetre):
    from src.gui_qt.decisions import FenetreDecisions
    from src.presentation.decisions import Vue

    _charger(qtbot, fenetre)
    d = FenetreDecisions(fenetre.runtime, fenetre.chargement.artist, {})
    qtbot.addWidget(d)
    assert d.occupe and not d.corps.isEnabled()
    qtbot.waitUntil(lambda: not d.occupe, timeout=10_000)
    assert d.boutons_vue[Vue.DECISIONS].isChecked()
    assert d.titre.text().endswith("triés par impact")
    tous = d.revue.actifs
    if tous:
        c = next(iter(tous))
        d.vue = Vue(
            next(
                v
                for v, n in __import__(
                    "src.presentation.decisions", fromlist=["NATURE_DE_LA_VUE"]
                ).NATURE_DE_LA_VUE.items()
                if n == c.nature
            )
        )
        d.normal(c)
        assert c in d.revue.masques
        d.retablir(c)
        assert c in d.revue.actifs
    d.changer_vue(Vue.JOURNAL)
    assert d.filtre.count() == 1


def test_le_panneau_corrige_hors_du_fil_et_refuse_un_second_geste(qtbot, fenetre, monkeypatch):
    """G14 de la revue du 2026-12-22 : l'analyse et la correction figeaient la
    fenêtre, et rien n'arrêtait un double clic sur une action réseau."""
    import threading

    from PyQt6.QtWidgets import QMessageBox

    from src.gui_qt import decisions

    _charger(qtbot, fenetre)
    d = decisions.FenetreDecisions(fenetre.runtime, fenetre.chargement.artist, {})
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: not d.occupe, timeout=10_000)
    fils, feu = [], threading.Event()

    def corriger(dm, artiste):
        fils.append(threading.current_thread())
        feu.wait(10)
        return SimpleNamespace(resume=lambda: "1 corrigé")

    monkeypatch.setattr(decisions.revue_auto, "cas_surs", lambda r: ["un cas"])
    monkeypatch.setattr(decisions.revue_auto, "corriger", corriger)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    appels = []
    monkeypatch.setattr(decisions.revue_actions, "executer", lambda *a: appels.append(a))
    d._corriger_surs()
    d.agir(SimpleNamespace(confirmation=None, reseau=True, libelle="x", resout=True), None)
    feu.set()
    qtbot.waitUntil(lambda: not d.occupe, timeout=10_000)
    assert fils and fils[0] is not threading.main_thread()
    assert d.compte_rendu.text() == "1 corrigé" and not appels


def test_format_impact():
    from src.presentation.decisions import format_impact

    assert [format_impact(n) for n in (0, 999, 12_000, 2_500_000)] == ["—", "999", "12 k", "2.5 M"]


# ── Certifications ───────────────────────────────────────────────────────────


def test_base_a_mettre_a_jour():
    from datetime import datetime

    from src.presentation.certifs import a_mettre_a_jour, ligne

    now = datetime(2026, 11, 22)
    frais = {"available": True, "last_global": "2026-11-01T10:00", "count": 12345}
    assert not a_mettre_a_jour(frais, now)
    assert a_mettre_a_jour({**frais, "last_global": "2026-09-01T10:00"}, now)
    assert a_mettre_a_jour({**frais, "partial": "RIAA coupée"}, now)
    assert a_mettre_a_jour({"available": False}, now)
    lg = ligne("SNEP", frais, {"gaps": ["2024-03"]}, now)
    assert (lg.etat, lg.certifications, lg.trous) == (
        "À jour",
        "12 345",
        "1 période(s) manquante(s)",
    )
    assert "France" in lg.libelle


def test_fenetre_certifs_met_a_jour_par_la_liste_de_taches(qtbot, monkeypatch):
    from src.gui_qt import certifs as fenetre_certifs
    from src.services import certifs as service

    taches = Taches()
    etats = [("SNEP", {"available": True, "last_global": "2020-01-01T00:00"})]
    monkeypatch.setattr(service, "executer_maj", lambda nom, progres: (0, "ok"))
    d = fenetre_certifs.FenetreCertifs(None, taches, None, lambda: etats, lambda s: {})
    qtbot.addWidget(d)
    with qtbot.waitSignal(d.a_jour, timeout=10_000) as signal:
        d.relire()
    assert signal.args == [1]  # base de 2020 : à mettre à jour
    assert d.arbre.topLevelItemCount() == 1
    with qtbot.waitSignal(taches.terminee, timeout=10_000):
        d.mettre_a_jour("SNEP")
    assert taches.tache("certifs:SNEP").etat is Etat.COMPLET
    assert not d.b_appliquer.isEnabled()  # aucun artiste chargé
    taches.fermer()


@pytest.fixture
def carte(qtbot, fenetre, monkeypatch):
    """La carte Maintenance de la fenêtre Certifications, sans corpus réel."""
    from src.gui_qt.certifs import FenetreCertifs

    _charger(qtbot, fenetre)
    _repondre_oui(monkeypatch)
    d = FenetreCertifs(
        fenetre.runtime,
        fenetre.taches,
        fenetre.chargement.artist,
        lambda: [],
        lambda s: {},
        mettre_en_file=fenetre.runs.mettre_en_file,
        debug=True,
    )
    qtbot.addWidget(d)
    return d.maintenance


def _constat(monkeypatch, geste, **valeurs):
    from src.services import certifs_maintenance as m

    constat = m.Constat("le rapport", "le bilan", **valeurs)
    monkeypatch.setattr(m, geste, lambda *a, **k: constat)


def test_le_mode_debug_montre_la_maintenance(qtbot, fenetre, monkeypatch):
    from src.gui_qt import certifs

    monkeypatch.setattr(certifs, "_etats_reels", lambda: [])
    assert not fenetre.barre.debug
    fenetre.barre.entrees_menu["Debug"].setChecked(True)
    assert fenetre.barre.debug
    for debug in (True, False):
        d = certifs.FenetreCertifs(fenetre.runtime, fenetre.taches, debug=debug)
        qtbot.addWidget(d)
        assert d.maintenance.isVisibleTo(d) is debug
        assert not d.maintenance.b_audit.isEnabled()  # aucun artiste chargé


def test_valider_puis_combler_les_trous(qtbot, fenetre, carte, monkeypatch):
    _constat(monkeypatch, "valider", ok=False, trous=["2020-02"])
    carte.source.setCurrentText("BPI")
    carte.valider()
    qtbot.waitUntil(lambda: bool(carte.rapports), timeout=10_000)
    (rapport,) = carte.rapports
    assert rapport.texte.toPlainText() == "le rapport" and carte.b_valider.isEnabled()
    rapport.boutons["Combler les trous…"].click()
    assert [t.args for t in fenetre.file.sections()["attente"]] == [("certifs", "combler", "BPI")]


@pytest.mark.parametrize(("propre", "boutons"), [(True, []), (False, ["Appliquer…"])])
def test_nettoyer_ne_propose_que_ce_qui_change(qtbot, carte, monkeypatch, propre, boutons):
    _constat(monkeypatch, "nettoyer", deja_propre=propre)
    carte.nettoyer()
    qtbot.waitUntil(lambda: bool(carte.rapports), timeout=10_000)
    assert list(carte.rapports[0].boutons) == boutons


def test_audit_snep_de_l_artiste_charge(qtbot, carte, monkeypatch):
    from src.services import certifs_maintenance as m

    recus = []

    def auditer(nom, titres, albums, **k):
        recus.append((nom, sorted(titres), albums))
        return m.Constat("audit", "0 orpheline")

    monkeypatch.setattr(m, "auditer_artiste", auditer)
    carte.auditer()
    qtbot.waitUntil(lambda: bool(carte.rapports), timeout=10_000)
    assert recus == [("Isha", ["Ailleurs", "J.000.$", "Sans crédits"], ["La vie augmente"])]


def test_libelles_rien_ne_se_decide_seul(qtbot):
    """La suggestion d'un titre coupé n'est pas pré-remplie : enregistrer une
    correction ne doit pas valider les autres."""
    from PyQt6.QtWidgets import QPushButton

    from src.gui_qt.certifs_maintenance import DialogueLibelles
    from src.services.certifs_maintenance import Libelle

    d = DialogueLibelles(
        [
            Libelle(True, "DES?REE", "LIFE", None, None),
            Libelle(True, "IAM", "L'empire du c", None, ("L'empire du cote obscur", "https://x")),
            Libelle(False, "A", "QUOI ?", None, None),
        ]
    )
    qtbot.addWidget(d)
    assert [d.table.isRowHidden(i) for i in range(3)] == [False, False, True]
    assert all((x.artiste, x.titre) == (x.artiste_fixe, x.titre_fixe) for x in d.decisions())
    d.table.item(0, 0).setText("DES'REE")
    d.table.cellWidget(1, 3).findChildren(QPushButton)[0].click()
    d.tous.setChecked(True)
    d.table.item(2, 2).setCheckState(Qt.CheckState.Checked)
    un, deux, trois = d.decisions()
    assert un.artiste_fixe == "DES'REE" and deux.titre_fixe == "L'empire du cote obscur"
    assert trois.correct and not un.correct


def test_maj_des_certifs_mise_en_file(qtbot, fenetre, monkeypatch):
    from src.gui_qt.certifs import FenetreCertifs

    _charger(qtbot, fenetre)
    _repondre_oui(monkeypatch)
    d = FenetreCertifs(
        fenetre.runtime,
        fenetre.taches,
        fenetre.chargement.artist,
        lambda: [],
        lambda s: {},
        mettre_en_file=fenetre.runs.mettre_en_file,
    )
    qtbot.addWidget(d)
    d.mettre_a_jour("SNEP")
    d.tout_mettre_a_jour()
    d.appliquer()
    d.noms.setText("Alpha Wann ; 1995")
    d.recuperer_artiste()
    assert [t.args for t in fenetre.file.sections()["attente"]] == [
        ("certifs", "update", "SNEP"),
        ("certifs", "update", "BRMA"),
        ("certifs", "update", "RIAA"),
        ("certifs", "update", "BPI"),
        ("certifs", "apply", "Isha"),
        ("certifs", "noms", "Alpha Wann", "1995"),
    ]
    assert fenetre.file.genantes(("streams", "Isha", "--fiches", "1")) == 1  # l'écriture : apply
    assert "mis en file" in d.etat.text()
    assert not fenetre.taches.occupe  # rien ne tourne dans l'app
    # Tous les noms de l'artiste chargé : le run est à noter au registre (G6).
    d.noms.setText("Isha")
    d.recuperer_artiste()
    derniere = fenetre.file.sections()["attente"][-1]
    assert derniere.args == ("certifs", "noms", "Isha", "--artiste", "Isha")


def test_fermer_sans_run_attend_que_la_session_soit_rangee(qtbot, fenetre):
    """2026-12-22 : fermée pendant le contrôle des verdicts, l'app sortait en le
    laissant tourner, code figé en place."""
    from src.taches.superviseur import Fermeture

    hote = _FauxHote()
    hote.sup.session = "20261222_003050"
    fenetre.file.hote = hote
    fenetre.show()
    fenetre.close()
    assert hote.fermetures == [Fermeture.APRES_COURANTE]
    attente = fenetre.fermeture.attente
    assert attente.isVisible() and not fenetre.fermeture.prete
    for fermer in (attente.close, attente.reject):  # la croix, Échap : elle se réduit
        fermer()
        assert attente.isVisible() and attente.isMinimized()
    hote.sup.session = None
    hote.fini.set()
    qtbot.waitUntil(lambda: fenetre.fermeture.prete, timeout=3000)


def test_la_file_detruite_avant_la_fenetre_des_certifs(qtbot, fenetre, monkeypatch):
    """2026-12-22 : l'app plantait en quittant (« FileTaches has been deleted »)."""
    from PyQt6 import sip

    from src.gui_qt import certifs

    monkeypatch.setattr(certifs, "_etats_reels", lambda: [])
    fenetre.panneaux.ouvrir_certifs()
    d = fenetre.findChild(certifs.FenetreCertifs)
    stockage = fenetre.file.stockage
    fenetre.file.fermer_minuterie()
    sip.delete(fenetre.file)
    sip.delete(d)  # une exception ici fait échouer le test (pytest-qt)
    fenetre.fermeture.file = FileTaches(stockage, None)  # pour la fermeture de la fixture


def test_une_tache_planifiee_ne_retient_pas_la_file(qtbot, tmp_path):
    from datetime import timedelta

    chemin = tmp_path / "taches.db"
    Stockage(chemin).ajouter(
        taches_modele.Tache(
            args=("sorties", "X", "--fiches", "1", "--passage", "1"),
            titre="Sortie — X",
            pas_avant=datetime.now() + timedelta(days=3),
        )
    )
    from src.taches.superviseur import Fermeture

    file = FileTaches.ouvrir(chemin, tmp_path)
    try:
        assert file.rattrapage.vide
        assert len(file.sections()["planifiees"]) == 1
    finally:
        file.fermer_minuterie()
        file.hote.fermer(Fermeture.APRES_COURANTE)
        assert file.hote.fini.wait(5)


@pytest.mark.parametrize("etat,boites", [("OK", 0), ("ERREUR", 1)])
def test_un_run_de_regle_ne_dit_que_ce_qui_est_a_regarder(
    qtbot, fenetre, monkeypatch, etat, boites
):
    from PyQt6.QtWidgets import QMessageBox

    vues = []
    monkeypatch.setattr(QMessageBox, "show", lambda self: vues.append(self))
    fenetre.runs.sur_fin(
        taches_modele.Tache(
            args=("streams", "X", "--fiches", "1"),
            titre="Streams X",
            etat=taches_modele.Etat[etat],
            origine=taches_modele.Origine.REGLE,
        )
    )
    assert len(vues) == boites


def test_planifications_activees_a_la_main(qtbot, tmp_path):
    from src.gui_qt.planifications import FenetrePlanifications
    from src.taches.planification import RECETTES

    stockage = Stockage(tmp_path / "planifs.db")
    d = FenetrePlanifications(stockage)
    qtbot.addWidget(d)
    assert stockage.planifications() == []  # proposées, jamais posées d'office
    ligne = d.lignes[RECETTES[0].args]
    ligne["active"].setChecked(True)
    ligne["fenetre"].setText("pas une heure")
    ligne["fenetre"].editingFinished.emit()
    assert "illisible" in d.message.text()
    ligne["fenetre"].setText("23-7")
    ligne["fenetre"].editingFinished.emit()
    (p,) = stockage.planifications()
    assert p.active and p.fenetre == "23:00-07:00"
    ligne["retirer"].click()
    assert stockage.planifications() == []


def test_pause_remet_le_run_en_tete_et_retient_la_file(qtbot, fenetre):
    hote = _FauxHote()
    hote.retenir = lambda oui: None
    fenetre.file.hote = hote
    run = fenetre.file.mettre_en_file(("streams", "Isha", "--fiches", "1"), "Streams — Isha")
    fenetre.file.mettre_en_file(("enrich", "Isha", "--fiches", "2"), "Données — Isha")
    fenetre.file.stockage.changer_etat(run.id, taches_modele.Etat.EN_COURS, debut=datetime.now())
    fenetre.file.relire()
    finies = []
    fenetre.file.terminee.connect(finies.append)
    fenetre.file.mettre_en_pause(run.id)
    assert fenetre.file.retenue
    assert fenetre.file.stockage.etat(run.id) is taches_modele.Etat.ARRET_DEMANDE
    fenetre.file.stockage.changer_etat(run.id, taches_modele.Etat.ARRETEE)
    fenetre.file.relire()
    assert [t.args[0] for t in fenetre.file.sections()["attente"]] == ["streams", "enrich"]
    assert finies == []
    fenetre.file.hote = None


def test_un_geste_pendant_le_run_du_meme_artiste_est_refuse(qtbot, fenetre, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from src.gui_qt import ecriture
    from src.persistence.ecrivain import BaseOccupee

    _charger(qtbot, fenetre)

    def occupe(db_path, artiste):
        raise BaseOccupee(f"run sur {artiste}")

    dits = []
    monkeypatch.setattr(ecriture, "geste", occupe)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: dits.append(a[-1]))
    avant = set(fenetre.chargement.ctx.desactives)
    fenetre._desactiver([fenetre.modele.lignes[0].id], True)
    assert dits == ["run sur Isha"]
    assert set(fenetre.chargement.ctx.desactives) == avant
    assert fenetre.runtime.disabled.load_disabled_tracks("Isha") == avant


def _finir(fenetre, tache, etat):
    fenetre.file.stockage.changer_etat(tache.id, etat, fin=datetime.now())
    fenetre.file.relire()


def test_notifications_ce_qui_attend_un_humain_et_la_fin(qtbot, fenetre, tmp_path):
    from src.gui_qt.notifications import Notifications

    dites, devant = [], [False]
    n = Notifications(
        fenetre.file,
        None,
        lambda: None,
        montrer=lambda titre, texte: dites.append(titre),
        app_devant=lambda: devant[0],
    )
    a, b, c = (
        fenetre.file.mettre_en_file((etape, "Isha", "--fiches", "1"), etape)
        for etape in ("streams", "credits", "enrich")
    )
    journal = tmp_path / "run.txt"
    journal.write_text(
        "défi non levé seul après 15 s — fenêtre au premier plan, résous-le : u\n", "utf-8"
    )
    fenetre.file.stockage.changer_etat(
        b.id, taches_modele.Etat.EN_COURS, debut=datetime.now(), journal=str(journal)
    )
    fenetre.file.relire()
    fenetre.file.relire()
    assert dites == ["Un défi Cloudflare vous attend"]  # une fois par défi
    dites.clear()
    _finir(fenetre, a, taches_modele.Etat.OK)
    _finir(fenetre, b, taches_modele.Etat.EN_HAUSSE)
    _finir(fenetre, c, taches_modele.Etat.OK)
    assert dites == ["À regarder : credits", "File terminée"]
    devant[0] = True
    _finir(
        fenetre,
        fenetre.file.mettre_en_file(("enrich", "Isha", "--fiches", "2"), "e"),
        taches_modele.Etat.ERREUR,
    )
    assert len(dites) == 2 and n.montrer


def test_clic_droit_et_chronologie(qtbot, fenetre):
    from src.gui_qt.centre_taches import LIBELLES, CentreTaches
    from src.gui_qt.chronologie import FenetreChronologie, lignes

    fenetre.file.hote = _FauxHote()
    fenetre.file.hote.demander = lambda action: action(fenetre.file.hote.sup)
    fenetre.file.hote.sup.arret_apres = None
    d = CentreTaches(fenetre.file)
    qtbot.addWidget(d)
    fini = fenetre.file.mettre_en_file(("credits", "Isha", "--fiches", "1"), "Crédits")
    fenetre.file.stockage.changer_etat(
        fini.id, taches_modele.Etat.PARTIEL, debut=datetime.now(), fin=datetime.now()
    )
    attente = fenetre.file.mettre_en_file(("streams", "Isha", "--fiches", "1"), "Streams")

    def actions(tache_id):
        return {a.text(): a for a in d.menu(tache_id).actions() if a.text()}

    menu = actions(attente.id)
    assert list(menu) == ["Mettre en tête", "Arrêter après celle-ci", "Annuler", "Ouvrir Isha"]
    menu["Arrêter après celle-ci"].trigger()
    assert fenetre.file.arret_apres == attente.id
    assert "Ne plus arrêter après celle-ci" in actions(attente.id)
    actions(fini.id)["Relancer ses échecs"].trigger()
    assert ("credits", "Isha", "--echecs", "--artiste-entier") in [
        t.args for t in fenetre.file.sections()["attente"]
    ]
    with qtbot.waitSignal(d.ouvrir_artiste) as signal:
        actions(fini.id)["Ouvrir Isha"].trigger()
    assert signal.args == ["Isha"]
    vues = lignes(fenetre.file.taches, fenetre.file.passages(), datetime.now(), LIBELLES)
    assert [v[3] for v in vues] == ["partiel", "à venir", "à venir"]
    assert vues[1][0].endswith("?")  # aucune durée dans l'historique
    f = FenetreChronologie(fenetre.file, LIBELLES)
    qtbot.addWidget(f)
    assert f.arbre.topLevelItemCount() == 3 and "durée inconnue" in f.fin.text()
    fenetre.file.hote = None


def test_une_relecture_en_retard_ne_ramene_pas_l_ancien_artiste(qtbot, fenetre):
    """R5 (2026-12-25) : la relecture de fin d'étape d'Isha, arrivée après le
    changement d'artiste, remettait l'écran sur Isha."""
    fenetre.runtime.data_manager.save_artist(Artist(name="Autre"))
    _charger(qtbot, fenetre)
    d_isha = fenetre.chargement
    fenetre.charger("Autre")
    qtbot.waitUntil(lambda: fenetre.chargement.artist.name == "Autre", timeout=10_000)
    fenetre.chargeur._recevoir(d_isha, "Isha", 99, relecture=True)
    assert fenetre.chargement.artist.name == "Autre" and "Autre" in fenetre.windowTitle()


def test_un_run_en_pause_fini_en_hausse_n_est_pas_refait(qtbot, fenetre):
    """R8 (2026-12-25) : code 4, le run est allé au bout."""
    fenetre.file.hote = _FauxHote()
    fenetre.file.hote.retenir = lambda _oui: None
    run = fenetre.file.mettre_en_file(("streams", "Isha", "--fiches", "1"), "Streams — Isha")
    fenetre.file.stockage.changer_etat(run.id, taches_modele.Etat.EN_COURS, debut=datetime.now())
    fenetre.file.relire()
    fenetre.file.mettre_en_pause(run.id)
    fenetre.file.stockage.changer_etat(run.id, taches_modele.Etat.EN_HAUSSE, code=4)
    fenetre.file.relire()
    assert fenetre.file.stockage.lister([taches_modele.Etat.EN_ATTENTE]) == []


def test_le_compte_rendu_d_un_geste_survit_a_la_relecture(qtbot, fenetre):
    """2026-12-26 : la relecture qui suit le geste vidait la barre d'état, son compte
    rendu (« 8 s ») disparaissait aussitôt."""
    _charger(qtbot, fenetre)
    arrives = []
    fenetre.chargeur.arrive.connect(lambda c, relecture: arrives.append(relecture))
    fenetre.gestes.dit.emit("Titre corrigé")
    fenetre.gestes.modifie.emit()
    qtbot.waitUntil(lambda: arrives == [True], timeout=10_000)
    assert fenetre.statusBar().currentMessage() == "Titre corrigé"
