"""Persistance du panneau « À trancher » (e38, 2026-09-27).

Deux magasins, deux notions :
- les VERDICTS de l'utilisateur (« c'est normal ») — un cas tranché n'est plus
  reproposé tant que ses preuves ne changent pas (la clé du cas porte leur
  empreinte) ;
- les SIGNALEMENTS des runs (oracles réseau : Kworb, Deezer, Spotify), que
  chaque run REMPLACE pour l'artiste traité — il connaît la vérité du moment ;
- le JOURNAL des corrections automatiques (e39) : ce que les détecteurs
  FORMELS ont corrigé seuls, avec de quoi le défaire.

Requiert `self.engine` (moteur SQLAlchemy Core), comme les autres repositories.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import delete, insert, select, text, update

from src.persistence.schema import (
    revue_corrections,
    revue_signalements,
    revue_verdicts,
    tracks,
)

VERDICT_NORMAL = "normal"
#: « Aucune donnée ne tranche » (décision utilisateur 2026-10-31) : le cas quitte
#: le panneau et le critère, mais l'audit le garde parmi les indécidables.
VERDICT_INDECIDABLE = "indecidable"


class RevueRepository:
    def decisions_humaines_par_fiche(self, artist_id: int) -> dict:
        """`{track_id: Decision}` : la décision HUMAINE la plus récente de chaque
        fiche de l'artiste (ou d'une ligne sœur) — le ⚖️ du panneau
        (`historique.marques_par_fiche`, 2026-10-31)."""
        from src.services.historique import marques_par_fiche

        with self.engine.connect() as conn:
            return marques_par_fiche(conn, artist_id)

    def verdicts_revue(self, artist_id: int) -> dict[tuple[str, str], dict]:
        """`{(détecteur, clé): {verdict, note, morceau, motif, decided_at}}`.

        Avec ceux des LIGNES SŒURS : la clé d'un cas sur une fiche à page
        Genius est « g<page>|<empreinte des preuves> », la même pour chaque
        artiste crédité ; un verdict y vaut pour tout l'enregistrement, sauf
        les certifs, jugées par ligne (2026-11-01 : « Freestyle France -
        Belgique », tranché chez Isha, revenait chez JeanJass)."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(revue_verdicts).where(revue_verdicts.c.artist_id == artist_id)
            ).mappings()
            verdicts = {(r["detecteur"], r["cle"]): dict(r) for r in rows}
            pages = {
                f"g{g}"
                for (g,) in conn.execute(
                    select(tracks.c.genius_id).where(
                        (tracks.c.artist_id == artist_id) & tracks.c.genius_id.is_not(None)
                    )
                )
            }
            if not pages:
                return verdicts
            soeurs = conn.execute(
                select(revue_verdicts).where(
                    (revue_verdicts.c.artist_id != artist_id)
                    & revue_verdicts.c.cle.like("g%")
                    & revue_verdicts.c.detecteur.not_like("certif%")
                )
            ).mappings()
            for r in soeurs:
                cle = (r["detecteur"], r["cle"])
                if cle not in verdicts and r["cle"].partition("|")[0] in pages:
                    verdicts[cle] = dict(r)
            return verdicts

    def trancher_cas(
        self,
        artist_id: int,
        detecteur: str,
        cle: str,
        *,
        verdict: str = VERDICT_NORMAL,
        morceau: str | None = None,
        motif: str | None = None,
        note: str | None = None,
    ) -> None:
        """Mémorise un verdict (le remplace s'il existait)."""
        with self.engine.begin() as conn:
            conn.execute(
                delete(revue_verdicts).where(
                    (revue_verdicts.c.artist_id == artist_id)
                    & (revue_verdicts.c.detecteur == detecteur)
                    & (revue_verdicts.c.cle == cle)
                )
            )
            conn.execute(
                insert(revue_verdicts).values(
                    artist_id=artist_id,
                    detecteur=detecteur,
                    cle=cle,
                    verdict=verdict,
                    morceau=morceau,
                    motif=motif,
                    note=note,
                    decided_at=datetime.now(),
                )
            )

    def annuler_verdict(self, artist_id: int, detecteur: str, cle: str) -> bool:
        """Retire un verdict : le cas redevient à trancher — chez les lignes
        sœurs aussi, dont le verdict vaut pour la fiche (`verdicts_revue`)."""
        condition = (revue_verdicts.c.detecteur == detecteur) & (revue_verdicts.c.cle == cle)
        if not (cle.startswith("g") and not detecteur.startswith("certif")):
            condition &= revue_verdicts.c.artist_id == artist_id
        with self.engine.begin() as conn:
            return conn.execute(delete(revue_verdicts).where(condition)).rowcount > 0

    def remplacer_signalements(self, artist_id: int, detecteur: str, cas) -> int:
        """Remplace TOUS les signalements d'un détecteur de run pour l'artiste
        (le run vient de tout revoir). `cas` : objets portant `cle`,
        `track_id`, `morceau`, `motif`, `preuves`, `impact`. Rend le nombre écrit."""
        maintenant = datetime.now()
        lignes = {}
        for c in cas:
            lignes[c.cle] = {
                "artist_id": artist_id,
                "detecteur": detecteur,
                "cle": c.cle,
                "track_id": c.track_id,
                "morceau": c.morceau,
                "motif": c.motif,
                "preuves": json.dumps(c.preuves, ensure_ascii=False, default=str),
                "impact": c.impact,
                "seen_at": maintenant,
            }
        with self.engine.begin() as conn:
            conn.execute(
                delete(revue_signalements).where(
                    (revue_signalements.c.artist_id == artist_id)
                    & (revue_signalements.c.detecteur == detecteur)
                )
            )
            if lignes:
                conn.execute(insert(revue_signalements), list(lignes.values()))
        return len(lignes)

    def ajouter_signalement(
        self,
        artist_id: int,
        detecteur: str,
        cle: str,
        *,
        track_id: int | None,
        morceau: str | None,
        motif: str | None,
        preuves: dict,
        impact: int = 0,
    ) -> None:
        """Remet UN signalement (un cas rouvert), sans toucher aux autres du
        détecteur ; le remplace s'il existait."""
        with self.engine.begin() as conn:
            conn.execute(
                delete(revue_signalements).where(
                    (revue_signalements.c.artist_id == artist_id)
                    & (revue_signalements.c.detecteur == detecteur)
                    & (revue_signalements.c.cle == cle)
                )
            )
            conn.execute(
                insert(revue_signalements).values(
                    artist_id=artist_id,
                    detecteur=detecteur,
                    cle=cle,
                    track_id=track_id,
                    morceau=morceau,
                    motif=motif,
                    preuves=json.dumps(preuves, ensure_ascii=False, default=str),
                    impact=impact,
                    seen_at=datetime.now(),
                )
            )

    def signalements_revue(self, artist_id: int) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(revue_signalements).where(revue_signalements.c.artist_id == artist_id)
            ).mappings()
            sortie = []
            for r in rows:
                d = dict(r)
                try:
                    d["preuves"] = json.loads(d["preuves"] or "{}")
                except json.JSONDecodeError:
                    d["preuves"] = {}
                sortie.append(d)
            return sortie

    def retirer_signalement(self, artist_id: int, detecteur: str, cle: str) -> bool:
        """Un signalement TRAITÉ par une action du panneau quitte la liste sans
        attendre le prochain passage du run."""
        with self.engine.begin() as conn:
            return (
                conn.execute(
                    delete(revue_signalements).where(
                        (revue_signalements.c.artist_id == artist_id)
                        & (revue_signalements.c.detecteur == detecteur)
                        & (revue_signalements.c.cle == cle)
                    )
                ).rowcount
                > 0
            )

    # ── Journal des corrections automatiques (e39) ──────────────────────────

    def journaliser_correction(
        self,
        artist_id: int,
        cas,
        action: str,
        compte_rendu: str,
        annulation: dict,
    ) -> int:
        """Consigne une correction faite SANS l'utilisateur. Rend son id.

        Un cas sans fiche y range ses PREUVES (`preuves_de_la_correction`) : sa
        clé n'en garde plus que l'empreinte (e75)."""
        if cas.cle.startswith("artiste|") and cas.preuves:
            annulation = {**annulation, "preuves": cas.preuves}
        with self.engine.begin() as conn:
            return conn.execute(
                insert(revue_corrections).values(
                    artist_id=artist_id,
                    detecteur=cas.detecteur,
                    cle=cas.cle,
                    track_id=cas.track_id,
                    morceau=cas.morceau,
                    motif=cas.motif,
                    action=action,
                    compte_rendu=compte_rendu,
                    annulation=json.dumps(annulation, ensure_ascii=False, default=str),
                    applied_at=datetime.now(),
                )
            ).inserted_primary_key[0]

    def videos_mortes_constatees(self) -> dict[int, set[str]]:
        """`{track_id: {video_id}}` que YouTube a répondu ne pas avoir, dans le délai."""
        from src.services.videos_mortes import constats_frais

        return constats_frais(self.engine)

    def pages_genius_supprimees(self) -> set[int]:
        """Les fiches dont la page Genius est constatée supprimée dans le délai
        des absences (`services.pages_supprimees`, 2026-11-23)."""
        from datetime import datetime, timedelta

        from src.config import settings
        from src.observability.repository import SourceUsageRepository
        from src.services.runtime import ABSENCE_PAGE_GENIUS

        depuis = datetime.now() - timedelta(days=settings.delai_absence_jours)
        repo = SourceUsageRepository(self.engine)
        return set(repo.absences_recentes([ABSENCE_PAGE_GENIUS], depuis))

    def pages_candidates(self) -> dict[int, set[str]]:
        """`{fiche: {suite de clé}}` : les pages Genius qui remplacent peut-être
        sa page supprimée (`pages_supprimees.Candidate`), dans le délai."""
        from datetime import datetime, timedelta

        from src.config import settings
        from src.observability.repository import PREFIXE_PAGE_CANDIDATE, SourceUsageRepository

        depuis = datetime.now() - timedelta(days=settings.delai_absence_jours)
        return SourceUsageRepository(self.engine).suites_de_cle(PREFIXE_PAGE_CANDIDATE, depuis)

    def durees_de_la_page(self, genius_id: int) -> list[int]:
        """Les durées des fiches, tous artistes, qui portent cette page Genius."""
        from sqlalchemy import text

        with self.engine.connect() as conn:
            lignes = conn.execute(
                text("SELECT duration FROM tracks WHERE genius_id = :g AND duration > 0"),
                {"g": genius_id},
            )
            return [int(r[0]) for r in lignes]

    def fusions_a_decider(self, ids_fiches) -> dict[int, dict]:
        """`{fiche: {"autre", "paroles", "ecart"}}` : les paires de ces fiches que
        les données disent le même enregistrement sous deux pages (lecture seule,
        `meme_enregistrement.fusions_a_decider`)."""
        from src.utils.meme_enregistrement import fusions_a_decider

        return fusions_a_decider(self.db_path, ids_fiches)

    def paroles_d_autres_artistes(self, artist_id: int, textes: dict) -> dict[int, list]:
        """`{fiche: [candidate]}` : les fiches d'autres artistes dont les paroles
        Genius contiennent un fragment de ces textes de repli (lecture seule,
        `paroles_entre_artistes.candidates`, règle 4 du 2026-11-22)."""
        from src.utils.paroles_entre_artistes import candidates

        return candidates(self.db_path, artist_id, textes)

    def hors_du_disque_a_decider(self, ids_fiches) -> dict[int, dict]:
        """`{fiche: {"release_id", "parution", "album_deezer", …}}` : les fiches
        rangées sur un disque dont la liste Deezer ne les contient pas, leur
        piste Deezer sur un autre disque (lecture seule,
        `appartenance_disque.a_decider`)."""
        from src.utils.appartenance_disque import a_decider

        return a_decider(self.db_path, ids_fiches)

    def non_music_sortis(self, fiches) -> set[int]:
        """Les pages « Non-Music » sans identifiant que la liste Deezer de leur
        album contient (lecture seule, `sortie_officielle`)."""
        from src.utils.sortie_officielle import sorties_par_leur_disque

        with self.engine.connect() as conn:
            return sorties_par_leur_disque(conn, fiches)

    def dernier_id_de_fiche(self) -> int:
        """Le plus grand `tracks.id` : lu AVANT une action, il dit ensuite
        quelles fiches elle a créées (`fiches_nees_apres`)."""
        with self.engine.connect() as conn:
            return int(conn.execute(text("SELECT COALESCE(MAX(id), 0) FROM tracks")).scalar())

    def fiches_nees_apres(self, artist_id: int, dernier_id: int) -> list[dict]:
        """`[{"id", "deezer_id", "genius_id"}]` des fiches de l'artiste créées
        depuis `dernier_id_de_fiche`."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT id, deezer_id, genius_id FROM tracks "
                    "WHERE artist_id = :a AND id > :d ORDER BY id"
                ),
                {"a": artist_id, "d": dernier_id},
            ).mappings()
            return [dict(r) for r in lignes]

    def corrections_revue(self, artist_id: int, *, retablies: bool = False) -> list[dict]:
        """Le journal de l'artiste, le plus récent d'abord (sans les corrections
        déjà défaites, sauf `retablies=True`)."""
        requete = select(revue_corrections).where(revue_corrections.c.artist_id == artist_id)
        if not retablies:
            requete = requete.where(revue_corrections.c.retablie_at.is_(None))
        with self.engine.connect() as conn:
            sortie = []
            for r in conn.execute(requete.order_by(revue_corrections.c.id.desc())).mappings():
                d = dict(r)
                try:
                    d["annulation"] = json.loads(d["annulation"] or "{}")
                except json.JSONDecodeError:
                    d["annulation"] = {}
                sortie.append(d)
            return sortie

    def marquer_correction_rouverte(self, correction_id: int) -> bool:
        """La correction ne vaut plus parce que sa RÈGLE a changé (pas un
        « ↩ Rétablir » humain) : défaite, son action préfixée `rouverte:` —
        hors des cas rendus à l'humain (`revue_auto._rendus_a_l_humain`)."""
        with self.engine.begin() as conn:
            ligne = conn.execute(
                select(revue_corrections.c.action).where(revue_corrections.c.id == correction_id)
            ).first()
            if ligne is None:
                return False
            conn.execute(
                update(revue_corrections)
                .where(revue_corrections.c.id == correction_id)
                .values(retablie_at=datetime.now(), action=f"rouverte:{ligne.action}")
            )
            return True

    def marquer_correction_retablie(self, correction_id: int) -> bool:
        with self.engine.begin() as conn:
            return (
                conn.execute(
                    update(revue_corrections)
                    .where(revue_corrections.c.id == correction_id)
                    .values(retablie_at=datetime.now())
                ).rowcount
                > 0
            )
