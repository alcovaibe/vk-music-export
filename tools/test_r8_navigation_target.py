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
        node = ET.SubElement(root, 'node', package=package, text=text, bounds=bounds)
        if package == 'android':
            if "isn't responding" in text:
                node.set('resource-id', 'android:id/alertTitle')
            if text == 'Wait':
                node.set('resource-id', 'android:id/aerr_wait')
                node.set('clickable', 'true')
                node.set('enabled', 'true')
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

    def test_quickstep_system_dialog_uses_its_identified_wait_button(self):
        root = hierarchy(('android', "Quickstep isn't responding", '[0,0][100,20]'),
                         ('android', 'Wait', '[0,40][100,60]'))
        self.assertEqual(navigation.resolve(root, 'Сохранённое'), ('wait', 50, 50))
        root[1].set('resource-id', 'other:id/wait')
        with self.assertRaises(ValueError):
            navigation.resolve(root, 'Сохранённое')

    def test_application_anr_wins_even_with_a_system_anr(self):
        root = hierarchy(('android', "System UI isn't responding", '[0,0][100,20]'),
                         ('android', "VK Music Export isn't responding", '[0,20][100,40]'),
                         ('android', 'Wait', '[0,40][100,60]'))
        with self.assertRaises(navigation.ApplicationAnr):
            navigation.resolve(root, 'Сохранённое')

    def test_disabled_or_unidentified_system_controls_fail(self):
        for attribute in ('enabled', 'clickable', 'resource-id'):
            root = hierarchy(('android', "Quickstep isn't responding", '[0,0][100,20]'),
                             ('android', 'Wait', '[0,40][100,60]'))
            root[1].set(attribute, '')
            with self.assertRaises(ValueError):
                navigation.resolve(root, 'Сохранённое')
