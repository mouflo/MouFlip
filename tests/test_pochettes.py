"""🎨 Pochettes des morceaux arrivés : contrôle, propositions, remplacement (son jamais touché, ancienne pochette sauvegardée).
Tout se passe dans un dossier temporaire avec de faux morceaux fabriqués par ffmpeg ; aucun accès à Internet."""
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from src import pochettes as P  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def image(couleur, taille=600, motif=True) -> bytes:
    im = Image.new("RGB", (taille, taille), couleur)
    if motif:
        d = ImageDraw.Draw(im)
        d.rectangle([taille // 5, taille // 5, taille // 2, taille // 2], fill=(255 - couleur[0], 255 - couleur[1], 255 - couleur[2]))
        d.ellipse([taille // 2, taille // 2, taille - 20, taille - 20], fill=(20, 200, 90))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=92)
    return b.getvalue()


def vide_deezer() -> bytes:
    im = Image.new("RGB", (500, 500), (232, 231, 236))
    ImageDraw.Draw(im).ellipse([170, 170, 330, 330], outline=(190, 190, 195), width=22)
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


@unittest.skipUnless(FFMPEG, "ffmpeg absent")
class PochettesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.racine = self.tmp / "Musique-arrivee"
        self.album = self.racine / "Rednex" / "Sex & Violins"
        self.album.mkdir(parents=True)
        self.donnees = self.tmp / "data" / "pochettes"
        for nom, args in (("Rednex - Sex & Violins - 01 - Cotton Eye Joe.m4a", ["-c:a", "aac", "-b:a", "64k"]),
                          ("Rednex - Sex & Violins - 02 - Old Pop In An Oak.mp3", ["-c:a", "libmp3lame", "-b:a", "64k"])):
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", *args, str(self.album / nom)], check=True)
        from mutagen.mp4 import MP4, MP4FreeForm
        m = MP4(str(self.album / "Rednex - Sex & Violins - 01 - Cotton Eye Joe.m4a"))
        m["\xa9ART"], m["\xa9alb"], m["----:com.apple.iTunes:ISRC"] = ["Rednex"], ["Sex & Violins"], [MP4FreeForm(b"SEXXX9400001")]
        m.save()
        self.ancienne = image((200, 30, 30))                               # la mauvaise pochette posée par le téléchargeur
        (self.album / "cover.jpg").write_bytes(self.ancienne)
        self.bonne = image((30, 60, 200))
        P.configurer(self.donnees, lambda: str(self.racine))
        self.aid = P._albums_bruts()[0]["id"]
        self.urls = {"https://cdn.example/bonne.jpg": self.bonne, "https://cdn.example/vide.jpg": vide_deezer()}
        self.p_tele = mock.patch.object(P, "_telecharger_image", side_effect=self._tele)
        self.p_deezer = mock.patch.object(P, "album_deezer", return_value={"titre": "Sex & Violins", "cover": "https://cdn.example/bonne.jpg"})
        self.p_tele.start()
        self.p_deezer.start()

    def tearDown(self):
        mock.patch.stopall()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _tele(self, url):
        octets = self.urls.get(url, b"")
        im = P._image(octets) if octets else None
        return (octets, im) if im is not None and not P.est_vide(im) else (b"", None)

    def test_liste_et_tags(self):
        l = P.lister()
        self.assertEqual(len(l["albums"]), 1)
        a = l["albums"][0]
        self.assertEqual((a["artiste"], a["album"], a["morceaux"], a["statut"]), ("Rednex", "Sex & Violins", 2, "a_controler"))
        t = P.tags(self.album / "Rednex - Sex & Violins - 01 - Cotton Eye Joe.m4a")
        self.assertEqual(t, {"artiste": "Rednex", "album": "Sex & Violins", "isrc": "SEXXX9400001"})

    def test_controle_signale_une_pochette_differente(self):
        r = P.controler_un(P._albums_bruts()[0])
        self.assertEqual(r["statut"], "douteuse")
        (self.album / "cover.jpg").write_bytes(self.bonne)
        self.assertEqual(P.controler_un(P._albums_bruts()[0])["statut"], "ok")

    def test_image_vide_de_deezer_jamais_prise(self):
        self.assertTrue(P.est_vide(P._image(vide_deezer())))
        self.assertFalse(P.est_vide(P._image(self.bonne)))
        with self.assertRaises(P.PochetteErreur):
            P.preparer(vide_deezer())

    def test_adresse_non_proposee_refusee(self):
        with mock.patch.object(P, "candidats", return_value=[{"url": "https://cdn.example/bonne.jpg", "source": "Deezer"}]):
            with self.assertRaises(P.PochetteErreur):
                P.appliquer(self.aid, "https://ailleurs.example/x.jpg")
        self.assertEqual((self.album / "cover.jpg").read_bytes(), self.ancienne)

    def test_remplacement_sans_toucher_au_son(self):
        fichiers = sorted(f for f in self.album.iterdir() if f.suffix in (".m4a", ".mp3"))
        avant = {f.name: P.empreinte_audio(f) for f in fichiers}
        with mock.patch.object(P, "candidats", return_value=[{"url": "https://cdn.example/bonne.jpg", "source": "Deezer"}]):
            r = P.appliquer(self.aid, "https://cdn.example/bonne.jpg")
        self.assertEqual(sorted(r["faits"]), sorted(avant))
        self.assertEqual(r["erreurs"], [])
        for f in fichiers:
            self.assertEqual(P.empreinte_audio(f), avant[f.name], f.name)            # le son est identique
            integree = P._image(P.image_integree(f))
            self.assertIsNotNone(integree, f.name)
            self.assertFalse(P.differente(integree, P._image(self.bonne)), f.name)
        self.assertFalse(P.differente(P._image((self.album / "cover.jpg").read_bytes()), P._image(self.bonne)))
        self.assertEqual(P.tags(self.album / "Rednex - Sex & Violins - 01 - Cotton Eye Joe.m4a")["isrc"], "SEXXX9400001")   # les infos restent
        self.assertEqual(Path(r["sauvegarde"], "cover.jpg").read_bytes(), self.ancienne)   # l'ancienne est sauvegardée
        self.assertFalse(any(p.name.endswith(".mouflip") for p in self.album.iterdir()))
        a = P.lister()["albums"][0]
        self.assertEqual((a["statut"], a["choisie"]), ("ok", True))

    def test_image_ajoutee_a_la_main(self):
        with mock.patch.object(P, "_groupe_de_sorties", return_value=("", "")):
            f = P.ajouter_perso(self.aid, octets=image((10, 120, 60), 800))
            perso = [c for c in f["candidats"] if c["source"] == "toi"]
            self.assertEqual(len(perso), 1)
            P.appliquer(self.aid, perso[0]["url"])
        self.assertFalse(P.differente(P._image((self.album / "cover.jpg").read_bytes()), P._image(image((10, 120, 60), 800))))
        with self.assertRaises(P.PochetteErreur):
            P.ajouter_perso(self.aid, octets=image((10, 120, 60), 100))              # trop petite


if __name__ == "__main__":
    unittest.main()
