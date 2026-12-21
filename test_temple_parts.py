import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from PIL import Image, ImageDraw
import gui_server as gui


class TemplePartsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        paths = patch.multiple(gui, PROJ_DIR=tmp.name, PARTS_OUT_DIR=tmp.name,
                               STATE_PATH=str(self.root / "project.json"))
        paths.start()
        self.addCleanup(paths.stop)
        self.st = dict(width=180, height=200, project_id="t",
                       layers=[dict(id=k, name_jp=k) for k in ("lock", "face", "empty")])
        self.body = dict(face="face", left="lock", right="lock", project_id="t", revision=gui.REFERENCE_WORKSPACE)
        for key, boxes in [("face", [(40,20,140,160)]), ("lock", [(28,24,59,130),(125,35,154,133)]), ("empty", [])]:
            im = Image.new("RGBA", (180,200))
            for box in boxes:
                ImageDraw.Draw(im).rectangle(box, fill="red")
            im.save(self.root / (key+".png"))
        gui.save_state(self.st)

    def test_combined_hair_and_preservation(self):
        ids = gui.add_temple_parts(self.st, self.body)
        layers = gui.load_state()["layers"]
        self.assertEqual([p["id"] for p in layers], ["lock", *ids, "face", "empty"])
        for idx, key in enumerate(ids):
            self.assertFalse(layers[idx+1]["visible"])
            with Image.open(self.root / (key+".png")) as image:
                self.assertEqual(image.size, (180,200))
                self.assertEqual(image.getbbox()[0] > 90, idx == 1)
        new_ids = gui.add_temple_parts(gui.load_state(), self.body)
        self.assertTrue(set(ids).isdisjoint(new_ids))
        self.assertEqual(len(gui.load_state()["layers"]),7)

    def test_failure_leaves_no_half_pair(self):
        original = (self.root / "project.json").read_bytes()
        for bad in [dict(right="empty"),dict(width=36),dict(face="../face"),dict(project_id="other"),dict(revision="old")]:
            with self.assertRaises(gui.InvalidProject):
                gui.add_temple_parts(self.st, {**self.body, **bad})
            self.assertFalse(list(self.root.glob("temple_fill*.png")))
            self.assertEqual((self.root / "project.json").read_bytes(), original)



    def test_profile_pair_without_existing_hair(self):
        layers = [dict(id="face", name_jp="顔ベース")]
        st = dict(self.st, layers=layers)
        body = dict(mode="profile", face="face", project_id="t", revision=gui.REFERENCE_WORKSPACE,
                    left=gui.pil_to_b64_png(Image.new("RGBA", (15,30), "red")),
                    right=gui.pil_to_b64_png(Image.new("RGBA", (15,30), "blue")))
        for bad in [dict(right="not-png"), dict(revision="old"), dict(face="missing")]:
            with self.assertRaises(gui.InvalidProject):
                gui.add_temple_parts(st, {**body, **bad})
            self.assertFalse(list(self.root.glob("temple_fill*.png")))
        ids=gui.add_temple_parts(st,body)
        for key, rgb, left in zip(ids, [(255,0,0),(0,0,255)], [True,False]):
            with Image.open(self.root / (key+".png")) as im:
                x,y,r,b=im.getbbox()
                self.assertEqual(x<90,left)
                self.assertEqual(im.getpixel(((x+r)//2,(y+b)//2))[:3],rgb)
        self.assertEqual([l["visible"] for l in gui.load_state()["layers"][:2]], [False,False])


if __name__ == "__main__":
    unittest.main()
