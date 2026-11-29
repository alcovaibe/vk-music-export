"""Resolve a real UI target; recover only the emulator's System UI ANR dialog."""
import re
import sys
import xml.etree.ElementTree as ET


def center(node):
    match = re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', node.get('bounds', ''))
    if match:
        left, top, right, bottom = map(int, match.groups())
        if right > left and bottom > top:
            return (left + right) // 2, (top + bottom) // 2
    return None


def resolve(root, label):
    nodes = list(root.iter('node'))
    system = [node for node in nodes if node.get('package') == 'android']
    if any(node.get('text') == "System UI isn't responding" for node in system):
        waits = {point for node in system if node.get('text') == 'Wait'
                 if (point := center(node)) is not None}
        if len(waits) != 1:
            raise ValueError('System UI ANR has no unique Wait action')
        return 'wait', *waits.pop()
    if any("isn't responding" in node.get('text', '') for node in system):
        raise ValueError('Application ANR must not be dismissed by the navigation test')
    points = {point for node in nodes
              if node.get('package') == 'app.alcovaibe.vkmusicexport'
              and label in (node.get('text'), node.get('content-desc'))
              if (point := center(node)) is not None}
    if len(points) != 1:
        raise ValueError(f'Expected one visible navigation target {label!r}, found {len(points)}')
    return 'tap', *points.pop()


if __name__ == '__main__':
    try:
        print(*resolve(ET.parse(sys.argv[1]).getroot(), sys.argv[2]))
    except (ValueError, ET.ParseError) as error:
        sys.exit(str(error))
