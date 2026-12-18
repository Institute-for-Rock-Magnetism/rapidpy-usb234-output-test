import unittest
from unittest.mock import Mock

from PySide6 import QtWidgets

from usb234_output_test import app
from rapidpy_common.glass import apply_glassmorphism_theme


class LayoutTests(unittest.TestCase):
    def test_minimum_size(self):
        qt = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        apply_glassmorphism_theme(qt)
        window = app.Usb234OutputTestDialog("FAKE", Mock())
        window._startup = lambda: None
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.hide)
        window.show()
        qt.processEvents()
        window.resize(window.minimumSize())
        qt.processEvents()
        labels = {label.text(): label for label in window.findChildren(QtWidgets.QLabel)}
        for _, _, name in app.DIGITAL_OUTPUTS:
            label = labels[name]
            self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(name))
