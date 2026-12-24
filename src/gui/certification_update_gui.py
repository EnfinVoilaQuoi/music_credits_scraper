"""Interface graphique pour la mise à jour des certifications musicales"""

import webbrowser
from pathlib import Path
from tkinter import TclError, messagebox

import customtkinter as ctk

from src.concurrency.lifecycle import start_worker, stop_requested
from src.config import DATA_PATH
from src.presentation import certifs as presentation
from src.services import certifs
from src.services import certifs_maintenance as maintenance
from src.services.certifs import MISES_A_JOUR, MiseAJour  # noqa: F401 — ré-export
from src.utils.cert_normalize import drapeau, libelle_tronque
from src.utils.cert_trous import BRUTS_PAR_SOURCE as _BRUTS_PAR_SOURCE
from src.utils.logger import get_logger

logger = get_logger(__name__)


# `MiseAJour`, `MISES_A_JOUR` et `ligne_bilan` vivent dans `src/services/certifs`
# depuis 2026-09-14 (partagés avec la CLI) ; ré-exportés ici pour les tests.
_ligne_bilan = certifs.ligne_bilan


class CertificationUpdateDialog(ctk.CTkToplevel):
    """Fenêtre de gestion des mises à jour de certifications"""

    def __init__(
        self,
        parent,
        default_artist=None,
        artist_tracks=None,
        artist_albums=None,
        app=None,
    ):
        super().__init__(parent)

        # Fenêtre principale : donne accès à current_artist + data_manager pour
        # l'action « Appliquer à l'artiste courant » (E7h). None = action masquée.
        self.app = app
        self.default_artist = default_artist
        self.artist_tracks = artist_tracks or []  # Morceaux pour l'audit
        self.artist_albums = artist_albums or []  # Albums pour l'audit
        self.missing_periods = {}  # Stocke les périodes manquantes par source
        #: Travaux en cours, par CLÉ. Aucune ré-entrance n'était gardée et aucun
        #: bouton n'était désactivé : deux clics sur « Mettre à jour » lançaient
        #: deux sous-processus écrivant le MÊME CSV.
        self._en_cours: dict[str, str] = {}
        self._ferme = False
        self.title("Mise à jour des certifications")
        self.geometry("600x700")

        # Centrer la fenêtre
        self.update_idletasks()
        x = (self.winfo_screenwidth() // 2) - (300)
        y = (self.winfo_screenheight() // 2) - (350)
        self.geometry(f"600x700+{x}+{y}")

        self.lift()
        self.focus_force()

        # Fermer pendant un run faisait exploser `after` sur un widget détruit,
        # au milieu de la boucle de relais de `_run_streaming`.
        self.protocol("WM_DELETE_WINDOW", self._on_closing)

        self._create_widgets()
        self._update_status()

    def _on_closing(self):
        """Ferme, en prévenant les fils de fond qu'ils écrivent dans le vide."""
        self._ferme = True
        if self._en_cours:
            logger.info(f"Fenêtre certifs fermée pendant : {', '.join(self._en_cours.values())}")
        self.destroy()

    def _demarrer(self, cle: str, travail, libelle: str = "") -> bool:
        """Lance `travail` dans un fil, en refusant les lancements CONCURRENTS.

        Les clés se PARTAGENT volontairement : tout ce qui écrit un magasin
        porte « ecriture », de sorte qu'une validation (lecture seule) reste
        possible pendant une mise à jour, mais que deux écritures ne se croisent
        jamais sur les mêmes CSV.
        """
        if cle in self._en_cours:
            messagebox.showinfo(
                "Déjà en cours",
                f"« {self._en_cours[cle]} » n'est pas terminé.\n\n"
                "Attends la fin — deux traitements qui écrivent les mêmes "
                "fichiers en même temps se marcheraient dessus.",
                parent=self,
            )
            return False

        self._en_cours[cle] = libelle or cle

        def enveloppe():
            try:
                travail()
            finally:
                self._en_cours.pop(cle, None)

        start_worker(enveloppe)
        return True

    def _signaler_erreur(self, titre: str, message: str) -> None:
        """Erreur AUSSI visible qu'un succès (depuis un fil de fond).

        Les succès de validation/nettoyage ouvrent une fenêtre de rapport ; les
        échecs ne posaient qu'un `_set_progress` — un label de 20 px qui s'efface
        au bout de quelques secondes. Une messagebox reste, elle, jusqu'à ce
        qu'on la ferme. Le bandeau garde son rôle de trace courte.
        """
        self._set_progress(f"❌ {message}")
        if self._ferme:
            return
        self.after(0, lambda: messagebox.showerror(titre, message, parent=self))

    def _rafraichir_apres_ecriture(self):
        """Rafraîchit l'état APRÈS une écriture, en INVALIDANT ce qui a vieilli.

        `missing_periods` n'était jamais vidé : le pavé « périodes manquantes »
        survivait à un rescrape réussi, affiché sous un horodatage
        « Vérification : maintenant » qui le démentait dans la même fenêtre.
        Les trous se recalculent depuis les CSV, qui viennent de changer — les
        garder, c'est afficher la mesure d'avant sous la date d'après.
        """
        self.missing_periods.clear()
        self._update_status()

    def _create_widgets(self):
        """Crée l'interface graphique"""
        # Titre principal
        title_label = ctk.CTkLabel(
            self, text="📊 Gestionnaire de Certifications Musicales", font=("Arial", 20, "bold")
        )
        title_label.pack(pady=20)

        # Frame principal
        main_frame = ctk.CTkFrame(self)
        main_frame.pack(fill="both", expand=True, padx=20, pady=10)

        # Section état
        status_frame = ctk.CTkFrame(main_frame)
        status_frame.pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(status_frame, text="État des certifications", font=("Arial", 16, "bold")).pack(
            pady=10
        )

        self.status_text = ctk.CTkTextbox(status_frame, height=200)
        self.status_text.pack(fill="both", expand=True, padx=10, pady=10)

        # Section sources
        sources_frame = ctk.CTkFrame(main_frame)
        sources_frame.pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(
            sources_frame, text="Sources de certifications", font=("Arial", 16, "bold")
        ).pack(pady=10)

        # Boutons pour chaque source
        buttons_frame = ctk.CTkFrame(sources_frame)
        buttons_frame.pack(fill="x", padx=10, pady=10)

        # Une LIGNE PAR SOURCE, construites par une boucle. C'étaient quatre
        # blocs isomorphes de vingt lignes, où seuls variaient le libellé et la
        # couleur — la cinquième des six énumérations parallèles des quatre
        # sources qu'il fallait éditer pour en ajouter une. Le libellé et la
        # couleur restent ici : ce sont des choix d'affichage, ils n'ont rien à
        # faire dans un référentiel de données.
        for nom, pays, couleur in (
            ("SNEP", "France", "blue"),
            ("BRMA", "Belgique", "orange"),
            ("RIAA", "USA", "red"),
            # BPI n'a aucune préparation CDP, contrairement à BRMA : son site est
            # rendu côté serveur et un GET nu passe (mesuré). Lui coller la
            # plomberie navigateur « par symétrie » coûterait un Chrome pour rien.
            ("BPI", "UK", "#1f4e8c"),
        ):
            ligne = ctk.CTkFrame(buttons_frame)
            ligne.pack(fill="x", pady=5)

            ctk.CTkLabel(ligne, text=f"{drapeau(nom)} {nom} ({pays})").pack(side="left", padx=10)
            ctk.CTkButton(
                ligne,
                text="Mettre à jour",
                command=lambda n=nom: self._lancer_maj(n),
                width=120,
                fg_color=couleur,
            ).pack(side="right", padx=(5, 10), pady=5)
            ctk.CTkButton(
                ligne,
                # Le brut PARTOUT (SNEP comme les trois autres) : c'est lui qui
                # porte les trous et ce que « Nettoyer » corrige. Dit dans le
                # libellé pour lever l'ambiguïté d'avant (brut/clean selon la ligne).
                text="🔎 Valider le brut",
                command=lambda n=nom: self._check_source(n),
                width=130,
                fg_color="gray40",
                hover_color="gray30",
            ).pack(side="right", padx=5, pady=5)

        # SNEP par artiste : récupère le CSV complet via ?interprete=
        # (seul export SNEP encore complet depuis le changement du site)
        artist_frame = ctk.CTkFrame(buttons_frame)
        artist_frame.pack(fill="x", pady=5)

        ctk.CTkLabel(artist_frame, text="🌍 Certifs par artiste").pack(side="left", padx=10)
        ctk.CTkButton(
            artist_frame,
            text="Récupérer",
            command=self._fetch_artist_all_sources,
            width=110,
            fg_color="#1F6AA5",
        ).pack(side="right", padx=(5, 10), pady=5)
        ctk.CTkButton(
            artist_frame,
            text="🔎 Audit",
            command=self._audit_snep_artist,
            width=90,
            fg_color="gray40",
            hover_color="gray30",
        ).pack(side="right", padx=5, pady=5)
        # Plusieurs noms séparés par « ; » : un membre de groupe est crédité
        # sous son nom ET sous celui de sa formation (Shurik'N chez IAM), et
        # chercher un seul des deux ampute la moitié de sa discographie
        # certifiée. Depuis le lot « groupes », ce champ se remplit tout seul
        # depuis les formations CONFIRMÉES — il reste éditable, parce que la
        # base ne connaît pas toutes les formations du monde.
        self.artist_entry = ctk.CTkEntry(
            artist_frame, placeholder_text="Artiste (; pour un groupe)", width=170
        )
        self.artist_entry.pack(side="right", padx=5, pady=5)
        prerempli = self._noms_a_preremplir()
        if prerempli:
            self.artist_entry.insert(0, " ; ".join(prerempli))

        # Section actions globales
        actions_frame = ctk.CTkFrame(main_frame)
        actions_frame.pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(actions_frame, text="Actions globales", font=("Arial", 16, "bold")).pack(
            pady=10
        )

        global_buttons_frame = ctk.CTkFrame(actions_frame)
        global_buttons_frame.pack(fill="x", padx=10, pady=10)

        # Tout mettre à jour
        ctk.CTkButton(
            global_buttons_frame,
            text="🔄 Tout mettre à jour",
            command=self._update_all,
            fg_color="green",
            hover_color="darkgreen",
            width=150,
        ).pack(side="left", padx=5)

        # Appliquer à l'artiste courant (E7h) : rematch des CSV clean + save.
        # Masqué si la fenêtre est ouverte hors contexte artiste.
        if getattr(self, "app", None) is not None:
            ctk.CTkButton(
                global_buttons_frame,
                text="🎯 Appliquer à l'artiste courant",
                command=self._apply_to_current_artist,
                fg_color="#1F6AA5",
                width=200,
            ).pack(side="left", padx=5)

        # Actualiser l'état
        ctk.CTkButton(
            global_buttons_frame,
            text="🔍 Actualiser l'état",
            command=self._update_status,
            width=150,
        ).pack(side="left", padx=5)

        # Vérifier les périodes manquantes (gaps par mois) dans les CSV brut
        ctk.CTkButton(
            global_buttons_frame,
            text="🕳️ Vérifier périodes manquantes",
            command=self._check_missing_periods_all,
            width=220,
        ).pack(side="left", padx=5)

        # Fermer
        ctk.CTkButton(global_buttons_frame, text="Fermer", command=self.destroy, width=100).pack(
            side="right", padx=5
        )

        # Zone de progression
        self.progress_label = ctk.CTkLabel(main_frame, text="")
        self.progress_label.pack(pady=5)

    def _update_status(self):
        """Met à jour l'affichage de l'état"""
        try:
            from src.enrichment.cert_source import all_certification_sources

            status_text = presentation.texte_etat(
                [(s.name, s.freshness(), s.clean_path) for s in all_certification_sources()],
                self.missing_periods,
                Path(DATA_PATH) / "certifications",
            )
        except Exception as e:
            # Dernier ressort : construire l'état touche le code arbitraire de
            # chaque CertificationSource (freshness, fichiers) ; il ne doit
            # jamais laisser le panneau vide sans rien dire.
            logger.exception("Mise à jour de l'état des certifications")
            status_text = f"❌ Erreur: {e}"
        self.status_text.delete("0.0", "end")
        self.status_text.insert("0.0", status_text)

    def _apply_to_current_artist(self):
        """Rematche les certifs de l'artiste courant depuis les CSV clean puis
        persiste (E7h). Offline (matcher en mémoire) ; reset_cert_matcher pour
        repartir des CSV fraîchement mis à jour dans cette session."""
        app = getattr(self, "app", None)
        artist = getattr(app, "current_artist", None) if app else None
        if not artist or not getattr(artist, "tracks", None):
            messagebox.showinfo("Appliquer", "Aucun artiste courant chargé.", parent=self)
            return

        def run():
            try:
                bilan = certifs.appliquer(app.runtime, artist)
                n = bilan.certifies
            except Exception as e:
                logger.exception("Application des certifications à l'artiste courant")
                # `e` est effacé à la sortie du except → capture par défaut.
                self.after(
                    0,
                    lambda err=e: messagebox.showerror("Appliquer", f"Échec : {err}", parent=self),
                )
                return

            def done():
                messagebox.showinfo(
                    "Appliquer",
                    f"{n} morceau(x) certifié(s) pour {artist.name}.",
                    parent=self,
                )
                if hasattr(app, "_populate_tracks_table"):
                    app._populate_tracks_table()
                self._update_status()

            self.after(0, done)

        start_worker(run)

    def _update_snep(self):
        """Lance la mise à jour SNEP"""
        self._lancer_maj("SNEP")

    def _noms_a_preremplir(self) -> list[str]:
        """L'artiste courant, puis les formations sous lesquelles il est crédité.

        Seuls les liens `member_of` comptent : on cherche les certifications de
        l'artiste sous le nom de SES groupes, pas sous celui de ses membres — un
        groupe n'est pas crédité sous le nom de chacun d'eux. Les `alias`
        comptent aussi : ils désignent la même personne.

        Les liens sont ceux CONFIRMÉS à la main. Une formation devinée par un
        rapprochement de noms n'a rien à faire dans une URL de recherche.
        """
        from src.utils.cert_artist import noms_de_recherche

        principal = getattr(self, "default_artist", None) or ""
        artiste = getattr(self.app, "current_artist", None) if self.app else None
        if artiste and artiste.id and principal == artiste.name:
            return certifs.noms_de_recherche_pour(self.app.runtime, artiste)
        return noms_de_recherche(principal, [])

    def _noms_artiste(self) -> list[str]:
        """Les noms saisis, séparés par « ; ». Un seul nom reste un seul nom."""
        from src.utils.cert_artist import noms_de_recherche

        brut = self.artist_entry.get().split(";")
        return noms_de_recherche(brut[0] if brut else "", brut[1:])

    def _fetch_artist_all_sources(self):
        """Récup des certifs d'un artiste sur les QUATRE corps.

        Ils ne s'interrogent pas de la même façon, et ce n'est pas un choix
        d'architecture — c'est ce que chaque site permet :
          · SNEP `?interprete=` rend un CSV portant tous les paliers du titre ;
          · RIAA `?ar=` déplie la timeline (échelle DATÉE) sur ses DEUX onglets,
            classique et latin ;
          · BPI expose un ANNUAIRE d'ids (`/artists?q=`) et un filtre cumulatif :
            c'est la seule des quatre où le rapprochement de noms se fait CHEZ
            ELLE. Corollaire : une entité BPI est la chaîne de crédit facturée,
            donc « Sigala » y rend 18 entités, toutes retenues ;
          · Ultratop n'expose aucune recherche par artiste qui nous soit
            accessible (Cloudflare, seules les pages par année passent) : BRMA
            contribue par LECTURE du corpus, complet et continu depuis 1995.
        On le dit à l'écran plutôt que de laisser croire à une requête.
        """

        noms = self._noms_artiste()
        if not noms:
            messagebox.showwarning("Artiste manquant", "Saisis un nom d'artiste.", parent=self)
            return
        artist = getattr(self.app, "current_artist", None) if self.app else None

        def run():
            etiquette = " + ".join(noms)
            bilan = certifs.rechercher_artiste(
                noms,
                progres=self._set_progress,
                artiste=(
                    certifs.artiste_interroge(self.app.runtime, artist, noms) if artist else None
                ),
                should_stop=stop_requested,
            )
            self._set_progress(
                f"✅ Certifs récupérées pour {etiquette}"
                if bilan.complete
                else f"⚠️ Certifs {etiquette} : {bilan.motif}"
            )
            self.after(
                0,
                lambda: self._show_report_window(
                    f"Certifs par artiste — {etiquette}", bilan.rapport
                ),
            )
            self.after(500, self._update_status)

        start_worker(run)

    def _update_brma(self):
        """MàJ BRMA — Chrome préparé EN AMONT (cf. `MISES_A_JOUR`)."""
        self._lancer_maj("BRMA")

    def _update_bpi(self):
        """MàJ BPI : fenêtre glissante, en HTTP nu.

        Aucun navigateur, donc aucun repli CDP : le site est du htmx rendu côté
        serveur et un client non-navigateur y passe sans défi (mesuré le
        2026-09-07). C'est la source la plus légère des quatre.
        """
        self._lancer_maj("BPI")

    def _update_riaa(self):
        """MàJ RIAA : **headless d'abord, CDP en repli**.

        Le Chrome de debug était préparé à CHAQUE mise à jour, comme pour BRMA.
        C'était injustifié : mesuré le 2026-09-06, patchright headless passe sur
        riaa.com, profil chaud comme froid. Le coût n'était pas seulement un
        lancement de navigateur pour rien — cela faisait du CDP la route
        NORMALE, donc celle qu'on n'a jamais vue échouer, et qu'on avait oublié
        de vérifier après la refonte du scraper.

        Le repli sert aussi de DIAGNOSTIC : s'il réussit là où le headless a
        échoué, c'était bien un problème d'accès et non un parseur cassé.
        """
        self._lancer_maj("RIAA")

    def _audit_snep_artist(self):
        """Audite les certifs SNEP de l'artiste face à sa discographie :
        liste les certifs orphelines (rattachées à aucun morceau).

        L'audit confronte des certifs à la discographie CHARGÉE, qui est la
        discographie RÉUNIE de l'artiste courant (ses groupes compris). Il
        audite donc ses alias et ses GROUPES avec lui (`certifs.noms_d_audit_pour`),
        jamais ses collectifs, qui n'apportent que les morceaux où il est
        présent. Pour un autre nom que l'artiste courant, seul ce nom.
        """
        noms = self._noms_artiste()
        artist = noms[0] if noms else ""
        autres, ecartes = [], []
        courant = getattr(self.app, "current_artist", None) if self.app else None
        if courant and courant.id and artist == courant.name:
            tous, ecartes = certifs.noms_d_audit_pour(self.app.runtime, courant)
            autres = tous[1:]
        if not artist:
            messagebox.showwarning("Artiste manquant", "Saisis un nom d'artiste.", parent=self)
            return
        if not self.artist_tracks:
            messagebox.showinfo(
                "Discographie absente",
                "Aucune discographie chargée pour l'audit.\n"
                "Charge d'abord l'artiste dans la fenêtre principale, puis "
                "rouvre les certifications.",
                parent=self,
            )
            return

        def run():
            try:
                self._set_progress(f"🔎 Audit des certifs de {artist}...")
                constat = maintenance.auditer_artiste(
                    artist,
                    self.artist_tracks,
                    self.artist_albums,
                    autres_noms=autres,
                    ecartes=ecartes,
                )
                self._montrer(f"Audit certifs — {artist}", constat)
            except Exception as e:
                logger.exception(f"Audit des certifications de {artist}")
                self._signaler_erreur("Audit certifs", f"Erreur audit {artist} : {e}")

        start_worker(run)

    def _montrer(self, titre: str, constat: maintenance.Constat, actions: list | None = None):
        """Un `Constat` du service : bandeau et fenêtre de rapport (depuis un fil de fond)."""
        self._set_progress(constat.resume)
        if self._ferme:
            return
        self.after(0, lambda: self._show_report_window(titre, constat.texte, actions=actions))

    def _show_report_window(self, title: str, text: str, actions: list | None = None):
        """Affiche un rapport texte dans une fenêtre scrollable + bouton copier.

        `actions` : liste de couples `(libellé, callback)` ajoutés à côté de
        « Copier ». C'est par là que la fenêtre de VALIDATION donne accès au
        nettoyage et à la correction des libellés : ces deux actions ne se
        décident qu'au vu du rapport, les proposer ailleurs revenait à demander
        de choisir avant d'avoir lu.
        """
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.geometry("640x560")
        # Rester au-dessus de la fenêtre parente (sinon CTkToplevel s'ouvre
        # souvent DERRIÈRE la GUI). transient + topmost temporaire = passage
        # au premier plan fiable, puis on relâche le topmost pour ne pas
        # bloquer les autres fenêtres.
        win.transient(self)
        win.lift()
        win.attributes("-topmost", True)

        def _bring_to_front():
            win.lift()
            win.focus_force()
            win.attributes("-topmost", False)

        # délai court : laisse CTkToplevel finir son init avant le lift/focus
        win.after(200, _bring_to_front)

        ctk.CTkLabel(win, text=title, font=("Arial", 16, "bold")).pack(pady=10)

        box = ctk.CTkTextbox(win, font=("Consolas", 12))
        box.pack(fill="both", expand=True, padx=12, pady=8)
        box.insert("0.0", text)
        box.configure(state="disabled")

        btns = ctk.CTkFrame(win)
        btns.pack(fill="x", padx=12, pady=(0, 10))

        def copy():
            try:
                self.clipboard_clear()
                self.clipboard_append(text)
                self._set_progress("📋 Rapport copié")
            except TclError:
                pass  # presse-papier indisponible : copie best-effort

        ctk.CTkButton(btns, text="📋 Copier", command=copy, width=100).pack(side="left", padx=5)

        def _lancer(callback):
            # Refermer le rapport AVANT : l'action ouvre sa propre fenêtre, et
            # une boîte de dialogue qui s'empile derrière celle-ci passe pour
            # une absence de réponse.
            win.destroy()
            callback()

        for libelle, callback in actions or []:
            ctk.CTkButton(
                btns, text=libelle, command=lambda cb=callback: _lancer(cb), width=190
            ).pack(side="left", padx=5)
        ctk.CTkButton(btns, text="Fermer", command=win.destroy, width=100).pack(
            side="right", padx=5
        )

    def _editer_titres_corrompus(self):
        """Édite à la main les libellés SNEP porteurs d'un « ? ».

        La restauration automatique (`cert_normalize.restore_apostrophes`) ne
        touche QUE des contextes sûrs — élisions, contractions, mots en Œ connus.
        Mesuré sur le CSV réel : des 102 « ? » restants, l'écrasante majorité
        sont de vrais points d'interrogation (« QUI SAIT ? ») ; seule une poignée
        est corrompue. Les élargir par motif ferait plus de dégâts que de bien,
        d'où cette saisie.

        Ce qui est saisi ne va PAS dans le CSV : il part dans
        `manual_fixes.json` et est réappliqué à chaque « 🧹 Nettoyer » — une
        ré-importation SNEP ressert sinon le libellé fautif.
        """

        def preparer():
            try:
                libelles = maintenance.libelles_a_corriger(self._set_progress)
            except (OSError, ValueError) as e:
                self._signaler_erreur("Titres à corriger", f"Lecture impossible : {e}")
                return
            self._set_progress("")

            def ouvrir():
                if not libelles:
                    messagebox.showinfo(
                        "Titres à corriger",
                        "Aucun libellé cassé ou tronqué à arbitrer : ce que la restauration "
                        "automatique sait réparer l'est déjà.",
                        parent=self,
                    )
                    return
                self._fenetre_correction(libelles)

            self.after(0, ouvrir)

        self._demarrer("slugs", preparer, "Index des slugs SNEP")

    def _fenetre_correction(self, candidats: list[maintenance.Libelle]):
        """Fenêtre de saisie des corrections (une ligne par libellé).

        `Libelle.suggestion` = (titre reconstruit, lien) : ce que le slug du site
        sait d'un titre COUPÉ (`snep_slugs`). Pré-rempli dans le
        champ, accents et apostrophes à remettre à la main — le slug les a
        perdus — et le lien de la page pour vérifier.

        Deux décisions y sont possibles, et la seconde compte autant que la
        première : CORRIGER un libellé cassé, ou le VALIDER tel quel. Sans cette
        seconde, la liste ne décroît jamais — or la plupart des « ? » sont de
        vrais points d'interrogation (« ET ALORS ? », « YES, AND? ») et
        reviendraient éternellement demander un arbitrage déjà rendu.

        Ceux-là sont d'ailleurs MASQUÉS par défaut : un « ? » en fin de libellé
        ou suivi d'une espace est un point d'interrogation, pas une corruption.
        Seuls les « ? » ENTRE DEUX LETTRES sont montrés d'emblée.
        """
        win = ctk.CTkToplevel(self)
        win.title("Corriger les libellés")
        win.geometry("980x620")
        win.transient(self)
        win.lift()
        win.attributes("-topmost", True)
        win.after(200, lambda: (win.lift(), win.focus_force(), win.attributes("-topmost", False)))

        ctk.CTkLabel(
            win,
            text="Libellés SNEP cassés ou tronqués",
            font=("Arial", 16, "bold"),
        ).pack(pady=(12, 2))
        suspects = [c for c in candidats if c[0]]
        legitimes = [c for c in candidats if not c[0]]

        ctk.CTkLabel(
            win,
            text=(
                "Deux champs : ARTISTE puis TITRE ; le champ encadré est celui à revoir.\n"
                "Orange = « ? » corrompu · Bleu = libellé COUPÉ par la source "
                "(il manque du texte).\n"
                "« ✓ correct » mémorise que le libellé est BON tel quel : il ne "
                "reviendra plus.\n"
                "Les corrections sont réappliquées à chaque « 🧹 Nettoyer »."
            ),
            justify="left",
        ).pack(pady=(0, 8))

        montrer_legitimes = ctk.BooleanVar(value=not suspects)
        zone = ctk.CTkScrollableFrame(win)

        def remplir():
            for enfant in zone.winfo_children():
                enfant.destroy()
            saisies.clear()
            visibles = suspects + (legitimes if montrer_legitimes.get() else [])
            for candidat in visibles:
                _ligne_correction(candidat)

        ctk.CTkCheckBox(
            win,
            text=(
                f"Afficher aussi les {len(legitimes)} libellé(s) dont le « ? » est "
                "probablement un vrai point d'interrogation"
            ),
            variable=montrer_legitimes,
            command=lambda: remplir(),
        ).pack(anchor="w", padx=16, pady=(0, 6))

        zone.pack(fill="both", expand=True, padx=12, pady=6)

        # DEUX champs, artiste et titre : le défaut est tantôt dans l'un, tantôt
        # dans l'autre (« DES?REE — LIFE » : c'est l'ARTISTE qui est corrompu ;
        # « LES T — QU'EST-CE QU'ON S'FAIT CHIER » : c'est lui qui est coupé).
        # N'offrir que le titre demandait de corriger ce qui n'était pas cassé.
        saisies = []

        def _ligne_correction(candidat):
            suspect, artiste, titre, correction, suggestion = candidat
            ligne = ctk.CTkFrame(zone)
            ligne.pack(fill="x", pady=3)
            ctk.CTkLabel(
                ligne,
                text="⚠️" if suspect else "  ",
                width=24,
                text_color="#FFA500" if suspect else None,
            ).pack(side="left", padx=(6, 0))

            champs = {}
            for cle, valeur in (("artist", artiste), ("title", titre)):
                # Deux défauts, deux couleurs : ils n'appellent pas le même
                # geste. Un « ? » se remplace par le bon caractère ; un libellé
                # coupé demande de retrouver le texte manquant, que la donnée ne
                # porte nulle part — c'est une recherche, pas une frappe.
                corrompu = "?" in valeur
                couleur = (
                    "#FFA500" if corrompu else ("#3B8ED0" if libelle_tronque(valeur) else None)
                )
                champ = ctk.CTkEntry(
                    ligne,
                    width=300,
                    # Le champ à corriger saute aux yeux ; l'autre reste
                    # modifiable, mais n'attire pas l'attention.
                    border_color=couleur,
                    border_width=2 if couleur else 1,
                )
                sugg = suggestion if cle == "title" else None
                champ.insert(0, (correction or {}).get(cle) or (sugg[0] if sugg else valeur))
                champ.pack(side="left", padx=6, pady=4)
                champs[cle] = champ
                if sugg:
                    lien = ctk.CTkLabel(
                        ligne, text="↗ slug", text_color="#3B8ED0", cursor="hand2", width=50
                    )
                    lien.pack(side="left", padx=(0, 4))
                    lien.bind("<Button-1>", lambda _e, url=sugg[1]: webbrowser.open(url))

            correct = ctk.BooleanVar(value=False)
            ctk.CTkCheckBox(ligne, text="✓ correct", variable=correct, width=90).pack(
                side="left", padx=(10, 6)
            )
            saisies.append((artiste, titre, champs, correct))

        remplir()

        def enregistrer():
            n_corrections, n_acceptes = maintenance.enregistrer_libelles(
                maintenance.Decision(
                    artiste, titre, champs["artist"].get(), champs["title"].get(), correct.get()
                )
                for artiste, titre, champs, correct in saisies
            )
            win.destroy()
            messagebox.showinfo(
                "Libellés à corriger",
                f"{n_corrections} correction(s) et {n_acceptes} libellé(s) validé(s) "
                "tels quels.\n\nLance « 🧹 Nettoyer » sur le SNEP pour appliquer "
                "les corrections au CSV.",
                parent=self,
            )
            self._set_progress(f"✏️ {n_corrections} correction(s), {n_acceptes} validation(s)")

        barre = ctk.CTkFrame(win)
        barre.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkButton(barre, text="💾 Enregistrer", command=enregistrer, width=140).pack(
            side="left", padx=5
        )
        ctk.CTkButton(barre, text="Fermer", command=win.destroy, width=100).pack(
            side="right", padx=5
        )

    def _check_source(self, nom: str):
        """Valide le CSV BRUT d'une source, affiche le rapport et propose les
        suites : nettoyer, corriger les libellés (SNEP), combler les trous."""

        def run():
            try:
                self._set_progress(f"🔎 Validation du CSV {nom}...")
                constat = maintenance.valider(nom)
                actions = [("🧹 Nettoyer", lambda: self._nettoyer(nom))]
                if nom == "SNEP":
                    actions.append(("✏️ Corriger les libellés", self._editer_titres_corrompus))
                # Le rattrapage n'apparaît QUE s'il y a des trous : proposer une
                # action sans objet, c'est laisser croire qu'il y a à faire.
                if constat.trous:
                    actions.append(
                        (
                            "🕳️ Rescraper les périodes",
                            lambda: self._rescraper_periodes(nom, constat.trous),
                        )
                    )
                self._montrer(f"Validation CSV {nom}", constat, actions)
            except Exception as e:
                logger.exception(f"Validation du CSV {nom}")
                self._signaler_erreur(f"Validation {nom}", f"Erreur validation {nom} : {e}")

        start_worker(run)

    def _rescraper_periodes(self, source: str, gaps: list[str]):
        """Relance la collecte sur les mois signalés par la validation, après accord."""
        plan = maintenance.plan_de_rattrapage(source, gaps)
        if not plan.commandes:
            messagebox.showinfo(f"Rescraper {source}", "Aucune période ciblable.", parent=self)
            return
        if not messagebox.askyesno(
            f"Rescraper {source}",
            f"{plan.apercu}\n\nLancer ? (les données sont fusionnées, jamais remplacées)",
            parent=self,
        ):
            return

        def travail():
            bilan = maintenance.rattraper(
                source, plan.commandes, progres=self._set_progress, should_stop=stop_requested
            )
            if bilan.complete:
                self._set_progress(f"✅ {source} : {len(bilan.lignes)} période(s) relancée(s)")
            else:
                self._signaler_erreur(f"Rescraper {source}", f"{source} : {bilan.motif}")
            self.after(500, self._update_status)

        start_worker(travail)

    def _nettoyer(self, source: str):
        """À blanc → rapport → confirmation → application, pour les quatre sources."""

        def executer(appliquer: bool, titre: str, bandeau: str, suite):
            def run():
                try:
                    self._set_progress(f"🧹 {source} : {bandeau}…")
                    suite(titre, maintenance.nettoyer(source, appliquer=appliquer))
                except Exception as e:
                    logger.exception(f"Nettoyage du CSV {source}")
                    self._signaler_erreur(f"Nettoyage {source}", f"Erreur nettoyage {source} : {e}")

            start_worker(run)

        def applique(titre, constat):
            self._montrer(titre, constat)
            self.after(500, self._update_status)

        def appliquer():
            executer(True, f"Nettoyage CSV {source} — appliqué", "nettoyage en cours", applique)

        def apercu(titre, constat):
            # Inutile de proposer une réécriture qui ne changerait rien.
            a_faire = constat.ok and not constat.deja_propre
            self._montrer(
                titre, constat, [("✅ Appliquer le nettoyage", appliquer)] if a_faire else None
            )

        executer(False, f"Nettoyage CSV {source} — aperçu", "analyse (aperçu)", apercu)

    def _update_all(self):
        """Les quatre sources, EN SÉRIE et avec leurs vrais arguments.

        Elles étaient lancées par `_run_script_sync(script)` **sans aucun
        argument** : BRMA et RIAA partaient en mode interactif, BPI affichait son
        aide et sortait en 0 — et la fenêtre annonçait « Toutes les mises à jour
        terminées ! ». En série et non en parallèle : quatre sous-processus
        écrivant leurs CSV en même temps ne se surveillent pas l'un l'autre.
        """

        def update_all():
            bilan = certifs.mettre_a_jour(
                should_stop=stop_requested,
                progres=self._set_progress,
            )
            echecs = bilan.echecs
            self._set_progress(
                f"❌ {len(echecs)}/{len(bilan.lignes)} source(s) en échec"
                if echecs
                else "Toutes les mises à jour terminées !"
            )
            self.after(3000, lambda: self._set_progress(""))
            self.after(500, self._rafraichir_apres_ecriture)
            rapport = "\n".join(bilan.lignes)
            self.after(
                0,
                lambda: (messagebox.showerror if echecs else messagebox.showinfo)(
                    "Mise à jour de toutes les sources", rapport, parent=self
                ),
            )

        self._demarrer("maj-toutes", update_all)

    def _executer_maj(self, nom: str) -> tuple[int, str]:
        """Met à jour UNE source, de façon SYNCHRONE (service `certifs.executer_maj`).

        BRMA sans Chrome de debug : le SCRIPT refuse de partir (code 1) et le
        dit dans sa sortie, que le dialogue d'erreur relaie — la fenêtre n'a plus
        à préparer Chrome ni à avertir de son côté."""
        return certifs.executer_maj(nom, progres=self._set_progress)

    def _lancer_maj(self, nom: str):
        """Un bouton de mise à jour : le corps ci-dessus, dans un fil, avec dialogue."""

        def run_script():
            try:
                code, sortie = self._executer_maj(nom)
                if code == 0:
                    self._set_progress(f"✅ Mise à jour {nom} réussie")
                    self.after(500, self._rafraichir_apres_ecriture)
                    # Retour visible, DÉBRUITÉ : la console garde le détail.
                    summary = presentation.resume_humain(sortie) or "Mise à jour terminée."
                    self.after(
                        0,
                        lambda: messagebox.showinfo(f"Mise à jour {nom}", summary, parent=self),
                    )
                else:
                    error_msg = (
                        presentation.resume_humain(sortie, lignes_max=12) or "Erreur inconnue"
                    )
                    self._set_progress(f"❌ Erreur {nom}: {error_msg[:50]}...")
                    logger.error(f"Erreur mise à jour {nom}: {error_msg}")
                    self.after(
                        0,
                        lambda: messagebox.showerror(
                            f"Erreur {nom}", error_msg[-600:], parent=self
                        ),
                    )
                self.after(3000, lambda: self._set_progress(""))
            except Exception as e:
                logger.exception(f"Erreur lors de la mise à jour {nom}")
                self._set_progress(f"❌ Erreur: {e}")
                self.after(3000, lambda: self._set_progress(""))

        self._demarrer(f"maj-{nom}", run_script)

    def _set_progress(self, message: str):
        """Met à jour le message de progression (depuis n'importe quel fil)."""
        if self._ferme:
            return

        def update():
            self.progress_label.configure(text=message)

        self.after(0, update)

    def _check_missing_periods_all(self):
        """Cherche les périodes manquantes des quatre sources, EN UN SEUL fil.

        Il en lançait QUATRE d'un coup, qui écrivaient tous dans
        `self.missing_periods` puis réécrivaient la même `CTkTextbox` — depuis
        leur propre fil, qui plus est. Quatre fils Tcl non synchronisés sur le
        même widget.
        """

        def travail():
            for nom in _BRUTS_PAR_SOURCE:
                if stop_requested() or self._ferme:
                    return
                self._analyser_trous(nom)
            # UN seul rendu, sur le fil Tk : `_update_status` touche la textbox.
            self.after(0, self._update_status)

        self._demarrer("trous", travail, "Vérification des périodes manquantes")

    def _analyser_trous(self, source_name: str) -> None:
        """Les périodes manquantes d'UNE source, depuis son brut — distinct de
        l'audit PAR ARTISTE."""
        self._set_progress(f"🔍 Analyse de {source_name}...")
        infos = maintenance.trous(source_name)
        self.missing_periods[source_name] = infos
        if infos.get("erreur"):
            self._set_progress(f"❌ {source_name}: {infos['erreur']}")
        elif infos["gaps"]:
            self._set_progress(
                f"⚠️ {source_name}: {len(infos['gaps'])} période(s) manquante(s) détectée(s)"
            )
        else:
            self._set_progress(f"✅ {source_name}: Aucune période manquante")
