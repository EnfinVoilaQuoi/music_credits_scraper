"""Vues YouTube Music : une vidéo liée par Genius qui ne nomme pas le morceau ne
compte pas, sauf validation (décision utilisateur 2026-10-10).

Cas réel : Médine « Skit - Limits » — Genius lie une pub G-SHOCK (2,8 M de
vues), la vraie piste audio fait 52 000 vues.
"""

from src.models import Artist, Track, TrackVideo
from src.utils.cles_revue import cle_du_cas
from src.utils.vues_comptees import vue_comptee


def _fiche(titre="Skit - Limits", gid=42):
    return Track(title=titre, artist=Artist(name="Médine"), genius_id=gid)


PUB = ("TcTGQhy3sDc", "G-SHOCK : CHALLENGE THE LIMITS !")


def test_un_lien_genius_qui_ne_nomme_pas_le_morceau_ne_compte_pas():
    assert not vue_comptee(_fiche(), *PUB, "genius_media", set())


def test_un_lien_genius_qui_nomme_le_morceau_compte():
    assert vue_comptee(_fiche(), "x", "Médine - Skit - Limits", "genius_media", set())


def test_les_autres_provenances_ne_sont_pas_concernees():
    for source in ("ytm_album", "search_auto", "manual"):
        assert vue_comptee(_fiche(), *PUB, source, set())


def test_titre_inconnu_on_ne_conclut_pas():
    assert vue_comptee(_fiche(), PUB[0], None, "genius_media", set())


def test_un_verdict_normal_la_fait_compter():
    fiche = _fiche()
    cle = cle_du_cas(fiche, {"video_id": PUB[0], "titre": PUB[1], "impact": 2_842_605})
    assert vue_comptee(fiche, *PUB, "genius_media", {cle})


def test_le_recalcul_calcule_lui_meme_les_exclusions(data_manager):
    """Chantier A (2026-11-22) : les exclusions `vues_comptees` ne viennent
    plus de l'appelant. Un ensemble passé à la main donnait un total que le
    verdict de la colonne (`_rematerialiser_fiche`) défaisait ensuite."""
    import inspect

    assert list(inspect.signature(data_manager.recalculer_vues_ytm).parameters) == ["track_id"]
    a = Artist(name="Médine")
    a.id = data_manager.save_artist(a)
    t = Track(title="Skit - Limits", artist=a, genius_id=42)
    data_manager.save_track(t)
    data_manager.record_track_videos(
        t.id,
        [
            TrackVideo(video_id=PUB[0], title=PUB[1], source="genius_media", views=2_842_605),
            TrackVideo(
                video_id="ZmVqva48lmE", title="Skit - Limits", source="ytm_album", views=52_583
            ),
        ],
    )
    assert data_manager.recalculer_vues_ytm(t.id) == 52_583
    # Le total écrit est celui du verdict : un recalcul de la fiche ne le change pas.
    assert data_manager.rematerialiser(appliquer=False) == {}


def _fiche_en_base(data_manager):
    a = Artist(name="Médine")
    a.id = data_manager.save_artist(a)
    t = Track(title="Skit - Limits", artist=a, genius_id=42)
    data_manager.save_track(t)
    data_manager.record_track_videos(
        t.id,
        [
            TrackVideo(video_id=PUB[0], title=PUB[1], source="genius_media", views=2_842_605),
            TrackVideo(
                video_id="ZmVqva48lmE", title="Skit - Limits", source="ytm_album", views=52_583
            ),
        ],
    )
    return t


def _ytm(data_manager, tid):
    with data_manager.engine.connect() as conn:
        return conn.exec_driver_sql("SELECT ytm_streams FROM tracks WHERE id = ?", (tid,)).scalar()


def test_sans_exclues_le_recalcul_les_relit_en_base(data_manager):
    t = _fiche_en_base(data_manager)
    assert data_manager.recalculer_vues_ytm(t.id) == 52_583


def test_un_recalcul_garde_la_date_du_releve(data_manager):
    """Aligner les sœurs ne relit pas YouTube : la date reste celle du relevé
    (2026-12-21 : 11 240 fiches datées du jour par un simple recalcul)."""
    t = _fiche_en_base(data_manager)
    with data_manager.engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE track_videos SET views_updated = CASE video_id "
            "WHEN 'ZmVqva48lmE' THEN '2026-12-01 10:00:00' ELSE '2026-12-05 10:00:00' END"
        )
    data_manager.recalculer_vues_ytm(t.id)
    with data_manager.engine.connect() as conn:
        dates = conn.exec_driver_sql(
            "SELECT t.ytm_streams_updated, o.seen_at FROM tracks t JOIN observations o "
            "ON o.track_id = t.id AND o.field = 'ytm_streams' WHERE t.id = ?",
            (t.id,),
        ).one()
    # La vidéo de la page, écartée du total, n'en donne pas la date.
    assert [str(d)[:19] for d in dates] == ["2026-12-01 10:00:00"] * 2


def test_sans_total_pas_de_date_de_releve(data_manager):
    """E14 : 686 fiches gardaient la date d'un total vidé ; la rematérialisation,
    qui ne comparait pas cette colonne, ne les montrait pas."""
    t = _fiche_en_base(data_manager)
    data_manager.recalculer_vues_ytm(t.id)
    lire = "SELECT ytm_streams, ytm_streams_updated FROM tracks WHERE id = ?"
    with data_manager.engine.begin() as conn:
        assert conn.exec_driver_sql(lire, (t.id,)).one()[1] is not None
        conn.exec_driver_sql("UPDATE track_videos SET views = NULL")
        conn.exec_driver_sql("UPDATE tracks SET ytm_streams = NULL")
    assert "ytm_streams_updated" in data_manager.rematerialiser([t.id])[t.id]
    data_manager.rematerialiser([t.id], appliquer=True)
    with data_manager.engine.connect() as conn:
        assert tuple(conn.exec_driver_sql(lire, (t.id,)).one()) == (None, None)


def test_valider_le_lien_genius_le_fait_compter_aussitot(data_manager):
    """✔️ dans la fiche : la vidéo passe en `manual`, le total suit sans
    attendre le prochain run YTM."""
    from src.utils.youtube_integration import set_youtube_link

    t = _fiche_en_base(data_manager)
    data_manager.recalculer_vues_ytm(t.id)
    t = next(x for x in data_manager.get_artist_tracks(t.artist.id) if x.id == t.id)
    set_youtube_link(data_manager, t, f"https://www.youtube.com/watch?v={PUB[0]}")
    assert _ytm(data_manager, t.id) == 2_842_605 + 52_583


def test_rejeter_une_video_mesuree_la_retire_du_total(data_manager):
    from src.utils.youtube_integration import reject_youtube_link, set_youtube_link

    class _Chercheur:
        def forget(self, *_):
            return True

    t = _fiche_en_base(data_manager)
    # Validée (✔️, `manual`) : la vidéo compte — puis elle est rejetée.
    set_youtube_link(data_manager, t, f"https://www.youtube.com/watch?v={PUB[0]}")
    assert _ytm(data_manager, t.id) == 2_842_605 + 52_583
    t = next(x for x in data_manager.get_artist_tracks(t.artist.id) if x.id == t.id)
    reject_youtube_link(
        data_manager,
        t,
        f"https://www.youtube.com/watch?v={PUB[0]}",
        "Médine",
        searcher=_Chercheur(),
    )
    assert _ytm(data_manager, t.id) == 52_583


def test_un_verdict_normal_recalcule_le_total_aussitot(data_manager):
    from src.services.revue import Cas
    from src.utils.vues_comptees import DETECTEUR, apres_verdict

    t = _fiche_en_base(data_manager)
    data_manager.recalculer_vues_ytm(t.id)
    preuves = {"video_id": PUB[0], "titre": PUB[1], "impact": 2_842_605}
    cas = Cas(DETECTEUR, t.id, t.title, "vidéo", preuves=preuves, cle=cle_du_cas(t, preuves))
    data_manager.trancher_cas(t.artist.id, DETECTEUR, cas.cle)
    apres_verdict(data_manager, cas)
    assert _ytm(data_manager, t.id) == 2_842_605 + 52_583
    data_manager.annuler_verdict(t.artist.id, DETECTEUR, cas.cle)
    apres_verdict(data_manager, cas)
    assert _ytm(data_manager, t.id) == 52_583


def test_un_verdict_normal_chez_la_soeur_vaut_ici(data_manager):
    """Le panneau ne montrait plus le cas, et le total restait amputé (A2,
    2026-12-22 : « Teleport 2 Me, Jamie », 5,2 M contre 6,4 M)."""
    t = _fiche_en_base(data_manager)
    b = Artist(name="Invité")
    b.id = data_manager.save_artist(b)
    soeur = Track(title=t.title, artist=b, genius_id=t.genius_id, is_featuring=True)
    data_manager.save_track(soeur)
    data_manager.recalculer_vues_ytm(t.id)
    assert _ytm(data_manager, soeur.id) == 52_583
    cle = cle_du_cas(t, {"video_id": PUB[0], "titre": PUB[1]})
    data_manager.trancher_cas(b.id, "video_etrangere", cle)
    data_manager.recalculer_vues_ytm(soeur.id)
    assert _ytm(data_manager, t.id) == _ytm(data_manager, soeur.id) == 2_842_605 + 52_583


def test_rejeter_la_video_partagee_rend_ses_vues_a_l_autre_fiche(data_manager):
    """« All of the Lights (Remix) » portait la vidéo de l'original : partagée,
    elle ne comptait nulle part. Rejetée du remix, elle compte pour l'original
    — tout de suite, pas au prochain run."""
    from src.utils.youtube_integration import reject_youtube_link

    class _Chercheur:
        def forget(self, *_):
            return True

    a = Artist(name="Kanye West")
    a.id = data_manager.save_artist(a)
    original = Track(title="All of the Lights", artist=a, genius_id=1)
    remix = Track(title="All of the Lights (Remix)", artist=a, genius_id=2)
    for t in (original, remix):
        data_manager.save_track(t)
    clip = TrackVideo(
        video_id="CLIPCLIP001", title="All Of The Lights", source="search_auto", views=64
    )
    data_manager.record_track_videos(original.id, [clip])
    data_manager.record_track_videos(remix.id, [clip])
    assert data_manager.recalculer_vues_ytm(original.id) is None  # partagée : ne compte pas
    remix = next(x for x in data_manager.get_artist_tracks(a.id) if x.id == remix.id)
    reject_youtube_link(
        data_manager,
        remix,
        "https://www.youtube.com/watch?v=CLIPCLIP001",
        "Kanye West",
        searcher=_Chercheur(),
    )
    assert _ytm(data_manager, original.id) == 64


# ── Vidéos posées par la RECHERCHE (option A, décision utilisateur 2026-10-20) ──

CHAOS = "FC05EcH6dUw"  # « Chaos » de Jango Jack, posé sur le « Chaos » de Django
JANGO = {"titre": "Chaos", "artistes": ["Jango Jack"], "album": None}


def _django():
    return Track(title="Chaos", artist=Artist(name="Django"), album="Anthracite")


def test_une_video_de_la_recherche_se_juge_au_score_courant():
    """Django « Chaos » ← le « Chaos » de Jango Jack (2026-10-02, avant le
    durcissement du score) : ses vues ne comptent plus."""
    assert not vue_comptee(_django(), CHAOS, "Chaos", "search_auto", set(), JANGO)
    juste = {"titre": "Chaos", "artistes": ["Django"], "album": "Anthracite"}
    assert vue_comptee(_django(), "x" * 11, "Chaos", "search_auto", set(), juste)


def test_sans_faits_de_pose_on_ne_conclut_pas():
    assert vue_comptee(_django(), CHAOS, "Chaos", "search_auto", set(), None)


def test_le_principal_d_un_featuring_compte():
    """La recherche d'un feat se fait sous le principal (`artiste_de_recherche`)."""
    fiche = Track(title="Moscou", artist=Artist(name="Sadek"), primary_artist_name="Bruler")
    vu = {"titre": "Moscou", "artistes": ["Bruler"], "album": None}
    assert vue_comptee(fiche, "x" * 11, "Moscou", "search_auto", set(), vu)


def test_les_faits_de_pose_sont_gardes_et_rejugent_le_total(data_manager):
    a = Artist(name="Django")
    a.id = data_manager.save_artist(a)
    t = Track(title="Chaos", artist=a, album="Anthracite", genius_id=711)
    data_manager.save_track(t)
    juste = {"titre": "Chaos", "artistes": ["Django"], "album": "Anthracite"}
    data_manager.record_track_videos(
        t.id,
        [
            TrackVideo(video_id=CHAOS, source="search_auto", views=400, recherche=JANGO),
            TrackVideo(video_id="b" * 11, source="search_auto", views=86_496, recherche=juste),
        ],
    )
    assert _ytm(data_manager, t.id) == 86_496
    # Une passe qui ne connaît pas les faits (relevé de vues) ne les efface pas.
    data_manager.record_track_videos(t.id, [TrackVideo(video_id=CHAOS, views=401)])
    (video,) = [v for v in data_manager.get_track_videos(t.id) if v.video_id == CHAOS]
    assert video.recherche == JANGO and video.views == 401
    assert _ytm(data_manager, t.id) == 86_496


def test_remplir_les_faits_d_une_video_d_avant_e60(data_manager):
    a = Artist(name="Django")
    a.id = data_manager.save_artist(a)
    t = Track(title="Chaos", artist=a, album="Anthracite", genius_id=711)
    data_manager.save_track(t)
    data_manager.record_track_videos(
        t.id, [TrackVideo(video_id=CHAOS, source="search_auto", views=400)]
    )
    assert _ytm(data_manager, t.id) == 400  # faits inconnus : elle compte
    assert data_manager.poser_recherches_videos([(t.id, CHAOS, JANGO)]) == 1
    assert _ytm(data_manager, t.id) is None
    # Jamais remplacés.
    autre = {"titre": "Chaos", "artistes": ["Django"], "album": None}
    assert data_manager.poser_recherches_videos([(t.id, CHAOS, autre)]) == 0


def test_le_portier_de_la_recherche_rejoue_les_totaux(data_manager):
    from src.services import regles

    a = Artist(name="Django")
    a.id = data_manager.save_artist(a)
    t = Track(title="Chaos", artist=a, album="Anthracite", genius_id=711)
    data_manager.save_track(t)
    data_manager.record_track_videos(
        t.id, [TrackVideo(video_id=CHAOS, source="search_auto", views=400, recherche=JANGO)]
    )
    with data_manager.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE tracks SET ytm_streams = 400 WHERE id = ?", (t.id,))
    a.tracks = data_manager.get_artist_tracks(a.id)
    assert "recherche_youtube" in regles.PORTIERS
    assert regles.rejouer_recherche_youtube(data_manager, a).startswith("1 total")
    assert _ytm(data_manager, t.id) is None
    assert regles.perimes(data_manager, "Django") == []


# ── Règle A (décision utilisateur 2026-11-19) : la recherche d'une fiche absorbée


SALAM = {"titre": "Je vous passe le salam", "artistes": ["Rim'K"], "album": "Famille nombreuse"}


def _salam(monkeypatch, fusions=True):
    from src.utils import corrections_fiches

    entrees = {
        "Rim'K": [
            {
                "fiche": {"titre": "Je vous passe le salam", "album": "Famille nombreuse"},
                "fusionner_dans": {"genius_id": 3177417},
            }
        ]
    }
    monkeypatch.setattr(corrections_fiches, "charger", lambda: entrees if fusions else {})
    fiche = Track(
        title="Salam", artist=Artist(name="Rim'K"), genius_id=3177417, album="Famille nombreuse"
    )
    fiche.durations_observees = {"deezer": 131, "ytmusic": 150}
    return fiche


def test_la_recherche_de_la_fiche_absorbee_reste_a_la_fiche(monkeypatch):
    """« Je vous passe le salam » (fiche Deezer) fusionnée dans « Salam » : la
    vidéo que la recherche avait trouvée sous ce titre compte, à ± 2 s du
    catalogue (2026-11-19)."""
    fiche = _salam(monkeypatch)
    assert vue_comptee(fiche, "n" * 11, "Je vous passe le salam", "search_auto", set(), SALAM, 132)


def test_la_duree_contraire_garde_le_refus(monkeypatch):
    """Une durée lue hors catalogue (YouTube Music) ne témoigne pas ; à plus de
    2 s des catalogues, la vidéo reste refusée (« Man On The Moon (Album
    Version (Explicit)) », 212 s contre 207 s)."""
    fiche = _salam(monkeypatch)
    assert not vue_comptee(fiche, "n" * 11, "Je vous passe", "search_auto", set(), SALAM, 150)
    assert not vue_comptee(fiche, "n" * 11, "Je vous passe", "search_auto", set(), SALAM, None)


def test_sans_fusion_consignee_le_score_seul_juge(monkeypatch):
    fiche = _salam(monkeypatch, fusions=False)
    assert not vue_comptee(fiche, "n" * 11, "Je vous passe", "search_auto", set(), SALAM, 132)


PSY4 = {"titre": "Inaya", "artistes": ["Psy 4 De La Rime"], "album": "Les Cités D'Or"}


def _inaya(groupes=("Psy 4 de la Rime",), durees=None):
    fiche = Track(title="Inaya", artist=Artist(name="Soprano"), genius_id=214817)
    fiche.groupes_artiste = groupes
    fiche.durations_observees = {"spotify_web": 301} if durees is None else durees
    return fiche


def test_la_video_du_groupe_compte_chez_son_membre():
    """« Inaya » chez Soprano : la recherche a vu « Psy 4 De La Rime », son groupe
    (décision utilisateur 2026-12-22)."""
    assert vue_comptee(_inaya(), "p" * 11, "Inaya", "search_auto", set(), PSY4, 302)


def test_la_video_du_groupe_exige_la_duree_et_le_titre():
    fiche = _inaya()
    assert not vue_comptee(fiche, "p" * 11, "Inaya", "search_auto", set(), PSY4, 320)
    assert not vue_comptee(fiche, "p" * 11, "Inaya", "search_auto", set(), PSY4, None)
    assert not vue_comptee(
        _inaya(durees={"ytmusic": 302}), "p" * 11, "Inaya", "search_auto", set(), PSY4, 302
    )
    autre = {**PSY4, "titre": "Le son des bandits"}
    assert not vue_comptee(fiche, "p" * 11, "Inaya", "search_auto", set(), autre, 302)


def test_sans_groupe_confirme_la_video_reste_refusee():
    assert not vue_comptee(_inaya(()), "p" * 11, "Inaya", "search_auto", set(), PSY4, 302)


def test_seul_un_groupe_confirme_entre_dans_groupes_artiste(data_manager):
    """Un collectif n'apporte que les morceaux où le membre est présent, une
    formation proposée n'est pas prouvée : ni l'un ni l'autre ne compte. Le total
    écrit et le chargement lisent les mêmes groupes."""
    from sqlalchemy import text

    from src.enrichment.observation import Observation

    a = Artist(name="Soprano")
    a.id = data_manager.save_artist(a)
    t = Track(title="Inaya", artist=a, genius_id=214817)
    data_manager.save_track(t)
    data_manager.upsert_observations(t.id, [Observation("duration", "301", "spotify_web")])

    def relier(nom, formation, status):
        with data_manager.engine.begin() as conn:
            conn.execute(text("DELETE FROM artist_relations"))
            conn.execute(
                text(
                    "INSERT INTO artist_relations "
                    "(artist_id, related_name, kind, source, formation, status, created_at) "
                    "VALUES (:a, :n, 'member_of', 'musicbrainz', :f, :s, '2026-12-22 00:00:00')"
                ),
                {"a": a.id, "n": nom, "f": formation, "s": status},
            )

    data_manager.record_track_videos(
        t.id,
        [
            TrackVideo(
                video_id="p" * 11,
                title="Inaya",
                source="search_auto",
                views=6_333_880,
                duration=302,
                recherche=PSY4,
            )
        ],
    )
    for formation, status, attendu in (
        ("collectif", "confirmed", None),
        ("groupe", "proposed", None),
        ("groupe", "confirmed", 6_333_880),
    ):
        relier("Psy 4 de la Rime", formation, status)
        (fiche,) = data_manager.get_artist_tracks(a.id)
        assert bool(fiche.groupes_artiste) is (attendu is not None)
        assert data_manager.recalculer_vues_ytm(t.id) == attendu
