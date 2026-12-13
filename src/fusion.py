"""Fusion d'artistes en double dans Emby (« (G)I-DLE », « (G)I-DLE (여자)아이들 », « i-dle » : trois artistes pour un seul groupe).

Emby crée un artiste par NOM écrit dans les fichiers (artiste, artiste de l'album, liste « Artists »), pas par dossier. Fusionner =
réécrire ces noms dans les fichiers (morceaux de la Musique et de Musique-arrivee, .nfo des clips) pour qu'ils portent tous le nom
choisi, puis demander à Emby de relire ces fichiers. Rien n'est déplacé ni renommé.

Chaque fusion est notée dans data/fusions/journal.jsonl (valeurs d'avant) : elle peut être annulée. Les anciens noms sont retenus
(data/fusions/alias.json) : le rangement de Musique-arrivee écrit ensuite directement le nom choisi."""
import json
import re
import time
from pathlib import Path

from mutagen import File as MFile
from mutagen.id3 import ID3, TXXX
from mutagen.mp4 import MP4, MP4FreeForm

RACINES = (Path("/mnt/mouflosyno/Emby-Media/Musique"), Path("/mnt/mouflosyno/Emby-Media/Musique-arrivee"),
           Path("/mnt/mouflosyno/Emby-Media/Video clip"))
_SEP = re.compile(r"(\s*(?:,|;|&|/|\bfeat\.?|\bft\.?|\bx\b|\bvs\.?|\bwith\b)\s*)", re.I)
_DOSSIER = {"d": Path(__file__).resolve().parent.parent / "data" / "fusions"}


def configurer(dossier: Path):
    _DOSSIER["d"] = Path(dossier)


def _cle(nom: str) -> str:
    return re.sub(r"\s+", " ", (nom or "").strip()).casefold()


def remplacer(texte: str, anciens: set, nouveau: str) -> str:
    """Remplace un nom d'artiste entier (seul, ou un des noms d'un « A, B feat. C ») ; jamais un morceau de nom."""
    if _cle(texte) in anciens:
        return nouveau
    morceaux = _SEP.split(texte or "")
    return "".join(nouveau if i % 2 == 0 and _cle(m) in anciens else m for i, m in enumerate(morceaux))


# ---------- étiquettes ----------

_MP4 = ("\xa9ART", "aART", "soar", "soaa")
_MP4_LIBRE = ("----:com.apple.iTunes:ARTISTS", "----:com.apple.iTunes:Artists")
_ID3 = ("TPE1", "TPE2", "TSOP", "TSO2")
_ID3_LIBRE = ("TXXX:Artists", "TXXX:ARTISTS")
_VORBIS = ("artist", "albumartist", "artists")


def lire_noms(chemin: Path) -> dict:
    """{champ: [valeurs]} des champs d'artiste d'un morceau."""
    f = MFile(chemin)
    if f is None or f.tags is None:
        return {}
    t, sortie = f.tags, {}
    if isinstance(f, MP4):
        for k in _MP4:
            if k in t:
                sortie[k] = [str(v) for v in t[k]]
        for k in _MP4_LIBRE:
            if k in t:
                sortie[k] = [bytes(v).decode("utf-8", "ignore") for v in t[k]]
    elif isinstance(t, ID3):
        for k in _ID3 + _ID3_LIBRE:
            if k in t:
                sortie[k] = [str(v) for v in t[k].text]
    else:
        for k in _VORBIS:
            if k in t:
                sortie[k] = [str(v) for v in t[k]]
    return sortie


def ecrire_noms(chemin: Path, valeurs: dict):
    f = MFile(chemin)
    t = f.tags
    if isinstance(f, MP4):
        for k, v in valeurs.items():
            t[k] = [MP4FreeForm(x.encode()) for x in v] if k.startswith("----:") else v
    elif isinstance(t, ID3):
        for k, v in valeurs.items():
            if k.startswith("TXXX:"):
                t.setall(k, [TXXX(encoding=3, desc=k[5:], text=v)])
            else:
                t[k].text = v
                t[k].encoding = 3
    else:
        for k, v in valeurs.items():
            t[k] = v
    f.save()


def nouvelles_valeurs(noms: dict, anciens: set, nouveau: str) -> dict:
    """Seulement les champs qui changent ; un nom de tri (soar, TSOP…) qui portait un ancien nom prend le nouveau."""
    sortie = {}
    for k, v in noms.items():
        n = [remplacer(x, anciens, nouveau) for x in v]
        if n != v:
            sortie[k] = n
    return sortie


def nfo_artiste_clip(chemin: Path, anciens: set, nouveau: str) -> tuple[str, str] | None:
    """(avant, après) du .nfo d'un clip si une balise <artist> porte un ancien nom ; None sinon."""
    from xml.sax.saxutils import escape, unescape
    nfo = chemin.with_suffix(".nfo")
    if not nfo.exists():
        return None
    avant = nfo.read_text(encoding="utf-8", errors="replace")
    apres = re.sub(r"(<artist>)(.*?)(</artist>)",
                   lambda m: m.group(1) + escape(remplacer(unescape(m.group(2)), anciens, nouveau)) + m.group(3), avant)
    return (avant, apres) if apres != avant else None


# ---------- Emby ----------

def _sur(p: str) -> Path | None:
    chemin = Path(p or "")
    try:
        chemin = chemin.resolve()
    except OSError:
        return None
    return chemin if any(r in chemin.parents for r in RACINES) and chemin.is_file() else None


def doublons(emby) -> list[dict]:
    """Groupes d'artistes Emby qui ont le même identifiant MusicBrainz mais des noms différents."""
    vus, groupes = {}, {}
    for route in ("/Artists", "/Artists/AlbumArtists"):
        d = emby._request("GET", route, params={"Recursive": "true", "Fields": "ProviderIds", "Limit": "20000"}).json()
        for a in d.get("Items", []):
            vus[a["Id"]] = a
    for a in vus.values():
        mb = (a.get("ProviderIds") or {}).get("MusicBrainzArtist")
        if mb:
            groupes.setdefault(mb, []).append({"id": a["Id"], "nom": a.get("Name", "")})
    sortie = [{"mbid": mb, "artistes": sorted(l, key=lambda x: x["nom"].casefold()), "probable": probable([x["nom"] for x in l])}
              for mb, l in groupes.items() if len({_cle(x["nom"]) for x in l}) > 1
              and not any(_cle(x["nom"]) == "various artists" for x in l)]
    return sorted(sortie, key=lambda g: (not g["probable"], g["artistes"][0]["nom"].casefold()))


def _variantes(nom: str) -> set:
    """Écritures comparables d'un nom : sans la fin « (nom d'origine) », sans aucune parenthèse, sans ponctuation ni casse.
    « (G)I-DLE (여자)아이들 » → {gidle, idle} ; « Ailee (에일리) » → {ailee}."""
    plat = lambda t: re.sub(r"[\W_]+", "", t.casefold())
    sans_fin = re.sub(r"\s+\(.*$", "", nom or "")
    return {v for v in (plat(sans_fin), plat(re.sub(r"\([^)]*\)", "", sans_fin)), plat(re.sub(r"\([^)]*\)", "", nom or ""))) if v}


def probable(noms: list[str]) -> bool:
    """Vrai si tous les noms ont une écriture commune (même nom sans la parenthèse ni la ponctuation) ; sinon c'est peut-être
    un vrai nom de personne ou un autre artiste rattaché à tort à la même fiche : à vérifier."""
    communs = None
    for n in noms:
        v = _variantes(n)
        communs = v if communs is None else communs & v
    return bool(communs)


def chercher(emby, q: str) -> list[dict]:
    d = emby._request("GET", "/Artists", params={"Recursive": "true", "SearchTerm": q, "Limit": "30"}).json()
    return [{"id": a["Id"], "nom": a.get("Name", "")} for a in d.get("Items", [])]


def elements(emby, ids: list[str]) -> list[dict]:
    """Morceaux et clips rattachés à ces artistes (artiste ou artiste de l'album), sans doublon."""
    if not ids:
        return []                                            # sans identifiant, Emby renverrait TOUTE la bibliothèque
    d = emby._request("GET", "/Items", params={"ArtistIds": ",".join(ids), "Recursive": "true", "IncludeItemTypes": "Audio,MusicVideo",
                                               "Fields": "Path,AlbumArtist,Artists", "Limit": "5000"}).json()
    d2 = emby._request("GET", "/Items", params={"AlbumArtistIds": ",".join(ids), "Recursive": "true", "IncludeItemTypes": "Audio",
                                                "Fields": "Path,AlbumArtist,Artists", "Limit": "5000"}).json()
    vus = {}
    for it in d.get("Items", []) + d2.get("Items", []):
        vus[it["Id"]] = {"id": it["Id"], "type": it["Type"], "chemin": it.get("Path", ""), "artistes": it.get("Artists") or [],
                         "artiste_album": it.get("AlbumArtist") or ""}
    return list(vus.values())


def apercu(emby, ids: list[str], noms: list[str]) -> dict:
    """Combien d'éléments portent chaque nom, et où ils sont (Musique, arrivée, clips)."""
    els = elements(emby, ids)
    compte = {n: 0 for n in noms}
    lieux = {}
    for e in els:
        for n in noms:
            if _cle(n) in {_cle(x) for x in e["artistes"] + [e["artiste_album"]]}:
                compte[n] += 1
        racine = next((r.name for r in RACINES if str(e["chemin"]).startswith(str(r) + "/")), "ailleurs")
        lieux[racine] = lieux.get(racine, 0) + 1
    return {"elements": len(els), "par_nom": compte, "lieux": lieux}


def fusionner(emby, ids: list[str], anciens_noms: list[str], nouveau: str, journal_fn=None, analyses: bool = True) -> dict:
    """Réécrit les noms dans les fichiers, note les valeurs d'avant, retient les alias, demande à Emby de relire."""
    anciens = {_cle(n) for n in anciens_noms if _cle(n) != _cle(nouveau)}
    if not anciens or not nouveau.strip():
        raise ValueError("Choisis le nom à garder et au moins un autre nom.")
    d = _DOSSIER["d"]
    d.mkdir(parents=True, exist_ok=True)
    fusion_id = time.strftime("%Y%m%d-%H%M%S")
    faits, ignores, erreurs, relire = 0, 0, [], []
    with open(d / "journal.jsonl", "a", encoding="utf-8") as journal:
        for e in elements(emby, ids):
            chemin = _sur(e["chemin"])
            if not chemin:
                ignores += 1
                continue
            try:
                if e["type"] == "MusicVideo":
                    r = nfo_artiste_clip(chemin, anciens, nouveau)
                    if r:
                        nfo = chemin.with_suffix(".nfo")
                        journal.write(json.dumps({"fusion": fusion_id, "fichier": str(nfo), "emby": e["id"], "nfo_avant": r[0]}, ensure_ascii=False) + "\n")
                        journal.flush()
                        nfo.write_text(r[1], encoding="utf-8")
                        faits += 1
                        relire.append(e["id"])
                    continue
                noms = lire_noms(chemin)
                nv = nouvelles_valeurs(noms, anciens, nouveau)
                if not nv:
                    continue
                journal.write(json.dumps({"fusion": fusion_id, "fichier": str(chemin), "emby": e["id"], "avant": {k: noms[k] for k in nv}},
                                         ensure_ascii=False) + "\n")
                journal.flush()                              # noté AVANT d'écrire : toujours annulable
                ecrire_noms(chemin, nv)
                faits += 1
                relire.append(e["id"])
            except Exception as ex:                          # un fichier en échec n'arrête pas les autres
                erreurs.append(f"{chemin.name} : {ex}"[:200])
    alias = _lire(d / "alias.json", {})
    for a in anciens:
        alias[a] = nouveau
    alias.pop(_cle(nouveau), None)
    for k, v in list(alias.items()):                         # une ancienne fusion vers un nom maintenant fusionné suit
        if _cle(v) in anciens:
            alias[k] = nouveau
    (d / "alias.json").write_text(json.dumps(alias, ensure_ascii=False, indent=1))
    _historique(d, {"fusion": fusion_id, "nouveau": nouveau, "anciens": sorted(anciens_noms), "fichiers": faits, "quand": int(time.time())})
    relire_emby(emby, relire)
    try:
        dossiers = renommer_et_noter(emby, nouveau, fusion_id)
    except Exception as ex:
        dossiers = {"dossiers": [], "fichiers": [], "conflits": [], "erreur": str(ex)}
    if analyses:
        deux_analyses(emby)
    h = _lire(d / "historique.json", [])
    if h and h[0]["fusion"] == fusion_id:
        h[0]["dossiers"] = len(dossiers["dossiers"])
        (d / "historique.json").write_text(json.dumps(h, ensure_ascii=False, indent=1))
    return {"fusion": fusion_id, "fichiers": faits, "ignores": ignores, "erreurs": erreurs, "relus": len(relire),
            "dossiers": [x["vers"].rsplit("/", 2)[-2] + "/" + x["vers"].rsplit("/", 1)[-1] for x in dossiers["dossiers"]],
            "conflits": dossiers["conflits"]}


def annuler(emby, fusion_id: str) -> dict:
    """Remet les valeurs d'avant d'une fusion (fichiers notés dans le journal) et retire ses alias."""
    d = _DOSSIER["d"]
    lignes = [json.loads(l) for l in (d / "journal.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()] \
        if (d / "journal.jsonl").exists() else []
    a_faire = [l for l in lignes if l.get("fusion") == fusion_id]
    if not a_faire:
        raise ValueError("Fusion introuvable dans le journal.")
    faits, erreurs = 0, []
    import shutil
    deplaces = [l["deplace"] for l in lignes if "deplace" in l and l.get("fusion") != fusion_id]

    def actuel(p: str) -> Path:                              # un fichier déplacé par une fusion de dossiers plus tard
        for dep in deplaces:
            if dep["de"] == p and not Path(p).exists():
                p = dep["vers"]
        return Path(p)

    for l in reversed(a_faire):
        try:
            if "deplace" in l:
                de, vers = Path(l["deplace"]["de"]), Path(l["deplace"]["vers"])
                if vers.exists() and not de.exists():
                    de.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(vers), str(de))
                    for parent in list(vers.parents)[:3]:
                        try:
                            parent.rmdir()
                        except OSError:
                            break
            elif "nfo_avant" in l:
                actuel(l["fichier"]).write_text(l["nfo_avant"], encoding="utf-8")
            else:
                ecrire_noms(actuel(l["fichier"]), l["avant"])
            faits += 1
        except Exception as ex:
            erreurs.append(f"{Path(l.get('fichier') or l['deplace']['de']).name} : {ex}"[:200])
    if any("deplace" in l for l in a_faire):
        (Path(__file__).resolve().parent.parent / "data" / "arrivee" / "artistes_musique.json").unlink(missing_ok=True)
    hist = _lire(d / "historique.json", [])
    h = next((x for x in hist if x["fusion"] == fusion_id), None)
    if h:
        alias = _lire(d / "alias.json", {})
        for a in h["anciens"]:
            if _cle(alias.get(_cle(a), "")) == _cle(h["nouveau"]):
                alias.pop(_cle(a), None)
        (d / "alias.json").write_text(json.dumps(alias, ensure_ascii=False, indent=1))
        h["annulee"] = int(time.time())
        (d / "historique.json").write_text(json.dumps(hist, ensure_ascii=False, indent=1))
    relire_emby(emby, [l["emby"] for l in a_faire if l.get("emby")])
    deux_analyses(emby)
    return {"fichiers": faits, "erreurs": erreurs}


def alias() -> dict:
    return _lire(_DOSSIER["d"] / "alias.json", {})


def historique() -> list:
    return _lire(_DOSSIER["d"] / "historique.json", [])


def _historique(d: Path, entree: dict):
    h = _lire(d / "historique.json", [])
    h.insert(0, entree)
    (d / "historique.json").write_text(json.dumps(h[:200], ensure_ascii=False, indent=1))


def _lire(fic: Path, defaut):
    try:
        return json.loads(fic.read_text())
    except (OSError, ValueError):
        return defaut


def appliquer_alias(chemin: Path) -> bool:
    """Le rangement de Musique-arrivee : un nom fusionné auparavant est remplacé par le nom choisi. Vrai si le fichier a changé."""
    table = alias()
    if not table:
        return False
    noms = lire_noms(chemin)
    nv = {}
    for nouveau in set(table.values()):
        anciens = {k for k, v in table.items() if v == nouveau}
        courant = {**noms, **nv}
        nv.update(nouvelles_valeurs(courant, anciens, nouveau))
    if nv:
        ecrire_noms(chemin, nv)
    return bool(nv)


def relire_emby(emby, ids) -> int:
    """Fait relire ENTIÈREMENT ces éléments par Emby. La relecture ordinaire ne relit pas les étiquettes d'un fichier modifié
    (vu le 13/12 : fichiers corrigés, Emby gardait les anciens noms) ; les images ne sont pas touchées."""
    n = 0
    for i in dict.fromkeys(ids):
        try:
            emby._request("POST", f"/Items/{i}/Refresh", params={"MetadataRefreshMode": "FullRefresh", "ImageRefreshMode": "Default",
                                                                 "ReplaceAllMetadata": "true", "ReplaceAllImages": "false"})
            n += 1
        except Exception:
            pass
    return n


def relire_noms(emby, noms: list[str]) -> int:
    """Relecture complète de tous les éléments d'artistes Emby portant ces noms (rattrapage des fusions déjà faites)."""
    voulus = {_cle(n) for n in noms}
    ids = []
    for route in ("/Artists", "/Artists/AlbumArtists"):
        for n in noms:
            d = emby._request("GET", route, params={"Recursive": "true", "SearchTerm": n, "Limit": "50"}).json()
            ids += [a["Id"] for a in d.get("Items", []) if _cle(a.get("Name", "")) in voulus]
    if not ids:
        return 0
    return relire_emby(emby, [e["id"] for e in elements(emby, list(dict.fromkeys(ids)))])


# ---------- dossiers sur le NAS ----------

def propre(nom: str) -> str:
    """Nom de dossier/fichier comme dans la Musique (caractères interdits → _), identique au rangement."""
    nom = re.sub(r'[\\/:*?"<>|]', "_", nom).strip()
    return nom.rstrip(". ") or "_"


def _meme_artiste(dossier: str, nom: str) -> bool:
    """Un dossier appartient à l'artiste si son nom est le même à la parenthèse près (« Sunmi (선미) » pour « Sunmi »)."""
    return _cle(dossier) == _cle(propre(nom)) or probable([dossier, nom])


def _deplacer(src: Path, dest: Path, actions: list, conflits: list, essai: bool, ancien_pref: str, nouveau_pref: str):
    """Déplace src vers dest (dossier : fusion récursive) ; les fichiers « Ancien - … » deviennent « Nouveau - … ».
    Jamais de remplacement : un fichier qui existe déjà de l'autre côté reste en place (conflit)."""
    if src.is_dir():
        if not dest.exists():
            if not essai:
                dest.mkdir(parents=True)
        for x in sorted(src.iterdir()):
            nom = x.name
            if x.is_file() and nom.startswith(ancien_pref + " - "):
                nom = nouveau_pref + nom[len(ancien_pref):]
            if x.name == "@eaDir":
                continue
            _deplacer(x, dest / nom, actions, conflits, essai, ancien_pref, nouveau_pref)
        if not essai:
            for reste in ("@eaDir", "Thumbs.db"):
                r = src / reste
                if r.is_dir():
                    import shutil
                    shutil.rmtree(r, ignore_errors=True)
                elif r.exists():
                    r.unlink()
            try:
                src.rmdir()
            except OSError:
                pass                                         # il reste un conflit dedans
        return
    if dest.exists():
        if src.suffix.lower() in (".nfo", ".jpg", ".jpeg", ".png", ".bif", ".txt") and not essai:
            sauve = _DOSSIER["d"].parent / "sauvegardes" / "fusions" / time.strftime("%Y-%m-%d") / src.parent.name
            sauve.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.move(str(src), str(sauve / src.name))     # fiche ou image en double : celle du dossier gardé reste, l'autre est sauvegardée
            actions.append({"de": str(src), "vers": str(sauve / src.name), "doublon": True})
        else:
            conflits.append(str(src))
        return
    actions.append({"de": str(src), "vers": str(dest)})
    if not essai:
        import shutil
        shutil.move(str(src), str(dest))


def renommer_dossiers(nouveau: str, racines=None, essai: bool = False) -> dict:
    """Dans chaque racine (Musique, Musique-arrivee, Video clip), les dossiers d'artiste du même nom à la parenthèse près
    prennent le nom gardé ; deux dossiers sont réunis en un. Les fichiers déplacés sont notés (annulable)."""
    cible_nom = propre(nouveau)
    actions, conflits, dossiers = [], [], []
    for racine in (racines or RACINES):
        if not racine.is_dir():
            continue
        cible = racine / cible_nom
        for d in sorted(x for x in racine.iterdir() if x.is_dir() and not x.name.startswith("@")):
            if d.name == cible_nom or not _meme_artiste(d.name, nouveau):
                continue
            dossiers.append({"de": str(d), "vers": str(cible), "fusion_dossiers": cible.exists()})
            _deplacer(d, cible, actions, conflits, essai, d.name, cible_nom)
    return {"dossiers": dossiers, "fichiers": actions, "conflits": conflits}


def renommer_et_noter(emby, nouveau: str, fusion_id: str, essai: bool = False) -> dict:
    r = renommer_dossiers(nouveau, essai=essai)
    if essai or not r["fichiers"]:
        return r
    d = _DOSSIER["d"]
    with open(d / "journal.jsonl", "a", encoding="utf-8") as journal:
        for a in r["fichiers"]:
            journal.write(json.dumps({"fusion": fusion_id, "deplace": a}, ensure_ascii=False) + "\n")
    arrivee = Path(__file__).resolve().parent.parent / "data" / "arrivee"
    (arrivee / "artistes_musique.json").unlink(missing_ok=True)   # le rangement relit les noms de dossiers de la Musique
    for nom_fic in ("artistes.json", "verifies.json"):            # images vérifiées de l'arrivée : suivent le nouveau nom
        fic = arrivee / nom_fic
        etat = _lire(fic, None)
        if not etat:
            continue
        for dd in r["dossiers"]:
            if Path(dd["de"]).parent.name == "Musique-arrivee" and Path(dd["de"]).name in etat:
                ancien = etat.pop(Path(dd["de"]).name)
                etat.setdefault(Path(dd["vers"]).name, ancien)
        fic.write_text(json.dumps(etat, ensure_ascii=False, indent=1))
    return r


def deux_analyses(emby):
    """Analyse de la bibliothèque, puis une seconde quand la première est finie : la première voit les nouveaux chemins,
    la seconde retire les fiches d'artiste restées vides (vu le 13/12 : « Sunmi (선미) » ne disparaissait qu'à la 2e)."""
    import threading

    def en_cours():
        try:
            return any(t.get("Name") == "Scan media library" and t.get("State") == "Running"
                       for t in emby._request("GET", "/ScheduledTasks").json())
        except Exception:
            return False

    def travail():
        for _ in range(2):
            try:
                emby._request("POST", "/Library/Refresh")
            except Exception:
                return
            time.sleep(20)
            for _ in range(180):                            # 30 min au plus
                if not en_cours():
                    break
                time.sleep(10)
        try:
            nettoyer_restes()
        except Exception:
            pass

    threading.Thread(target=travail, daemon=True, name="emby-analyses").start()


# ---------- noms latins seuls (« Sunmi (선미) » → « Sunmi ») ----------

_NON_LATIN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u1100-\u11ff\u0400-\u04ff\u0e00-\u0e7f]")


def nom_latin(nom: str) -> str:
    """« Sunmi (선미) » → « Sunmi » ; un nom sans parenthèse d'écriture d'origine est rendu tel quel."""
    m = re.match(r"^(.*\S)\s+\(([^()]*)\)$", nom or "")
    if m and _NON_LATIN.search(m.group(2)) and not _NON_LATIN.search(m.group(1)):
        return m.group(1)
    return nom


def latin_seul(emby, essai: bool = False, journal=print) -> dict:
    """Tous les artistes « Latin (origine) » (noms dans Emby et dossiers sur le NAS) deviennent « Latin » : fusion par artiste
    (étiquettes, dossiers, noms de fichiers ; annulable une par une), puis deux analyses Emby à la fin."""
    tous = {}
    for route in ("/Artists", "/Artists/AlbumArtists"):
        for a in emby._request("GET", route, params={"Recursive": "true", "Limit": "20000"}).json().get("Items", []):
            tous[a["Id"]] = a["Name"]
    groupes = {}                                             # nom latin → {noms, ids}
    for i, n in tous.items():
        l = nom_latin(n)
        if l != n:
            groupes.setdefault(l, {"noms": set(), "ids": set()})
            groupes[l]["noms"].add(n)
            groupes[l]["ids"].add(i)
    for r in RACINES:
        if r.is_dir():
            for d in r.iterdir():
                if d.is_dir() and not d.name.startswith("@") and nom_latin(d.name) != d.name:
                    groupes.setdefault(nom_latin(d.name), {"noms": set(), "ids": set()})["noms"].add(d.name)
    for l, g in groupes.items():                            # l'artiste déjà écrit en latin seul est réuni avec lui
        g["ids"] |= {i for i, n in tous.items() if _cle(n) == _cle(l)}
    if essai:
        return {l: sorted(g["noms"]) for l, g in sorted(groupes.items())}
    bilan = {"artistes": 0, "fichiers": 0, "dossiers": 0, "conflits": []}
    for l, g in sorted(groupes.items()):
        try:
            if g["ids"]:
                r = fusionner(emby, sorted(g["ids"]), sorted(g["noms"]) + [l], l, analyses=False)
                bilan["dossiers"] += len(r["dossiers"])
                bilan["fichiers"] += r["fichiers"]
                bilan["conflits"] += r["conflits"]
            else:
                fid = "latin-" + time.strftime("%Y%m%d-%H%M%S")
                r = renommer_et_noter(emby, l, fid)
                _historique(_DOSSIER["d"], {"fusion": fid, "nouveau": l, "anciens": sorted(g["noms"]), "fichiers": 0,
                                            "dossiers": len(r["dossiers"]), "quand": int(time.time())})
                bilan["dossiers"] += len(r["dossiers"])
                bilan["conflits"] += r["conflits"]
            bilan["artistes"] += 1
            journal(f"{', '.join(sorted(g['noms']))} → {l}")
        except Exception as ex:
            bilan["conflits"].append(f"{l} : {ex}")
    deux_analyses(emby)
    return bilan


_RESTES = re.compile(r"^(artist\.nfo|folder\.(jpg|png)|fanart\d*\.(jpg|png)|backdrop\d*\.(jpg|png)|clearlogo\.png|logo\d*\.png|"
                     r"banner\.(jpg|png)|clearart\.png|landscape\.(jpg|png)|thumb\.(jpg|png)|Thumbs\.db)$", re.I)


def nettoyer_restes(racines=None) -> list[str]:
    """Emby réécrit la fiche et les images d'un artiste dans un dossier À SON NOM (réglage « enregistrer dans les dossiers
    des médias ») : tant que l'ancien artiste existe, il recrée « Sunmi (선미) » avec artist.nfo et images. Un tel dossier qui ne
    contient QUE ces fichiers (aucune musique, aucun sous-dossier hors extrafanart) et dont le nom fusionné existe est retiré ;
    ses fichiers vont en sauvegarde."""
    import shutil
    table = alias()
    retires = []
    for racine in (racines or RACINES):
        if not racine.is_dir():
            continue
        for d in sorted(x for x in racine.iterdir() if x.is_dir() and not x.name.startswith("@")):
            cible = nom_latin(d.name)
            if cible == d.name:
                cible = table.get(_cle(d.name), d.name)
            cible = propre(cible)
            if cible == d.name or not (racine / cible).is_dir():
                continue
            contenu = [x for x in d.iterdir() if x.name != "@eaDir"]
            if not all((x.is_file() and _RESTES.match(x.name)) or (x.is_dir() and x.name == "extrafanart") for x in contenu):
                continue
            sauve = _DOSSIER["d"].parent / "sauvegardes" / "fusions" / time.strftime("%Y-%m-%d") / ("restes-" + d.name)
            sauve.mkdir(parents=True, exist_ok=True)
            for x in contenu:
                shutil.move(str(x), str(sauve / x.name))
            shutil.rmtree(d, ignore_errors=True)
            retires.append(str(d))
        for artiste in sorted(x for x in racine.iterdir() if x.is_dir() and not x.name.startswith("@")):   # pareil pour un album
            for d in sorted(x for x in artiste.iterdir() if x.is_dir() and not x.name.startswith("@")):
                cible = propre(nom_latin(d.name))
                if cible == d.name or not (artiste / cible).is_dir():
                    continue
                contenu = [x for x in d.iterdir() if x.name != "@eaDir"]
                if not all(x.is_file() and (_RESTES.match(x.name) or re.match(r"^(album\.nfo|cover\.(jpg|png)|disc\.png|cdart\.png)$", x.name, re.I))
                           for x in contenu):
                    continue
                sauve = _DOSSIER["d"].parent / "sauvegardes" / "fusions" / time.strftime("%Y-%m-%d") / ("restes-" + artiste.name + "-" + d.name)
                sauve.mkdir(parents=True, exist_ok=True)
                for x in contenu:
                    shutil.move(str(x), str(sauve / x.name))
                shutil.rmtree(d, ignore_errors=True)
                retires.append(str(d))
    return retires
