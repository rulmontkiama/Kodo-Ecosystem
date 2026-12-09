# -*- coding: utf-8 -*-
"""
Tests de fiabilité pour :
1. `Shopify_Liens` (liaison persistante par `inventory_item_id`, résistante au renommage de SKU sur Shopify
   et cloisonnée par domaine `.myshopify.com`).
2. `POST /api/shopify/publish` (publication directe sans fichier CSV : création de fiche brouillon/active,
   ajout des seules tailles manquantes sans doublon sur une fiche existante, et refus clair 403 si la
   portée `write_products` manque).
"""
import os
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import database_manager  # noqa: E402
from database_manager import get_connection, initialiser_db  # noqa: E402
from kodo_core.api.routes.products_routes import handle_products_request  # noqa: E402
from kodo_core.api.routes.system_routes import handle_system_request  # noqa: E402
from kodo_core.db import shopify_alignement, shopify_liens  # noqa: E402
from kodo_core.sync.shopify import ShopifySync  # noqa: E402


class FakeShopifyMemory:
    """Simule en mémoire les routes REST/GraphQL Shopify nécessaires aux tests de publication et liaison."""

    def __init__(self):
        self.location_id = 777
        self.next_product_id = 9000
        self.next_variant_id = 50000
        self.next_item_id = 80000
        self.products = []  # [{id, title, status, variants: [{id, inventory_item_id, sku, barcode, option1, title}]}]
        self.levels = {}    # {inventory_item_id: int}
        self.forbid_write_products = False

    def handle(self, engine: ShopifySync, endpoint: str, method: str = "GET", data=None, **kwargs):
        parsed = urllib.parse.urlparse(endpoint)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if method == "GET" and path == "locations.json":
            return {"locations": [{"id": self.location_id, "name": "Boutique", "active": True}]}

        if method == "GET" and path == "products.json":
            if "since_id" in qs:
                return {"products": []}
            return {"products": self.products}

        if method == "GET" and path == "inventory_levels.json":
            raw_ids = (qs.get("inventory_item_ids") or [""])[0]
            wanted = [int(x) for x in raw_ids.split(",") if x.strip().isdigit()]
            out = []
            for iid in wanted:
                if iid in self.levels:
                    out.append({
                        "inventory_item_id": iid,
                        "location_id": self.location_id,
                        "available": self.levels[iid],
                    })
            return {"inventory_levels": out}

        if method == "POST" and path == "graphql.json":
            query_str = (data or {}).get("query") or ""
            variables = (data or {}).get("variables") or {}
            if "productVariants" in query_str:
                q = str(variables.get("query") or "")
                # Extraction du terme sku:<terme>
                terme = q.split("sku:")[-1].split(" OR ")[0].strip().strip('"')
                edges = []
                for p in self.products:
                    for v in p["variants"]:
                        if v.get("sku") == terme or (v.get("barcode") and v.get("barcode") == terme):
                            edges.append({
                                "node": {
                                    "sku": v.get("sku") or "",
                                    "barcode": v.get("barcode") or "",
                                    "product": {"status": (p.get("status") or "active").upper()},
                                    "inventoryItem": {"id": f"gid://shopify/InventoryItem/{v['inventory_item_id']}"},
                                }
                            })
                return {"data": {"productVariants": {"edges": edges}}}
            if "inventoryAdjustQuantities" in query_str:
                changes = ((variables.get("input") or {}).get("changes")) or []
                for ch in changes:
                    iid = int(str(ch["inventoryItemId"]).split("/")[-1])
                    self.levels[iid] = int(self.levels.get(iid, 0)) + int(ch["delta"])
                return {"data": {"inventoryAdjustQuantities": {"userErrors": [], "inventoryAdjustmentGroup": {"createdAt": "2026-12-09T23:00:00Z"}}}}

        if method == "POST" and path == "inventory_levels/set.json":
            iid = int(data["inventory_item_id"])
            self.levels[iid] = int(data["available"])
            return {"inventory_level": {"inventory_item_id": iid, "available": self.levels[iid]}}

        if method == "POST" and path == "inventory_levels/adjust.json":
            iid = int(data["inventory_item_id"])
            self.levels[iid] = int(self.levels.get(iid, 0)) + int(data["available_adjustment"])
            return {"inventory_level": {"inventory_item_id": iid, "available": self.levels[iid]}}

        if method == "POST" and path == "products.json":
            if self.forbid_write_products:
                engine._dernier_code_http = 403
                engine.dernier_echec = "http"
                engine.dernier_echec_detail = "403 : This action requires merchant approval for write_products scope."
                return None
            p_in = (data or {}).get("product") or {}
            pid = self.next_product_id
            self.next_product_id += 1
            created_variants = []
            for v_in in p_in.get("variants") or []:
                vid = self.next_variant_id
                self.next_variant_id += 1
                iid = self.next_item_id
                self.next_item_id += 1
                opt1 = v_in.get("option1") or "Default Title"
                v_obj = {
                    "id": vid,
                    "product_id": pid,
                    "inventory_item_id": iid,
                    "sku": v_in.get("sku") or "",
                    "barcode": v_in.get("barcode") or "",
                    "price": v_in.get("price") or "0.00",
                    "option1": opt1,
                    "title": opt1,
                }
                self.levels[iid] = 0
                created_variants.append(v_obj)
            prod_obj = {
                "id": pid,
                "title": p_in.get("title") or "",
                "status": p_in.get("status") or "draft",
                "variants": created_variants,
            }
            self.products.append(prod_obj)
            return {"product": prod_obj}

        if method == "POST" and path.startswith("products/") and path.endswith("/variants.json"):
            if self.forbid_write_products:
                engine._dernier_code_http = 403
                engine.dernier_echec = "http"
                engine.dernier_echec_detail = "403 : write_products scope required"
                return None
            spid = int(path.split("/")[1])
            prod_obj = next((p for p in self.products if p["id"] == spid), None)
            if prod_obj is None:
                engine._dernier_code_http = 404
                return None
            v_in = (data or {}).get("variant") or {}
            vid = self.next_variant_id
            self.next_variant_id += 1
            iid = self.next_item_id
            self.next_item_id += 1
            opt1 = v_in.get("option1") or "Default Title"
            v_obj = {
                "id": vid,
                "product_id": spid,
                "inventory_item_id": iid,
                "sku": v_in.get("sku") or "",
                "barcode": v_in.get("barcode") or "",
                "price": v_in.get("price") or "0.00",
                "option1": opt1,
                "title": opt1,
            }
            self.levels[iid] = 0
            prod_obj["variants"].append(v_obj)
            return {"variant": v_obj}

        raise AssertionError(f"Appel Shopify non simulé : {method} {endpoint}")


class TestShopifyLiensEtPublication(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "kodo_pub.db")
        self._orig_db = database_manager.DB_NAME
        database_manager.DB_NAME = self.db
        os.environ["KODO_DB_PATH"] = self.db
        initialiser_db()

        conn = get_connection()
        c = conn.cursor()
        for cle, val in (
            ("shopify_store_url", "boutique-test.myshopify.com"),
            ("shopify_access_token", "shpat_test_123"),
            ("shopify_auto_sync", "1"),
        ):
            c.execute("INSERT OR REPLACE INTO Parametres (cle, valeur) VALUES (?, ?)", (cle, val))
        conn.commit()
        conn.close()

        self.fake = FakeShopifyMemory()
        self._patcher = mock.patch.object(
            ShopifySync,
            "make_request",
            autospec=True,
            side_effect=self.fake.handle,
        )
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        database_manager.DB_NAME = self._orig_db
        os.environ.pop("KODO_DB_PATH", None)
        for suf in ("", "-wal", "-shm"):
            try:
                os.remove(self.db + suf)
            except OSError:
                pass

    def test_publication_cree_fiche_puis_ajoute_nouvelle_taille_sans_doublon(self):
        code, rep = handle_products_request(
            "POST",
            "/api/products",
            {},
            {"name": "Pull Cachemire", "category": "PULLS", "price": 89.0, "barcode": "PC900", "sizes": "S:2 | M:4"},
        )
        self.assertEqual(code, 200, rep)
        pid = int(rep["productId"])

        # 1) Publication initiale en brouillon -> crée 1 seule fiche avec S=2 et M=4
        code_pub, rep_pub = handle_system_request(
            "POST",
            "/api/shopify/publish",
            {},
            {"confirmer": True, "productIds": [pid], "status": "draft"},
            {},
        )
        self.assertEqual(code_pub, 200, rep_pub)
        self.assertEqual(rep_pub["bilan"]["produitsCrees"], 1)
        self.assertEqual(rep_pub["bilan"]["variantesCreees"], 2)
        self.assertEqual(len(self.fake.products), 1)
        self.assertEqual(self.fake.products[0]["status"], "draft")
        v_s, v_m = self.fake.products[0]["variants"]
        self.assertEqual(self.fake.levels[v_s["inventory_item_id"]], 2)
        self.assertEqual(self.fake.levels[v_m["inventory_item_id"]], 4)

        # 2) Le commerçant ajoute une taille XL:3 en réassort et modifie M:4 -> M:7
        code_up, _ = handle_products_request(
            "POST",
            "/api/products",
            {},
            {"id": pid, "name": "Pull Cachemire", "category": "PULLS", "price": 89.0, "barcode": "PC900", "sizes": "S:2 | M:7 | XL:3"},
        )
        self.assertEqual(code_up, 200)

        code_pub2, rep_pub2 = handle_system_request(
            "POST",
            "/api/shopify/publish",
            {},
            {"confirmer": True, "productIds": [pid]},
            {},
        )
        self.assertEqual(code_pub2, 200, rep_pub2)
        self.assertEqual(len(self.fake.products), 1, "aucun doublon de fiche produit ne doit être créé")
        self.assertEqual(rep_pub2["bilan"]["produitsCrees"], 0)
        self.assertEqual(rep_pub2["bilan"]["produitsCompletes"], 1)
        self.assertEqual(rep_pub2["bilan"]["variantesCreees"], 1)
        self.assertEqual(len(self.fake.products[0]["variants"]), 3)
        v_xl = self.fake.products[0]["variants"][2]
        self.assertEqual(v_xl["option1"], "XL")
        self.assertEqual(self.fake.levels[v_xl["inventory_item_id"]], 3)
        self.assertEqual(self.fake.levels[v_m["inventory_item_id"]], 7, "la taille existante M est aussi alignée")

    def test_liaison_par_id_survit_au_renommage_du_sku_sur_shopify_et_isole_les_domaines(self):
        code, rep = handle_products_request(
            "POST",
            "/api/products",
            {},
            {"name": "Veste Laine", "price": 120.0, "barcode": "VL100", "sizes": "M:5 | L:2"},
        )
        self.assertEqual(code, 200)
        pid = int(rep["productId"])

        # Publication initiale -> mémorise `Shopify_Liens`
        handle_system_request("POST", "/api/shopify/publish", {}, {"confirmer": True, "productIds": [pid]}, {})
        v_m = self.fake.products[0]["variants"][0]
        iid_m = v_m["inventory_item_id"]
        self.assertEqual(self.fake.levels[iid_m], 5)

        # Le client renomme le titre ET modifie le SKU directement dans l'admin Shopify !
        self.fake.products[0]["title"] = "Veste Laine Hiver Édition Limitée"
        v_m["sku"] = "SKU-PERSO-CLIENT-999"

        # Réassort de +3 sur M dans Kōdo -> doit quand même trouver et mettre à jour `iid_m` (5 -> 8) !
        code_mvt, _ = handle_products_request(
            "POST",
            "/api/stock/mouvements",
            {},
            {"product_id": pid, "taille": "M", "sens": "entree", "motif": "reception_fournisseur", "quantite": 3},
        )
        self.assertEqual(code_mvt, 200)

        bilan_align = ShopifySync().aligner_lignes_modifiees()
        self.assertEqual(bilan_align["ajustees"], 1, bilan_align)
        self.assertEqual(self.fake.levels[iid_m], 8)

        # La comparaison la voit toujours « identique » grâce à l'ID mémorisé
        comp = ShopifySync().comparer_stock()
        ligne_m = next(l for l in comp["lignes"] if l["produitId"] == pid and l["taille"] == "M")
        self.assertEqual(ligne_m["etat"], "identique")
        self.assertEqual(ligne_m["quantiteSite"], 8)

        # Si on change de boutique `.myshopify.com`, l'ancien ID n'est jamais réutilisé à tort
        conn = get_connection()
        conn.execute("UPDATE Parametres SET valeur = 'autre-boutique.myshopify.com' WHERE cle = 'shopify_store_url'")
        conn.commit()
        sid_m = ligne_m["stockId"]
        self.assertIsNone(shopify_liens.lire_item(conn.cursor(), sid_m, "autre-boutique.myshopify.com"))
        conn.close()

    def test_refus_403_write_products_retourne_message_clair(self):
        self.fake.forbid_write_products = True
        _, rep = handle_products_request(
            "POST", "/api/products", {}, {"name": "Chemise", "price": 55.0, "barcode": "CH1", "sizes": "M:2"}
        )
        code_pub, rep_pub = handle_system_request(
            "POST",
            "/api/shopify/publish",
            {},
            {"confirmer": True, "productIds": [int(rep["productId"])]},
            {},
        )
        self.assertEqual(code_pub, 403)
        self.assertTrue(rep_pub.get("scopeMissing"))
        self.assertIn("write_products", rep_pub.get("error", ""))


if __name__ == "__main__":
    unittest.main()
