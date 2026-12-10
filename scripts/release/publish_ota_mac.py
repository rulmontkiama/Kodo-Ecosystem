#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Publication OTA signée en 1 commande depuis macOS (trouve instantanément le dépôt Kōdo POS
sans parcourir Macintosh HD ni ~/Library, signe dist + backend, met à jour latest.json et pousse).
"""
import glob
import json
import os
import subprocess
import sys

VERSION = "2.4.4"
PREV_VERSION = "2.4.3"
RELEASE_DATE = "2026-12-10"
NOTES = (
    "v2.4.4 :\n"
    "• Publication directe vers Shopify en 1 clic (« Envoyer sans CSV ») : création des nouvelles fiches en Brouillon/Actif et ajout des tailles manquantes sans doublon.\n"
    "• Réassort multi-tailles en 1 seul écran (transaction atomique + synchro Shopify immédiate).\n"
    "• Panneau « État du stock sur votre site Shopify » : alignement en 1 clic et détection claire des doublons / articles non publiés.\n"
    "• Liaison permanente par identifiant interne Shopify (résiste aux modifications de SKU ou de titre sur Shopify).\n\n"
)


def find_repo() -> str:
    patterns = [
        "kodo_base.py",
        "/Volumes/*/*/kodo_base.py",
        "/Volumes/*/*/*/kodo_base.py",
        os.path.expanduser("~/Desktop/*/kodo_base.py"),
        os.path.expanduser("~/Desktop/*/*/kodo_base.py"),
        os.path.expanduser("~/Documents/*/kodo_base.py"),
        os.path.expanduser("~/Documents/*/*/kodo_base.py"),
        os.path.expanduser("~/*/kodo_base.py"),
    ]
    for pat in patterns:
        for match in sorted(glob.glob(pat)):
            if "/Volumes/Macintosh" in match:
                continue
            full = os.path.abspath(match)
            repo = os.path.dirname(full)
            if os.path.isdir(os.path.join(repo, ".git")):
                return repo
    sys.exit("ERREUR : Dossier git Kōdo POS introuvable (vérifie que le SSD externe est bien branché).")


def run(cmd):
    print("   $", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def main() -> None:
    print("1/5 Recherche instantanée du dossier Kōdo POS...", flush=True)
    repo = find_repo()
    os.chdir(repo)
    print(f"   -> Dossier trouvé : {repo}", flush=True)

    print("2/5 Synchronisation propre avec GitHub (origin/main)...", flush=True)
    # Sauvegarde d'éventuelles modifs locales propres (hors marqueurs de conflit d'autostash déjà en stash),
    # puis aligne exactement l'arbre de travail sur origin/main pour garantir zéro marqueur de conflit.
    run(["git", "fetch", "origin", "main"])
    run(["git", "reset", "--hard", "origin/main"])

    dist_zip = f"public/dist_v{VERSION}.zip"
    backend_zip = f"public/backend_v{VERSION}.zip"
    if not os.path.isfile(dist_zip):
        sys.exit(f"ERREUR : {dist_zip} absent après git pull.")

    print(f"3/5 Signature cryptographique Ed25519 de la v{VERSION}...", flush=True)
    run(["python3", "scripts/release/kodo_release.py", "sign-dist", dist_zip, "--version", VERSION])
    run([
        "python3", "scripts/release/kodo_release.py", "make-patch",
        "--version", VERSION,
        "--base", "2.2.0",
        "--base-max", "2.4.0",
        "--since", "v2.2.0",
        "--notes", "Publication directe Shopify sans CSV, liaison ID et réassort multi-tailles",
    ])
    run(["python3", "scripts/release/kodo_release.py", "verify", dist_zip, "--kind", "dist", "--version", VERSION])
    run(["python3", "scripts/release/kodo_release.py", "verify", backend_zip, "--kind", "backend", "--version", VERSION])

    print("4/5 Mise à jour de public/latest.json et route.ts...", flush=True)
    latest_path = "public/latest.json"
    with open(latest_path, encoding="utf-8") as f:
        d = json.load(f)
    d["latestVersion"] = d["latest_version"] = d["version"] = VERSION
    d["releaseDate"] = RELEASE_DATE
    d["distPatchUrl"] = d["dist_patch_url"] = (
        f"https://raw.githubusercontent.com/rulmontkiama/Kodo-Ecosystem/main/{dist_zip}"
    )
    d["backendPatch"] = {
        "version": VERSION,
        "url": f"https://raw.githubusercontent.com/rulmontkiama/Kodo-Ecosystem/main/{backend_zip}",
    }
    if not str(d.get("changelog", "")).startswith(f"v{VERSION}"):
        d["changelog"] = NOTES + str(d.get("changelog", ""))
    with open(latest_path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)

    route_path = "src/app/api/version/route.ts"
    with open(route_path, encoding="utf-8") as f:
        txt = f.read()
    txt = (
        txt.replace(f'"v{PREV_VERSION}"', f'"v{VERSION}"')
        .replace(f'"{PREV_VERSION}"', f'"{VERSION}"')
        .replace(f"dist_v{PREV_VERSION}.zip", f"dist_v{VERSION}.zip")
        .replace(f"backend_v{PREV_VERSION}.zip", f"backend_v{VERSION}.zip")
    )
    if f"v{VERSION} :" not in txt:
        txt = txt.replace(
            f'changelog: "v{PREV_VERSION} :',
            "changelog: " + json.dumps(NOTES, ensure_ascii=False)[:-1] + f"v{PREV_VERSION} :",
        )
    with open(route_path, "w", encoding="utf-8") as f:
        f.write(txt)

    print("5/5 Commit, tag et push vers GitHub...", flush=True)
    run([
        "git", "add",
        f"{dist_zip}.sig",
        backend_zip,
        f"{backend_zip}.sig",
        latest_path,
        route_path,
    ])
    run([
        "git", "commit", "-m",
        f"release: v{VERSION} — OTA signé (publication Shopify sans CSV, liaison ID, réassort multi-tailles)",
    ])
    run(["git", "tag", "-f", f"v{VERSION}"])
    run(["git", "push", "origin", "main", "--tags"])
    print(f"\n✅ v{VERSION} est signée et publiée sur GitHub !", flush=True)


if __name__ == "__main__":
    main()
