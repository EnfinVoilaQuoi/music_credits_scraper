"""Albums et projets : nature, streams, nom, liste de l'artiste."""

import json
from datetime import datetime
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.persistence.binding import date_bind
from src.persistence.schema import tracks
from src.utils.logger import get_logger
from src.utils.projets_en_base import (
    SQL_DISQUES_PARTAGES,
    BilanProjets,
    cas_de_projets,
    disques_divergents,
    memoriser_meme_projet,
    oublier_meme_projet,
    poser_nature_edition,
    poser_nature_manuelle,
    poser_second_disque,
    poser_streams_spotify,
    poser_streams_ytm,
    projet_de,
    regrouper_en_base,
    seconds_disques,
)
from src.utils.title_matching import normalize_title

logger = get_logger(__name__)


class DepotAlbums:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def album_de_la_fiche(self, track_id: int) -> tuple[str | None, int | None] | None:
        """`(album, album_override)` tels qu'écrits, None si la fiche manque —
        pour l'appelant qui vient de changer l'album repère et tient la fiche
        en mémoire (`revue_actions._sortir_du_disque`)."""
        with self.engine.connect() as conn:
            ligne = conn.execute(
                select(tracks.c.album, tracks.c.album_override).where(tracks.c.id == track_id)
            ).first()
        return (ligne[0], ligne[1]) if ligne is not None else None

    def clear_track_album(self, track_id: int) -> bool:
        """Détache un morceau de son album (édition MANUELLE : album_override=1
        empêche l'API de re-remplir le champ au prochain prefill). Par `_ecrire`
        (2026-10-29) : l'album entre dans le score de la recherche YouTube, donc
        dans le total YTM (`_videos_exclues`)."""
        try:
            stmt = (
                update(tracks)
                .where(tracks.c.id == track_id)
                .values(album=None, album_override=1, updated_at=datetime.now())
            )
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(stmt)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_album (track_id={track_id}): {e}")
            return False

    def oublier_pochettes(self, chemins) -> int:
        """Vide `cover_path` de TOUTES les lignes qui désignent un de ces fichiers
        (relatifs à IMAGES_DIR), lignes sœurs comprises : la colonne est
        partagée, une sœur qui le garderait le rendrait. `save_track` ne le peut
        pas (`COALESCE`). Sert au retrait des photos d'artiste que Genius sert à
        la place d'une pochette (2026-11-03). Renvoie le nombre de lignes."""
        chemins = sorted(set(chemins))
        if not chemins:
            return 0
        try:
            with self._ecrire() as conn:
                ids = [
                    r[0]
                    for r in conn.execute(
                        select(tracks.c.id).where(tracks.c.cover_path.in_(chemins))
                    )
                ]
                for track_id in ids:
                    self._toucher(conn, track_id)
                if ids:
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id.in_(ids))
                        .values(cover_path=None, updated_at=datetime.now())
                    )
            return len(ids)
        except SQLAlchemyError as e:
            logger.error(f"Erreur oublier_pochettes ({len(chemins)} fichiers): {e}")
            return 0

    def cas_de_projets(self, artist_id: int) -> list[dict]:
        """Les cas du panneau « même projet ? » (`projets_en_base.cas_de_projets`)."""
        with self.engine.connect() as conn:
            return cas_de_projets(conn, artist_id)

    def memoriser_meme_projet(self, artist_id: int, release_ids) -> BilanProjets:
        """Geste du panneau : ces éditions sont du même projet (décision gardée)."""
        with self.engine.begin() as conn:
            return memoriser_meme_projet(conn, artist_id, release_ids)

    def oublier_meme_projet(self, artist_id: int, release_ids) -> BilanProjets:
        """« ↩ Rétablir » du geste : les règles reprennent la main."""
        with self.engine.begin() as conn:
            return oublier_meme_projet(conn, artist_id, release_ids)

    def poser_second_disque(self, artist_id: int, release_id: int, oui: bool = True) -> bool:
        """Type une édition « second disque » du projet, ou l'oublie (décision
        gardée, `projets_en_base.poser_second_disque`)."""
        with self.engine.begin() as conn:
            change = poser_second_disque(conn, artist_id, release_id, oui)
            regrouper_en_base(conn, artist_id)  # la base du projet en dépend
            return change

    def projet_d_album(
        self, artist_id: int, titre: str, spotify_album_ids: str | None = None
    ) -> int | None:
        """Le projet qu'un album nommé par une source désigne (`projet_de`)."""
        with self.engine.connect() as conn:
            return projet_de(conn, artist_id, spotify_album_ids=spotify_album_ids, titre=titre)

    def albums_spotify_de_la_fiche(self, track_id: int) -> list[str]:
        """Les albums Spotify reliés aux disques de l'artiste qui portent cette fiche."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT DISTINCT p.spotify_album_ids FROM release_tracks rt "
                    "JOIN releases r ON r.id = rt.release_id AND r.scope = 'own' "
                    "JOIN projets p ON p.id = r.projet_id "
                    "WHERE rt.track_id = :t AND p.spotify_album_ids IS NOT NULL ORDER BY p.id"
                ),
                {"t": track_id},
            ).all()
        ids = (i.strip() for (liste,) in lignes for i in liste.split(","))
        return list(dict.fromkeys(i for i in ids if i))

    def compteurs_du_projet(self, projet_id: int) -> dict[int, dict]:
        """`{fiche: {streams, daily}}` des pistes des disques d'un projet qui ont un
        compteur Spotify en colonne (une fiche au compteur compté ailleurs n'en a pas)."""
        with self.engine.connect() as conn:
            return {
                r["id"]: {"streams": r["spotify_streams"], "daily": r["spotify_daily_streams"]}
                for r in conn.execute(
                    text(
                        "SELECT DISTINCT t.id, t.spotify_streams, t.spotify_daily_streams "
                        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                        "JOIN tracks t ON t.id = rt.track_id "
                        "WHERE r.projet_id = :p AND r.status = 'confirmed' "
                        "AND t.spotify_streams IS NOT NULL"
                    ),
                    {"p": projet_id},
                ).mappings()
            }

    @staticmethod
    def _artistes_des_parutions(conn, track_id: int) -> list[int]:
        """Les artistes dont une parution porte la fiche (projets à refaire)."""
        return [
            a
            for (a,) in conn.execute(
                text(
                    "SELECT DISTINCT r.artist_id FROM release_tracks rt "
                    "JOIN releases r ON r.id = rt.release_id WHERE rt.track_id = :t ORDER BY 1"
                ),
                {"t": track_id},
            )
        ]

    def artistes_qui_apparaissent_chez(self, artist_id: int) -> list[tuple[int, str]]:
        """Les AUTRES artistes de la base dont une édition d'apparition est créditée
        à cet artiste (les membres d'un groupe, `projets_en_base.reunies_par_l_hote`),
        ou qui séparent un disque que lui réunit (`reunies_par_identifiant`)."""
        from src.utils.cert_normalize import normalize_text

        with self.engine.connect() as conn:
            nom = conn.execute(
                text("SELECT name FROM artists WHERE id = :a"), {"a": artist_id}
            ).scalar()
            if not nom:
                return []
            cle = normalize_text(nom)
            divergents = {
                artiste
                for artiste, _, _ in disques_divergents(
                    conn.execute(
                        text(SQL_DISQUES_PARTAGES.format(filtre="hi.artist_id = :a")),
                        {"a": artist_id},
                    )
                )
            }
            return sorted(
                {
                    (aid, autre)
                    for aid, autre in conn.execute(text("SELECT id, name FROM artists"))
                    if aid in divergents
                }
                | {
                    (aid, membre)
                    for aid, membre, credit in conn.execute(
                        text(
                            "SELECT DISTINCT r.artist_id, a.name, r.credited_artist_name "
                            "FROM releases r JOIN artists a ON a.id = r.artist_id "
                            "WHERE r.scope = 'appearance' AND r.artist_id != :a "
                            "AND r.credited_artist_name IS NOT NULL"
                        ),
                        {"a": artist_id},
                    )
                    if credit and normalize_text(credit) == cle
                }
            )

    def regrouper_projets(self, artist_id: int) -> BilanProjets:
        """Réunit les éditions de l'artiste en projets (e67, `utils/projets_disques`).
        Idempotent ; appelé en fin des étapes qui écrivent des parutions
        (discographie, identité) et par les gestes qui en créent ou en
        suppriment. Écrivain par lots, hors `_ecrire` (aucune fiche touchée)."""
        with self.engine.begin() as conn:
            return regrouper_en_base(conn, artist_id)

    def upsert_album(
        self,
        artist_id: int,
        title: str,
        streams: int,
        daily_streams: int,
        spotify_album_ids: str = None,
        updated_at=None,
        source: str = "kworb",
        editions_json: str = None,
    ) -> bool:
        """Le total Spotify d'un album, posé sur son PROJET (e68) — celui que
        désignent ses ID d'album Spotify, sinon son titre (`projet_de`). Rend
        False si aucun projet n'est désigné : un total sans disque n'a pas de
        lecteur (la table `albums`, clé : le titre, est retirée en e69).

        `source` dit QUI a calculé le total, et les deux ne mesurent pas la même
        chose : Kworb ne somme que les morceaux DE L'ARTISTE, Spotify **toutes**
        les pistes du disque. D'où la seule règle d'arbitrage : **un total Kworb
        n'écrase jamais un total Spotify** ; les ID d'édition fusionnent
        toujours ; le total de chaque édition (`editions_json`) va sur
        l'édition (`projets_en_base.poser_streams_spotify`)."""
        try:
            with self.engine.begin() as conn:
                projet = projet_de(
                    conn, artist_id, spotify_album_ids=spotify_album_ids, titre=title
                )
                if projet is None:
                    logger.info(f"💿 « {title} » : aucun disque en base, total Spotify non posé")
                    return False
                poser_streams_spotify(
                    conn,
                    projet,
                    streams=streams,
                    daily_streams=daily_streams,
                    spotify_album_ids=spotify_album_ids,
                    updated_at=date_bind(updated_at or datetime.now()),
                    source=source,
                    editions_json=editions_json,
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur upsert_album (artist_id={artist_id}, title={title!r}): {e}")
            return False

    RECORD_TYPES = ("album", "ep", "single", "compile")

    def set_album_record_type(
        self,
        artist_id: int,
        title: str,
        record_type: str | None,
        *,
        source: str = "deezer",
        deezer_album_id: int | None = None,
    ) -> bool:
        """Pose la nature du disque (e26), SOURCÉE : `deezer` ou `manual`.

        Depuis e68 la nature vit sur l'ÉDITION (Deezer, par son ID d'album) et
        son verdict sur le PROJET (`projets_en_base`) ; un titre que ne porte
        aucune parution n'a nulle part où la ranger (rend False).

        **Une valeur `manual` n'est jamais écrasée par `deezer`** (même règle
        que Kworb face à Spotify) ; `record_type=None` avec `source="manual"`
        efface la saisie.

        Returns:
            True si quelque chose a été écrit.
        """
        if record_type is not None and record_type not in self.RECORD_TYPES:
            raise ValueError(f"record_type inconnu : {record_type!r}")
        if source not in ("deezer", "manual"):
            raise ValueError(f"source inconnue : {source!r}")
        title = (title or "").strip()
        if not title:
            return False
        try:
            with self.engine.begin() as conn:
                # (e68) Deezer décrit UNE édition : sa nature va sur les
                # parutions de cet ID, et leur projet se recalcule (une nature
                # `manual` du projet ne bouge pas) ; une saisie à la main va au
                # projet que désigne le titre.
                if source == "deezer" and deezer_album_id is not None:
                    return poser_nature_edition(conn, artist_id, deezer_album_id, record_type) > 0
                projet = projet_de(conn, artist_id, deezer_album_id=deezer_album_id, titre=title)
                if projet is None:
                    return False
                if source == "manual":
                    poser_nature_manuelle(conn, projet, record_type)
                    return True
                # Deezer sans ID d'album : la nature au projet du titre, sauf
                # saisie manuelle.
                return bool(
                    conn.execute(
                        text(
                            "UPDATE projets SET nature = :n, nature_source = 'deezer', "
                            "nature_maj = :q WHERE id = :p AND nature_source IS NOT 'manual' "
                            "AND nature IS NOT :n"
                        ),
                        {"n": record_type, "q": datetime.now(), "p": projet},
                    ).rowcount
                )
        except SQLAlchemyError as e:
            logger.error(f"Erreur set_album_record_type({artist_id}, {title!r}): {e}")
            return False

    def get_albums_for_artist(self, artist_id: int) -> list[dict[str, Any]]:
        """Les disques de l'artiste, lus dans les PROJETS (e68) : une ligne par
        TITRE d'édition (titre normalisé distinct) d'un projet qui a au moins
        une fiche, portant la nature et les streams du PROJET, l'ID Deezer de
        cette édition, `projet_id` et `projet_titre`. Les lecteurs qui
        cherchent un disque par son titre (vue Albums, Timeline du studio,
        identité, écarts Deezer, validation) le trouvent sous chacun de ses
        titres ; ceux qui AGISSENT par disque dédoublonnent par `projet_id`.
        Triés par streams Spotify décroissants.

        Le disque d'un autre artiste (apparition) n'y est que s'il porte des
        streams d'album ou une nature saisie. Un projet sans fiche (disque d'un
        homonyme dont les fiches ont été retirées) n'y est pas : l'oracle d'identité Deezer le compterait comme
        connu (WZRD, CFR, The Graduates : 43 lignes `albums`, 2026-11-13)."""
        try:
            # `text()` brut : les TIMESTAMP reviennent en chaînes verbatim
            # (piège E2), comme du temps de la table `albums`.
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT p.id AS projet_id, p.titre AS projet_titre, r.title, "
                            "r.deezer_album_id, r.release_date, r.id AS release_id, "
                            "p.spotify_streams, p.spotify_daily_streams, "
                            "p.spotify_streams_updated, p.spotify_streams_source, "
                            "p.spotify_album_ids, p.ytm_streams, p.nature, p.nature_source, "
                            "p.nature_maj FROM projets p JOIN releases r ON r.projet_id = p.id "
                            "WHERE p.artist_id = :aid AND EXISTS (SELECT 1 FROM release_tracks rt "
                            "WHERE rt.release_id = r.id) "
                            # Le disque d'un AUTRE (apparition) n'est un album de
                            # l'artiste que s'il porte ses streams d'album, comme
                            # du temps de `albums` (Kworb et YTM seuls y écrivaient).
                            "AND (r.scope = 'own' OR p.spotify_streams IS NOT NULL "
                            "OR p.ytm_streams IS NOT NULL OR p.nature_source = 'manual') "
                            "ORDER BY p.spotify_streams DESC, p.id, r.id = p.edition_reference_id "
                            "DESC, r.deezer_album_id IS NULL, r.id"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
                editions_spotify = self._totaux_spotify_par_edition(conn, artist_id)
            vus: set[tuple[int, str]] = set()
            albums_lus = []
            for row in rows:
                cle = (row["projet_id"], normalize_title(row["title"] or ""))
                if cle in vus:
                    continue
                vus.add(cle)
                albums_lus.append(
                    {
                        "title": row["title"],
                        "projet_id": row["projet_id"],
                        "projet_titre": row["projet_titre"],
                        "spotify_streams": row["spotify_streams"],
                        "spotify_daily_streams": row["spotify_daily_streams"],
                        "spotify_streams_updated": row["spotify_streams_updated"],
                        # Kworb ne somme que les morceaux de l'artiste, Spotify
                        # toutes les pistes : un total sans sa provenance ne se
                        # lit pas (2026-09-05).
                        "spotify_streams_source": row["spotify_streams_source"],
                        "spotify_editions_json": editions_spotify.get(row["projet_id"]),
                        # IDs d'édition : la passe Spotify atteint par eux une
                        # réédition que la page artiste ne liste pas.
                        "spotify_album_ids": row["spotify_album_ids"],
                        "ytm_streams": row["ytm_streams"],
                        # Nature du PROJET : `manual`, `deezer` ou `parution`.
                        "record_type": row["nature"],
                        "record_type_source": row["nature_source"],
                        "record_type_updated": row["nature_maj"],
                        "deezer_album_id": row["deezer_album_id"],
                    }
                )
            return albums_lus
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_albums_for_artist (artist_id={artist_id}): {e}")
            return []

    def projets_sans_album_spotify(self, artist_id: int) -> list[dict[str, Any]]:
        """Les projets de l'artiste SANS ID d'album Spotify dont une fiche a un
        ID Spotify principal (2026-11-23) : `projet_id`, `nature`, `titres` (ceux
        de ses éditions), `signatures` ((titre, crédit) de chaque édition, pour
        `participation.signe_son_disque`) et `pistes` (ID Spotify de ses fiches).
        La passe des albums Spotify les rattache à un album par l'une de leurs
        pistes : la page artiste ne cite que ~10 disques par rayon (mesuré : 25
        albums ou EP propres sur 41 jamais cités, donc jamais totalisés)."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT p.id AS projet_id, p.nature, r.title, "
                            "r.credited_artist_name, t.spotify_id "
                            "FROM projets p JOIN releases r ON r.projet_id = p.id "
                            "JOIN release_tracks rt ON rt.release_id = r.id "
                            "JOIN tracks t ON t.id = rt.track_id "
                            "WHERE p.artist_id = :aid "
                            "AND COALESCE(p.spotify_album_ids, '') = '' "
                            "AND t.spotify_id IS NOT NULL "
                            "ORDER BY p.id, r.id, rt.disc_number, rt.track_number, t.id"
                        ),
                        {"aid": artist_id},
                    )
                    .mappings()
                    .all()
                )
        except SQLAlchemyError as e:
            logger.error(f"Erreur projets_sans_album_spotify (artist_id={artist_id}): {e}")
            return []
        projets: dict[int, dict[str, Any]] = {}
        for row in rows:
            projet = projets.setdefault(
                row["projet_id"],
                {
                    "projet_id": row["projet_id"],
                    "nature": row["nature"],
                    "titres": [],
                    "signatures": [],
                    "pistes": [],
                },
            )
            if row["title"] and row["title"] not in projet["titres"]:
                projet["titres"].append(row["title"])
                projet["signatures"].append((row["title"], row["credited_artist_name"]))
            if row["spotify_id"] not in projet["pistes"]:
                projet["pistes"].append(row["spotify_id"])
        return list(projets.values())

    def get_projets_for_artist(self, artist_id: int) -> list[dict[str, Any]]:
        """Les PROJETS de l'artiste (e67/e68), chacun avec ses éditions — ce que
        lit la Timeline du studio (voie (b), décision utilisateur 2026-11-20 :
        « autant être cohérent partout ») : un disque et sa réédition sont un
        projet à deux éditions, au lieu d'une réédition devinée sur les dates.

        `[{projet_id, titre, scope, nature, nature_source, spotify_streams,
        spotify_streams_source, ytm_streams, edition_reference_id,
        track_ids: [...], editions: [{release_id, titre, date, type,
        track_ids, places}], certifications: [...]}]` (`track_ids` d'une édition dans
        l'ordre du disque — disque, place —, `places` leurs numéros, None
        quand la parution n'en donne pas, ceux du projet dans l'ordre de la
        première édition qui les porte ; `certifications` : e72, les
        certifs d'album du disque au format `album_certifications`), éditions de la plus ancienne à la plus récente, `type` =
        « base » (l'édition de référence), « second_disque » (décidé à la main)
        ou « bonus » ; seuls les projets qui ont au moins une fiche."""
        try:
            with self.engine.connect() as conn:
                projets = {
                    r["id"]: {
                        "projet_id": r["id"],
                        "titre": r["titre"],
                        "scope": None,
                        "nature": r["nature"],
                        "nature_source": r["nature_source"],
                        "spotify_streams": r["spotify_streams"],
                        "spotify_streams_source": r["spotify_streams_source"],
                        "ytm_streams": r["ytm_streams"],
                        "edition_reference_id": r["edition_reference_id"],
                        "track_ids": [],
                        "editions": [],
                    }
                    for r in conn.execute(
                        text(
                            "SELECT id, titre, nature, nature_source, spotify_streams, "
                            "spotify_streams_source, ytm_streams, edition_reference_id "
                            "FROM projets WHERE artist_id = :a ORDER BY id"
                        ),
                        {"a": artist_id},
                    ).mappings()
                }
                editions: dict[int, dict[str, Any]] = {}
                seconds = seconds_disques(conn, artist_id)
                for r in conn.execute(
                    text(
                        "SELECT r.id, r.projet_id, r.title, r.release_date, r.scope, rt.track_id, "
                        "rt.track_number "
                        "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
                        "WHERE r.artist_id = :a AND r.projet_id IS NOT NULL "
                        # Les pistes d'une édition dans l'ORDRE DU DISQUE (disque,
                        # place) : le studio n'a pas d'autre tracklist quand les
                        # fiches n'ont pas de numéro (2026-12-09, B.B. Jacques).
                        "ORDER BY r.release_date IS NULL, r.release_date, r.id, "
                        "rt.disc_number IS NULL, rt.disc_number, "
                        "rt.track_number IS NULL, rt.track_number, rt.track_id"
                    ),
                    {"a": artist_id},
                ).mappings():
                    projet = projets.get(r["projet_id"])
                    if projet is None:
                        continue
                    projet["scope"] = r["scope"]
                    ed = editions.get(r["id"])
                    if ed is None:
                        ed = editions[r["id"]] = {
                            "release_id": r["id"],
                            "titre": r["title"],
                            "date": str(r["release_date"])[:10] if r["release_date"] else None,
                            "type": (
                                "base"
                                if r["id"] == projet["edition_reference_id"]
                                else "second_disque" if r["id"] in seconds else "bonus"
                            ),
                            "track_ids": [],
                            "places": [],
                        }
                        projet["editions"].append(ed)
                    ed["track_ids"].append(r["track_id"])
                    ed["places"].append(r["track_number"])
                    if r["track_id"] not in projet["track_ids"]:
                        projet["track_ids"].append(r["track_id"])
                # (e72) Les certifs d'album du disque, au format colonne.
                from src.utils.certifs_projets import certifs_du_projet

                certifs = certifs_du_projet(conn, projets)
                for pid, projet in projets.items():
                    projet["certifications"] = certifs.get(pid, [])
            return [p for p in projets.values() if p["track_ids"]]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_projets_for_artist({artist_id}): {e}")
            return []

    @staticmethod
    def _totaux_spotify_par_edition(conn, artist_id: int) -> dict[int, str]:
        """`{projet_id: JSON {ID d'album Spotify: total}}` des éditions qui ont le
        leur — la forme de l'ancienne `albums.spotify_editions_json`."""
        par_projet: dict[int, dict[str, int]] = {}
        for pid, ext, total in conn.execute(
            text(
                "SELECT r.projet_id, ri.external_id, r.spotify_streams FROM releases r "
                "JOIN release_identifiers ri ON ri.release_id = r.id AND ri.source = 'spotify_web' "
                "WHERE r.artist_id = :a AND r.projet_id IS NOT NULL "
                "AND r.spotify_streams IS NOT NULL"
            ),
            {"a": artist_id},
        ):
            par_projet.setdefault(pid, {})[ext] = total
        return {pid: json.dumps(d, sort_keys=True) for pid, d in par_projet.items()}

    def renommer_album(self, artist_id: int, ancien: str, nouveau: str) -> tuple[int, int]:
        """Renomme un disque partout où son TITRE est stocké, pour un artiste.

        Deux magasins portent ce titre en clair — `tracks.album` (l'album
        REPÈRE) et `releases.title` (le catalogue des parutions) — et les
        laisser diverger ferait deux disques là où il y en a un (le titre du
        projet suit son édition de référence au prochain regroupement). Rend (morceaux, parutions) touchés.

        `album_override` n'est PAS posé : ce n'est pas une saisie humaine mais
        le nettoyage d'une convention de Genius, et le marquer en manuel
        empêcherait toute correction ultérieure par la source.

        Par `_ecrire` (2026-10-29) : l'album entre dans le total YTM (score de
        la recherche, `_videos_exclues`) — les morceaux du disque (quelques
        dizaines au plus) sont recalculés.
        """
        if not ancien or not nouveau or ancien == nouveau:
            return 0, 0
        try:
            with self._ecrire() as conn:
                self._toucher(
                    conn,
                    *(
                        r[0]
                        for r in conn.execute(
                            text(
                                "SELECT id FROM tracks WHERE artist_id = :aid AND album = :ancien"
                            ),
                            {"aid": artist_id, "ancien": ancien},
                        )
                    ),
                )
                morceaux = conn.execute(
                    text(
                        "UPDATE tracks SET album = :nouveau, updated_at = :now "
                        "WHERE artist_id = :aid AND album = :ancien"
                    ),
                    {"nouveau": nouveau, "ancien": ancien, "aid": artist_id, "now": datetime.now()},
                ).rowcount
                parutions = conn.execute(
                    text(
                        "UPDATE releases SET title = :nouveau, updated_at = :now "
                        "WHERE artist_id = :aid AND title = :ancien"
                    ),
                    {"nouveau": nouveau, "ancien": ancien, "aid": artist_id, "now": datetime.now()},
                ).rowcount
            logger.info(f"💿 Album renommé : {ancien!r} → {nouveau!r} ({morceaux} morceau(x))")
            return int(morceaux or 0), int(parutions or 0)
        except SQLAlchemyError as e:
            logger.error(f"Erreur renommer_album({ancien!r} → {nouveau!r}): {e}")
            return 0, 0

    def update_album_ytm_streams(
        self, artist_id: int, title: str, streams: int, updated_at=None
    ) -> bool:
        """Le total YouTube Music d'un album, posé sur l'édition que nomme le
        titre et sur son PROJET (e68, `poser_streams_ytm`). False sans disque.
        `updated_at` : la date de la lecture, pour un recalcul hors ligne."""
        try:
            with self.engine.begin() as conn:
                projet = projet_de(conn, artist_id, titre=title)
                if projet is None:
                    return False
                poser_streams_ytm(conn, projet, streams, updated_at, titre=title)
            return True
        except SQLAlchemyError as e:
            logger.error(
                f"Erreur update_album_ytm_streams (artist_id={artist_id}, title={title!r}): {e}"
            )
            return False
