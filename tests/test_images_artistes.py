"""Images des nouveaux artistes de Musique-arrivee : jamais de remplacement sans sauvegarde, jamais hors du dossier d'arrivée."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from src import images_artistes as ia


def _jpeg(couleur=(200, 0, 0), taille=(400, 400)):
    t = io.BytesIO()
    Image.new("RGB", taille, couleur).save(t, "JPEG")
    return t.getvalue()


class ImagesArtistesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = Path(self.tmp.name)
        self.arr, self.mus, self.don = r / "arr", r / "mus", r / "data" / "arrivee"
        for p in (self.arr / "ABBA", self.mus / "BLACKPINK", self.arr / "BLACKPINK", self.don):
            p.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dossier_sur(self):
        self.assertEqual(ia.dossier_sur(self.arr, "ABBA"), self.arr / "ABBA")
        for mauvais in ("..", "../mus", "", "ABBA/x", "Inconnu"):
            with self.assertRaises(ValueError):
                ia.dossier_sur(self.arr, mauvais)

    def test_poser_sauvegarde_l_ancienne(self):
        d = self.arr / "ABBA"
        (d / "folder.jpg").write_bytes(b"ancienne")
        ia.poser(d, "vignette", _jpeg(), self.don)
        self.assertNotEqual((d / "folder.jpg").read_bytes(), b"ancienne")
        copies = list((self.don.parent / "sauvegardes" / "arrivee").rglob("*folder.jpg"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_bytes(), b"ancienne")

    def test_equiper_ne_remplace_jamais(self):
        d = self.arr / "ABBA"
        (d / "folder.jpg").write_bytes(b"a moi")
        cands = {"vignette": [{"url": "https://x/v.jpg", "source": "fanart.tv"}], "fanart": [{"url": "https://x/f.jpg", "source": "fanart.tv"}],
                 "logo": [], "banniere": []}
        faux = {"candidats": cands, "fiche": {"nom": "ABBA"}, "bio": ("Texte", "fr", "Wikipédia"), "genre": "Pop"}
        with mock.patch.object(ia, "candidats", return_value=faux), mock.patch.object(ia, "telecharger", return_value=(_jpeg(), "jpg")):
            r = ia.equiper(d, "id", "/Musique/ABBA")
        self.assertEqual((d / "folder.jpg").read_bytes(), b"a moi")
        self.assertTrue((d / "fanart.jpg").exists())
        self.assertIn("logo", r["manque"])
        self.assertIn("<genre>Pop</genre>", (d / "artist.nfo").read_text())

    def test_passage_ignore_les_artistes_deja_dans_la_musique_et_garde_les_pannes(self):
        with mock.patch.object(ia, "mbid_du_dossier", return_value="id"), \
             mock.patch.object(ia, "pochettes_albums", return_value=[]), \
             mock.patch.object(ia, "equiper", side_effect=ia.sources.SourceIndisponible("fanart.tv a répondu 500")) as eq:
            ia.passage(self.arr, self.mus, self.don, journal=lambda t: None)
            self.assertEqual([c.args[0].name for c in eq.call_args_list], ["ABBA"])
            fiches = ia._lire(self.don / "artistes.json", {})
            self.assertIn("erreur", fiches["ABBA"])
            ia.passage(self.arr, self.mus, self.don, journal=lambda t: None)   # panne récente : pas de nouvel essai tout de suite
            self.assertEqual(eq.call_count, 1)


if __name__ == "__main__":
    unittest.main()
