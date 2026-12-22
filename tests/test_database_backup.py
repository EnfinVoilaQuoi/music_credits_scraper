"""Filet de sécurité DB : `DatabaseBackupManager`.

La règle projet « toujours passer par le système de backup avant une opération
destructive » (reset, merge, migration Alembic) n'était vérifiée par AUCUN test :
le module était à 0 % de couverture. Or un backup qui ne restaure pas ne se
découvre qu'au moment où on en a besoin.

Tout se joue sur des bases SQLite jetables en `tmp_path` — aucun accès à
data/music_credits.db.
"""

import io
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.utils import database_backup as db_mod
from src.utils.database_backup import DatabaseBackupManager, SauvegardeImpossible


def _make_db(path, artists=("Jul",)):
    """Petite base réaliste : la table `artists` est celle que vérifie le backup."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE artists (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO artists (name) VALUES (?)", [(a,) for a in artists])
    conn.commit()
    conn.close()
    return path


def _read_artists(path):
    if path.suffix == db_mod.COMPRESSE:
        ouverte = path.with_name(path.name + ".lue")
        db_mod.decompresser(path, ouverte)
        path = ouverte
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT name FROM artists ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture
def manager(tmp_path):
    db = _make_db(tmp_path / "music.db")
    return DatabaseBackupManager(str(db), str(tmp_path / "backups"))


class TestCreation:
    def test_dossier_de_backup_cree_a_l_instanciation(self, tmp_path):
        cible = tmp_path / "pas" / "encore" / "la"
        DatabaseBackupManager(str(tmp_path / "music.db"), str(cible))
        assert cible.is_dir()

    def test_backup_nominal(self, manager):
        path = manager.create_backup("before_fetch")
        assert path is not None
        assert path.exists()
        assert path.name.startswith("backup_before_fetch_")
        assert path.name.endswith(".db.zst")
        assert _read_artists(path) == ["Jul"]

    def test_operation_par_defaut(self, manager):
        assert manager.create_backup().name.startswith("backup_manual_")

    def test_le_backup_est_une_copie_independante(self, manager):
        """Une écriture sur la base source après coup ne doit pas atteindre le backup."""
        path = manager.create_backup("avant")
        conn = sqlite3.connect(manager.db_path)
        conn.execute("INSERT INTO artists (name) VALUES ('Nekfeu')")
        conn.commit()
        conn.close()
        assert _read_artists(manager.db_path) == ["Jul", "Nekfeu"]
        assert _read_artists(path) == ["Jul"]

    def test_base_absente_rend_none(self, tmp_path):
        """Régression AUDIT.md §4 : le backup pré-fetch retournait None en silence
        parce que le chemin par défaut ne pointait sur rien. Le None reste, mais
        il doit venir d'une base réellement absente."""
        mgr = DatabaseBackupManager(str(tmp_path / "jamais_creee.db"), str(tmp_path / "backups"))
        assert mgr.create_backup("x") is None

    def test_base_sans_table_refusee(self, tmp_path):
        """Un fichier SQLite vide passe l'integrity_check mais n'a rien à sauver."""
        vide = tmp_path / "vide.db"
        sqlite3.connect(vide).close()
        mgr = DatabaseBackupManager(str(vide), str(tmp_path / "backups"))
        assert mgr.create_backup("x") is None

    def test_backup_corrompu_est_supprime(self, manager, monkeypatch):
        """Si la copie produit un fichier illisible, on ne laisse pas traîner un
        backup inutilisable qui ferait croire à une sauvegarde valide."""

        def _copie_pourrie(src, dest):
            dest.write_bytes(b"ceci n'est pas une base SQLite")

        monkeypatch.setattr(DatabaseBackupManager, "_sqlite_copy", staticmethod(_copie_pourrie))
        with pytest.raises(SauvegardeImpossible):
            manager.create_backup("x")
        assert list(manager.backup_dir.iterdir()) == []

    def test_integrite_compromise(self, manager, monkeypatch):
        """Un PRAGMA integrity_check qui ne répond pas « ok » invalide le backup.

        Cas difficile à provoquer avec un vrai fichier (une corruption franche
        lève une exception au lieu de répondre), d'où la connexion factice : ce
        qu'on vérifie ici, c'est la lecture du verdict, pas SQLite.
        """

        class _Cursor:
            def execute(self, sql):
                return self

            def fetchone(self):
                return ("*** in database main *** Page 4 is never used",)

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self):
                return _Cursor()

            def close(self):
                pass

        monkeypatch.setattr(db_mod.sqlite3, "connect", lambda path: _Conn())
        assert manager._verify_backup(manager.db_path) is False

    def test_une_copie_ratee_leve_et_ne_laisse_rien(self, manager, monkeypatch):
        """A3 (2026-12-22) : le None rendu ici se perdait chez l'appelant, qui
        écrivait sans filet. Le début de copie ne doit pas rester non plus."""

        def _boom(src, dest):
            dest.write_bytes(b"debut")
            raise OSError("disque plein")

        monkeypatch.setattr(DatabaseBackupManager, "_sqlite_copy", staticmethod(_boom))
        with pytest.raises(SauvegardeImpossible, match="disque plein"):
            manager.create_backup("x")
        assert list(manager.backup_dir.iterdir()) == []

    def test_une_base_illisible_leve(self, tmp_path):
        """Une base corrompue n'est pas « rien à protéger »."""
        abimee = tmp_path / "abimee.db"
        abimee.write_bytes(b"ceci n'est pas une base SQLite" * 100)
        with pytest.raises(SauvegardeImpossible):
            DatabaseBackupManager(str(abimee), str(tmp_path / "backups")).create_backup("x")


class TestPlaceSurLeDisque:
    def _libre(self, monkeypatch, octets):
        monkeypatch.setattr(
            db_mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=octets, total=0, used=0)
        )

    def test_disque_trop_plein_refuse_avant_d_ecrire(self, manager, monkeypatch):
        def _jamais(src, dest):
            raise AssertionError("copie commencée sur un disque trop plein")

        monkeypatch.setattr(DatabaseBackupManager, "_sqlite_copy", staticmethod(_jamais))
        self._libre(monkeypatch, db_mod.RESERVE_LIBRE)  # la réserve, sans la copie
        with pytest.raises(SauvegardeImpossible, match="disque trop plein.*Go libres"):
            manager.create_backup("x")

    def test_la_reserve_et_la_copie_suffisent(self, manager, monkeypatch):
        taille = manager.db_path.stat().st_size
        self._libre(monkeypatch, db_mod.RESERVE_LIBRE + 2 * taille)
        assert manager.create_backup("x") is not None


class TestDossierDeLaBase:
    """A5 (2026-12-22) : sauvegarder une base de test écrivait dans le vrai
    `data/backups` et y déclenchait la purge (7 vraies sauvegardes perdues)."""

    def test_une_autre_base_se_sauvegarde_a_cote_d_elle(self, tmp_path, monkeypatch):
        vrai = tmp_path / "vrai"
        monkeypatch.setattr(db_mod, "_DEFAULT_DB_PATH", str(vrai / "music_credits.db"))
        monkeypatch.setattr(db_mod, "_DEFAULT_BACKUP_DIR", vrai / "backups")
        ailleurs = tmp_path / "essai"
        ailleurs.mkdir()
        chemin = DatabaseBackupManager(str(_make_db(ailleurs / "t.db"))).create_backup("x")
        assert chemin.parent == ailleurs / "backups"
        assert not (vrai / "backups").exists()

    def test_la_vraie_base_garde_son_dossier(self):
        assert db_mod.dossier_des_sauvegardes(db_mod._DEFAULT_DB_PATH) == Path(
            db_mod._DEFAULT_BACKUP_DIR
        )

    def test_une_autre_base_dans_data_ne_partage_pas_le_dossier(self):
        voisine = Path(db_mod._DEFAULT_DB_PATH).with_name("essai.db")
        assert db_mod.dossier_des_sauvegardes(voisine).name == "backups_essai"


class TestRotation:
    def _semer(self, manager, nombre):
        """`nombre` backups aux mtimes strictement croissants (backup_0 = le plus vieux)."""
        for i in range(nombre):
            p = manager.backup_dir / f"backup_seed{i}_2026090{i}_120000.db"
            _make_db(p)
            os.utime(p, (1_700_000_000 + i * 60, 1_700_000_000 + i * 60))

    def test_garde_les_n_plus_recents(self, manager):
        self._semer(manager, 5)
        manager._cleanup_old_backups(plancher=2)
        restants = sorted(p.name for p in manager.backup_dir.glob("backup_*.db"))
        assert restants == ["backup_seed3_20260903_120000.db", "backup_seed4_20260904_120000.db"]

    def test_ne_supprime_rien_sous_le_seuil(self, manager):
        self._semer(manager, 3)
        manager._cleanup_old_backups(plancher=10)
        assert len(list(manager.backup_dir.glob("backup_*.db"))) == 3

    def test_creation_plafonne_a_dix(self, manager):
        self._semer(manager, 12)
        manager.create_backup("nouveau")
        # 12 semés + 1 créé = 13, ramenés à 10 par le nettoyage automatique.
        assert len(db_mod.fichiers_de_sauvegarde(manager.backup_dir)) == 10

    def test_erreur_de_nettoyage_silencieuse(self, manager):
        """Un nettoyage qui échoue ne doit pas faire perdre le backup tout juste créé."""
        manager.backup_dir = _DossierCasse()
        manager._cleanup_old_backups(plancher=1)  # ne lève pas


class TestRetentionParAge:
    """Décision utilisateur 2026-10-10 : la rotation à 10 avait chassé en
    quelques heures la sauvegarde d'avant 23 fusions."""

    MAINTENANT = db_mod.datetime(2026, 10, 10, 12, 0)

    def _jours(self, *ages):
        return [self.MAINTENANT - db_mod.timedelta(days=a) for a in ages]

    def test_une_journee_chargee_ne_chasse_rien_de_la_semaine(self):
        dates = self._jours(*([0] * 15), 3, 6.9)
        assert db_mod.a_garder(dates, self.MAINTENANT) == set(range(17))

    def test_au_dela_de_30_jours_la_derniere_de_chaque_jour(self):
        # trois le même jour (il y a 40 j), une il y a 50 j
        d = self.MAINTENANT - db_mod.timedelta(days=40)
        dates = [d, d.replace(hour=8), d.replace(hour=18), self.MAINTENANT - db_mod.timedelta(50)]
        assert db_mod.a_garder(dates, self.MAINTENANT, plancher=0) == {2, 3}

    def test_au_dela_de_60_jours_la_derniere_de_chaque_semaine(self):
        lundi = db_mod.datetime(2026, 7, 6, 12)  # > 60 j
        dates = [lundi, lundi + db_mod.timedelta(days=2), lundi + db_mod.timedelta(days=7)]
        assert db_mod.a_garder(dates, self.MAINTENANT, plancher=0) == {1, 2}

    def test_les_etapes_48_h_puis_une_par_jour_le_reste_30_jours(self):
        """Décision utilisateur 2026-12-22 : large pour ce qui précède une fusion."""
        dates = self._jours(1.9, 5, 5.01, 5, 5.01, 29.9)
        gardes = db_mod.a_garder(dates, self.MAINTENANT, plancher=0, etapes={0, 1, 2})
        # Étapes de J-5 : seule la dernière du jour ; réparations de J-5 : toutes.
        assert gardes == {0, 1, 3, 4, 5}

    def test_le_plancher_garde_les_plus_recentes_quel_que_soit_leur_age(self):
        vieux = db_mod.datetime(2025, 1, 6, 12)
        dates = [vieux + db_mod.timedelta(minutes=i) for i in range(12)]  # même semaine
        assert db_mod.a_garder(dates, self.MAINTENANT) == set(range(2, 12))

    def test_nettoyage_sur_disque(self, manager):
        for nom, age in (
            ("recente", 1),
            ("before_fetch_tracks_20261000_100000", 10.2),
            ("before_fetch_tracks_20261000_120000", 10),
            ("before_repair_x_20261000_090000", 10.3),
            ("an", 400),
        ):
            p = manager.backup_dir / f"backup_{nom}.db"
            _make_db(p)
            t = (self.MAINTENANT - db_mod.timedelta(days=age)).timestamp()
            os.utime(p, (t, t))
        manager._cleanup_old_backups(plancher=0, maintenant=self.MAINTENANT)
        restants = sorted(p.name for p in manager.backup_dir.glob("backup_*.db"))
        assert restants == [
            "backup_an.db",
            "backup_before_fetch_tracks_20261000_120000.db",
            "backup_before_repair_x_20261000_090000.db",
            "backup_recente.db",
        ]


class TestRestauration:
    def test_aller_retour(self, manager):
        path = manager.create_backup("avant_merge")
        conn = sqlite3.connect(manager.db_path)
        conn.execute("DELETE FROM artists")
        conn.commit()
        conn.close()
        assert _read_artists(manager.db_path) == []

        assert manager.restore_backup(path) is True
        assert _read_artists(manager.db_path) == ["Jul"]

    def test_backup_de_securite_avant_ecrasement(self, manager):
        """La base courante est elle-même sauvée avant d'être écrasée : une
        restauration sur le mauvais backup reste rattrapable."""
        path = manager.create_backup("avant")
        conn = sqlite3.connect(manager.db_path)
        conn.execute("INSERT INTO artists (name) VALUES ('Nekfeu')")
        conn.commit()
        conn.close()

        manager.restore_backup(path)
        securite = manager.db_path.with_suffix(".db.before_restore")
        assert securite.exists()
        assert _read_artists(securite) == ["Jul", "Nekfeu"]  # l'état d'AVANT restauration

    def test_backup_introuvable(self, manager, tmp_path):
        assert manager.restore_backup(tmp_path / "fantome.db") is False

    def test_base_cible_inexistante(self, tmp_path):
        """Restaurer sur une installation neuve : pas de backup de sécurité à faire."""
        source = _make_db(tmp_path / "source.db")
        cible = tmp_path / "pas_encore.db"
        mgr = DatabaseBackupManager(str(cible), str(tmp_path / "backups"))
        assert mgr.restore_backup(source) is True
        assert _read_artists(cible) == ["Jul"]
        assert not cible.with_suffix(".db.before_restore").exists()

    def test_base_restauree_corrompue(self, manager, monkeypatch):
        path = manager.create_backup("avant")
        monkeypatch.setattr(DatabaseBackupManager, "_verify_backup", lambda self, p: False)
        assert manager.restore_backup(path) is False

    def test_erreur_de_copie(self, manager, monkeypatch):
        path = manager.create_backup("avant")
        monkeypatch.setattr(
            DatabaseBackupManager,
            "_sqlite_copy",
            staticmethod(lambda src, dest: (_ for _ in ()).throw(OSError("io"))),
        )
        assert manager.restore_backup(path) is False


class TestCompression:
    """2026-12-22 : 800 → 223 Mo ; une sauvegarde qu'on ne rouvre pas ne vaut rien."""

    def test_rien_d_autre_que_la_sauvegarde_ne_reste(self, manager):
        path = manager.create_backup("x")
        assert list(manager.backup_dir.iterdir()) == [path]

    def test_une_ancienne_sauvegarde_non_compressee_se_restaure(self, manager):
        vieille = _make_db(manager.backup_dir / "backup_x_20260901_120000.db", ("Oxmo",))
        assert manager.restore_backup(vieille) is True
        assert _read_artists(manager.db_path) == ["Oxmo"]

    @pytest.mark.parametrize("abime", ["tronquee", "octet"])
    def test_une_sauvegarde_abimee_ne_touche_pas_la_base(self, manager, abime):
        path = manager.create_backup("x")
        octets = bytearray(path.read_bytes())
        if abime == "tronquee":
            octets = octets[: len(octets) // 2]
        else:
            octets[len(octets) // 2] ^= 0xFF
        path.write_bytes(octets)
        assert manager.restore_backup(path) is False
        assert _read_artists(manager.db_path) == ["Jul"]
        assert not manager.db_path.with_suffix(".db.before_restore").exists()
        assert list(manager.backup_dir.iterdir()) == [path]

    def test_une_compression_infidele_leve(self, manager, monkeypatch):
        """La relecture compare les octets : le contrôle ne se croit pas sur parole."""
        vrai = db_mod.zstandard.ZstdDecompressor

        class _Menteur:
            def stream_reader(self, f):
                return vrai().stream_reader(io.BytesIO(db_mod.zstandard.compress(b"autre")))

        monkeypatch.setattr(db_mod.zstandard, "ZstdDecompressor", _Menteur)
        with pytest.raises(SauvegardeImpossible, match="ne se relit pas"):
            manager.create_backup("x")
        assert list(manager.backup_dir.iterdir()) == []

    def test_un_reste_de_copie_tuee_part_le_lendemain(self, manager):
        for nom, age in (("backup_vieux.db.part", 2), ("backup_neuf.db.part", 0)):
            p = manager.backup_dir / nom
            p.write_bytes(b"x")
            t = (db_mod.datetime.now() - db_mod.timedelta(days=age)).timestamp()
            os.utime(p, (t, t))
        manager._cleanup_old_backups()
        assert [p.name for p in manager.backup_dir.iterdir()] == ["backup_neuf.db.part"]


class TestInventaire:
    def test_liste_du_plus_recent_au_plus_ancien(self, manager):
        for i, nom in enumerate(
            ["backup_vieux_20260901_120000.db", "backup_neuf_20260902_120000.db"]
        ):
            p = manager.backup_dir / nom
            _make_db(p)
            os.utime(p, (1_700_000_000 + i * 60, 1_700_000_000 + i * 60))

        noms = [b["name"] for b in manager.list_backups()]
        assert noms == ["backup_neuf_20260902_120000.db", "backup_vieux_20260901_120000.db"]

    def test_nom_d_operation_extrait(self, manager):
        """L'opération est ce qui reste une fois le préfixe et l'horodatage retirés —
        y compris quand elle contient elle-même des underscores."""
        manager.create_backup("before_fetch_tracks")
        assert manager.list_backups()[0]["operation"] == "before_fetch_tracks"

    def test_champs_exposes(self, manager):
        manager.create_backup("x")
        info = manager.list_backups()[0]
        assert set(info) == {"path", "name", "size_mb", "created", "operation"}
        assert info["size_mb"] > 0

    def test_liste_vide(self, manager):
        assert manager.list_backups() == []

    def test_liste_en_erreur(self, manager):
        manager.backup_dir = _DossierCasse()
        assert manager.list_backups() == []

    def test_stats(self, manager):
        manager.create_backup("un")
        manager.create_backup("deux")
        stats = manager.get_backup_stats()
        assert stats["count"] == 2
        assert stats["total_size_mb"] > 0
        assert stats["latest"].startswith("backup_")
        assert stats["backup_dir"] == str(manager.backup_dir)

    def test_stats_sans_backup(self, manager):
        stats = manager.get_backup_stats()
        assert stats["count"] == 0
        assert stats["latest"] is None

    def test_stats_en_erreur(self, manager):
        manager.backup_dir = _DossierCasse()
        assert manager.get_backup_stats() == {}


class _DossierCasse:
    """Faux dossier dont le parcours échoue (disque HS, permission refusée…)."""

    def glob(self, pattern):
        raise OSError("dossier illisible")


def test_instance_globale_partagee(tmp_path, monkeypatch):
    created = []

    class _Manager(DatabaseBackupManager):
        def __init__(self):
            super().__init__(str(tmp_path / "music.db"), str(tmp_path / "backups"))
            created.append(self)

    monkeypatch.setattr(db_mod, "DatabaseBackupManager", _Manager)
    monkeypatch.setattr(db_mod, "_backup_manager", None)

    first = db_mod.get_backup_manager()
    assert db_mod.get_backup_manager() is first
    assert len(created) == 1
