"""Rejeu des rôles sur les crédits en base (`scripts/reclass_credit_roles.py`)."""

import pytest
from sqlalchemy import text

from scripts.reclass_credit_roles import (
    _cle,
    _credit,
    _etat,
    credits_du_disque,
    libelles_de_la_page,
    rejouer,
)
from src.models.track import Credit


def _c(role, detail=None, source="genius", nom="Ana", autres=(), pistes=None):
    return Credit(
        name=nom,
        role=role,
        role_detail=detail,
        source=source,
        tracks=pistes,
        confirmations=frozenset(autres),
    )


def _lignes(credits):
    return {_cle(c): (c.source, sorted(c.confirmations)) for c in credits}


class TestGenius:
    def test_un_other_au_libelle_connu_prend_son_role_sans_detail(self):
        """Un libellé gardé sous un vrai rôle dédoublerait la ligne à la
        lecture suivante : les lecteurs n'en posent un que pour un `Other`."""
        apres = rejouer([_c("Other", "Mixed At", autres=["genius_api"])], None, {})
        assert _lignes(apres) == {("Ana", "Mixed At", ""): ("genius", ["genius_api"])}

    def test_il_se_fond_dans_la_ligne_qui_existe_deja(self):
        apres = rejouer(
            [_c("Keyboard", source="discogs"), _c("Other", "Keyboards")],
            None,
            {},
        )
        assert _lignes(apres) == {("Ana", "Keyboard", ""): ("discogs", ["genius"])}

    def test_un_libelle_inconnu_reste(self):
        credits = [_c("Other", "Horns")]
        assert _lignes(rejouer(credits, None, {})) == {("Ana", "Other", "Horns"): ("genius", [])}

    def test_un_role_faux_se_corrige_par_la_page(self):
        apres = rejouer([_c("Vocals")], None, {"Ana": {"Vocal Editor"}})
        assert _lignes(apres) == {("Ana", "Other", "Vocal Editor"): ("genius", [])}

    def test_il_reste_si_un_autre_libelle_le_justifie(self):
        apres = rejouer([_c("Vocals")], None, {"Ana": {"Vocal Editor", "Vocals"}})
        assert set(_lignes(apres)) == {("Ana", "Vocals", ""), ("Ana", "Other", "Vocal Editor")}

    def test_le_producteur_du_morceau_le_reste_s_il_en_fait_la_postproduction(self):
        page = libelles_de_la_page(
            {
                "response": {
                    "song": {
                        "producer_artists": [{"id": 1, "name": "Ana"}],
                        "custom_performances": [
                            {
                                "label": "Post Producer",
                                "artists": [{"name": "Ana"}, {"name": "Bob"}],
                            }
                        ],
                    }
                }
            }
        )
        apres = rejouer([_c("Producer"), _c("Producer", nom="Bob")], None, page)
        assert set(_lignes(apres)) == {
            ("Ana", "Producer", ""),
            ("Ana", "Other", "Post Producer"),
            ("Bob", "Other", "Post Producer"),
        }

    def test_sans_la_page_un_role_ne_bouge_pas(self):
        assert _lignes(rejouer([_c("Vocals")], None, {})) == {("Ana", "Vocals", ""): ("genius", [])}


class TestDiscogs:
    def _disque(self, *credits):
        return {
            "extraartists": [{"name": n, "role": r, "tracks": t} for n, r, t in credits],
        }

    def test_un_libelle_a_deux_roles_rend_deux_credits(self):
        disque = credits_du_disque(self._disque(("Ana", "Composed By, Lyrics By", "")), "1")
        apres = rejouer([_c("Composer", source="discogs")], disque, {})
        assert set(_lignes(apres)) == {("Ana", "Composer", ""), ("Ana", "Lyricist", "")}

    def test_l_assistant_quitte_la_ligne_que_genius_tient(self):
        """Discogs ne confirme plus l'ingénieur : Genius garde sa ligne."""
        disque = credits_du_disque(self._disque(("Ana", "Mixed By [Assistant]", "")), "1")
        apres = rejouer([_c("Mixing Engineer", autres=["discogs"])], disque, {})
        assert _lignes(apres) == {
            ("Ana", "Mixing Engineer", ""): ("genius", []),
            ("Ana", "Assistant Mixing Engineer", ""): ("discogs", []),
        }

    def test_un_credit_d_une_autre_piste_part(self):
        disque = credits_du_disque(
            self._disque(("Ana", "Producer", "4, 14"), ("Ana", "Written-By", "")), "1"
        )
        assert set(_lignes(rejouer([_c("Producer", source="discogs")], disque, {}))) == {
            ("Ana", "Writer", "")
        }

    def test_une_personne_absente_de_la_fiche_n_y_entre_pas(self):
        disque = credits_du_disque(self._disque(("Bob", "Producer", "")), "1")
        apres = rejouer([_c("Guitar", source="discogs")], disque, {})
        assert set(_lignes(apres)) == {("Ana", "Guitar", "")}

    @pytest.mark.parametrize(("pistes", "role"), [(None, "Trumpet"), ("A2", "Other")])
    def test_sans_le_disque_un_other_attache_a_des_pistes_attend(self, pistes, role):
        apres = rejouer([_c("Other", "Trumpet", source="discogs", pistes=pistes)], None, {})
        assert [c.role for c in apres] == [role]

    def test_rejouer_deux_fois_ne_change_plus_rien(self):
        disque = credits_du_disque(self._disque(("Ana", "Producer, Violin, Pipe", "")), "1")
        une = rejouer([_c("Other", "Violin, Pipe", source="discogs")], disque, {})
        etats = [_etat(c) for c in une]
        assert [_etat(c) for c in rejouer(une, disque, {})] == etats


class TestEcrivain:
    def _lire(self, dm, tid):
        with dm.engine.connect() as conn:
            return conn.execute(
                text("SELECT name, role, role_detail, source FROM credits WHERE track_id = :t"),
                {"t": tid},
            ).fetchall()

    def _fiche(self, dm):
        with dm.engine.begin() as conn:
            conn.execute(text("INSERT INTO artists (id, name) VALUES (1, 'A')"))
            conn.execute(text("INSERT INTO tracks (id, title, artist_id) VALUES (1, 'T', 1)"))
            conn.execute(
                text(
                    "INSERT INTO credits (track_id, name, role, role_detail, source) "
                    "VALUES (1, 'Ana', 'Other', 'Mixed At', 'genius')"
                )
            )

    def test_aller_et_retour(self, data_manager):
        """Le journal du passage suffit à le défaire."""
        self._fiche(data_manager)
        avant, apres = [_c("Other", "Mixed At")], [_c("Mixed At")]
        assert data_manager.remplacer_credits({1: (avant, apres)}) == (1, 1)
        assert self._lire(data_manager, 1) == [("Ana", "Mixed At", None, "genius")]
        rendus = [_credit(_etat(c)) for c in avant]
        data_manager.remplacer_credits({1: (apres, rendus)})
        assert self._lire(data_manager, 1) == [("Ana", "Other", "Mixed At", "genius")]

    def test_une_erreur_annule_tout(self, data_manager):
        self._fiche(data_manager)
        double = [_c("Guitar"), _c("Guitar")]
        with pytest.raises(Exception, match="UNIQUE"):
            data_manager.remplacer_credits({1: ([_c("Other", "Mixed At")], double)})
        assert self._lire(data_manager, 1) == [("Ana", "Other", "Mixed At", "genius")]

    def test_les_credits_d_album_suivent_leur_libelle(self, data_manager):
        with data_manager.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO genius_album_credits (genius_album_id, name, role, role_detail, "
                    "libelle) VALUES (1, 'X', 'Other', 'Copyright ©', 'Copyright ©')"
                )
            )
        assert data_manager.reclasser_credits_d_album() == 1
        assert data_manager.reclasser_credits_d_album() == 0
