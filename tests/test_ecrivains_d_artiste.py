"""Garde STRUCTURELLE : un écrivain de `ArtistRepository` ouvre sa transaction
par `_ecrire_artiste()` et DÉCLARE ce qu'il invalide (`_invalider`).

Les écrivains d'artiste n'ont pas de colonne dérivée, mais certains changent la
façon dont les MORCEAUX sont jugés sans rien redéclencher (revue du
2026-10-19) : un alias confirmé change les noms sous lesquels on cherche ses
certifs, un profil Spotify ce que le gate d'identité accepte, un ID Deezer ou
Discogs ce que les oracles tranchent. Il fallait relancer « Appliquer les
certifs » ou un run à la main — sans que rien ne dise lesquels.

Ce crible interdit le MOTIF, comme `test_ecrivains_passent_par_ecrire` pour
`TrackRepository` : toute méthode qui ouvre elle-même une transaction passe par
`_ecrire_artiste` et y appelle `_invalider`, sauf une liste FERMÉE d'exceptions
dont aucun portier ne dépend.
"""

from pathlib import Path

import pytest
from sqlalchemy import text

from src.models import ArtistRelation
from tests.test_ecrivains_passent_par_ecrire import _appels_de_transaction, _methodes

FICHIER = Path(__file__).resolve().parents[1] / "src" / "utils" / "artist_repository.py"

#: Écrivains HORS `_ecrire_artiste`. Liste FERMÉE : une entrée dit pourquoi
#: aucun jugement de morceau n'en dépend.
EXCEPTIONS: dict[str, str] = {
    "_ecrire_artiste": "le mécanisme lui-même",
    "set_artist_image_path": "photo de profil : affichage seul",
    "set_artist_ytm_channel": (
        "chaîne YTM : relue par CHAQUE run YTM, qui rejuge tout ce qu'il lit ; "
        "aucun verdict stocké ne dépend de l'ancienne"
    ),
    "clear_artist_ytm_channel": "idem `set_artist_ytm_channel` (ré-inférée au run suivant)",
    "update_artist_kworb_totals": "totaux du récapitulatif Kworb : affichage seul",
    "update_artist_monthly_listeners": "auditeurs mensuels et leur historique : affichage seul",
    "oublier_auditeurs_ytm": "idem `update_artist_monthly_listeners`",
    "delete_artist": (
        "un RETRAIT : ses fiches partent avec lui, et les liens des autres vers "
        "lui restent (par nom) — rien ne devient trouvable"
    ),
    "poser_genius_id_formation": (
        "ID Genius d'une formation : sert à lancer sa discographie et à mesurer "
        "sa nature, aucun morceau n'est jugé par lui"
    ),
    "propose_artist_relations": (
        "lien PROPOSÉ ou `info` : seuls les liens confirmés jugent "
        "(`get_artist_relations`) — c'est leur confirmation qui invalide"
    ),
}


def _appelle(fonction, methode: str) -> bool:
    import ast

    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == methode
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "self"
        for n in ast.walk(fonction)
    )


def _ecrivains():
    methodes = _methodes(FICHIER.read_text(encoding="utf-8"), "ArtistRepository")
    return {nom: f for nom, f in methodes.items() if _appels_de_transaction(f)} | {
        nom: f for nom, f in methodes.items() if _appelle(f, "_ecrire_artiste")
    }


def test_tout_ecrivain_d_artiste_passe_par_ecrire_artiste():
    fautifs = sorted(
        nom
        for nom, f in _ecrivains().items()
        if nom not in EXCEPTIONS and not _appelle(f, "_ecrire_artiste")
    )
    assert not fautifs, (
        f"Écrivain(s) d'artiste hors `_ecrire_artiste` : {fautifs}. Ouvrir la "
        "transaction par `with self._ecrire_artiste() as conn:` et déclarer ce "
        "qu'il invalide (`self._invalider(conn, artist_id, …)`) ; sinon, une "
        "exception JUSTIFIÉE dans `EXCEPTIONS`."
    )


def test_tout_ecrivain_d_artiste_declare_ce_qu_il_invalide():
    """Passer par `_ecrire_artiste` sans rien invalider, c'est n'avoir aucun
    dépendant : sa place est dans `EXCEPTIONS`, avec sa raison."""
    muets = sorted(
        nom
        for nom, f in _ecrivains().items()
        if nom not in EXCEPTIONS
        and _appelle(f, "_ecrire_artiste")
        and not _appelle(f, "_invalider")
    )
    assert not muets, f"Écrivain(s) qui n'invalident rien : {muets}"


def test_aucune_exception_perimee():
    ecrivains = _ecrivains()
    perimees = sorted(
        nom
        for nom in EXCEPTIONS
        if nom != "_ecrire_artiste"
        and (nom not in ecrivains or _appelle(ecrivains[nom], "_ecrire_artiste"))
    )
    assert not perimees, f"Exception(s) sans objet : {perimees}"


# ── Ce que chaque décision déclare ───────────────────────────────────────────


@pytest.fixture
def notes(data_manager, monkeypatch):
    """Les artistes notés à rejuger, par transaction COMMITÉE."""
    vues: list[dict] = []
    original = type(data_manager)._noter_a_rejuger

    def noter(self, conn):
        vues.append({a: set(p) for a, p in (conn.info.get(self._A_REJUGER) or {}).items()})
        original(self, conn)

    monkeypatch.setattr(type(data_manager), "_noter_a_rejuger", noter)
    return vues


def _artiste(dm, nom="Swing"):
    from src.models import Artist

    artiste = Artist(name=nom)
    artiste.id = dm.save_artist(artiste)
    return artiste


def _alias(nom="Swingo"):
    return ArtistRelation(related_name=nom, kind="alias", source="manual")


def test_confirmer_un_alias_invalide_certifs_et_identites(data_manager, notes):
    artiste = _artiste(data_manager)
    notes.clear()

    data_manager.record_artist_relations(artiste.id, [_alias()])

    assert notes == [{artiste.id: {"certifs", "identite_spotify", "identite_deezer"}}]


def test_refuser_un_lien_seulement_propose_n_invalide_rien(data_manager, notes):
    artiste = _artiste(data_manager)
    data_manager.propose_artist_relations(artiste.id, [_alias()])
    notes.clear()

    assert data_manager.set_relation_status(artiste.id, "Swingo", "alias", "refused")

    assert notes == [{}]


def test_retirer_un_lien_confirme_invalide(data_manager, notes):
    artiste = _artiste(data_manager)
    data_manager.record_artist_relations(artiste.id, [_alias()])
    notes.clear()

    assert data_manager.forget_artist_relation(artiste.id, "Swingo", "alias")

    # Un retrait : les certifs seules (rien ne devient trouvable sur Spotify / Deezer).
    assert notes == [{artiste.id: {"certifs"}}]


def test_un_id_deezer_inchange_n_invalide_rien(data_manager, notes):
    artiste = _artiste(data_manager)
    data_manager.update_artist_deezer_id(artiste.id, 42)
    notes.clear()

    data_manager.update_artist_deezer_id(artiste.id, 42)
    data_manager.update_artist_deezer_id(artiste.id, 43)
    data_manager.update_artist_deezer_id(artiste.id, None)  # effacé : un retrait

    assert notes == [{}, {artiste.id: {"identite_deezer"}}, {}]


def test_un_profil_spotify_confirme_invalide_le_gate(data_manager, notes):
    artiste = _artiste(data_manager)
    notes.clear()

    data_manager.confirmer_profil_spotify(artiste.id, "7ctD")
    data_manager.record_artist_spotify_ids(artiste.id, ["A", "B"], "musicbrainz")
    data_manager.record_artist_spotify_ids(artiste.id, ["B", "A"], "musicbrainz")
    data_manager.record_artist_spotify_ids(artiste.id, ["A"], "musicbrainz")  # retrait

    assert notes == [
        {artiste.id: {"identite_spotify"}},
        {artiste.id: {"identite_spotify"}},
        {},
        {},
    ]


def test_un_save_sans_changement_n_invalide_rien(data_manager, notes):
    artiste = _artiste(data_manager)
    notes.clear()

    data_manager.save_artist(artiste)
    artiste.name = "Swing (FR)"
    data_manager.save_artist(artiste)

    assert notes == [{}, {artiste.id: set(_portiers())}]


def test_un_portier_inconnu_est_refuse(data_manager):
    with pytest.raises(ValueError), data_manager._ecrire_artiste() as conn:
        data_manager._invalider(conn, 1, "certfis")


def _portiers():
    from src.utils.artist_repository import PORTIERS_DE_L_ARTISTE

    return PORTIERS_DE_L_ARTISTE


# ── Le rejugement (validé par l'utilisateur le 2026-10-20) ───────────────────


def _fiche(dm, artiste, titre, **colonnes):
    from sqlalchemy import text

    from src.models import Track

    track = Track(title=titre, artist=artiste)
    dm.save_track(track)
    if colonnes:
        champs = ", ".join(f"{c} = :{c}" for c in colonnes)
        with dm.engine.begin() as conn:
            conn.execute(
                text(f"UPDATE tracks SET {champs} WHERE id = :id"), {**colonnes, "id": track.id}
            )
    return track


def _constats(dm, *ids):
    with dm.engine.connect() as conn:
        return {
            r[0]: (r[1], r[2])
            for r in conn.exec_driver_sql(
                "SELECT id, spotify_id_checked_at, deezer_checked_at FROM tracks "
                f"WHERE id IN ({', '.join(str(i) for i in ids)})"
            )
        }


def test_un_alias_confirme_rejuge_certifs_et_constats(data_manager):
    from src.services import regles

    artiste = _artiste(data_manager)
    absent = _fiche(
        data_manager,
        artiste,
        "Absent",
        spotify_id_checked_at="2026-10-01T00:00:00",
        deezer_checked_at="2026-10-01T00:00:00",
    )
    trouve = _fiche(
        data_manager,
        artiste,
        "Trouvé",
        spotify_id="SP",
        spotify_id_checked_at="2026-10-01T00:00:00",
    )
    regles.marquer(data_manager, artiste.name, "certifs")
    assert regles.perimes(data_manager, artiste.name) == []

    data_manager.record_artist_relations(artiste.id, [_alias()])

    assert regles.perimes(data_manager, artiste.name) == ["certifs"]
    constats = _constats(data_manager, absent.id, trouve.id)
    assert constats[absent.id] == (None, None)  # redemandée au prochain run
    assert constats[trouve.id][0] == "2026-10-01T00:00:00"  # elle a son ID : rien à rejuger


def _absence_spotify(dm, track_id, le):
    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO source_track_absences "
                "(track_id, source_key, premiere_absence, derniere_absence) "
                "VALUES (:t, 'spotify_embed', :le, :le)"
            ),
            {"t": track_id, "le": le},
        )


def test_un_alias_ne_refait_pas_les_recherches_spotify_vaines(data_manager):
    """Drake : 1 124 recherches expirées juste après avoir été faites (2026-11-29).
    Spotify n'avait rien rendu, et la recherche part du nom de l'artiste."""
    artiste = _artiste(data_manager)
    le = "2026-10-01T00:00:00"
    vaine, refusee, ancienne = (
        _fiche(data_manager, artiste, t, spotify_id_checked_at=le, deezer_checked_at=le)
        for t in ("Vaine", "Refusée", "Ancienne")
    )
    _absence_spotify(data_manager, vaine.id, "2026-09-30T23:59:58")
    # Rien en août, un ID trouvé puis refusé en octobre : à redemander.
    _absence_spotify(data_manager, ancienne.id, "2026-08-01T00:00:00")
    ids = (vaine.id, refusee.id, ancienne.id)

    data_manager.record_artist_relations(artiste.id, [_alias()])

    constats = _constats(data_manager, *ids)
    assert [constats[i] for i in ids] == [(le, None), (None, None), (None, None)]


def test_un_artiste_renomme_refait_toutes_ses_recherches(data_manager):
    artiste = _artiste(data_manager)
    le = "2026-10-01T00:00:00"
    vaine = _fiche(data_manager, artiste, "Vaine", spotify_id_checked_at=le)
    _absence_spotify(data_manager, vaine.id, le)
    artiste.name = "Un autre nom"
    data_manager.save_artist(artiste)
    assert _constats(data_manager, vaine.id)[vaine.id][0] is None


def test_un_id_deezer_change_n_expire_que_les_constats_deezer(data_manager):
    artiste = _artiste(data_manager)
    absent = _fiche(
        data_manager,
        artiste,
        "Absent",
        spotify_id_checked_at="2026-10-01T00:00:00",
        deezer_checked_at="2026-10-01T00:00:00",
    )

    data_manager.update_artist_deezer_id(artiste.id, 42)

    assert _constats(data_manager, absent.id)[absent.id] == ("2026-10-01T00:00:00", None)


class TestIdentiteDeLArtiste:
    """`genius_id` et `spotify_id` sont des colonnes d'IDENTITÉ : `save_artist`
    les REMPLIT, ne les remplace ni ne les efface (2026-10-20 — un
    `Artist(id, name)` les effaçait toutes deux, `discogs_id` était déjà
    protégé). Un changement voulu passe par `update_artist_spotify_id`."""

    @staticmethod
    def _colonnes(dm, artist_id):
        with dm.engine.connect() as conn:
            return tuple(
                conn.exec_driver_sql(
                    "SELECT genius_id, spotify_id FROM artists WHERE id = ?", (artist_id,)
                ).one()
            )

    def test_un_artiste_sans_identifiants_ne_les_efface_pas(self, data_manager):
        from src.models import Artist

        artiste = Artist(name="Swing", genius_id=42, spotify_id="SP1")
        artiste.id = data_manager.save_artist(artiste)

        data_manager.save_artist(Artist(id=artiste.id, name="Swing"))

        assert self._colonnes(data_manager, artiste.id) == (42, "SP1")

    def test_un_autre_identifiant_ne_remplace_pas(self, data_manager):
        from src.models import Artist

        artiste = Artist(name="Swing", genius_id=42, spotify_id="SP1")
        artiste.id = data_manager.save_artist(artiste)

        data_manager.save_artist(Artist(id=artiste.id, name="Swing", genius_id=7, spotify_id="SP2"))

        assert self._colonnes(data_manager, artiste.id) == (42, "SP1")

    def test_un_identifiant_vide_se_remplit(self, data_manager, notes):
        from src.models import Artist

        artiste = Artist(name="Swing")
        artiste.id = data_manager.save_artist(artiste)
        notes.clear()

        data_manager.save_artist(
            Artist(id=artiste.id, name="Swing", genius_id=42, spotify_id="SP1")
        )

        assert self._colonnes(data_manager, artiste.id) == (42, "SP1")
        assert notes == [{artiste.id: {"identite_spotify"}}]

    def test_l_ecrivain_dedie_change_l_id_spotify(self, data_manager):
        from src.models import Artist

        artiste = Artist(name="Swing", spotify_id="SP1")
        artiste.id = data_manager.save_artist(artiste)

        data_manager.update_artist_spotify_id(artiste.id, "SP2")

        assert self._colonnes(data_manager, artiste.id)[1] == "SP2"


def test_un_groupe_confirme_ou_retire_recompte_les_videos(data_manager):
    """La vidéo d'un groupe confirmé compte chez son membre (2026-12-22) : poser,
    changer de nature ou retirer ce lien rejoue les vues, un alias non."""
    from sqlalchemy import text

    from src.models import Artist
    from src.services import regles

    artiste = Artist(name="Soprano")
    artiste.id = data_manager.save_artist(artiste)
    with data_manager.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO artist_relations "
                "(artist_id, related_name, kind, source, status, created_at) VALUES "
                "(:a, 'Psy 4 de la Rime', 'member_of', 'musicbrainz', 'proposed', '2026-12-22')"
            ),
            {"a": artiste.id},
        )

    def perime_apres(geste) -> bool:
        regles.marquer(data_manager, artiste.name, "recherche_youtube")
        geste()
        return "recherche_youtube" in regles.perimes(data_manager, artiste.name)

    def statuer(nature):
        return lambda: data_manager.set_relation_status(
            artiste.id, "Psy 4 de la Rime", "member_of", "confirmed", nature
        )

    assert perime_apres(statuer("groupe"))
    assert perime_apres(statuer("collectif"))
    assert perime_apres(
        lambda: data_manager.forget_artist_relation(artiste.id, "Psy 4 de la Rime", "member_of")
    )
    assert not perime_apres(lambda: data_manager.record_artist_relations(artiste.id, [_alias()]))
