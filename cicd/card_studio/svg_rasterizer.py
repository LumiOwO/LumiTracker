"""Small offline SVG subset for the HUD artwork. Coordinates are in viewBox units."""

import math
import re
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw

NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _arc(start, end, rx, ry, rotation, large, sweep):
    if start == end or not rx or not ry:
        return [end]
    angle = math.radians(rotation)
    axis = complex(math.cos(angle), math.sin(angle))
    delta = (start - end) / (2 * axis)
    scale = max(1, math.hypot(delta.real / rx, delta.imag / ry))
    rx, ry = abs(rx) * scale, abs(ry) * scale
    unit = complex(delta.real / rx, delta.imag / ry)
    center = unit * 1j * math.sqrt(max(0, 1 / abs(unit)**2 - 1))
    if large != sweep:
        center = -center
    a, b = unit - center, -unit - center
    first = math.atan2(a.imag, a.real)
    span = (math.atan2(b.imag, b.real) - first) % math.tau
    if not sweep:
        span -= math.tau
    points = []
    for i in range(1, 65):
        t = first + span * i / 64
        points.append((start + end) / 2 + axis * complex(
            rx * (center.real + math.cos(t)), ry * (center.imag + math.sin(t))))
    return points


def _paths(data):
    tokens = re.findall(NUMBER + r"|[A-Za-z]", data)[::-1]
    points = []
    current = 0j
    while tokens:
        if tokens[-1].isalpha():
            command = tokens.pop()
        op = command.upper()
        origin = current if command.islower() else 0j

        def point():
            return origin + complex(float(tokens.pop()), float(tokens.pop()))

        if op == "M":
            if points:
                yield points
            points = [point()]
            command = "l" if command.islower() else "L"
        elif op == "Z":
            points.append(points[0])
            yield points
            current = points[0]
            points = []
            continue
        elif op == "L":
            points.append(point())
        elif op == "H":
            points.append(complex(origin.real + float(tokens.pop()), current.imag))
        elif op == "V":
            points.append(complex(current.real, origin.imag + float(tokens.pop())))
        elif op in ("Q", "C"):
            controls = [current] + [point() for _ in range(2 if op == "Q" else 3)]
            for i in range(1, 33):
                row = controls
                while len(row) > 1:
                    row = [a + (b - a) * i / 32 for a, b in zip(row, row[1:])]
                points.append(row[0])
        elif op == "A":
            args = [float(tokens.pop()) for _ in range(5)]
            points.extend(_arc(current, point(), *args))
        else:
            raise ValueError("Unsupported path command " + command)
        current = points[-1]
    if points:
        yield points


def _transform(z, transforms):
    for name, args in reversed(transforms):
        if name == "translate":
            z += complex(*args)
        elif name == "scale":
            z = complex(z.real * args[0], z.imag * args[-1])
        elif name == "rotate":
            angle = math.radians(args[0])
            pivot = complex(*args[1:])
            z = pivot + (z - pivot) * complex(math.cos(angle), math.sin(angle))
        elif name == "matrix":
            a, b, c, d, e, f = args
            z = z.real * complex(a, b) + z.imag * complex(c, d) + complex(e, f)
        else:
            raise ValueError("Unsupported transform " + name)
    return z


def rasterize_svg(path, size=None):
    root = ET.parse(path).getroot()
    x0, y0, w, h = map(float, re.findall(NUMBER, root.attrib["viewBox"]))
    width, height = size or (round(w), round(h))
    image = Image.new("RGB", (width * 4, height * 4))
    draw = ImageDraw.Draw(image)
    sx, sy = image.width / w, image.height / h

    def render(node, style, transforms):
        tag = node.tag.split("}")[-1]
        attrs = node.attrib
        style = {**style, **attrs}
        transforms = transforms + [(name, list(map(float, re.findall(NUMBER, args))))
                                   for name, args in re.findall(r"(\w+)\(([^)]*)\)", attrs.get("transform", ""))]
        if tag in ("svg", "g"):
            for child in node:
                render(child, style, transforms)
            return

        def value(key):
            return float(attrs.get(key, 0))

        if tag == "path":
            paths = _paths(attrs["d"])
        elif tag == "rect":
            a = complex(value("x"), value("y"))
            b, c = value("width"), value("height") * 1j
            paths = [[a, a + b, a + b + c, a + c, a]]
        elif tag in ("circle", "ellipse"):
            center = complex(value("cx"), value("cy"))
            rx, ry = value("r") or value("rx"), value("r") or value("ry")
            paths = [[center + complex(rx * math.cos(i * math.pi / 64), ry * math.sin(i * math.pi / 64))
                      for i in range(129)]]
        elif tag == "line":
            paths = [[complex(value("x1"), value("y1")), complex(value("x2"), value("y2"))]]
        elif tag in ("polygon", "polyline"):
            coords = iter(map(float, re.findall(NUMBER, attrs["points"])))
            points = [complex(x, y) for x, y in zip(coords, coords)]
            paths = [points + points[:1] if tag == "polygon" else points]
        else:
            raise ValueError("Unsupported SVG element " + tag)
        fill, stroke = style.get("fill", "black"), style.get("stroke", "none")
        weight = round(float(style.get("stroke-width", 1)) * sx *
                       abs(_transform(1, transforms) - _transform(0, transforms)))
        for path_points in paths:
            points = [((p.real - x0) * sx, (p.imag - y0) * sy)
                      for p in (_transform(z, transforms) for z in path_points)]
            if fill != "none" and len(points) > 2:
                draw.polygon(points, fill)
            if stroke != "none" and weight:
                draw.line(points, stroke, weight, joint="curve")
                if style.get("stroke-linecap") == "round":
                    r = weight / 2
                    for x, y in (points[0], points[-1]):
                        draw.ellipse((x-r, y-r, x+r, y+r), stroke)

    render(root, {}, [])
    return image.resize((width, height), Image.Resampling.BOX)
