# -*- coding: utf-8 -*-
"""
Liaison persistante par identifiants internes Shopify (`Shopify_Liens`) — Kōdo POS.

Pourquoi ce module existe
-------------------------
Tant que Kōdo ne retrouvait une variante en ligne que par son SKU texte, renommer ou corriger un
SKU dans l'administration Shopify cassait aussitôt la synchronisation de cette taille.

Dès qu'une ligne de stock (`Stocks.id`) est appairée de façon unique à une variante Shopify (lors
d'une comparaison, d'un alignement, d'une vente poussée ou d'une publication directe depuis Kōdo),
son `inventory_item_id` (ainsi que `variant_id` et `shopify_product_id` lorsqu'ils sont connus) est
mémorisé pour le domaine `.myshopify.com` actif.

Règles de sécurité
------------------
- Colonnes nommées `stock_id` et `produit_id` (jamais `id_stock` / `id_produit`) pour ne jamais
  bloquer la suppression ou la fusion d'articles dans le catalogue (même convention que
  `shopify_alignement.py`).
- Liaison cloisonnée par `domaine` : changer de boutique Shopify dans les Paramètres n'utilise
  jamais un identifiant appartenant à l'ancienne boutique.
- Jamais bloquant : toute erreur SQLite inattendue est journalisée et ignorée.
"""
import datetime
import logging
from typing import Dict, Optional

logger = logging.getLogger("kodo_core.db.shopify_liens")

TABLE = "Shopify_Liens"


def assurer_table(cursor) -> None:
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            stock_id INTEGER NOT NULL,
            domaine TEXT NOT NULL,
            produit_id INTEGER,
            shopify_product_id INTEGER,
            variant_id INTEGER,
            inventory_item_id INTEGER NOT NULL,
            sku_lie TEXT,
            date_maj TEXT NOT NULL,
            PRIMARY KEY (stock_id, domaine)
        )
    """)
    cursor.execute(
        f"CREATE INDEX IF NOT EXISTS idx_shopify_liens_produit ON {TABLE}(produit_id, domaine)"
    )


def enregistrer(
    cursor,
    stock_id: int,
    domaine: str,
    inventory_item_id: int,
    *,
    produit_id: Optional[int] = None,
    shopify_product_id: Optional[int] = None,
    variant_id: Optional[int] = None,
    sku_lie: Optional[str] = None,
) -> None:
    """Mémorise ou rafraîchit le lien d'une ligne de stock vers son `inventory_item_id` Shopify."""
    dom = str(domaine or "").strip().lower()
    if not dom or not stock_id or not inventory_item_id:
        return
    try:
        assurer_table(cursor)
        maintenant = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            f"""
            INSERT INTO {TABLE}
                (stock_id, domaine, produit_id, shopify_product_id, variant_id, inventory_item_id, sku_lie, date_maj)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, domaine) DO UPDATE SET
                produit_id = COALESCE(excluded.produit_id, {TABLE}.produit_id),
                shopify_product_id = COALESCE(excluded.shopify_product_id, {TABLE}.shopify_product_id),
                variant_id = COALESCE(excluded.variant_id, {TABLE}.variant_id),
                inventory_item_id = excluded.inventory_item_id,
                sku_lie = COALESCE(excluded.sku_lie, {TABLE}.sku_lie),
                date_maj = excluded.date_maj
            """,
            (
                int(stock_id),
                dom,
                int(produit_id) if produit_id is not None else None,
                int(shopify_product_id) if shopify_product_id is not None else None,
                int(variant_id) if variant_id is not None else None,
                int(inventory_item_id),
                str(sku_lie).strip() if sku_lie else None,
                maintenant,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Liaison Shopify non mémorisée pour stock {stock_id} : {exc}")


def lire_item(cursor, stock_id: int, domaine: str) -> Optional[int]:
    """Retourne l'`inventory_item_id` mémorisé pour `(stock_id, domaine)`, ou None."""
    dom = str(domaine or "").strip().lower()
    if not dom or not stock_id:
        return None
    try:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
        )
        if cursor.fetchone() is None:
            return None
        cursor.execute(
            f"SELECT inventory_item_id FROM {TABLE} WHERE stock_id = ? AND domaine = ?",
            (int(stock_id), dom),
        )
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] is not None else None
    except Exception:  # noqa: BLE001
        return None


def lire_tous(cursor, domaine: str) -> Dict[int, Dict[str, Optional[int]]]:
    """Retourne `{stock_id: {'inventory_item_id': ..., 'variant_id': ..., 'shopify_product_id': ...}}`."""
    dom = str(domaine or "").strip().lower()
    if not dom:
        return {}
    try:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
        )
        if cursor.fetchone() is None:
            return {}
        cursor.execute(
            f"SELECT stock_id, inventory_item_id, variant_id, shopify_product_id, produit_id "
            f"FROM {TABLE} WHERE domaine = ?",
            (dom,),
        )
        out: Dict[int, Dict[str, Optional[int]]] = {}
        for sid, iid, vid, spid, pid in cursor.fetchall():
            if sid is not None and iid is not None:
                out[int(sid)] = {
                    "inventory_item_id": int(iid),
                    "variant_id": int(vid) if vid is not None else None,
                    "shopify_product_id": int(spid) if spid is not None else None,
                    "produit_id": int(pid) if pid is not None else None,
                }
        return out
    except Exception:  # noqa: BLE001
        return {}


def supprimer(cursor, stock_id: int, domaine: str) -> None:
    """Retire un lien devenu obsolète (variante supprimée côté Shopify)."""
    dom = str(domaine or "").strip().lower()
    if not dom or not stock_id:
        return
    try:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
        )
        if cursor.fetchone() is None:
            return
        cursor.execute(
            f"DELETE FROM {TABLE} WHERE stock_id = ? AND domaine = ?",
            (int(stock_id), dom),
        )
    except Exception:  # noqa: BLE001
        pass
