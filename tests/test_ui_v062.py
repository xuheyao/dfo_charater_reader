"""Local icon identity, readable name marks and independent playback status."""
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import pixels
import test_ui_v05 as v05
from dfo_reader.contracts import Action, PoseTable, ThumbnailCell, ThumbnailPage


class LocalIconService(v05.PreviewService):
    def __init__(self):
        super().__init__()
        self.network_flags = []

    def skill_actions(self, character_id, job_id, progress=None, *, verify=True):
        return (Action("license", "Lightsabre License", "公開技能", False, playback_status="metadata_only"),
                Action("dance", "Blade Dance", "公開技能", playback_status="playable_recording", source_count=1),
                Action("script", "Local Script Passive", "公開技能", False, playback_status="metadata_only"),
                Action("hidden", "Metadata Active", "公開技能", False, playback_status="metadata_only"))

    def skill_tree(self, character_id, job_id, progress=None, *, verify=True):
        return {"nodes": ({"id": "license", "label": "Lightsabre License", "required_level": 15,
                           "skill_type": "Passive", "playback_status": "metadata_only"},
                          {"id": "dance", "label": "Blade Dance", "required_level": 40,
                           "skill_type": "Active", "playback_status": "playable_recording"},
                          {"id": "script", "label": "Local Script Passive", "required_level": 60,
                           "skill_type": "Passive", "playback_status": "metadata_only"},
                          {"id": "hidden", "label": "Metadata Active", "required_level": 10,
                           "skill_type": "Active", "playback_status": "metadata_only"}), "groups": (), "notes": ()}

    def prepare_skill_icons(self, character_id, action_ids, progress=None, *, allow_network=True):
        self.network_flags.append(allow_network)

    def skill_icon(self, character_id, action_id, progress=None, *, allow_network=True):
        self.network_flags.append(allow_network)
        if action_id == "script":
            return ThumbnailCell(action_id, action_id, pixels("#965721", (32, 32)), icon_kind="local_script_icon",
                source_paths=("fixture/local.skl:[icon]", "fixture.npk::exact_icon.img#IMG7"))
        return ThumbnailCell(action_id, action_id, status="unavailable", icon_kind="wiki_reference_icon",
            notes=("本機尚無已核對圖示；線上圖示查詢已停用。",))


class StudioV062Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = v05.StudioV05Tests.setUp
    tearDown = v05.StudioV05Tests.tearDown
    wait = v05.StudioV05Tests.wait
    window = v05.StudioV05Tests.window

    def test_missing_icons_show_distinct_names_without_losing_level_type_or_size(self):
        window = self.window(LocalIconService())
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        panel = window.skill_learning
        self.assertEqual(len(panel.bucket_headers), 5)
        license = panel.tiles["license"]
        dance = panel.tiles["dance"]
        self.assertTrue(license.icon().isNull())
        self.assertEqual(license.property("nameMark"), "LL")
        self.assertEqual(dance.property("nameMark"), "BD")
        self.assertEqual(license.accessibleName(), "Lightsabre License")
        self.assertEqual((license.width(), license.height()), (48, 53))
        self.assertEqual(license.property("skillType"), "passive")
        self.assertEqual(dance.property("skillType"), "active")
        self.assertIn("名稱標記", license.toolTip())
        self.assertIn("本機來源：錄製可預覽", dance.toolTip())
        self.assertEqual(panel.scroll.horizontalScrollBar().maximum(), 0)
        self.assertNotIn("hidden", panel.tiles)
        self.assertIn("已隱藏 1 項僅資料主動技能", panel.filter_note.text())
        self.assertIn("資料來源可顯示", panel.filter_note.text())
        image = license.grab().toImage()
        caption_pixels = sum(image.pixelColor(x, y).name() == "#3d576c"
                             for x in range(4, image.width() - 4) for y in range(37, min(50, image.height() - 3)))
        self.assertGreater(caption_pixels, 0)

    def test_script_icon_is_local_and_passive_selection_never_fabricates_playback(self):
        service = LocalIconService()
        window = self.window(service)
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        panel = window.skill_learning
        self.assertFalse(panel.tiles["script"].icon().isNull())
        self.assertIn("本機腳本明確引用", panel.tiles["script"].toolTip())
        self.assertIn("本機圖示 1", panel.status.text())
        self.assertIn("名稱標記 2", panel.status.text())
        calls = len(service.loaded)
        QTest.mouseClick(panel.tiles["license"], Qt.MouseButton.LeftButton)
        self.wait(lambda: not window._workers)
        self.assertEqual(len(service.loaded), calls)
        self.assertEqual(window.detail_title.text(), "被動技能資料與圖示")
        self.assertIn("目前沒有獨立播放序列", panel.selection_note.text())
        self.assertIn("圖示與動作來源分別核對", window.detail_summary.text())
        self.assertTrue(service.network_flags)
        self.assertTrue(all(flag is False for flag in service.network_flags))

    def test_local_atlas_is_unassigned_and_character_error_clears_previous_images(self):
        class AtlasService(LocalIconService):
            fail_atlas = False
            def local_skill_icon_atlases(self, character_id, progress=None):
                if self.fail_atlas:
                    raise ValueError("此角色沒有已核對圖示表")
                return (PoseTable("fixture-icons::atlas.img", "本機圖示表", 515,
                                  source_paths=("fixture native archive::atlas.img",)),)

            def local_skill_icon_page(self, character_id, atlas_id, page=0, page_size=32, progress=None):
                cells = tuple(ThumbnailCell(str(index), f"IMG {index}", pixels("#aabb55", (28, 28)),
                    image_index=index, source_paths=(f"fixture-icons::atlas.img#IMG{index}",), icon_kind="local_icon_atlas",
                    notes=("尚未對應技能",)) for index in range(page * page_size, min(515, (page + 1) * page_size)))
                return ThumbnailPage(cells, page, page_size, 515, 65, 17)
        service = AtlasService()
        window = self.window(service)
        window.show_skill_learning()
        self.wait(lambda: not window._workers)
        old_selection = window.skill_learning._selected_action_id
        old_source_loads = len(service.loaded)
        window.show_local_icon_index()
        self.wait(lambda: len(window.local_icon_index.tiles) == 32 and not window._workers)
        index = window.local_icon_index
        self.assertEqual([tile.property("image_index") for tile in index.tiles], list(range(32)))
        QTest.mouseClick(index.tiles[0], Qt.MouseButton.LeftButton)
        self.assertIn("尚未對應技能", index.source_note.text())
        self.assertEqual(window.skill_learning._selected_action_id, old_selection)
        self.assertEqual(len(service.loaded), old_source_loads)
        QTest.mouseClick(index.next, Qt.MouseButton.LeftButton)
        self.wait(lambda: not window._workers)
        self.assertEqual(index.tiles[0].property("image_index"), 32)
        service.fail_atlas = True
        window.character_combo.setCurrentIndex(1)
        window.show_local_icon_index()
        self.assertEqual(index.tiles, [])
        self.assertEqual(index.atlas_combo.count(), 0)
        self.wait(lambda: not window._workers)
        self.assertEqual(index.tiles, [])
        self.assertEqual(index.page_label.text(), "—")
        self.assertIn("沒有已核對圖示表", index.status.text())
        self.assertEqual(index.source_note.toolTip(), "")


if __name__ == "__main__":
    unittest.main()
