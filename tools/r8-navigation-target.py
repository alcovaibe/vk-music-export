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


class ApplicationAnr(ValueError):
    pass


def resolve(root, label):
    nodes = list(root.iter('node'))
    system = [node for node in nodes if node.get('package') == 'android']
    titles = [node for node in system if "isn't responding" in node.get('text', '')]
    known = {"System UI isn't responding", "Quickstep isn't responding"}
    if any(node.get('text') not in known for node in titles):
        raise ApplicationAnr('Application or unknown ANR must not be dismissed by the navigation test')
    if titles:
        if len(titles) != 1 or titles[0].get('resource-id') != 'android:id/alertTitle':
            raise ValueError('System ANR title is not uniquely identified')
        waits = {point for node in system if node.get('text') == 'Wait'
                 and node.get('resource-id') == 'android:id/aerr_wait'
                 and node.get('clickable') == 'true' and node.get('enabled') == 'true'
                 if (point := center(node)) is not None}
        if len(waits) != 1:
            raise ValueError('System ANR has no unique enabled Wait action')
        return 'wait', *waits.pop()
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
    except ApplicationAnr as error:
        print(str(error), file=sys.stderr)
        sys.exit(20)
    except (ValueError, ET.ParseError) as error:
        sys.exit(str(error))
