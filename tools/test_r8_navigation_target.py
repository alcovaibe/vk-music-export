import importlib.util
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

spec = importlib.util.spec_from_file_location('navigation', Path(__file__).with_name('r8-navigation-target.py'))
navigation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(navigation)


def hierarchy(*items):
    root = ET.Element('hierarchy')
    for package, text, bounds in items:
        ET.SubElement(root, 'node', package=package, text=text, bounds=bounds)
    return root


class NavigationTargetTest(unittest.TestCase):
    def test_real_navigation_target(self):
        root = hierarchy(('app.alcovaibe.vkmusicexport', 'Сохранённое', '[10,20][30,40]'))
        self.assertEqual(navigation.resolve(root, 'Сохранённое'), ('tap', 20, 30))

    def test_system_ui_anr_can_only_request_wait(self):
        root = hierarchy(('android', "System UI isn't responding", '[0,0][100,20]'),
                         ('android', 'Close app', '[0,20][100,40]'),
                         ('android', 'Wait', '[0,40][100,60]'))
        self.assertEqual(navigation.resolve(root, 'Сохранённое'), ('wait', 50, 50))

    def test_application_anr_is_not_dismissed(self):
        root = hierarchy(('android', "VK Music Export isn't responding", '[0,0][100,20]'),
                         ('android', 'Wait', '[0,40][100,60]'),
                         ('app.alcovaibe.vkmusicexport', 'Сохранённое', '[0,70][100,90]'))
        with self.assertRaises(ValueError):
            navigation.resolve(root, 'Сохранённое')

    def test_missing_and_ambiguous_navigation_fail(self):
        for items in [(), (('app.alcovaibe.vkmusicexport', 'Сохранённое', '[0,0][10,10]'),
                           ('app.alcovaibe.vkmusicexport', 'Сохранённое', '[20,20][30,30]'))]:
            with self.assertRaises(ValueError):
                navigation.resolve(hierarchy(*items), 'Сохранённое')

    def test_unrelated_wait_button_is_not_clicked(self):
        with self.assertRaises(ValueError):
            navigation.resolve(hierarchy(('other.package', 'Wait', '[0,0][10,10]')), 'Сохранённое')
