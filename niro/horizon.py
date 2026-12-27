"""Original, locally painted twilight landscape for the Ultra theme."""

from functools import lru_cache
from math import sin
from random import Random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient


def _tone(hex_code, opacity):
    color = QColor(hex_code)
    color.setAlpha(opacity)
    return color


def _gradient(gradient, stops):
    for position, color in stops:
        gradient.setColorAt(position, QColor(color))
    return gradient


@lru_cache(maxsize=1)
def horizon():
    """Paint the illustration once, including at the first gallery preview."""
    rng = Random(23)
    image = QImage(2400, 400, QImage.Format.Format_RGB32)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    sky = _gradient(QLinearGradient(0, 0, 0, 270), (
        (0, "#252566"), (.36, "#5755ab"), (.69, "#bd88c6"), (.87, "#f9aeb3"), (1, "#ffdab2"),
    ))
    p.fillRect(image.rect(), sky)
    p.save()
    p.scale(2.5, 1)
    p.fillRect(QRectF(0, 0, 960, 270), _gradient(QRadialGradient(241, 235, 230), (
        (0, "#fff5ca"), (.26, "#ffc5a2"), (.58, "#90f899ac"), (1, "#00ffbc98"),
    )))
    p.restore()
    for _ in range(270):
        x, y = rng.uniform(0, 1650), rng.uniform(0, 165)
        radius = rng.uniform(.25, 1.65)
        p.setBrush(_tone("#fffcea", rng.randint(55, 215)))
        p.drawEllipse(QPointF(x, y), radius, radius)
    moon = QPointF(615, 163)
    p.setBrush(_gradient(QRadialGradient(moon, 172), (
        (0, "#ffffe6"), (.26, "#fff3c9"), (.51, "#73fff0be"), (1, "#00fffbf0"),
    )))
    p.drawEllipse(moon, 172, 172)
    p.setBrush(_gradient(QLinearGradient(0, 97, 0, 230), ((0, "#ffffff"), (1, "#fff0ce"))))
    p.drawEllipse(moon, 63, 63)
    for _ in range(31):
        x, y = rng.uniform(-150, 1260), rng.uniform(130, 224)
        width = rng.uniform(22, 185)
        p.setBrush(_tone("#ffefdc", rng.randint(20, 84)))
        p.drawEllipse(QPointF(x, y), width, rng.uniform(.6, 3.4))
    # Ridge contours keep an open valley, with cool foothills framing the lake.
    for layer, (start, end, valley, amplitude) in enumerate((
        ("#b676ae", "#ffbaae", 225, 57), ("#805a9f", "#cd8eae", 236, 97),
        ("#514792", "#956eab", 244, 110), ("#343576", "#695393", 262, 116),
        ("#252957", "#4b447f", 277, 156),
    )):
        path = QPainterPath(QPointF(-5, 278))
        noise = 0
        for x in range(-5, 1861, 4):
            shoulder = min(1, abs(x - 615) / (465 + layer * 43))
            noise = noise * .87 + rng.uniform(-2.3, 2.3)
            profile = .89 + .23 * sin(x / 91 + layer * 2) + .1 * sin(x / 27 + layer)
            y = valley - amplitude * shoulder * profile + 5 * sin(x / 32 + layer) + noise
            path.lineTo(x, y)
        path.lineTo(1860, 278)
        path.closeSubpath()
        p.fillPath(path, _gradient(QLinearGradient(0, 116, 0, 277), ((0, start), (1, end))))
    water = _gradient(QLinearGradient(0, 268, 0, 400), (
        (0, "#e39daa"), (.19, "#a783bb"), (.58, "#685caa"), (1, "#393d85"),
    ))
    p.fillRect(0, 268, 2400, 132, water)
    for _ in range(425):
        y = rng.uniform(269, 400)
        x = rng.uniform(170, 1140)
        p.setBrush(_tone("#ece2ff", rng.randint(12, 72)))
        p.drawEllipse(QPointF(x, y), rng.uniform(3, 45), rng.uniform(.25, 1.35))
    for _ in range(158):
        y = rng.uniform(268, 400)
        x = rng.gauss(615, 16 + (y - 268) * .28)
        p.setBrush(_tone("#fff4d1", rng.randint(90, 215)))
        p.drawEllipse(QPointF(x, y), rng.uniform(2, 36), rng.uniform(.6, 1.8))
    # Shorelines and individual cypress silhouettes give the foreground depth.
    for reflected, width, base, height, ink in (
        (False, 413, 310, 111, "#373476"), (True, 625, 331, 163, "#322e67"),
        (False, 291, 366, 142, "#222453"), (True, 464, 390, 173, "#23214b"),
        (False, 186, 400, 134, "#151936"),
    ):
        p.save()
        if reflected:
            p.translate(1410, 0)
            p.scale(-1, 1)
        p.setBrush(QColor(ink))
        shore = QPainterPath(QPointF(-1, base))
        for x in range(0, width + 1, 3):
            depth = (1 - x / width) ** 1.42
            y = base - depth * (height + 12 * sin(x / 20) + 10 * sin(x / 38))
            shore.lineTo(x, y)
            tree = rng.uniform(6, 55) * depth
            if tree > 2:
                p.drawEllipse(QPointF(x, y - .3 * tree), tree * .104, .74 * tree)
        shore.lineTo(width, base)
        shore.closeSubpath()
        p.drawPath(shore)
        p.restore()
    for x, y, size in ((379, 114, 13), (408, 106, 8), (441, 124, 11), (363, 136, 8)):
        wings = QPainterPath(QPointF(x - size, y))
        wings.quadTo(x - size * .5, y - 2, x, y + size * .36)
        wings.quadTo(x + size * .24, y, x + size * .88, y - size * .27)
        p.setPen(QPen(QColor("#302d65"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(wings)
    veil = _gradient(QLinearGradient(0, 0, 1810, 0), (
        (0, "#21201a54"), (.36, "#00201a54"), (.57, "#4d231e56"), (.75, "#ff23234d"), (1, "#181c42"),
    ))
    p.fillRect(image.rect(), veil)
    p.end()
    return image
