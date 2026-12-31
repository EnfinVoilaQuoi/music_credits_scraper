"""Schéma SQLAlchemy Core — reflet EXACT du schéma SQLite actuel (phase E1).

Ce module NE PILOTE PAS encore le runtime : le schéma reste créé par
`src/utils/db.py` (CREATE TABLE + migrations `user_version`, gel du schéma
jusqu'à E3). Il sert de source unique de vérité pour :
  - la révision initiale Alembic (E1c : `create_all` sur base vide ≡ `upgrade head`),
  - la bascule Core des repositories (E2 : `select(tracks).where(...)`),
  - le mapper ORM↔domaine.

**Contrainte** : `metadata.create_all(engine)` sur une base vide doit produire
EXACTEMENT le schéma que `db.py` produit aujourd'hui — mêmes colonnes, mêmes
types SQLite déclarés. Vérifié par `tests/test_schema_reflects_db.py`
(comparaison MetaData ↔ `PRAGMA table_info` sur base réelle).

Choix de types pour un rendu SQLite IDENTIQUE au legacy :
  - ``Integer`` → ``INTEGER``  ・ ``Text`` → ``TEXT``  ・ ``TIMESTAMP`` → ``TIMESTAMP``
  - ``Boolean(create_constraint=False)`` → ``BOOLEAN`` (le legacy n'a PAS de CHECK).
    (``DateTime`` rendrait ``DATETIME``, ``String`` rendrait ``VARCHAR`` : à proscrire.)

Toute évolution de colonne passera désormais par une révision Alembic (à partir
de E3), plus jamais par ``_MIGRATIONS`` de ``db.py``.
"""

from sqlalchemy import (
    REAL,
    TIMESTAMP,
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    text,
)

metadata = MetaData()

# Booléen legacy : "BOOLEAN DEFAULT 0" SANS contrainte CHECK.
_BOOL = Boolean(create_constraint=False)
_FALSE = text("0")
# Statut par défaut d'un lien d'artiste (e26).
_CONFIRMED = text("'confirmed'")
# Migration e28 : nature d'un ID Spotify (`track_spotify_ids.kind`).
_EDITION = text("'edition'")


artists = Table(
    "artists",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", Text, nullable=False, unique=True),
    Column("genius_id", Integer),
    Column("spotify_id", Text),
    Column("discogs_id", Integer),
    Column("spotify_monthly_listeners", Integer),
    Column("ytm_monthly_listeners", Integer),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    # Migrations user_version 3-8
    Column("ytm_channel_id", Text),
    Column("kworb_total_streams", Integer),
    Column("kworb_daily_streams", Integer),
    Column("kworb_lead_streams", Integer),
    Column("kworb_feat_streams", Integer),
    Column("kworb_updated", TIMESTAMP),
    # Origine du canal épinglé : 'manual' (saisie GUI) / 'inferred' (vote) — E8.
    # En FIN de table : `add_column` Alembic (e8) l'appose en dernière position,
    # `create_all` doit produire le MÊME ordre (garde-fou test_alembic_baseline).
    Column("ytm_channel_source", Text),
    # Chantier « Media » (e9) : chemin relatif (à IMAGES_DIR) de la photo de profil.
    Column("image_path", Text),
    # e30 : identifiant Deezer tranché par l'oracle d'identité (jamais le 1ᵉʳ hit).
    Column("deezer_id", Integer),
    # e42 : provenance de `discogs_id` — 'manuelle' | 'disques' | 'musicbrainz'
    # (NULL = posé avant e42, tenu pour vérifié). Une identité 'musicbrainz'
    # reste révisable par le vote des disques (`utils/discogs_identite`).
    Column("discogs_id_source", Text),
    sqlite_autoincrement=True,
)


monthly_listeners_history = Table(
    "monthly_listeners_history",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("spotify_listeners", Integer),
    Column("ytm_listeners", Integer),
    Column("total_estimated", Integer),
    Column("recorded_at", TIMESTAMP),
    sqlite_autoincrement=True,
)


tracks = Table(
    "tracks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("title", Text, nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("album", Text),
    Column("track_number", Integer),
    Column("release_date", TIMESTAMP),
    Column("genius_id", Integer),
    Column("spotify_id", Text),
    Column("discogs_id", Integer),
    Column("duration", Integer),
    Column("genre", Text),
    Column("genius_url", Text),
    Column("youtube_url", Text),
    Column("is_featuring", _BOOL, server_default=_FALSE),
    Column("primary_artist_name", Text),
    Column("lyrics", Text),
    Column("has_lyrics", _BOOL, server_default=_FALSE),
    Column("lyrics_scraped_at", TIMESTAMP),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    Column("last_scraped", TIMESTAMP),
    # Migrations user_version 15-42 (colonnes ajoutées après le schéma de départ)
    Column("isrc", Text),
    Column("secondary_role", Text),
    Column("lyrics_source", Text),
    Column("lyrics_synced", Text),
    Column("lyrics_synced_source", Text),
    Column("lyrics_synced_confidence", Integer),
    Column("relationships", Text),
    Column("certifications", Text),
    Column("album_certifications", Text),
    Column("anecdotes", Text),
    Column("spotify_page_title", Text),
    Column("spotify_streams", Integer),
    Column("spotify_daily_streams", Integer),
    Column("spotify_streams_updated", TIMESTAMP),
    Column("ytm_streams", Integer),
    Column("ytm_streams_updated", TIMESTAMP),
    Column("youtube_url_source", Text),
    Column("album_override", Integer),
    # Chantier « Media » (e9), EN FIN de table (ordre = add_column Alembic) :
    # chemins d'images (relatifs à IMAGES_DIR) + métadonnées de la vidéo YouTube.
    Column("cover_path", Text),
    Column("yt_thumbnail_path", Text),
    Column("youtube_video_kind", Text),  # 'clip'/'show'/'audio'/'unknown'
    Column("youtube_video_views", Integer),  # vues de LA vidéo (≠ ytm_streams)
    Column("youtube_video_views_updated", TIMESTAMP),
    # Migration e17 : date de la dernière RÉSOLUTION d'ID Spotify menée à
    # terme, quel qu'en soit le résultat. Distingue « cherché et absent »
    # de « jamais cherché » — un `spotify_id` vide ne disait pas lequel.
    Column("spotify_id_checked_at", TIMESTAMP),
    # Migration e19 : les trois valeurs que le provider Deezer posait sur le
    # Track sans qu'aucune colonne ne les attende. `explicit_lyrics` est
    # NULLABLE à dessein — NULL = jamais mesuré, 0 = Deezer dit que non.
    Column("deezer_id", Integer),
    Column("deezer_url", Text),
    Column("explicit_lyrics", _BOOL),
    # Migration e27 : « Genius dit que c'est un instrumental ». NULLABLE à
    # dessein — NULL = jamais constaté, 1 = placeholder vu sur la page,
    # 0 = des paroles ont été trouvées. Sans ce constat, un interlude sans
    # paroles était un échec de scrape re-tenté à chaque run.
    Column("instrumental", _BOOL),
    # Migration e34 : « Genius référence un morceau pas encore sorti » (leak,
    # snippet, titre annoncé — la communauté le marque d'une astérisque finale).
    # NULLABLE au même titre que `instrumental` : NULL = jamais constaté,
    # 1 = inédit, 0 = sorti (une trace de plateforme le prouve). Sans lui, un
    # inédit porte un ⚠️ qu'aucun run ne pourra jamais lever.
    Column("unreleased", _BOOL),
    # Migration e41 (2026-09-28) : date du dernier passage Deezer par morceau
    # qui a eu une RÉPONSE, trouvé ou non. Calque de `spotify_id_checked_at` :
    # sans elle, une fiche hors plateformes était redemandée à chaque passage
    # de l'étape Identité. Jamais posée sur une panne (`SansReponse`).
    Column("deezer_checked_at", TIMESTAMP),
    # e43 (lot B6) : ID Apple Music VÉRIFIÉ (proposé par Genius, contrôlé par
    # iTunes lookup), et date de la vérification ayant eu une RÉPONSE.
    Column("apple_music_id", Text),
    Column("apple_music_checked_at", TIMESTAMP),
    # e45 (2026-10-10) : dernière lecture du détail Genius `/songs/{id}` ayant
    # eu une RÉPONSE. Sans elle, la garde du prefill restait ouverte pour
    # toujours (aucune relation, pas sur Spotify) : un appel par morceau et par run.
    Column("genius_detail_checked_at", TIMESTAMP),
    sqlite_autoincrement=True,
)


credits = Table(
    "credits",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("role_detail", Text),
    Column("source", Text),
    # Pistes de la galette auxquelles le crédit s'applique (« A1,B3 »), séparées
    # de `role_detail` qui, lui, qualifie le RÔLE (e18). Déclarée APRÈS `source` :
    # `ALTER TABLE ADD COLUMN` ajoute en fin de table, et `test_alembic_baseline`
    # exige que ce fichier rende le MÊME DDL que la suite des migrations.
    Column("tracks", Text),
    # Les AUTRES sources qui donnent le même crédit (e70, 2026-11-23) : triées,
    # séparées par des virgules, NULL = aucune (`utils.credit_sources`).
    Column("confirme_par", Text),
    # Le nom que chacune de ces sources donne, quand il diffère de `name` (e71) :
    # JSON `{source: nom}`, NULL = aucun.
    Column("graphies", Text),
    # L'ID Genius de la personne créditée (e74, 2026-12-18) : deux homonymes au
    # même nom affiché (« Lucci’ (FRA) » / « Lucci (LTF) ») ne se confondent
    # plus. NULL = inconnu (source sans ID Genius, ou pas encore rattrapé).
    Column("genius_artist_id", Integer),
    UniqueConstraint("track_id", "name", "role", "role_detail"),
    sqlite_autoincrement=True,
)


# `albums` (streams et nature d'album sous le TITRE du disque) : retirée en e69,
# remplacée par les PROJETS (`projets`, e67-e68) plus bas.


# Catalogue des parutions (e31). L'ancienne table `albums` (clé `(artist_id,
# title)`) ne pouvait représenter ni une compilation extérieure ni deux éditions
# homonymes : une parution est une entité de catalogue séparée, reliée aux
# fiches `tracks` ci-dessous ; les éditions d'un même disque forment un projet.
#
# `artist_id` est l'artiste dont on consulte le catalogue, pas nécessairement
# l'auteur crédité du disque : une compilation Booska-P dans la base de Diam's
# est une `appearance`, son `credited_artist_name` est « Booska-P ».
releases = Table(
    "releases",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("title", Text, nullable=False),
    Column("credited_artist_name", Text),
    Column("release_date", TIMESTAMP),
    Column("record_type", Text),
    Column("deezer_album_id", Integer),
    # own = discographie principale ; appearance = compilation/disque tiers.
    Column("scope", Text, nullable=False, server_default=text("'own'")),
    # Clé déterministe : `deezer:<id>` quand la source le connaît, sinon une
    # clé manuelle normalisée. Elle évite un doublon de parution sans imposer
    # une fausse unicité sur un simple titre.
    Column("identity_key", Text, nullable=False),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    # (e32 : ajoutée APRÈS updated_at, l'ordre des colonnes suit la migration.)
    # confirmed = utilisable dans la discographie ; suggested = donnée source
    # trop incomplète pour rapprocher silencieusement une autre parution.
    Column("status", Text, nullable=False, server_default=text("'confirmed'")),
    # (e54) Code-barres UPC/EAN : désigne l'ÉDITION chez toutes les sources
    # (Deezer `upc`, Discogs et MusicBrainz `barcode`) — clé inter-sources.
    Column("upc", Text),
    # (e56) Dernière recherche RÉPONDUE de l'album Apple par le code-barres
    # (trouvé ou non) : refaite seulement à expiration (`constat_perime`).
    Column("apple_checked_at", TIMESTAMP),
    # (e57) Dernière recherche RÉPONDUE de la parution MusicBrainz par le
    # code-barres (album Spotify de l'édition) — refaite à expiration.
    Column("mb_checked_at", TIMESTAMP),
    # (e64) La parution est un album LIVE selon MusicBrainz (type secondaire
    # « Live » du release-group), lu à la même recherche : 1 / 0, NULL =
    # inconnu. Une fiche studio n'en reçoit aucune piste (`studio_sur_live`).
    Column("mb_live", _BOOL),
    # (e67) Le PROJET de l'édition (`projets`) : NULL pour une parution pas
    # confirmée ; une apparition (`appearance`) a le sien, jamais mêlé à un
    # disque de l'artiste (ses streams d'album en dépendent aussi). Posé par
    # `regrouper_projets` (`utils/projets_disques`), jamais à la main.
    Column("projet_id", Integer, ForeignKey("projets.id")),
    # (e68) Total Spotify de CETTE édition (page album `spotify_web`) ; le
    # total du disque, enregistrements distincts, est celui du projet.
    Column("spotify_streams", Integer),
    Column("spotify_streams_updated", TIMESTAMP),
    # (e68) Total YouTube Music de CETTE édition (album YTM au même titre) ;
    # le projet prend le plus grand (YTM ne dédoublonne pas les éditions).
    Column("ytm_streams", Integer),
    Column("ytm_streams_updated", TIMESTAMP),
    UniqueConstraint("artist_id", "identity_key"),
    sqlite_autoincrement=True,
)


# Projets (e67) : les ÉDITIONS d'un même disque réunies (*M.A.N* + *M.A.N
# (Bonus)*), par artiste comme `releases`. Le titre est celui de l'édition de
# référence (la plus ancienne hors live). Règles : `utils/projets_disques`.
# `edition_reference_id` n'a pas de clé étrangère déclarée (`releases` désigne
# déjà `projets`) ; l'audit `orphelin` la vérifie par son nom.
projets = Table(
    "projets",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("titre", Text, nullable=False),
    Column("edition_reference_id", Integer),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    # (e68) Nature du disque, VERDICT du projet : `manual` d'abord, sinon la
    # nature que Deezer déclare pour l'édition de référence, puis pour une
    # autre édition (`releases.record_type`, observation par édition).
    Column("nature", Text),
    Column("nature_source", Text),
    Column("nature_maj", TIMESTAMP),
    # (e68) Streams d'album, au disque et non plus au TITRE (`albums`) :
    # mêmes arbitrages (un total Kworb n'écrase jamais un total Spotify).
    Column("spotify_streams", Integer),
    Column("spotify_daily_streams", Integer),
    Column("spotify_streams_updated", TIMESTAMP),
    Column("spotify_streams_source", Text),
    Column("spotify_album_ids", Text),
    Column("ytm_streams", Integer),
    Column("ytm_streams_updated", TIMESTAMP),
    sqlite_autoincrement=True,
)


# (e72) Les certifs d'ALBUM portées par le PROJET, et non plus recopiées fiche par
# fiche (décisions utilisateur 2026-12-07/08, `utils/certifs_projets`). `hote` = 1 :
# certif du disque d'un AUTRE (projet d'apparition), que seule une fiche PROD lit.
# `preuve` : `edition` (une édition signée par l'artiste) ou `certif` (la certif
# signée par l'artiste prouve le disque). Écrivain unique, autoritatif par artiste.
projet_certifications = Table(
    "projet_certifications",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("projet_id", Integer, ForeignKey("projets.id"), nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("body", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("artist_name", Text),
    Column("certification", Text, nullable=False),
    Column("certification_date", Text, nullable=False),
    Column("country", Text),
    Column("hote", Integer, nullable=False, server_default="0"),
    Column("preuve", Text),
    Column("entree", Text, nullable=False),
    Column("created_at", TIMESTAMP),
    UniqueConstraint("projet_id", "body", "title", "certification", "certification_date", "hote"),
)
Index("ix_projet_certifications_artist", projet_certifications.c.artist_id)


# Apparition d'UN enregistrement sur UNE parution. L'unicité protège contre
# les réimports : le même morceau peut avoir N parutions, pas N fois la même.
release_tracks = Table(
    "release_tracks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("release_id", Integer, ForeignKey("releases.id"), nullable=False),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("disc_number", Integer),
    Column("track_number", Integer),
    Column("source", Text),
    # deezer_id | isrc | manual | legacy : pourquoi le rapprochement est sûr.
    Column("matched_by", Text),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    # (e32 : ajoutée après updated_at.)
    Column("external_track_id", Text),
    # (e52) Qui a dit `disc_number`/`track_number` — pas forcément `source`,
    # qui a créé le lien. Deux positions ne se comparent qu'à source égale
    # (`utils/positions_disque`).
    Column("position_source", Text),
    # (e55) Le libellé de place tel que `position_source` l'écrit (« A1 »,
    # « 1-03 ») ; il suit la place retenue. NULL pour une source qui ne donne
    # que des numéros (Deezer, Apple).
    Column("position_brute", Text),
    UniqueConstraint("release_id", "track_id"),
    sqlite_autoincrement=True,
)


# Les IDs sont par catalogue d'artiste : la même compilation Deezer peut être
# une apparition chez plusieurs artistes sans partager leur objet ``releases``.
release_identifiers = Table(
    "release_identifiers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("release_id", Integer, ForeignKey("releases.id"), nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("source", Text, nullable=False),
    Column("external_id", Text, nullable=False),
    Column("created_at", TIMESTAMP),
    UniqueConstraint("artist_id", "source", "external_id"),
    sqlite_autoincrement=True,
)


# Une même appartenance peut être observée par Genius, Deezer et Spotify. La
# ligne historique de ``release_tracks`` reste un résumé de compatibilité ;
# cette table garde toutes les preuves sans que la dernière écriture efface les
# précédentes.
release_track_sources = Table(
    "release_track_sources",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("release_track_id", Integer, ForeignKey("release_tracks.id"), nullable=False),
    Column("source", Text, nullable=False),
    Column("external_track_id", Text),
    Column("matched_by", Text, nullable=False),
    Column("created_at", TIMESTAMP),
    UniqueConstraint("release_track_id", "source", "external_track_id", "matched_by"),
    sqlite_autoincrement=True,
)


# Appartenance à une formation (e22). Table de LIENS : la discographie d'un
# membre est réunie par UNION d'`artist_id` à la lecture, jamais en dupliquant
# des morceaux (`UNIQUE(title, artist_id)` l'interdit, et cela doublerait
# streams et certifications).
#
# Depuis e26 la table porte aussi des liens PROPOSÉS par l'enrichissement
# (MusicBrainz + Discogs, en fin de run), REFUSÉS (une mémoire : le run ne les
# repropose pas) et « pour info » (alias d'un type non proposable : état civil,
# indice de recherche, variante de graphie). Seuls les CONFIRMÉS se LISENT —
# `get_artist_relations` filtre sur `status` par défaut.
#
# `related_artist_id` est NULLABLE à dessein : le groupe lié n'est pas forcément
# en base, et le lien reste une information — il deviendra une jointure le jour
# où on l'ajoutera. C'est pourquoi la clé d'unicité porte sur le NOM.
#
# `begin_date`/`end_date` en TEXTE : MusicBrainz rend des dates PARTIELLES
# (« 1989-10 », « 2009 ») qu'un type date refuserait ou mutilerait. Et surtout,
# la colonne ne s'appelle PAS `end` — mot réservé SQL, que les nombreux `text()`
# du projet devraient quoter à chaque fois (la colonne `key` a déjà imposé ça).
artist_relations = Table(
    "artist_relations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("related_artist_id", Integer, ForeignKey("artists.id")),
    Column("related_name", Text, nullable=False),
    Column("kind", Text, nullable=False),  # member_of | has_member | alias
    Column("source", Text),  # musicbrainz | discogs | manual
    # Nature de la formation : un GROUPE apporte tous ses morceaux au membre,
    # un COLLECTIF seulement ceux où le membre est présent (écriture, prod,
    # performance). Nulle pour un alias.
    Column("formation", Text),  # groupe | collectif
    Column("begin_date", Text),
    Column("end_date", Text),
    Column("confirmed_at", TIMESTAMP),
    Column("created_at", TIMESTAMP),
    # Migration e26 : proposed | confirmed | refused | info (défaut `confirmed`
    # = tout l'existant, confirmé à la main par la fenêtre « Groupes »).
    Column("status", Text, nullable=False, server_default=_CONFIRMED),
    # Type d'alias tel que la source le nomme (« Artist name », « Legal name »,
    # « Search hint », « name_variation ») ; NULL pour une formation.
    Column("detail", Text),
    # e65 : ID Genius de l'autre bout (une formation), prouvé par les morceaux
    # du membre (`utils.formations_genius`), jamais par le seul nom.
    Column("genius_id", Integer),
    # e65 : qui a choisi `formation` — NULL = à la main (toute nature d'avant
    # e65), « regle:<code> » = une règle, qui peut la recalculer.
    Column("formation_origine", Text),
    UniqueConstraint("artist_id", "related_name", "kind"),
    sqlite_autoincrement=True,
)


# Identifiants Spotify d'un morceau (e23) — un morceau en a souvent PLUSIEURS :
# le single et l'album, une réédition, un intl. Le pluriel était déjà modélisé
# côté objet (`Track.spotify_ids`, `add_spotify_id`) et affiché par la GUI
# (sélecteur « Version 1 / Version 2 »), mais AUCUNE colonne ne le portait : la
# liste mourait au `save_track`, et « accepter un ID alternatif » dégénérait en
# « écraser l'ID de l'autre ligne ».
#
# Calque exact de `track_videos` (e20), pour les mêmes raisons : écrivain DÉDIÉ
# et ADDITIF (`record_track_spotify_ids`), retrait EXPLICITE
# (`forget_track_spotify_id`), lecture groupée par artiste. Aucun producteur ne
# connaît la liste complète — Genius en donne un, Kworb un autre, le scraper un
# troisième.
#
# `tracks.spotify_id` RESTE et désigne l'ID PRINCIPAL (celui qu'on ouvre, celui
# qu'on interroge) : même partage des rôles que `tracks.youtube_url` face à
# `track_videos`. `is_primary` en est la matérialisation, maintenue par
# l'écrivain — le verdict reste la colonne, jamais ce drapeau.
#
# ⚠️ Plusieurs IDs = plusieurs ÉDITIONS DU MÊME enregistrement : elles portent
# les MÊMES compteurs. On visite UNE page (l'ID principal) mais on RECONNAÎT
# toutes les IDs, et on ne SOMME JAMAIS deux éditions (JOURNAL 2026-09-05 :
# 99 M au lieu de 50 M sur « Bitume Caviar »).
#
# Migration e28 : `kind` distingue l'ÉDITION (défaut) de la RENDITION — une
# autre prise du même morceau par l'artiste (« DKR - Bonus Track », « … -
# Unplugged »), rattachée au morceau souche avec son compteur PROPRE
# (`streams`/`daily_streams`/`streams_at`, mono-source Kworb, jamais arbitré,
# jamais en colonne) et son titre Spotify (`label`). Les lecteurs qui font d'un
# ID une clé du morceau (`get_track_ids_by_spotify_id`, l'audit d'identité) ne
# lisent que les éditions.
track_spotify_ids = Table(
    "track_spotify_ids",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("spotify_id", Text, nullable=False),
    Column("source", Text),
    Column("is_primary", _BOOL, server_default=_FALSE),
    Column("seen_at", TIMESTAMP),
    Column("kind", Text, nullable=False, server_default=_EDITION),
    Column("label", Text),
    Column("streams", Integer),
    Column("daily_streams", Integer),
    Column("streams_at", TIMESTAMP),
    # Migration e29 : sur une rendition du souche, l'id du morceau qui EST cette
    # version quand elle a sa propre fiche (l'indication reste sur le souche).
    Column("variant_track_id", Integer),
    UniqueConstraint("track_id", "spotify_id"),
    sqlite_autoincrement=True,
)


# Profils Spotify CONNUS d'un artiste, par source (e53) : `artists.spotify_id`
# n'en tient qu'un, Spotify en dédouble certains. Lus par le garde des
# homonymes (`spotify_identity.ids_artiste_attendus`) ; MusicBrainz les lie.
artist_spotify_ids = Table(
    "artist_spotify_ids",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("spotify_id", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("seen_at", TIMESTAMP),
    UniqueConstraint("artist_id", "spotify_id", "source"),
    sqlite_autoincrement=True,
)


# Index de la clé d'enregistrement (e23). `genius_id` identifie l'ENREGISTREMENT
# là où `tracks.id` identifie la ligne d'UN artiste : c'est par lui que se
# retrouvent les lignes sœurs d'un même morceau (le titre chez son auteur, la
# ligne « feat » chez l'invité). La colonne était nue, ce parcours est désormais
# fait à chaque écriture de donnée d'enregistrement.
Index("ix_tracks_genius_id", tracks.c.genius_id)

# Identité d'une fiche (e36, 2026-09-24). `UNIQUE(title, artist_id)` faisait
# FUSIONNER en une ligne des morceaux Genius différents au même titre : l'API
# `/artists/{id}/songs` rend aussi les covers de tiers où l'artiste est auteur,
# et le premier `genius_id` gagnait pendant que les champs des autres se
# mélangeaient (« goosebumps » portait la page de la cover de Skylar Grey et les
# streams de Travis ; 117 fiches, 132 collisions loggées). Une fiche Genius est
# désormais unique par (artiste, genius_id) ; le titre ne reste unique que
# parmi les fiches SANS genius_id (Deezer, remix Kworb), qui n'ont que lui.
# Clé d'un crédit sûre face aux NULL (e47). Le `UNIQUE(…, role_detail)` de la
# table laisse passer deux crédits identiques dont `role_detail` est NULL (deux
# NULL sont DISTINCTS dans un index UNIQUE SQLite) — 12 doublons en base ; tout
# le code tient NULL et '' pour la même clé (`_unir_credits`, `add_credit`).
Index(
    "ux_credits_cle",
    credits.c.track_id,
    credits.c.name,
    credits.c.role,
    text("IFNULL(role_detail, '')"),
    unique=True,
)

# (e77) Même piège sur `external_track_id` : Discogs et la page Genius n'en ont pas.
Index(
    "ux_release_track_sources_cle",
    release_track_sources.c.release_track_id,
    release_track_sources.c.source,
    text("IFNULL(external_track_id, '')"),
    release_track_sources.c.matched_by,
    unique=True,
)

Index(
    "ux_tracks_artist_genius",
    tracks.c.artist_id,
    tracks.c.genius_id,
    unique=True,
    sqlite_where=tracks.c.genius_id.isnot(None),
)
Index(
    "ux_tracks_titre_sans_genius",
    tracks.c.artist_id,
    tracks.c.title,
    unique=True,
    sqlite_where=tracks.c.genius_id.is_(None),
)

# Index de lien (e73, 2026-12-08). Les deux index partiels ci-dessus ne servent
# pas une recherche par le seul `artist_id` : « les fiches de l'artiste X »
# parcourait les 50 820 fiches (lignes lourdes : paroles, LRC), et une jointure
# `tracks JOIN artists` les relisait pour CHAQUE artiste (82 s contre 0,5 s
# mesurées sur la base ; l'audit de Kanye West seul : 621 s → 345 s).
Index("ix_tracks_artist_id", tracks.c.artist_id)
Index("ix_release_tracks_track_id", release_tracks.c.track_id)
Index("ix_releases_projet_id", releases.c.projet_id)
Index("ix_projets_artist_id", projets.c.artist_id)

# « Qui porte cet ID Spotify ? » et « les identifiants de cette parution » (e76,
# 2026-12-23) : 182 ms par ID vérifié sans index, 0,04 ms avec.
Index("ix_tracks_spotify_id", tracks.c.spotify_id)
Index("ix_track_spotify_ids_spotify_id", track_spotify_ids.c.spotify_id)
Index("ix_release_identifiers_release_id", release_identifiers.c.release_id)


# Vidéos YouTube d'un morceau (e20). Un morceau en a souvent DEUX — le clip
# officiel et la version « audio » servie par YouTube Music (chaîne « - Topic »)
# — et les colonnes `tracks.youtube_*` n'en tenaient qu'UNE : la seconde était
# perdue, avec ses vues (mesuré sur « Magot » et « Déluge »).
#
# `video_id` est la clé métier (11 caractères), `url` n'en est que la forme
# affichable : deux URL différentes (youtu.be / watch?v=) désignent la même
# vidéo, l'unicité porte donc sur (track_id, video_id).
#
# `kind` ∈ clip · audio · show · unknown (cf. `youtube_utils.classify_video_kind`).
# `source` ∈ genius_media · search_auto · ytm_album · manual — la provenance du
# LIEN, qui décide de sa priorité (cf. `update_track_youtube_url`).
#
# Les colonnes `tracks.youtube_url` / `youtube_video_*` RESTENT en place : elles
# portent la vidéo « principale » affichée par la GUI. Cette table les complète,
# elle ne les remplace pas encore.
track_videos = Table(
    "track_videos",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("video_id", Text, nullable=False),
    Column("url", Text),
    Column("kind", Text),
    Column("source", Text),
    Column("views", Integer),
    Column("views_updated", TIMESTAMP),
    Column("created_at", TIMESTAMP),
    # Titre de la vidéo (e21), EN FIN de table (ordre d'`add_column` Alembic).
    # C'est lui qui rend VÉRIFIABLE une vidéo partagée par plusieurs morceaux :
    # « B.B. Jacques - Donjon & 2h22 » est un clip double légitime, un titre qui
    # ne nomme qu'un morceau trahit un lien fautif.
    Column("title", Text),
    # Ce que la RECHERCHE a vu en posant la vidéo (e60, JSON : `titre`,
    # `artistes`, `album` du résultat ytmusicapi), `search_auto` seulement :
    # le verdict des vues comptées rejuge le lien quand le score change.
    Column("recherche", Text),
    # Durée de LA vidéo, en secondes (e62, `contentDetails` de YouTube Data) :
    # celle de la fiche n'en est qu'un verdict, et une vidéo partagée par deux
    # pages au même titre ne se départage que par la sienne. NULL = inconnue.
    Column("duration", Integer),
    # Chaîne de LA vidéo (e63, `snippet` de YouTube Data, même appel que la
    # durée) : nom affiché et identifiant stable. « X - Topic » nomme
    # l'interprète d'une parution. NULL = inconnue.
    Column("channel", Text),
    Column("channel_id", Text),
    UniqueConstraint("track_id", "video_id"),
    sqlite_autoincrement=True,
)


# Éditions de DIFFUSION d'un morceau (e37, 2026-09-24) : radio edit, clean,
# explicit, album/single version, remaster. Décision utilisateur : même
# enregistrement coupé ou censuré ⇒ UNE fiche, dont la ligne garde les données
# de l'original ; l'édition vit ici (« radio edit de 3:12 »), avec ses propres
# identifiants. `label` = le libellé d'édition (`parse_variant(...).edition`).
track_editions = Table(
    "track_editions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("label", Text, nullable=False),
    Column("title", Text),
    Column("source", Text),
    Column("duration", Integer),
    Column("spotify_id", Text),
    Column("deezer_id", Integer),
    Column("isrc", Text),
    Column("genius_id", Integer),
    Column("created_at", TIMESTAMP),
    UniqueConstraint("track_id", "label"),
    sqlite_autoincrement=True,
)


# Samples et interpolations d'un morceau (e79, 2026-12-31). Un FAIT avec sa
# PROVENANCE : une ligne par (morceau, SOURCE, original) — Genius et WhoSampled
# sont des PAIRS, aucun ne subsume l'autre (décision utilisateur 2026-12-31).
# L'accord entre sources se calcule à la MATÉRIALISATION (comme un verdict
# d'observation), qui alimente `relationships` pour les types samples/interpolates.
# Les cover_of / remix_of / version_of RESTENT dans `relationships` : ils pilotent
# l'héritage de versions (`version_heritage`), hors de cette table. `element`
# (« Multiple Elements »…) et le minutage ne viennent que de WhoSampled.
track_samples = Table(
    "track_samples",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    # samples | interpolates (jamais cover_of / remix_of / version_of).
    Column("type", Text, nullable=False),
    # genius | whosampled | manual.
    Column("source", Text, nullable=False),
    # Élément pris (WhoSampled) : « Multiple Elements », « Vocals / Lyrics »…
    Column("element", Text),
    # Fiche de l'original en base, si rapprochée (lien SOUPLE, sans FK, comme
    # relationships.track_id) ; NULL sinon.
    Column("sampled_track_id", Integer),
    Column("sampled_title", Text),
    Column("sampled_artist", Text),
    Column("sampled_year", Integer),
    # Adresse de l'original : page Genius, ou page /sample/ WhoSampled.
    Column("sampled_url", Text),
    # Minutage des deux côtés (WhoSampled, page /sample/) : rattrapage Analyse.
    Column("minutage_morceau", Text),
    Column("minutage_original", Text),
    Column("created_at", TIMESTAMP),
    Column("updated_at", TIMESTAMP),
    sqlite_autoincrement=True,
)

# Clé par SOURCE, sûre face aux NULL (comme `ux_credits_cle`) : l'original est
# identifié par son adresse, sinon par son titre. L'accord inter-sources se
# calcule à part (il n'est pas une contrainte d'unicité).
Index(
    "ux_track_samples_cle",
    track_samples.c.track_id,
    track_samples.c.source,
    track_samples.c.type,
    text("IFNULL(sampled_url, '')"),
    text("IFNULL(sampled_title, '')"),
    unique=True,
)
Index("ix_track_samples_track_id", track_samples.c.track_id)
Index("ix_track_samples_sampled_track_id", track_samples.c.sampled_track_id)


# Observations (phase E4) : provenance scalaire par (morceau, champ, source).
# Modèle UPSERT — au plus une valeur par (track_id, field, source), la dernière
# vue (`seen_at`). Alimentée par backfill E4 (bpm/key/mode depuis les colonnes
# `*_source`) puis, en E5, par les providers (triple écriture). `value` en TEXT
# (coercition au retour par le mapper, E6). `confidence` REAL (sémantique BPM).
# FK déclarative sans cascade (PRAGMA foreign_keys jamais activé) → delete/merge
# gèrent les observations explicitement (track_repository).
# key/mode = DEUX observations distinctes (même source `key_mode_source`), la
# paire est l'unité fiable côté moteur (E5).
observations = Table(
    "observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("field", Text, nullable=False),
    Column("value", Text),
    Column("source", Text, nullable=False),
    Column("confidence", REAL),
    Column("seen_at", TIMESTAMP),
    UniqueConstraint("track_id", "field", "source"),
    sqlite_autoincrement=True,
)


# Usage réel des sources (chantier « état des sources nourri par l'usage »).
# Compteurs AGRÉGÉS, en forme longue : une ligne par nature de verdict, si bien
# qu'ajouter une `IssueKind` ne coûtera aucune migration. `day` est en TEXT et
# non en TIMESTAMP parce que c'est une CLÉ d'agrégation, pas un instant — cela
# l'exempte du piège double-face du type TIMESTAMP (bind typé en écriture,
# reparse en datetime en lecture).
#
# PIÈGE SQLITE : dans un index UNIQUE, deux NULL sont DISTINCTS. La contrainte
# ci-dessous ne se déclenche donc JAMAIS pour les lignes `artist_id IS NULL`
# (usage hors contexte artiste) : l'upsert du repository est explicite et
# null-safe (UPDATE ... WHERE artist_id IS :aid, puis INSERT si rowcount == 0),
# la contrainte n'étant qu'un filet pour les lignes à artiste renseigné.
source_usage_daily = Table(
    "source_usage_daily",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("day", Text, nullable=False),
    Column("source_key", Text, nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id")),
    Column("flow", Text, nullable=False),
    Column("issue", Text, nullable=False),
    Column("n_calls", Integer),
    Column("n_attempts", Integer),
    Column("expected_blocked", Integer),
    Column("latency_ms_total", Integer),
    Column("last_seen", TIMESTAMP),
    UniqueConstraint("day", "source_key", "artist_id", "flow", "issue"),
    sqlite_autoincrement=True,
)


# Fenêtre glissante des derniers échecs PAR SOURCE (50), pour le diagnostic.
# Indexée par source, elle porte la NATURE de l'échec. Purgée au vidage, jamais à chaque
# insertion → plafond dur d'environ 800 lignes quelle que soit l'ancienneté de
# la base.
source_usage_failures = Table(
    "source_usage_failures",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_key", Text, nullable=False),
    Column("issue", Text, nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id")),
    Column("track_id", Integer, ForeignKey("tracks.id")),
    Column("status_code", Integer),
    Column("message", Text),
    Column("occurred_at", TIMESTAMP),
    sqlite_autoincrement=True,
)


# Suivi des échecs PAR MORCEAU (e44, 2026-09-30) : « ce qui n'est pas passé »,
# gardé de côté pour être retenté (`--echecs`). Une ligne par (morceau, source),
# posée au premier échec de communication, mise à jour aux suivants, RETIRÉE
# dès que la source RÉPOND pour ce morceau (`ok` ou `absent` — une absence est
# une réponse, il n'y a rien à retenter). `skipped`/`config`/`indeterminate` ne
# touchent à rien : ils ne disent pas si la source aurait répondu. Contrairement
# à `source_usage_failures` (fenêtre de diagnostic de 50 par source), rien n'y
# est rogné : un run de 500 morceaux à 200 échecs les garde tous.
source_track_failures = Table(
    "source_track_failures",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("source_key", Text, nullable=False),
    Column("flow", Text, nullable=False),
    Column("artist_id", Integer, ForeignKey("artists.id")),
    Column("issue", Text, nullable=False),
    Column("status_code", Integer),
    Column("message", Text),
    Column("n_echecs", Integer, nullable=False),
    Column("premier_echec", TIMESTAMP),
    Column("dernier_echec", TIMESTAMP),
    UniqueConstraint("track_id", "source_key"),
    sqlite_autoincrement=True,
)


# Absences PAR MORCEAU (e46, 2026-10-11) : la source a RÉPONDU qu'elle n'avait
# rien pour ce morceau. Posée au verdict `absent`, mise à jour aux suivants,
# RETIRÉE au verdict `ok`. Un morceau dont toutes les sources d'un flux ont un
# constat récent n'est plus « manquant » pour ce flux (`runtime.est_manquant`),
# jusqu'à expiration du délai (`settings.delai_absence_jours`).
source_track_absences = Table(
    "source_track_absences",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("track_id", Integer, ForeignKey("tracks.id"), nullable=False),
    Column("source_key", Text, nullable=False),
    Column("premiere_absence", TIMESTAMP),
    Column("derniere_absence", TIMESTAMP),
    UniqueConstraint("track_id", "source_key"),
    sqlite_autoincrement=True,
)


# Refus décidés À LA MAIN (e48, chantier C lot 2, 2026-10-12) — ex-clés
# `retirer_*` de `data/corrections/fiches.json`. Fiche désignée par sa page
# Genius (`cle_fiche` = « g<id> »), sinon titre + album sous un artiste ;
# `valeur` = CLÉ normalisée de la nature (unicité), `detail` = l'entrée
# d'origine. Lus et écrits par `src/utils/corrections_fiches.py` seulement.
refus = Table(
    "refus",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("cle_fiche", Text, nullable=False),
    Column("genius_id", Integer),
    Column("artiste", Text, nullable=False),
    Column("titre", Text),
    Column("album", Text),
    Column("nature", Text, nullable=False),
    Column("valeur", Text, nullable=False),
    Column("detail", Text),
    Column("decide_le", TIMESTAMP),
    # e59 (2026-10-19) : qui a refusé — NULL = à la main (ou d'avant e59),
    # « regle:<code> » = une règle automatique, dont le motif peut tomber.
    Column("origine", Text),
    UniqueConstraint("cle_fiche", "artiste", "nature", "valeur"),
    sqlite_autoincrement=True,
)
Index("ix_refus_genius_nature", refus.c.genius_id, refus.c.nature)


# Le pendant de `refus` (e58, 2026-10-19) : une valeur ACCEPTÉE à la main contre
# un gate qui ne peut pas la prouver — un ID Spotify juste dont Spotify ne
# crédite pas l'artiste (« Température - Live 2006 » de Diam's, crédité à 113),
# ou rangé sur le profil d'un homonyme (SDM). Même désignation que `refus`.
acceptations = Table(
    "acceptations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("cle_fiche", Text, nullable=False),
    Column("genius_id", Integer),
    Column("artiste", Text, nullable=False),
    Column("titre", Text),
    Column("album", Text),
    Column("nature", Text, nullable=False),
    Column("valeur", Text, nullable=False),
    Column("detail", Text),
    Column("decide_le", TIMESTAMP),
    UniqueConstraint("cle_fiche", "artiste", "nature", "valeur"),
    sqlite_autoincrement=True,
)
Index("ix_acceptations_genius_nature", acceptations.c.genius_id, acceptations.c.nature)

# HISTORIQUE des lectures de compteurs Spotify (e61, 2026-10-27) : `observations`
# n'en garde qu'UNE par (fiche, source), la suivante écrase la précédente. Ici,
# une lecture par JOUR et par source (la dernière du jour gagne), clé = l'ID
# Spotify lu (jamais la fiche : une fusion ou une suppression n'a rien à purger).
# `quotidien` : le rythme du jour, que Kworb seul donne. Écrit par
# `TrackRepository` (`_noter_lecture_compteur`), purgé au-delà de
# trois ans (`LECTURES_COMPTEURS_JOURS`).
lectures_compteurs = Table(
    "lectures_compteurs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("spotify_id", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("valeur", Integer, nullable=False),
    Column("quotidien", Integer),
    Column("lu_le", TIMESTAMP, nullable=False),
    Column("jour", Text, nullable=False),
    UniqueConstraint("spotify_id", "source", "jour"),
    sqlite_autoincrement=True,
)


# Les CORRECTIONS de fiches décidées à la main (e49, chantier C lot 3) : le
# reste de `fiches.json` après les refus — fusions, suppressions, départages,
# liens YouTube, inédits, relations, versions d'un tiers. Une ligne par action ;
# `fiche` garde la désignation EXACTE (JSON : un titre sans album vaut pour
# tout album), `valeur` la valeur de l'action (JSON).
corrections = Table(
    "corrections",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("cle_fiche", Text, nullable=False),
    Column("genius_id", Integer),
    Column("artiste", Text, nullable=False),
    Column("fiche", Text, nullable=False),
    Column("action", Text, nullable=False),
    Column("valeur", Text, nullable=False),
    Column("decide_le", TIMESTAMP),
    UniqueConstraint("cle_fiche", "artiste", "action"),
    sqlite_autoincrement=True,
)
Index("ix_corrections_artiste_action", corrections.c.artiste, corrections.c.action)


# Les décisions de rapprochement Kworb (e50, chantier C lot 3), naguère
# `data/kworb_links/<artiste>.json`. Clé : (artiste, titre Kworb normalisé,
# nature) ; nature `lien` (statut `confirme` + `track_id`, ou `rejete`) ou
# `decision` (statut = la taxonomie des variantes, qui l'emporte).
kworb_decisions = Table(
    "kworb_decisions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artiste", Text, nullable=False),
    Column("titre", Text, nullable=False),
    Column("nature", Text, nullable=False),
    Column("statut", Text, nullable=False),
    Column("track_id", Integer),
    Column("decide_le", TIMESTAMP),
    UniqueConstraint("artiste", "titre", "nature"),
    sqlite_autoincrement=True,
)


# L'empreinte de la RÈGLE qui a produit les verdicts d'un portier, par artiste
# (e51) : un run qui trouve une autre empreinte rejoue le portier
# (`src/services/regles.py`) — une règle changée dans le code n'écrit rien,
# le recalcul à l'écriture du chantier A ne la voyait pas.
regles_appliquees = Table(
    "regles_appliquees",
    metadata,
    Column("artiste", Text, primary_key=True),
    Column("portier", Text, primary_key=True),
    Column("empreinte", Text, nullable=False),
    Column("applique_le", TIMESTAMP),
)


# Panneau « À trancher », étape 3 (e38, 2026-09-27). Deux notions distinctes :
# - `revue_verdicts` : la mémoire des DÉCISIONS de l'utilisateur sur un cas
#   (« c'est normal »). Clé = (artiste, détecteur, clé du cas) ; la clé du cas
#   porte l'EMPREINTE de ses preuves — de nouvelles preuves font revenir le cas.
# - `revue_signalements` : les cas que seuls les RUNS savent (oracles réseau :
#   Kworb, Deezer, Spotify). Chaque run REMPLACE ses signalements pour
#   l'artiste traité ; le panneau les lit à côté de ses détecteurs hors ligne.
# Les mémoires de DONNÉES (liens Deezer, statut des alias, décisions Kworb,
# corrections de fiches) restent où elles sont : ce sont les données elles-mêmes.
revue_verdicts = Table(
    "revue_verdicts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("detecteur", Text, nullable=False),
    Column("cle", Text, nullable=False),
    Column("verdict", Text, nullable=False),
    Column("morceau", Text),
    Column("motif", Text),
    Column("note", Text),
    Column("decided_at", TIMESTAMP),
    UniqueConstraint("artist_id", "detecteur", "cle"),
    sqlite_autoincrement=True,
)

revue_signalements = Table(
    "revue_signalements",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("detecteur", Text, nullable=False),
    Column("cle", Text, nullable=False),
    Column("track_id", Integer),
    Column("morceau", Text),
    Column("motif", Text),
    Column("preuves", Text),
    Column("impact", Integer),
    Column("seen_at", TIMESTAMP),
    UniqueConstraint("artist_id", "detecteur", "cle"),
    sqlite_autoincrement=True,
)


# Panneau « À trancher », niveau FORMEL (e39, 2026-09-27) : le JOURNAL des
# corrections faites sans l'utilisateur. Une ligne par correction, avec de quoi
# la défaire (`annulation`, JSON : les observations retirées, la certification
# ôtée…). `retablie_at` posé = l'utilisateur l'a défaite ; le cas est alors
# marqué « normal » dans `revue_verdicts`, sans quoi la passe suivante le
# recorrigerait.
revue_corrections = Table(
    "revue_corrections",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("artist_id", Integer, ForeignKey("artists.id"), nullable=False),
    Column("detecteur", Text, nullable=False),
    Column("cle", Text, nullable=False),
    Column("track_id", Integer),
    Column("morceau", Text),
    Column("motif", Text),
    Column("action", Text, nullable=False),
    Column("compte_rendu", Text),
    Column("annulation", Text),
    Column("applied_at", TIMESTAMP),
    Column("retablie_at", TIMESTAMP),
    sqlite_autoincrement=True,
)


# Les crédits d'ALBUM de Genius (e66, 2026-11-20) : le bloc « Album Credits »
# de la page album (Artwork, Photography, Graphic Design, Executive Producer,
# Label…), lu par `GET /albums/{id}` de l'API (`performance_groups` ; jamais
# `song_performances`, l'union des crédits des morceaux, déjà en base fiche par
# fiche). Clé = l'ID d'album Genius, comme `lectures_compteurs` est indexée par
# l'ID Spotify : l'album se relie à ses parutions par `release_identifiers`
# (source `genius`), une fusion de parutions n'a donc rien à déplacer. Écrivain
# dédié : `TrackRepository.enregistrer_credits_album`. `libelle` = le libellé
# Genius tel quel (le rôle en est la traduction par `credit_roles.map_role`).
genius_album_credits = Table(
    "genius_album_credits",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("genius_album_id", Integer, nullable=False),
    Column("name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("role_detail", Text),
    Column("libelle", Text, nullable=False),
    Column("genius_artist_id", Integer),
    UniqueConstraint("genius_album_id", "name", "role", "role_detail"),
    sqlite_autoincrement=True,
)


# La DERNIÈRE lecture des crédits d'album d'un ID Genius (e66) : `issue` =
# « lu » (des crédits), « absent » (Genius a répondu, aucun crédit d'album) ou
# « echec » (pas de réponse : les crédits d'avant restent). Sert à la sélection
# de l'étape crédits : un album lu ne se relit pas sans forcer.
genius_album_lectures = Table(
    "genius_album_lectures",
    metadata,
    Column("genius_album_id", Integer, primary_key=True),
    Column("issue", Text, nullable=False),
    Column("nb_credits", Integer, nullable=False),
    Column("detail", Text),
    Column("lu_le", TIMESTAMP, nullable=False),
)
