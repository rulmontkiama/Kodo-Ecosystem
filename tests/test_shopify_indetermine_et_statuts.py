# -*- coding: utf-8 -*-
"""
Kōdo POS — Priorité aux fiches Shopify `active` face aux doublons `archived`/`draft`,
et consultation / acquittement des ventes Shopify au statut `INDETERMINE`.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import database_manager
from kodo_core.api.app import kodo_app
from kodo_core.api.session_manager import create_session_token
from kodo_core.services import startup_check
from kodo_core.sync import shopify as shopify_sync
from kodo_core.sync.shopify import ShopifySync, compter_file_attente
from tests.test_shopify_alignement_stock import BaseAlignement
from tests.test_shopify_sync import BaseTemporaire, MoteurBouchonne, REPONSE_LOCATIONS


class TestPrioriteFichesActivesShopify(BaseAlignement):
    """
    Cas client L'Adresse B (décembre 2026) : 348 SKU ressortaient en `SKU AMBIGUS` parce que
    d'anciennes fiches produits archivées ou en brouillon portaient encore le même SKU que la
    fiche active en boutique.
    """

    def test_comparaison_et_alignement_ignorent_les_doublons_archives_ou_brouillons(self):
        # Fiche archivée (item 901, stock 99) + fiche brouillon (item 902, stock 50) +
        # fiche active réelle (item 101, stock 2 alors que la caisse a 5 en M).
        self.etat["produits"] = [
            {
                "id": 10,
                "title": "Pull noir col demi-montant (ancienne collection)",
                "status": "archived",
                "variants": [
                    {"id": 1001, "sku": "CF-7907-1-M", "barcode": "", "option1": "M", "inventory_item_id": 901},
                    {"id": 1002, "sku": "CF-7907-1-L", "barcode": "", "option1": "L", "inventory_item_id": 903},
                ],
            },
            {
                "id": 11,
                "title": "Pull noir col demi-montant (brouillon)",
                "status": "draft",
                "variants": [
                    {"id": 1101, "sku": "CF-7907-1-M", "barcode": "", "option1": "M", "inventory_item_id": 902},
                ],
            },
            {
                "id": 12,
                "title": "Pull noir col demi-montant",
                "status": "active",
                "variants": [
                    {"id": 1201, "sku": "CF-7907-1-M", "barcode": "", "option1": "M", "inventory_item_id": 101},
                    {"id": 1202, "sku": "CF-7907-1-L", "barcode": "", "option1": "L", "inventory_item_id": 102},
                ],
            },
        ]
        self.etat["niveaux"] = {901: 99, 902: 50, 903: 99, 101: 2, 102: 3}

        rapport = ShopifySync().comparer_stock()
        self.assertEqual(rapport["resume"]["ambigues"], 0, "les doublons archivés/brouillons ne bloquent plus")
        self.assertEqual(rapport["resume"]["ecarts"], 1)
        par_taille = {l["taille"]: l for l in rapport["lignes"]}
        self.assertEqual(par_taille["M"]["etat"], "ecart")
        self.assertEqual(par_taille["M"]["quantiteSite"], 2)
        self.assertEqual(par_taille["L"]["etat"], "identique")

        statut, corps, _ = kodo_app.handle_request("POST", "/api/shopify/stock-align", {}, {}, {"confirmer": True})
        self.assertEqual(statut, 200, corps)
        self.assertEqual(self.ajustements_site(), [(101, 3)], "seule la variante ACTIVE reçoit l'ajustement")
        self.assertEqual(self.etat["niveaux"][901], 99, "la fiche archivée n'est jamais touchée")
        self.assertEqual(self.etat["niveaux"][902], 50, "la fiche brouillon n'est jamais touchée")
        self.assertEqual(self.etat["niveaux"][101], 5)

    def test_deux_fiches_actives_au_meme_sku_restent_signalees_ambigues(self):
        self.etat["produits"] = [
            {
                "id": 20,
                "title": "Pull doublon A",
                "status": "active",
                "variants": [{"id": 2001, "sku": "CF-7907-1-M", "barcode": "", "option1": "M", "inventory_item_id": 101}],
            },
            {
                "id": 21,
                "title": "Pull doublon B",
                "status": "active",
                "variants": [{"id": 2101, "sku": "CF-7907-1-M", "barcode": "", "option1": "M", "inventory_item_id": 201}],
            },
        ]
        self.etat["niveaux"] = {101: 2, 201: 2}
        rapport = ShopifySync().comparer_stock()
        par_taille = {l["taille"]: l for l in rapport["lignes"]}
        self.assertEqual(par_taille["M"]["etat"], "ambigu")

    def test_graphql_choisit_la_variante_active_meme_si_une_archivee_arrive_avant(self):
        moteur = MoteurBouchonne(
            {
                "locations.json": REPONSE_LOCATIONS,
                "graphql.json": {
                    "data": {
                        "productVariants": {
                            "edges": [
                                {
                                    "node": {
                                        "sku": "CF-7907-1-M",
                                        "barcode": "",
                                        "product": {"status": "ARCHIVED"},
                                        "inventoryItem": {"id": "gid://shopify/InventoryItem/901"},
                                    }
                                },
                                {
                                    "node": {
                                        "sku": "CF-7907-1-M",
                                        "barcode": "",
                                        "product": {"status": "DRAFT"},
                                        "inventoryItem": {"id": "gid://shopify/InventoryItem/902"},
                                    }
                                },
                                {
                                    "node": {
                                        "sku": "CF-7907-1-M",
                                        "barcode": "",
                                        "product": {"status": "ACTIVE"},
                                        "inventoryItem": {"id": "gid://shopify/InventoryItem/101"},
                                    }
                                },
                            ]
                        }
                    }
                },
            },
            store_url="boutique.myshopify.com",
            access_token="jeton",
        )
        self.assertEqual(moteur.find_inventory_item_id("CF-7907-1-M"), 101)

    def test_repli_rest_choisit_la_variante_active_meme_apres_une_archivee(self):
        moteur = MoteurBouchonne(
            {
                "locations.json": REPONSE_LOCATIONS,
                "graphql.json": {"errors": [{"message": "GraphQL indisponible"}]},
                "products.json": {
                    "products": [
                        {
                            "id": 1,
                            "status": "archived",
                            "variants": [{"sku": "CF-7907-1-M", "barcode": "", "inventory_item_id": 901}],
                        },
                        {
                            "id": 2,
                            "status": "active",
                            "variants": [{"sku": "CF-7907-1-M", "barcode": "", "inventory_item_id": 101}],
                        },
                    ]
                },
            },
            store_url="boutique.myshopify.com",
            access_token="jeton",
        )
        self.assertEqual(moteur.find_inventory_item_id("CF-7907-1-M"), 101)


class TestAcquittementVentesIndeterminees(BaseTemporaire):
    """Vérification et acquittement des ventes `INDETERMINE` via l'API de Paramètres › Shopify."""

    def setUp(self):
        super().setUp()
        self.regler_shopify("boutique.myshopify.com", "shpat_test")
        self.ecrire("INSERT OR REPLACE INTO Parametres (cle, valeur) VALUES (?, '0')",
                    (shopify_sync.PARAM_SEUIL_TICKETS,))
        p1 = self.creer_produit("CF-7957-4", "Pull en laine - surpiqure gris", [("M", 1)])
        p2 = self.creer_produit("200000002331", "Parfum Voyages", [("Taille Unique", 50)])
        self.s_pull = self.rows("SELECT id FROM Stocks WHERE id_produit = ?", (p1,))[0][0]
        self.s_parfum = self.rows("SELECT id FROM Stocks WHERE id_produit = ?", (p2,))[0][0]

        self.t1 = self.creer_ticket("TCK-2026-0277", [(self.s_pull, 1)])
        self.t2 = self.creer_ticket("TCK-2026-0278", [(self.s_parfum, 3), (self.s_pull, 1)])
        lignes_t1 = self.rows("SELECT id FROM Ventes_Details WHERE id_ticket = ?", (self.t1,))
        lignes_t2 = self.rows("SELECT id FROM Ventes_Details WHERE id_ticket = ? ORDER BY id", (self.t2,))
        self.vd_t1 = lignes_t1[0][0]
        self.vd_t2_indet = lignes_t2[0][0]
        # La 2e ligne de T2 n'a PAS encore été poussée du tout (absente de Shopify_Sync_Lignes).
        self.vd_t2_non_poussee = lignes_t2[1][0]

        for vd_id, t_id, sku, delta in (
            (self.vd_t1, self.t1, "CF-7957-4-M", -1),
            (self.vd_t2_indet, self.t2, "200000002331", -3),
        ):
            self.ecrire(
                "INSERT INTO Shopify_Sync_Lignes "
                "(id_vente_detail, id_ticket, code_barre, inventory_item_id, quantite_poussee, statut, date_heure) "
                "VALUES (?, ?, ?, 777, ?, 'INDETERMINE', '2026-11-27 11:43:32')",
                (vd_id, t_id, sku, delta),
            )
            self.ecrire(
                "INSERT INTO sync_queue "
                "(id_vente_detail, id_ticket, code_barre, delta, statut, tentatives, derniere_erreur, date_creation, date_maj) "
                "VALUES (?, ?, ?, ?, 'INDETERMINE', 1, 'aucune réponse de Shopify', "
                "'2026-11-27 11:43:32', '2026-11-27 11:43:32')",
                (vd_id, t_id, sku, delta),
            )

    def test_liste_les_lignes_indeterminees_avec_stock_caisse(self):
        statut, corps, _ = kodo_app.handle_request("GET", "/api/shopify/indeterminate", {}, {}, {})
        self.assertEqual(statut, 200)
        self.assertTrue(corps["success"])
        self.assertEqual(corps["count"], 2)
        par_vd = {l["idVenteDetail"]: l for l in corps["lines"]}
        self.assertEqual(par_vd[self.vd_t1]["numeroTicket"], "TCK-2026-0277")
        self.assertEqual(par_vd[self.vd_t1]["produit"], "Pull en laine - surpiqure gris")
        self.assertEqual(par_vd[self.vd_t1]["taille"], "M")
        self.assertEqual(par_vd[self.vd_t1]["delta"], -1)
        self.assertEqual(par_vd[self.vd_t1]["stockCaisse"], 1)
        self.assertEqual(par_vd[self.vd_t2_indet]["stockCaisse"], 50)

    def test_acquittement_refuse_sans_confirmation_ou_profil_non_gerant(self):
        # Sans confirmer: true -> 400
        statut, _, _ = kodo_app.handle_request("POST", "/api/shopify/indeterminate/acknowledge", {}, {}, {})
        self.assertEqual(statut, 400)

        # ids invalide -> 400
        statut, _, _ = kodo_app.handle_request(
            "POST", "/api/shopify/indeterminate/acknowledge", {}, {}, {"confirmer": True, "ids": ["x"]}
        )
        self.assertEqual(statut, 400)

        # Caissier (non-Gérant) -> 403
        jeton_caissier = create_session_token(user_id="2", user_name="Lucas", role="Caissier")
        statut, _, _ = kodo_app.handle_request(
            "POST",
            "/api/shopify/indeterminate/acknowledge",
            {},
            {"Authorization": f"Bearer {jeton_caissier}"},
            {"confirmer": True},
        )
        self.assertEqual(statut, 403)
        self.assertEqual(compter_file_attente()["indeterminate"], 2)

    def test_acquittement_passe_le_controle_shopify_au_vert_sans_cloturer_un_ticket_partiel(self):
        # Avant acquittement : le contrôle Shopify lève ATTENTION
        rapport_avant = startup_check.executer_controle(db_path=self.path, ecrire=False)
        avant = next(c for c in rapport_avant["controles"] if c["id"] == "shopify.file")
        self.assertEqual(avant["statut"], "attention")

        jeton_gerant = create_session_token(user_id="1", user_name="Camille", role="Gérant")
        statut, corps, _ = kodo_app.handle_request(
            "POST",
            "/api/shopify/indeterminate/acknowledge",
            {},
            {"Authorization": f"Bearer {jeton_gerant}"},
            {"confirmer": True},
        )
        self.assertEqual(statut, 200, corps)
        self.assertEqual(corps["acknowledged"], 2)
        self.assertEqual(corps["remaining"], 0)
        self.assertEqual(compter_file_attente()["indeterminate"], 0)

        # T1 (1 seule ligne, acquittée) passe à synced_shopify = 1 ;
        # T2 (contient encore une 2e ligne jamais poussée) reste à synced_shopify = 0 !
        sync_t = dict(self.rows("SELECT id, synced_shopify FROM Tickets WHERE id IN (?, ?)", (self.t1, self.t2)))
        self.assertEqual(sync_t[self.t1], 1)
        self.assertEqual(sync_t[self.t2], 0)

        # Après acquittement : le contrôle Shopify repasse immédiatement à OK
        rapport_apres = startup_check.executer_controle(db_path=self.path, ecrire=False)
        apres = next(c for c in rapport_apres["controles"] if c["id"] == "shopify.file")
        self.assertEqual(apres["statut"], "ok", apres)


class TestExportShopifyCustomRoute(BaseTemporaire):
    """Enregistrement disque du CSV Shopify sélectif (dernier arrivage / sélection manuelle)."""

    def test_enregistre_csv_selectif_et_assainit_le_nom_de_fichier(self):
        statut_vide, _, _ = kodo_app.handle_request(
            "POST", "/api/products/export/shopify-custom", {}, {}, {"filename": "test.csv", "content": "   "}
        )
        self.assertEqual(statut_vide, 400)

        csv_body = "Handle,Title,Variant SKU\npull-gris,Pull gris,CF-7957-4-M\n"
        statut, corps, _ = kodo_app.handle_request(
            "POST",
            "/api/products/export/shopify-custom",
            {},
            {},
            {"filename": "../../arrivage test 2026", "content": csv_body, "reveal": False},
        )
        self.assertEqual(statut, 200, corps)
        self.assertTrue(corps["success"])
        self.assertEqual(corps["filename"], "arrivage_test_2026.csv")
        self.assertTrue(corps["filePath"] and os.path.isfile(corps["filePath"]))
        try:
            with open(corps["filePath"], "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), csv_body)
        finally:
            if os.path.exists(corps["filePath"]):
                os.remove(corps["filePath"])


if __name__ == "__main__":
    unittest.main()
