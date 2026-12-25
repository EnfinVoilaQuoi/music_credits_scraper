"""Matcher de certifications UNIFIÉ (multi-pays).

Une seule logique de raccordement morceau/album ↔ certification, partagée par
toutes les sources (SNEP 🇫🇷, BRMA 🇧🇪, RIAA 🇺🇸 à venir), au lieu d'un manager
par pays. On AGRÈGE les sources dans un magasin normalisé en mémoire, puis on
applique les **stratégies de matching éprouvées de la SNEP** (exact → featuring
→ préfixe tronqué) — en réutilisant son `normalize_text` pour garantir une
normalisation identique (zéro régression SNEP, vérifié par test comparatif).

Les résultats sont tagués par pays (`country`/`body`/`flag`) → l'affichage peut
grouper par territoire.

RIAA-ready : ajouter une source = une méthode `_load_riaa()` qui pousse des
lignes au même format ; le matcher ne change pas.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from src.config import DATA_PATH
from src.utils.cert_normalize import (
    ORGANISMES,
    PROGRAMME_LATIN,
    RANG_PALIERS,
    date_riaa,
    palier_effectif,
    programme_riaa,
    riaa_level,
)
from src.utils.cert_normalize import normalize_text as _normalize_text
from src.utils.cert_titres import place_grecque
from src.utils.logger import get_logger
from src.utils.title_matching import either_contains_as_words, normalize_name

logger = get_logger(__name__)

_FEAT_RE = re.compile(r"^(.+?)\s+(?:FEAT\.?|FT\.?|FEATURING)\s+(.+)$", re.IGNORECASE)


def _contient_en_mots(colonne: pd.Series, aiguille: str) -> pd.Series:
    """Équivalent VECTORISÉ de `title_matching.contains_as_words` sur une colonne
    `*_clean` : l'aiguille doit y figurer comme MOT (ou suite de mots) entier.

    Remplace `str.contains(..., regex=False)` — la sous-chaîne nue, mesurée sur
    la base réelle le 2026-09-06, rattachait 21 certifications à tort sur 448
    (« SCH » ⊂ « HAMLI-SCH » et « High **Sch**ool Musical », « RAC » ⊂
    « SOUNDT-RAC-K », « V » ⊂ « J-V-LIVS », « N » ⊂ « S'E-N ALLER »). Six d'entre
    elles venaient d'un artiste étranger, les autres du bon artiste mais du
    mauvais disque.

    Les valeurs `*_clean` sortent de `cert_normalize.normalize_text` : majuscules,
    sans accents, ponctuation retirée sauf apostrophe et trait d'union, symboles
    translittérés (« $ » → « S »). L'apostrophe peut donc les terminer
    (« RIDIN' ») : l'ancrage se fait par regards arrière/avant, pas par `\\b`.

    Deux passes, pour le coût : la sous-chaîne est une condition NÉCESSAIRE de
    l'inclusion en mots entiers, et sa recherche littérale est bien plus rapide
    qu'un balayage regex. On la garde donc en pré-filtre et on n'ancre que les
    survivants — sur les 61 000 lignes du magasin, la version tout-regex faisait
    passer un rattachement de quelques millisecondes à plusieurs secondes.
    """
    if not aiguille:
        return pd.Series(False, index=colonne.index)
    grossier = colonne.str.contains(aiguille, regex=False, na=False)
    if not grossier.any():
        return grossier
    # `(?<!\w)…(?!\w)` et non `\b…\b` : `normalize_text` GARDE l'apostrophe, et
    # `\b` ne s'ancre pas après elle — « RIDIN' » ne se contenait pas lui-même
    # (2026-10-12 : seule la branche exacte rattachait le Diamant de Booba
    # « Ridin’ »).
    ancre = colonne[grossier].str.contains(
        r"(?<!\w)" + re.escape(aiguille) + r"(?!\w)", regex=True, na=False
    )
    return grossier & ancre.reindex(colonne.index, fill_value=False)


# Catégorie unifiée
_CAT_MAP = {
    "singles": "single",
    "single": "single",
    "albums": "album",
    "album": "album",
    "vidéos": "video",
    "videos": "video",
    "vidéo": "video",
    "video": "video",
    # RIAA : un EP. Rangé à part, il n'allait à aucun projet (Q8, 2026-12-25).
    "shortformalbum": "album",
    "short form album": "album",
    # BPI : le site écrit « Music DVDs » (au pluriel) pour ce que les trois
    # autres sources appellent une vidéo.
    "music dvds": "video",
    "music dvd": "video",
}


# Priorité d'affichage (plus petit = plus haut). Les multi-platine BE sont
# classés juste au-dessus de Platine selon le multiplicateur.
#: Ré-export : le rang des paliers vit dans `cert_normalize`, avec les autres
#: référentiels. `cert_artist` allait le chercher ICI, sous son nom PRIVÉ — la
#: façon la plus discrète de créer une dépendance qu'aucun outil ne signale.
#: Nom local conservé pour les appelants et les tests.
_RANK = RANG_PALIERS


def _norm_cat(cat: str) -> str:
    return _CAT_MAP.get((cat or "").strip().lower(), (cat or "").strip().lower())


def _to_iso_date(s: str) -> str:
    """« October 17, 2017 » → « 2017-10-17 », la valeur telle quelle si illisible.

    Ré-export : le lecteur de dates RIAA vit dans `cert_normalize`. Il en
    existait TROIS copies, qui divergeaient sur ce seul point — que faire d'une
    date illisible — sans que rien ne dise laquelle avait raison. C'est
    désormais un paramètre nommé, décidé au site d'appel.
    """
    return date_riaa(s, verbatim=True)


#: Ré-export : la normalisation des niveaux RIAA vit dans `cert_normalize`
#: (elle était dupliquée à l'octet près avec `update_riaa`). Nom local conservé
#: pour les appelants et les tests.
_riaa_level = riaa_level


def trier_certs(certs: list[dict]) -> list[dict]:
    """PUR. Les certifications dans l'ordre du matcher (`CertMatcher._cle_de_tri`)."""
    return sorted(certs, key=CertMatcher.__new__(CertMatcher)._cle_de_tri)


class CertMatcher:
    """Magasin unifié + raccordement morceau/album ↔ certifs, multi-pays."""

    def __init__(self):
        # Normalisation partagée (parité entre sources garantie par cert_normalize)
        # mémoïsée : 231 500 appels au chargement, pour bien moins de textes distincts.
        self._norm = lru_cache(maxsize=None)(_normalize_text)
        #: Un CSV présent mais illisible : à relire, même inchangé.
        self.lecture_ratee = False
        self.df = self._load_all()
        # Sous-ensembles par artiste (cf. `_sous_ensemble_artiste`).
        self._cache_artiste: dict[str, pd.DataFrame] = {}
        logger.info(
            f"✅ CertMatcher : {len(self.df)} certifs unifiées "
            f"({self.df['body'].value_counts().to_dict() if not self.df.empty else {}})"
        )

    def _norm_credit(self, credit: str) -> str:
        """Le crédit d'un organisme (ou le nom cherché), « / » lu comme une
        séparation : `normalize_text` l'ôte, et « RIHANNA/KANYE WEST/MCCARTNEY »
        devenait un seul mot où « KANYE WEST » ne se trouvait plus — 149 certifs BPI
        manquaient sur 90 fiches, l'audit cherchant par la même clé (Q1,
        2026-12-25). `normalize_text` ne change pas : elle fait la clé
        d'accumulation des corpus nettoyés."""
        return " / ".join(n for p in (credit or "").split("/") if (n := self._norm(p)))

    # ------------------------------------------------------------------ chargement
    def _load_all(self) -> pd.DataFrame:
        rows: list[dict] = []
        rows += self._load_snep()
        rows += self._load_brma()
        rows += self._load_riaa()
        rows += self._load_bpi()
        if not rows:
            return pd.DataFrame(
                columns=[
                    "artist_clean",
                    "title_clean",
                    "cat",
                    "level",
                    "date",
                    "country",
                    "body",
                    "flag",
                    "artist_name",
                    "title",
                    "release_date",
                    "publisher",
                    "detail_url",
                ]
            )
        df = pd.DataFrame(rows)
        df["title_len"] = df["title_clean"].str.len()
        return df

    def _load_snep(self) -> list[dict]:
        # CSV canonique (brut→clean via snep_build) — lu en direct comme BRMA/RIAA,
        # normalisation à la volée (parité assurée par cert_normalize).
        csv = Path(DATA_PATH) / "certifications" / "snep" / "certif_snep.csv"
        if not csv.exists():
            return []
        try:
            df = pd.read_csv(csv, encoding="utf-8-sig", dtype=str).fillna("")
        except (OSError, ValueError) as e:  # pandas : ParserError herite de ValueError
            logger.error(f"CertMatcher: chargement SNEP impossible : {e}")
            self.lecture_ratee = True
            return []
        rows = []
        for r in df.to_dict("records"):
            artist = str(r.get("artist", "")).strip()
            title = str(r.get("title", "")).strip()
            rows.append(
                {
                    "artist_clean": self._norm_credit(artist),
                    "title_clean": self._norm(title),
                    "cat": _norm_cat(r.get("category", "")),
                    "level": str(r.get("certification", "")).strip(),
                    "date": str(r.get("certification_date", "")).strip()[:10],
                    "country": ORGANISMES["SNEP"][0],
                    "body": "SNEP",
                    "flag": ORGANISMES["SNEP"][1],
                    "artist_name": artist,
                    "title": title,
                    "release_date": str(r.get("release_date", "")).strip()[:10],
                    "publisher": str(r.get("publisher", "")).strip(),
                    "detail_url": "",
                }
            )
        return rows

    def _load_brma(self) -> list[dict]:
        csv = Path(DATA_PATH) / "certifications" / "brma" / "certif_brma.csv"
        if not csv.exists():
            return []
        try:
            df = pd.read_csv(csv, encoding="utf-8-sig", dtype=str).fillna("")
        except (OSError, ValueError) as e:  # pandas : ParserError herite de ValueError
            logger.error(f"CertMatcher: chargement BRMA impossible : {e}")
            self.lecture_ratee = True
            return []
        rows = []
        for r in df.to_dict("records"):
            artist = str(r.get("artist", "")).strip()
            title = str(r.get("title", "")).strip()
            rows.append(
                {
                    "artist_clean": self._norm_credit(artist),
                    "title_clean": self._norm(title),
                    "cat": _norm_cat(r.get("category", "")),
                    "level": str(r.get("certification_level", "")).strip(),
                    "date": str(r.get("certification_date", "")).strip()[:10],
                    "country": ORGANISMES["BRMA"][0],
                    "body": "BRMA",
                    "flag": ORGANISMES["BRMA"][1],
                    "artist_name": artist,
                    "title": title,
                    "release_date": "",
                    "publisher": "",
                    "detail_url": str(r.get("detail_url", "")).strip(),
                }
            )
        return rows

    def _load_bpi(self) -> list[dict]:
        """Charge les certifs BPI (UK) — « BRIT Certified ».

        Schéma minuscule (`certif_bpi.csv`), le plus riche des quatre : il porte
        la date de sortie, le label, l'URL de détail ET l'identité stable de la
        ligne côté source. Seules les colonnes utiles au magasin sont reprises —
        les ids servent à la dédup de l'updater, pas au rapprochement.
        """
        csv = Path(DATA_PATH) / "certifications" / "bpi" / "certif_bpi.csv"
        if not csv.exists():
            return []
        try:
            df = pd.read_csv(csv, encoding="utf-8-sig", dtype=str).fillna("")
        except (OSError, ValueError) as e:  # pandas : ParserError herite de ValueError
            logger.error(f"CertMatcher: chargement BPI impossible : {e}")
            self.lecture_ratee = True
            return []
        rows = []
        for r in df.to_dict("records"):
            artist = str(r.get("artist", "")).strip()
            title = str(r.get("title", "")).strip()
            rows.append(
                {
                    "artist_clean": self._norm_credit(artist),
                    "title_clean": self._norm(title),
                    "cat": _norm_cat(r.get("category", "")),
                    "level": str(r.get("certification_level", "")).strip(),
                    "date": str(r.get("certification_date", "")).strip()[:10],
                    "country": ORGANISMES["BPI"][0],
                    "body": "BPI",
                    "flag": ORGANISMES["BPI"][1],
                    "artist_name": artist,
                    "title": title,
                    "release_date": str(r.get("release_date", "")).strip()[:10],
                    "publisher": str(r.get("label", "")).strip(),
                    "detail_url": str(r.get("detail_url", "")).strip(),
                }
            )
        return rows

    def _load_riaa(self) -> list[dict]:
        """Charge les certifs RIAA (US). Fichier historique : certif_riaa.csv.

        Schéma toléré (insensible à la casse) : Artist, Title, Certification_Date
        (« October 17, 2017 »), Format_Type (SINGLE/ALBUM), Certification_Type
        (« 4x Multi-Platinum »), Label. Compatible aussi avec un futur schéma
        minuscule (award_level, format).
        """
        csv = Path(DATA_PATH) / "certifications" / "riaa" / "certif_riaa.csv"
        if not csv.exists():
            return []
        try:
            df = pd.read_csv(csv, encoding="utf-8-sig", dtype=str).fillna("")
        except (OSError, ValueError) as e:  # pandas : ParserError herite de ValueError
            logger.error(f"CertMatcher: chargement RIAA impossible : {e}")
            self.lecture_ratee = True
            return []

        cmap = {c.lower(): c for c in df.columns}

        def col(row, *names, default=""):
            for n in names:
                if n in cmap:
                    return str(row.get(cmap[n], "")).strip()
            return default

        rows = []
        # `to_dict` : `iterrows` bâtissait une Series par ligne, le tiers du coût.
        for r in df.to_dict("records"):
            artist = col(r, "artist")
            title = col(r, "title")
            if not artist or not title:
                continue
            level = _riaa_level(col(r, "certification_type", "award_level", "certification_level"))
            # Deux programmes RIAA, deux ÉCHELLES : un Platino vaut 60 000
            # unités, un Platinum 1 000 000. Les laisser sous le même corps
            # revenait à présenter comme comparables des récompenses qui ne le
            # sont pas. La colonne fait foi ; à défaut (lignes du corpus
            # historique), le vocabulaire du niveau tranche.
            programme = col(r, "award_programme") or programme_riaa(level)
            latin = programme == PROGRAMME_LATIN
            rows.append(
                {
                    "artist_clean": self._norm_credit(artist),
                    "title_clean": self._norm(title),
                    "cat": _norm_cat(col(r, "format_type", "format")),
                    "level": level,
                    "date": _to_iso_date(col(r, "certification_date")),
                    "country": ORGANISMES["RIAA"][0],
                    "body": "RIAA Latin" if latin else "RIAA",
                    "flag": ORGANISMES["RIAA"][1],
                    "artist_name": artist,
                    "title": title,
                    "release_date": _to_iso_date(col(r, "release_date")),
                    "publisher": col(r, "label"),
                    "detail_url": "",
                }
            )
        return rows

    # ------------------------------------------------------------------ matching
    def _sous_ensemble_artiste(self, a: str) -> pd.DataFrame:
        """Les seules lignes où `a` figure comme MOT — mémoïsées par artiste.

        Toutes les stratégies commencent par filtrer sur l'artiste, et
        `apply_certifications` traite un artiste ENTIER : sans mémoïsation, le
        balayage des 61 015 lignes était refait pour chaque morceau ET chaque
        stratégie, avec la même aiguille. Une fois réduit, le reste du travail
        porte sur quelques centaines de lignes.

        Le magasin est immuable pendant la vie du matcher (chargé au `__init__`,
        `reset_cert_matcher()` en reconstruit un) : le cache n'a rien à invalider.
        """
        if a not in self._cache_artiste:
            self._cache_artiste[a] = (
                self.df[_contient_en_mots(self.df["artist_clean"], a)]
                if not self.df.empty and a
                else self.df
            )
        return self._cache_artiste[a]

    #: Ordre d'affichage des pays.
    _ORDRE_PAYS = {"FR": 0, "BE": 1, "US": 2, "GB": 3}
    #: Le CORPS s'intercale entre le pays et le niveau : « RIAA Latin » partage
    #: le pays « US » avec « RIAA », mais son échelle est autre (Platino
    #: 60 000 unités contre 1 000 000). Sans ce cran, un Platino se rangerait à
    #: égalité d'un Platinum — ils partagent le rang 7 — et pourrait passer
    #: devant lui à la date.
    _ORDRE_CORPS = {"RIAA Latin": 1}

    def _cle_de_tri(self, cert: dict) -> tuple:
        """Clé de tri d'une certification : pays, corps, niveau, date CROISSANTE.

        Extraite du tri le 2026-09-06 : elle porte quatre décisions, et un test
        qui la réécrirait pour la vérifier ne vérifierait que lui-même.
        La date croissante est voulue — `certification_enricher` prend
        `entries[0]`, donc à niveau égal on veut la PLUS ANCIENNE (meilleur
        proxy de la date d'obtention).
        """
        return (
            self._ORDRE_PAYS.get(cert["country"], 9),
            self._ORDRE_CORPS.get(cert.get("body", ""), 0),
            self._level_rank(cert["certification"]),
            cert["certification_date"] or "",
        )

    def _level_rank(self, level: str) -> float:
        """Rang d'affichage d'un palier. Le découpage « Nx » est PARTAGÉ.

        Il était refait ici avec sa propre liste de paliers multipliables, une
        troisième copie de la même expression rationnelle.
        """
        lvl = (level or "").strip().lower()
        if lvl in _RANK:
            return _RANK[lvl]
        multiplicateur, palier = palier_effectif(lvl)
        if multiplicateur > 1 and palier in _RANK:
            # Un cran au-dessus du palier simple, sans jamais le dépasser.
            return _RANK[palier] - min(multiplicateur - 1, 9) * 0.1
        return 99.0

    def _track_match_indices(self, a: str, t: str) -> list[int]:
        """Stratégies SNEP portées (exact → feat → featuring → tronqué)."""
        df = self._sous_ensemble_artiste(a)
        if df.empty or not a:
            return []
        seen: list[int] = []
        sset = set()

        def add(sub):
            for idx in sub.index:
                if idx not in sset:
                    sset.add(idx)
                    seen.append(idx)

        ac = df["artist_clean"]
        tc = df["title_clean"]

        # Titre tout-symbole (ex: Ed Sheeran « ÷ », « = ») → normalize_text = ''.
        # On fait UNIQUEMENT un match exact (artiste + titre vide) ; surtout pas
        # de substring « LIKE %% » qui ramènerait TOUTE la disco (bug historique).
        if not t:
            add(df[(ac == a) & (tc == "")])
            return seen

        # `df` est DÉJÀ restreint aux lignes où l'artiste figure en mot entier
        # (`_sous_ensemble_artiste`) : re-tester l'artiste dans chaque stratégie
        # serait une tautologie. Seul `ac == a`, plus STRICT que l'ancrage,
        # garde un sens — c'est ce qui distingue la branche exacte du repli.

        # S1 : exact (artiste+titre). Son repli « titre en mots entiers » était
        # celui de S3 (audit 2026-10-11 §9.3) : retiré le 2026-10-13, mesuré sur
        # les 11 568 fiches de la base — aucun résultat ne change.
        add(df[(ac == a) & (tc == t)])

        # S2 : si le titre contient un featuring, retenter avec la partie principale
        m = _FEAT_RE.match(t)
        if m:
            main = m.group(1).strip()
            s2 = df[(ac == a) & (tc == main)]
            if s2.empty and main:
                s2 = df[_contient_en_mots(tc, main)]
            add(s2)

        # S3 : l'artiste apparaît en featuring (il est déjà dans `df`) — le titre
        # en mots entiers suffit à retenir la ligne.
        s3 = df[_contient_en_mots(tc, t)]
        add(s3)

        # S4 : titre de certif TRONQUÉ (préfixe du morceau) — en dernier recours
        if not seen and len(t) >= 8:
            cand = df[(ac == a) & df["title_len"].between(8, len(t) - 1)]
            if not cand.empty:
                cand = cand[
                    cand["title_clean"].apply(lambda x: isinstance(x, str) and t.startswith(x))
                ]
                add(cand)
        return seen

    def get_track_certifications(
        self, artist: str, title: str, extra_artists=None, juge=None
    ) -> list[dict[str, Any]]:
        """Toutes les certifs (tous pays) raccordées à ce morceau, triées.

        `extra_artists` : noms d'artistes supplémentaires à tester (ex:
        `primary_artist_name`, featurings) → permet de rattacher une certif
        déposée sous l'ARTISTE PRINCIPAL à un morceau où notre artiste n'est
        que secondaire/feat (cas « morceau secondaire »).

        `juge` (`version_descriptors.titres_equivalents`) : ajoute les certifs
        dont il dit le titre équivalent sous une autre graphie
        (`_indices_par_le_juge`).
        """
        t = self._norm(title)
        candidates = [self._norm_credit(artist)]
        for x in extra_artists or []:
            nx = self._norm_credit(x)
            if nx and nx not in candidates:
                candidates.append(nx)

        idx, seen = [], set()
        for a in candidates:
            for i in self._track_match_indices(a, t):
                if i not in seen:
                    seen.add(i)
                    idx.append(i)
        for i in self._indices_par_le_juge([artist, *(extra_artists or [])], title, juge):
            if i not in seen:
                seen.add(i)
                idx.append(i)
        if not idx:
            idx = self._indices_sans_sous_titre(candidates, title)
        return self._format(self.df.loc[idx]) if idx else []

    def _indices_sans_sous_titre(self, artistes: list[str], titre: str) -> list:
        """Dernier recours : le SIGLE que le sous-titre développe (RIAA « B.O.B. »
        ← « B.O.B. (Bombs Over Baghdad) », décision utilisateur 2026-12-03). S4
        ne le voit pas (titre certifié de moins de 8 caractères). Le seul titre
        sans sous-titre, simulé sur toute la base, posait aussi des versions que
        le juge ne nomme pas (« (Reprise) », « (Megamix) », « (SLEEZEMIX) ») :
        5 fausses certifs pour 3 justes. Aussi le sous-titre qui DÉCRIT la place
        du morceau (`sous_titre_descriptif` : RIAA « 1985 » ← « 1985 (Intro to
        "The Fall Off") », décision utilisateur 2026-12-07)."""
        from src.utils.version_descriptors import (
            sigle_developpe,
            sous_titre_descriptif,
            titre_sans_sous_titre,
        )

        sans_texte = titre_sans_sous_titre(titre)
        if not (sigle_developpe(titre) or sous_titre_descriptif(titre)):
            return []
        sans = self._norm(sans_texte or "")
        if not sans or sans == self._norm(titre):
            return []
        idx: list = []
        for a in artistes:
            df = self._sous_ensemble_artiste(a)
            if df.empty:
                continue
            for i in df[(df["artist_clean"] == a) & (df["title_clean"] == sans)].index:
                if i not in idx:
                    idx.append(i)
        return idx

    def _indices_par_le_juge(self, noms: Iterable[str], titre: str, juge) -> list:
        """Les lignes des certifs de ces artistes (mot entier) dont `juge(titre,
        titre de la certif)` admet le titre, hors certifs d'ALBUM (portées par
        le projet, `certifs_projets`). Sans `juge`, aucune.

        Le complément du pré-filtre (2026-11-16) : les stratégies S1-S4
        comparent des titres NORMALISÉS, et ratent le même titre sous une
        autre graphie — « NI**AS IN PARIS » (lettres masquées), « FEIN » /
        « FE!N », « INCH' ALLAH » / « Inch’Allah », « SCELLÉ PART.2 » /
        « Scellé Part. 2 ». Le juge de la pose
        (`cert_titres.certif_du_morceau`) ne voyait jamais ces certifs. Le juge
        passé ici est l'ÉQUIVALENCE (`titres_equivalents`), pas
        `certif_du_morceau` : simulé sur toute la base, celui-ci ajoutait des
        sous-titres et des titres coupés faux (« ASTROWORLD » sur l'album
        « Astroworld Festival 2021 », « SWIMMING » sur « Swimming in Circles »,
        « RUNAWAY » sur « Runaway (Film) »). ~60 µs l'appel : une porte bon
        marché (même première lettre ou chiffre du titre normalisé) le réserve
        aux lignes qui peuvent passer ; aucune des graphies admises ne touche
        l'initiale.
        """
        cle = self._norm(titre)
        if juge is None or self.df.empty or not cle:
            return []
        # L'initiale du titre, et celle du mot suivant quand le premier n'est
        # qu'un signe : la place en lettre grecque des pistes d'*Ipséité*
        # (« Θ. Macarena » ← SNEP « MACARENA », Damso 2026-11-26).
        mots = cle.split()
        initiales = {cle[:1]} | ({mots[1][:1]} if len(mots) > 1 and len(mots[0]) == 1 else set())
        idx: list = []
        vus: set = set()
        juges: dict[str, bool] = {}
        for nom in noms:
            a = self._norm_credit(nom)
            if not a:
                continue
            df = self._sous_ensemble_artiste(a)
            titres = df["title_clean"]
            possibles = titres.str[:1].isin(initiales)
            if place_grecque(titre):
                # La SNEP écrit la place en lettre latine (« C. MOSAÏQUE SOLITAIRE »).
                possibles |= titres.str.match(r"[A-Z] ") & titres.str[2:3].isin(initiales)
            df = df[(df["cat"] != "album") & possibles]
            for i, titre_certif in zip(df.index, df["title"], strict=True):
                if i in vus:
                    continue
                if titre_certif not in juges:
                    juges[titre_certif] = juge(titre, titre_certif)
                if juges[titre_certif]:
                    vus.add(i)
                    idx.append(i)
        return idx

    def toutes(self) -> list[dict[str, Any]]:
        """Tout le corpus, au format des autres lectures (la pose après une
        mise à jour globale y cherche les certifs nouvelles)."""
        return [] if self.df.empty else self._format(self.df)

    def _lignes_de_l_artiste(self, artiste: str) -> pd.DataFrame:
        """Les lignes créditant cet artiste (nom BRUT), en mot entier.

        Un nom fait de symboles se cherche tel qu'écrit : « ¥$ » se normalise en
        « S » et ramenait 415 certifs d'autres artistes (Destiny's Child, S Club
        7…), 2026-12-22."""
        nom = (artiste or "").strip()
        if self.df.empty or not nom:
            return self.df.iloc[0:0]
        if not any(ch.isalnum() for ch in nom):
            return self.df[self.df["artist_name"].str.contains(nom, regex=False)]
        a = self._norm_credit(nom)
        return self._sous_ensemble_artiste(a) if a else self.df.iloc[0:0]

    def get_artist_certifications(self, artist: str) -> list[dict[str, Any]]:
        """Toutes les certifs (tous pays) de l'artiste (artiste en MOT ENTIER)."""
        lignes = self._lignes_de_l_artiste(artist)
        return [] if lignes.empty else self._format(lignes)

    def audit_artist_certifications(
        self,
        artist_name: str,
        track_titles: list[str],
        album_titles: list[str] | None = None,
        autres_noms: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Audite les certifs SNEP d'un artiste face à sa discographie connue.

        Porté de l'ancien SNEPCertificationManager sur le magasin unifié filtré
        `body == 'SNEP'`. Retourne les certifs « orphelines » (rattachées à rien),
        chacune avec sa meilleure correspondance approximative — pour distinguer
        une certif probablement TRONQUÉE/corrompue (proche d'un titre existant)
        d'une certif réellement ABSENTE de la discographie. Une certif d'album est
        comparée aux albums ; une certif single/vidéo aux morceaux.

        `autres_noms` : les noms sous lesquels la discographie FOURNIE est aussi
        créditée (alias, GROUPES dont elle réunit les morceaux — jamais un
        collectif, qui n'apporte que les morceaux où le membre est présent :
        ses autres certifs passeraient pour orphelines). Une certif trouvée par
        deux noms ne compte qu'une fois ; chaque orpheline dit sous quel nom.
        """
        import difflib

        a = self._norm(artist_name)
        empty = {
            "artist": artist_name,
            "total": 0,
            "matched": 0,
            "matched_tracks": 0,
            "matched_albums": 0,
            "orphans": [],
            "has_tracks": bool(track_titles),
        }
        if self.df.empty or not a:
            return empty

        # Certifs SNEP de l'artiste, en MOT ENTIER (évite IAM ⊂ WILLIAMS).
        # Une seule implémentation de l'ancrage, partagée avec les accesseurs :
        # cet audit portait sa propre copie, et c'est ce qui avait permis aux
        # accesseurs de garder la sous-chaîne nue jusqu'au 2026-09-06.
        certs, vus = [], set()
        for nom in [artist_name, *autres_noms]:
            sous = self._lignes_de_l_artiste(nom)
            for idx, r in sous[sous["body"] == "SNEP"].iterrows():
                if idx not in vus:
                    vus.add(idx)
                    certs.append((nom, r))

        track_cleans = [self._norm(t) for t in track_titles if t]
        album_cleans = [self._norm(x) for x in (album_titles or []) if x]

        matched_tracks = 0
        matched_albums = 0
        orphans = []
        for nom, cert in certs:
            ct = cert["title_clean"] or ""
            if not ct:
                continue
            is_album = cert["cat"] == "album"
            ref_cleans = album_cleans if (is_album and album_cleans) else track_cleans
            ref_set = set(ref_cleans)

            # L'inclusion compte en MOTS ENTIERS. Nue, elle déclarait « rattaché »
            # un titre certifié qui n'était qu'une sous-chaîne d'un des nôtres
            # (« ares » ⊂ « la paresse ») : l'audit annonçait alors zéro orphelin
            # là où il y en avait — soit exactement l'inverse de sa raison d'être.
            is_match = (
                ct in ref_set
                or (len(ct) >= 8 and any(rc.startswith(ct) for rc in ref_cleans))
                or any(
                    either_contains_as_words(normalize_name(ct), normalize_name(rc))
                    for rc in ref_cleans
                    if rc
                )
            )
            if is_match:
                if is_album:
                    matched_albums += 1
                else:
                    matched_tracks += 1
                continue

            best, best_r = None, 0.0
            for rc in ref_cleans:
                r = difflib.SequenceMatcher(None, ct, rc).ratio()
                if r > best_r:
                    best_r, best = r, rc
            orphans.append(
                {
                    "kind": "album" if is_album else "morceau",
                    "nom": nom,
                    "title": cert["title"],
                    "certification": cert["level"],
                    "category": cert["cat"],
                    "certification_date": cert["date"],
                    "closest": best,
                    "ratio": round(best_r, 2),
                }
            )

        orphans.sort(key=lambda o: -o["ratio"])
        return {
            "artist": artist_name,
            "total": len(certs),
            "matched": matched_tracks + matched_albums,
            "matched_tracks": matched_tracks,
            "matched_albums": matched_albums,
            "orphans": orphans,
            "has_tracks": bool(track_cleans),
        }

    # ------------------------------------------------------------------ sortie
    def _format(self, rows: pd.DataFrame) -> list[dict[str, Any]]:
        out = []
        for _, r in rows.iterrows():
            out.append(
                {
                    "certification": r["level"],
                    "title": r["title"],
                    "artist_name": r["artist_name"],
                    "category": r["cat"],
                    "certification_date": r["date"],
                    "release_date": r.get("release_date", ""),
                    "publisher": r.get("publisher", ""),
                    "detail_url": r.get("detail_url", ""),
                    "country": r["country"],
                    "body": r["body"],
                    "flag": r["flag"],
                }
            )
        # Tri : pays (FR, BE, US), puis niveau (le plus haut d'abord), puis date
        # CROISSANTE. Le commentaire disait « décroissante » jusqu'au 2026-09-03 :
        # c'est le commentaire qui avait tort, et l'ordre croissant est le bon —
        # `certification_enricher` prend `entries[0]` pour peupler
        # `track.certs.level`/`date`, donc à niveau égal on veut la date la PLUS
        # ANCIENNE (meilleur proxy de la date d'obtention, et `calculate_
        # certification_duration` mesure alors le vrai délai sortie→certif).
        out.sort(key=self._cle_de_tri)
        return out


#: Les CSV clean que le matcher lit, un par source.
_CSV = tuple(f"certifications/{s}/certif_{s}.csv" for s in ("snep", "brma", "riaa", "bpi"))

_instance: CertMatcher | None = None
_etat_charge: tuple | None = None
_a_verifier = False


def _etat_des_csv() -> tuple:
    """`(chemin, date, taille)` de chaque CSV ; un fichier absent en est un état."""
    etat = []
    for nom in _CSV:
        chemin = Path(DATA_PATH) / nom
        try:
            st = chemin.stat()
            etat.append((str(chemin), st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            etat.append((str(chemin), None, None))
    return tuple(etat)


def get_cert_matcher() -> CertMatcher:
    global _instance, _etat_charge, _a_verifier
    if _instance is None or _a_verifier:
        # L'état se lit AVANT le chargement : un CSV réécrit pendant la lecture
        # se rechargera au contrôle suivant.
        etat = _etat_des_csv()
        if _instance is None or _instance.lecture_ratee or etat != _etat_charge:
            _instance = CertMatcher()
            _etat_charge = etat
        _a_verifier = False
    return _instance


def reset_cert_matcher() -> None:
    """Fait relire les CSV au prochain `get_cert_matcher`, s'ils ont CHANGÉ
    (après une MàJ de certifs). L'étape certifs le demande trois fois par
    artiste ; sans ce contrôle, 143 chargements de 14 à 20 s le 2026-12-21."""
    global _a_verifier
    _a_verifier = True
