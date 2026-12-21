"""La durée annoncée d'une tâche (`taches.estimation`) : l'historique, pas l'avancement."""

from datetime import datetime, timedelta

from src.taches.estimation import annonce, duree_prevue, en_clair
from src.taches.modele import Etat, Execution, Tache

T0 = datetime(2026, 12, 22, 0, 0, 0)


def _ex(args, secondes, issue=Etat.OK):
    return Execution(tuple(args), T0, issue, fin=T0 + timedelta(seconds=secondes))


def _t(*args, **k):
    return Tache(args=args, titre="x", **k)


def test_les_derniers_runs_du_meme_artiste_d_abord():
    histo = [_ex(("enrich", "Sniper", "--fiches", "1,2"), s) for s in (900, 160, 170, 180)]
    histo += [_ex(("enrich", "A2H", "--fiches", "1"), 50)] * 9
    assert duree_prevue(_t("enrich", "Sniper", "--fiches", "7,8"), histo) == 170
    # Une taille sans rapport ne renseigne pas : les voisins par la taille.
    assert duree_prevue(_t("enrich", "Sniper", "--fiches", "7"), histo[:1] + histo[4:]) == 900
    gros = ",".join(str(i) for i in range(20))
    assert duree_prevue(_t("enrich", "Sniper", "--fiches", gros), histo) == 50


def test_ce_que_l_historique_ne_sait_pas_ne_s_annonce_pas():
    histo = [_ex(("credits", "X"), 100)] * 20 + [_ex(("streams", "X", "--fiches", "1"), 60)] * 3
    assert duree_prevue(_t("credits", "X"), histo) is None  # artiste entier : imprévisible
    assert duree_prevue(_t("streams", "Y", "--fiches", "1"), histo) is None  # trop peu
    assert duree_prevue(_t("streams", "X"), histo) is None  # ciblé ≠ entier
    tues = [_ex(("streams", "Y", "--fiches", "1"), 7200, Etat.DELAI)] * 9
    assert duree_prevue(_t("streams", "Y", "--fiches", "1"), tues) is None


def test_le_reste_descend_meme_quand_l_avancement_est_fige():
    """2026-12-22 : à 50 % pendant l'audit, « reste » montait avec la durée."""
    t = _t(
        "enrich", "Sniper", "--fiches", "1,2",
        etat=Etat.EN_COURS, debut=T0, courant=1, total=2,
        progression_le=T0 + timedelta(seconds=30),
    )  # fmt: skip

    def a(secondes, prevue):
        return annonce(t, prevue, T0 + timedelta(seconds=secondes))

    assert [a(s, 300) for s in (30, 120, 270)] == [
        "reste ~4 min",
        "reste ~3 min",
        "reste moins d'1 min",
    ]
    assert a(400, 300) == "d'habitude ~5 min"
    assert a(40, None) == "reste moins d'1 min"  # sans historique : au rythme vu
    assert a(120, None) is None


def test_une_tache_en_attente_annonce_sa_duree():
    assert annonce(_t("streams", "X"), 170, T0) == "durée ~3 min"
    assert annonce(_t("streams", "X"), None, T0) is None
    assert en_clair(3 * 3600 + 7 * 60) == "~3 h 05"
