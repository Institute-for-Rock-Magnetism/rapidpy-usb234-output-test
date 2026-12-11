from __future__ import annotations

import sys
from pathlib import Path

from PySide6 import QtCore, QtGui

RAPIDPY_ROOT = Path(__file__).resolve().parents[2]
if str(RAPIDPY_ROOT) not in sys.path:
    sys.path.insert(0, str(RAPIDPY_ROOT))

from rapidpy_common.app_icon import TileStyle, generate_icon_files, run_icon_cli

TILE = TileStyle(
    start_color="#862037",
    end_color="#3c0d24",
    corner_radius_ratio=0.25,
    border_color="#FBF7F2",
    border_opacity=0.16,
    border_width_ratio=3.0 / 256.0,
)
FILL_RATIO = 0.78
SMALL_FILL_RATIO = 0.83


def draw_glyph(painter: QtGui.QPainter, size: float, stroke_scale: float) -> None:
    gold_grad = QtGui.QLinearGradient(200, 160, 824, 864)
    gold_grad.setColorAt(0.0, QtGui.QColor("#f9d27a"))
    gold_grad.setColorAt(1.0, QtGui.QColor("#efbc5c"))
    gold_pen = QtGui.QPen(
        QtGui.QBrush(gold_grad),
        34.0 * stroke_scale,
        QtCore.Qt.PenStyle.SolidLine,
        QtCore.Qt.PenCapStyle.RoundCap,
        QtCore.Qt.PenJoinStyle.RoundJoin,
    )

    # Side IC pins (3 left, 3 right).
    pin_pen = QtGui.QPen(
        QtGui.QBrush(gold_grad),
        38.0 * stroke_scale,
        QtCore.Qt.PenStyle.SolidLine,
        QtCore.Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(pin_pen)
    for y in (322, 512, 702):
        painter.drawLine(142, y, 240, y)
        painter.drawLine(784, y, 882, y)

    # IC body.
    body = QtCore.QRectF(240, 178, 544, 668)
    painter.setPen(gold_pen)
    painter.setBrush(QtGui.QColor("#401027"))
    painter.drawRoundedRect(body, 96, 96)

    # Square pulse waveform inside chip.
    pulse_pen = QtGui.QPen(
        QtGui.QBrush(gold_grad),
        42.0 * stroke_scale,
        QtCore.Qt.PenStyle.SolidLine,
        QtCore.Qt.PenCapStyle.RoundCap,
        QtCore.Qt.PenJoinStyle.RoundJoin,
    )
    painter.setPen(pulse_pen)
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    pulse = QtGui.QPainterPath(QtCore.QPointF(328, 608))
    pulse.lineTo(418, 608)
    pulse.lineTo(418, 408)
    pulse.lineTo(606, 408)
    pulse.lineTo(606, 608)
    pulse.lineTo(696, 608)
    painter.drawPath(pulse)


def draw_icon(output_png: Path, output_ico: Path) -> None:
    generate_icon_files(
        output_png=output_png,
        output_ico=output_ico,
        tile=TILE,
        glyph_drawer=draw_glyph,
        fill_ratio=FILL_RATIO,
        small_fill_ratio=SMALL_FILL_RATIO,
    )


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    return run_icon_cli(
        output_png=root / "assets" / "usb234_output_test.png",
        output_ico=root / "assets" / "usb234_output_test.ico",
        output_icns=root / "assets" / "usb234_output_test.icns",
        iconset_name="usb234_output_test",
        tile=TILE,
        glyph_drawer=draw_glyph,
        fill_ratio=FILL_RATIO,
        small_fill_ratio=SMALL_FILL_RATIO,
    )


if __name__ == "__main__":
    raise SystemExit(main())
