"""Paroles et LRC : corriger, revérifier, retirer ; le constat d'instrumental."""

from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.enrichment.observation import Observation
from src.models.track import SOURCE_NON_TRANSCRITES
from src.persistence.schema import tracks
from src.utils.logger import get_logger
from src.utils.paroles_genius import paroles_factices
from src.utils.track_mapper import _clean_duration
from src.utils.track_soeurs import effacer_chez_les_soeurs, ids_soeurs

logger = get_logger(__name__)


class DepotParoles:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def oublier_paroles_ytm(self, track_id: int) -> bool:
        """Oublie des paroles TEXTE venues de YouTube Music et le LRC YTM qui
        les accompagne — ils sortent du même résultat de recherche (2026-09-26 :
        199 textes YTM sur 284 étaient ceux d'un autre morceau, la recherche ne
        regardant que l'artiste). La fiche redevient « à chercher » : le
        prochain run passe par `get_lyrics(exiger_titre=True)`. Ne touche PAS à
        des paroles d'une autre provenance (Genius, héritage). Sœurs comprises.
        """
        from src.enrichment.reconcile import _reconcile_lyrics_synced

        fait = [False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def oublier(tid: int) -> None:
                    ligne = conn.execute(
                        text("SELECT lyrics_source, duration FROM tracks WHERE id = :id"),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    source, duree = ligne
                    s = (source or "").lower()
                    if not (s.startswith("source:") or s == "youtube music"):
                        return
                    conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            "AND field = 'lyrics_synced' AND source = 'ytmusic'"
                        ),
                        {"id": tid},
                    )
                    restantes = [
                        Observation("lyrics_synced", v, src)
                        for src, v in conn.execute(
                            text(
                                "SELECT source, value FROM observations "
                                "WHERE track_id = :id AND field = 'lyrics_synced'"
                            ),
                            {"id": tid},
                        ).all()
                    ]
                    res = _reconcile_lyrics_synced(restantes, _clean_duration(duree))
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics = NULL, has_lyrics = 0, lyrics_source = NULL, "
                            "lyrics_scraped_at = NULL, lyrics_synced = :v, "
                            "lyrics_synced_source = :s, lyrics_synced_confidence = :c, "
                            "updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": res.value if res else None,
                            "s": res.source if res else None,
                            "c": int(res.confidence) if res and res.confidence else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )
                    fait[0] = True

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return fait[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_paroles_ytm({track_id}): {e}")
            return False

    def corriger_tetes_de_paroles(self, track_id: int, ancien: str, nouveau: str) -> int:
        """Remplace le texte des paroles, chez la fiche et ses sœurs qui portent
        encore `ancien` : seules les têtes de section changent, c'est donc la même
        lecture de la page, qui garde sa date. Rend le nombre de lignes changées."""
        changees = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def remplacer(tid: int) -> None:
                    changees[0] += conn.execute(
                        text(
                            "UPDATE tracks SET lyrics = :nouveau, updated_at = :now "
                            "WHERE id = :id AND lyrics = :ancien"
                        ),
                        {"nouveau": nouveau, "now": datetime.now(), "id": tid, "ancien": ancien},
                    ).rowcount

                remplacer(track_id)
                effacer_chez_les_soeurs(conn, track_id, remplacer)
            return changees[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur corriger_tetes_de_paroles({track_id}): {e}")
            return 0

    def reverifier_lrc(self, track_id: int) -> tuple[int, bool]:
        """Retire les LRC que les paroles Genius DÉMENTENT et ré-arbitre (2026-09-26).

        Observations `lyrics_synced` démenties supprimées (toute source), puis
        colonnes `lyrics_synced*` réécrites depuis ce qui reste — ou vidées. Un
        LRC présent en COLONNE seule (ancien, sans observation) est jugé aussi.
        Même oracle et même arbitrage que la lecture (`reconcile`), appliqués
        aux lignes SŒURS : les observations y sont partagées, les laisser chez
        une sœur les ferait revenir à la première synchronisation.

        Rend (observations retirées, colonnes modifiées) cumulés sur la famille."""
        from src.enrichment.reconcile import _reconcile_lyrics_synced
        from src.utils.concordance_paroles import lrc_dementi, paroles_de_reference

        bilan = [0, False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def reverifier(tid: int) -> None:
                    ligne = conn.execute(
                        text(
                            "SELECT lyrics, lyrics_source, duration, lyrics_synced FROM tracks WHERE id = :id"
                        ),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    texte, source_texte, duree, colonne = ligne
                    duree = _clean_duration(duree)
                    paroles = paroles_de_reference(texte, source_texte)
                    obs = conn.execute(
                        text(
                            "SELECT id, source, value FROM observations "
                            "WHERE track_id = :id AND field = 'lyrics_synced'"
                        ),
                        {"id": tid},
                    ).all()
                    dementies = [i for i, _s, v in obs if lrc_dementi(paroles, v, duree)]
                    for i in dementies:
                        conn.execute(text("DELETE FROM observations WHERE id = :i"), {"i": i})
                    bilan[0] += len(dementies)
                    restantes = [
                        Observation("lyrics_synced", v, s) for i, s, v in obs if i not in dementies
                    ]
                    res = _reconcile_lyrics_synced(restantes, duree, paroles)
                    if res is not None:
                        valeur, source, conf = res.value, res.source, res.confidence
                    elif colonne and (dementies or lrc_dementi(paroles, colonne, duree)):
                        valeur = source = conf = None
                    else:
                        return
                    if valeur == colonne and not dementies:
                        return
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics_synced = :v, lyrics_synced_source = :s, "
                            "lyrics_synced_confidence = :c, updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": valeur,
                            "s": source,
                            "c": int(conf) if conf is not None else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )
                    bilan[1] = bilan[1] or valeur != colonne

                reverifier(track_id)
                effacer_chez_les_soeurs(conn, track_id, reverifier)
            return bilan[0], bilan[1]
        except SQLAlchemyError as e:
            logger.error(f"Erreur reverifier_lrc({track_id}): {e}")
            return 0, False

    def constater_instrumental(self, track_id: int) -> bool:
        """Pose le constat « instrumental » et retire le faux texte — un en-tête
        « [Morceau instrumental : X] » enregistré comme paroles (2026-09-26).

        Écrivain dédié : `save_track` écrit les paroles en COALESCE et ne sait
        pas les vider. Appliqué aux lignes SŒURS aussi (paroles et constat sont
        partagés) : sinon la synchronisation regarnirait le texte. Le LRC part
        aussi, observations comprises : sans paroles, aucun LRC n'est celui du
        morceau (*Intro (A2)* portait celui de *G5 (Intro)*, la reprise
        instrumentale de *Ghost Town* par Justice Der celui du titre chanté)."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._poser_constat_instrumental(conn, track_id)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur constater_instrumental({track_id}): {e}")
            return False

    @staticmethod
    def _poser_constat_instrumental(conn, track_id: int) -> None:
        """Corps de `constater_instrumental`, dans la transaction de l'appelant
        (aussi `save_track`, quand l'objet porte un constat neuf)."""

        def poser(tid: int) -> None:
            conn.execute(
                text(
                    "UPDATE tracks SET instrumental = 1, lyrics = NULL, has_lyrics = 0, "
                    "lyrics_synced = NULL, lyrics_synced_source = NULL, "
                    "lyrics_synced_confidence = NULL, updated_at = :now WHERE id = :id"
                ),
                {"id": tid, "now": datetime.now()},
            )
            conn.execute(
                text("DELETE FROM observations WHERE track_id = :id AND field = 'lyrics_synced'"),
                {"id": tid},
            )

        poser(track_id)
        effacer_chez_les_soeurs(conn, track_id, poser)

    def paroles_factices_de_la_base(self) -> list[dict[str, Any]]:
        """Les fiches dont le texte n'est pas des paroles (`paroles_factices`) :
        `[{id, title, lyrics, nature, lyrics_synced, unreleased}]`. Lecture seule."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                select(
                    tracks.c.id,
                    tracks.c.title,
                    tracks.c.lyrics,
                    tracks.c.lyrics_synced,
                    tracks.c.unreleased,
                ).where(tracks.c.lyrics.is_not(None))
            ).mappings()
            return [
                {**ligne, "nature": nature}
                for ligne in lignes
                if (nature := paroles_factices(ligne["lyrics"], ligne["title"]))
            ]

    def constater_paroles_factices(self, track_id: int) -> bool:
        """Retire un texte qui n'est pas des paroles (`paroles_factices`), au
        constat que la page n'en a pas : `SOURCE_NON_TRANSCRITES`, daté par sa
        lecture, comme le placeholder officiel de Genius ; le LRC garde ses juges.
        Chez les sœurs aussi, sauf une sœur à vrai texte : sa lecture décide."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def poser(tid: int) -> None:
                    ligne = conn.execute(
                        select(tracks.c.lyrics, tracks.c.title).where(tracks.c.id == tid)
                    ).first()
                    if ligne is None or not paroles_factices(ligne.lyrics, ligne.title):
                        return
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id == tid)
                        .values(
                            lyrics=None,
                            has_lyrics=False,
                            lyrics_source=SOURCE_NON_TRANSCRITES,
                            updated_at=datetime.now(),
                        )
                    )

                poser(track_id)
                effacer_chez_les_soeurs(conn, track_id, poser)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur constater_paroles_factices({track_id}): {e}")
            return False

    @staticmethod
    def _paroles_a_retirer(conn, track_id: int, genius_id) -> bool:
        """La fiche ou une sœur porte encore paroles, LRC ou observation LRC."""
        ids = [track_id, *ids_soeurs(conn, track_id, genius_id)[0]]
        cible = bindparam("ids", expanding=True)
        return bool(
            conn.execute(
                text(
                    "SELECT 1 FROM tracks WHERE id IN :ids AND ((lyrics IS NOT NULL "
                    "AND lyrics <> '') OR lyrics_synced IS NOT NULL) UNION ALL "
                    "SELECT 1 FROM observations WHERE track_id IN :ids "
                    "AND field = 'lyrics_synced' LIMIT 1"
                ).bindparams(cible),
                {"ids": ids},
            ).first()
        )

    def lever_constat_instrumental(self, track_id: int) -> bool:
        """Remet le constat « instrumental » à NULL (jamais constaté), sœurs
        comprises — quand il a été posé à tort (2026-09-27 : l'héritage rangeait
        les a cappella avec les instrumentaux). Le morceau redevient « à
        chercher » pour les paroles ; rien d'autre n'est touché."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def lever(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET instrumental = NULL, updated_at = :now "
                            "WHERE id = :id AND instrumental = 1"
                        ),
                        {"id": tid, "now": datetime.now()},
                    )

                lever(track_id)
                effacer_chez_les_soeurs(conn, track_id, lever)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur lever_constat_instrumental({track_id}): {e}")
            return False

    def retirer_lrc(self, track_id: int, lrc: str, retirees: list | None = None) -> int:
        """Retire UN LRC jugé faux (panneau « À trancher »), sœurs comprises :
        ses observations `lyrics_synced` (toute source qui l'a servi) puis la
        colonne, ré-arbitrée depuis ce qui reste — même arbitrage que
        `reverifier_lrc`. Rend le nombre d'observations retirées.

        `retirees` reçoit les lignes supprimées (`track_id`, `source`, `value`,
        `confidence`, `seen_at`) : c'est ce qui rend une correction AUTOMATIQUE
        rétablissable (`restaurer_observations`)."""
        from src.enrichment.reconcile import _reconcile_lyrics_synced
        from src.utils.concordance_paroles import paroles_de_reference

        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    ligne = conn.execute(
                        text(
                            "SELECT lyrics, lyrics_source, duration, lyrics_synced "
                            "FROM tracks WHERE id = :id"
                        ),
                        {"id": tid},
                    ).first()
                    if ligne is None:
                        return
                    texte, source_texte, duree, colonne = ligne
                    obs = conn.execute(
                        text(
                            "SELECT id, source, value, confidence, seen_at FROM observations "
                            "WHERE track_id = :id AND field = 'lyrics_synced'"
                        ),
                        {"id": tid},
                    ).all()
                    visees = [o.id for o in obs if o.value == lrc]
                    for o in obs:
                        if o.id in visees:
                            conn.execute(
                                text("DELETE FROM observations WHERE id = :i"), {"i": o.id}
                            )
                            if retirees is not None:
                                retirees.append(
                                    {
                                        "track_id": tid,
                                        "field": "lyrics_synced",
                                        "source": o.source,
                                        "value": o.value,
                                        "confidence": o.confidence,
                                        "seen_at": str(o.seen_at) if o.seen_at else None,
                                    }
                                )
                    total[0] += len(visees)
                    if colonne != lrc and not visees:
                        return
                    restantes = [
                        Observation("lyrics_synced", o.value, o.source)
                        for o in obs
                        if o.id not in visees
                    ]
                    res = _reconcile_lyrics_synced(
                        restantes, _clean_duration(duree), paroles_de_reference(texte, source_texte)
                    )
                    valeur, source, conf = (
                        (res.value, res.source, res.confidence) if res else (None, None, None)
                    )
                    conn.execute(
                        text(
                            "UPDATE tracks SET lyrics_synced = :v, lyrics_synced_source = :s, "
                            "lyrics_synced_confidence = :c, updated_at = :now WHERE id = :id"
                        ),
                        {
                            "v": valeur,
                            "s": source,
                            "c": int(conf) if conf is not None else None,
                            "now": datetime.now(),
                            "id": tid,
                        },
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_lrc({track_id}): {e}")
            return 0

    def poser_fournisseurs_lrc(self, faits) -> int:
        """Pose `lrc_fournisseur` des LRC YouTube Music lus AVANT qu'on le garde
        (2026-12-26). `faits` : `(track_id, lrc, fournisseur)` ; rien si l'observation a
        changé depuis. Le verdict LRC des fiches suit. Rend le nombre posé."""
        from src.utils.lrc_garde import CHAMP_FOURNISSEUR

        poses = 0
        with self._ecrire() as conn:
            for track_id, lrc, fournisseur in faits or []:
                lue = conn.execute(
                    text(
                        "SELECT value, seen_at FROM observations WHERE track_id = :t "
                        "AND field = 'lyrics_synced' AND source = 'ytmusic'"
                    ),
                    {"t": track_id},
                ).first()
                if lue is None or lue[0] != lrc or not fournisseur:
                    continue
                obs = Observation(CHAMP_FOURNISSEUR, fournisseur, "ytmusic", seen_at=lue[1])
                self._upsert_observations(conn, track_id, [obs])
                poses += 1
        return poses

    def poser_durees_audio_lrc(self, faits) -> int:
        """Pose `lrc_duree_audio` (`lrc_garde.CHAMP_DUREE_AUDIO`) des LRC lus
        AVANT qu'on la garde (2026-10-27). `faits` : `(track_id, source, lrc,
        seen_at, duree)` — `lrc` et `seen_at` sont ceux de l'observation
        `lyrics_synced` de cette source, que la durée accompagne. Rien n'est
        posé si cette observation a changé depuis (la source a relu : la durée
        dirait l'audio d'un autre LRC) ou si une durée de la même lecture existe
        déjà. Le verdict LRC des fiches suit en fin de transaction. Rend le
        nombre posé."""
        from src.utils.lrc_garde import CHAMP_DUREE_AUDIO

        posees = 0
        try:
            with self._ecrire() as conn:
                for track_id, source, lrc, seen_at, duree in faits or []:
                    if not duree or duree <= 0:
                        continue
                    lue = conn.execute(
                        text(
                            "SELECT value, seen_at FROM observations WHERE track_id = :t "
                            "AND field = 'lyrics_synced' AND source = :s"
                        ),
                        {"t": track_id, "s": source},
                    ).first()
                    if lue is None or lue[0] != lrc or str(lue[1]) != str(seen_at):
                        continue
                    deja = conn.execute(
                        text(
                            "SELECT 1 FROM observations WHERE track_id = :t AND field = :f "
                            "AND source = :s AND seen_at = :vu"
                        ),
                        {"t": track_id, "f": CHAMP_DUREE_AUDIO, "s": source, "vu": lue[1]},
                    ).first()
                    if deja:
                        continue
                    self._upsert_observations(
                        conn,
                        track_id,
                        [Observation(CHAMP_DUREE_AUDIO, int(round(duree)), source, seen_at=lue[1])],
                    )
                    posees += 1
            return posees
        except SQLAlchemyError as e:
            logger.error(f"Erreur poser_durees_audio_lrc : {e}")
            return 0
