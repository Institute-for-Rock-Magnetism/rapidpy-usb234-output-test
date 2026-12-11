"""Operator-controlled VB6-style output check for an isolated USB-234 board."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from rapid_main.dac import DacChannelConfig, DacCommandPlanner, execute_dac_command
from rapid_main.glass_theme import TOKENS, apply_main_glass_theme, set_semantic_status
from rapidpy_common.mcc_daq import MccDaq, MccError
from rapidpy_common.ui import apply_liquid_glass_theme, load_app_icon, set_app_icon


AUXPORT = 1
BIP10VOLTS = 1
AOUT_MIN_V = 0.0
AOUT_MAX_V = 1.0
TITLE = "RAPID · USB-234 Output Test"
ICON_NAME = "usb234_output_test.png"
ASSETS = Path(__file__).resolve().parent / "assets"

# Each entry records the channel number, USB-234 screw-terminal pin, and VB6 role.
DIGITAL_OUTPUTS = (
    (0, 17, "ARM coil relay (ARMSet)"),
    (1, 18, "IRM fire trigger (IRMFire)"),
    (2, 19, "Degausser cooling air (DegausserToggle)"),
    (3, 20, "IRM trim control (IRMTrim)"),
    (4, 21, "Unassigned in VB6"),
    (5, 22, "Vacuum pump (MotorToggle)"),
    (6, 23, "Rod vacuum valve (VacuumToggleA)"),
    (7, 24, "VacuumToggleB (declared, unused)"),
)
ANALOG_OUTPUTS = (
    (0, 14, "ARM DC bias setpoint (ARMVoltageOut)"),
    (1, 15, "IRM charge setpoint (IRMVoltageOut)"),
)

BENCH_STYLE = f"""
QDialog#glassDialog, QDialog#usb234Guide {{
    background: #f6efed;
}}
QLabel {{ background: transparent; color: {TOKENS.ink}; }}
QLabel#benchTitle {{ color: {TOKENS.maroon_dark}; font-size: 22px; font-weight: 700; }}
QLabel#benchBoard, QLabel#benchPin, QLabel#benchRange {{ color: {TOKENS.muted}; }}
QLabel#benchSection {{ color: {TOKENS.maroon_dark}; font-size: 14px; font-weight: 700; }}
QLabel#benchChannel {{
    font-weight: 700; padding: 2px 4px; border-radius: 4px; border-left: 3px solid transparent;
}}
QLabel#benchChannel[active="true"] {{
    color: {TOKENS.maroon_dark}; background: #f4e0e5; border-left-color: {TOKENS.maroon};
}}
QFrame#benchInterlock {{
    background: #fff3d4; border: 1px solid #e5c979; border-left: 3px solid #b87b12;
    border-radius: 7px;
}}
QFrame#benchInterlock QCheckBox {{ background: transparent; color: #51360d; }}
QFrame#benchInterlock QCheckBox::indicator {{
    width: 14px; height: 14px; background: #fffdf8; border: 1px solid #aa8849;
    border-radius: 3px;
}}
QFrame#benchInterlock QCheckBox::indicator:checked {{
    background: {TOKENS.maroon}; border-color: {TOKENS.maroon};
}}
QFrame#benchOutputs, QTextBrowser#benchGuideText {{
    background: #fffbfa; border: 1px solid #e5d8d9; border-radius: 10px;
}}
QPushButton#benchCommand, QPushButton#benchOff, QPushButton#benchReset,
QPushButton#benchFooter {{
    min-height: 20px; padding: 3px 9px; border-radius: 6px;
    color: {TOKENS.ink}; background: #ffffff; border: 1px solid #d6c5c9;
}}
QPushButton#benchCommand:hover, QPushButton#benchFooter:hover {{ background: #f8eaed; }}
QPushButton#benchCommand:pressed, QPushButton#benchFooter:pressed {{ background: #eedadd; }}
QPushButton#benchOff:enabled, QPushButton#benchReset:enabled {{
    color: white; background: {TOKENS.maroon}; border-color: {TOKENS.maroon};
    font-weight: 650;
}}
QPushButton#benchOff:hover:enabled, QPushButton#benchReset:hover:enabled {{
    background: {TOKENS.maroon_dark};
}}
QPushButton#benchOff:focus:enabled, QPushButton#benchReset:focus:enabled {{
    border: 1px solid {TOKENS.gold};
}}
QLineEdit#benchVoltage {{
    min-height: 20px; padding: 3px 7px; border-radius: 6px;
    background: white; border: 1px solid #bdabb0;
}}
QPushButton#benchCommand:disabled, QPushButton#benchOff:disabled, QPushButton#benchReset:disabled,
QLineEdit#benchVoltage:disabled {{
    color: #786b6f; background: #f3eeee; border: 1px dashed #c8b6b2; font-weight: 400;
}}
QPushButton:focus, QLineEdit#benchVoltage:focus, QCheckBox:focus {{
    border: 1px solid {TOKENS.maroon};
}}
QLabel#benchStatus {{
    padding: 7px 10px; border-radius: 7px; background: #efe5e6; color: #513a40;
}}
QLabel#benchStatus[status="ready"] {{ background: #e9f1e9; color: #24502e; }}
QLabel#benchStatus[status="active"] {{ background: #f4e0e5; color: {TOKENS.maroon_dark}; }}
QLabel#benchStatus[status="error"] {{ background: #fce6e4; color: #891d21; }}
"""


@contextmanager
def _registered_device(ul, device, board_number_in_use: int):
    """Use an existing registration or allocate a temporary number."""
    board = ul.get_board_number(device)
    if board >= 0:
        yield MccDaq(board)
        return

    for board in range(99, -1, -1):
        try:
            ul.create_daq_device(board, device)
        except ul.ULError as exc:
            if exc.errorcode != board_number_in_use:
                raise
        else:
            break
    else:
        raise MccError("There is no free MCC board number for this test.")

    try:
        yield MccDaq(board)
    finally:
        ul.release_daq_device(board)


@contextmanager
def _bench_dialog_lock(serial: str):
    path = QtCore.QDir.temp().filePath(f"rapid-usb234-{serial}.lock")
    lock = QtCore.QLockFile(path)
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QtCore.QLockFile.LockError.LockFailedError:
            raise MccError(f"Close the other RAPID bench test for USB-234 {serial} first.")
        raise MccError(f"Could not reserve USB-234 {serial} for the bench test.")
    try:
        yield
    finally:
        lock.unlock()


def show_output_test(parent: QtWidgets.QWidget | None = None, *, serial: str | None = None) -> None:
    """Open the bench dialog in an existing QApplication."""
    try:
        from mcculw import ul
        from mcculw.enums import ErrorCode, InterfaceType
    except (ImportError, OSError) as exc:
        raise MccError("This test requires MCC Universal Library for Windows and the mcculw Python package.") from exc

    try:
        devices = [
            device for device in ul.get_daq_device_inventory(InterfaceType.USB)
            if device.product_name == "USB-234" and device.unique_id.isascii() and device.unique_id.isalnum()
        ]
        if not devices:
            raise MccError("No USB-234 with a readable serial number is connected.")

        if serial is None and len(devices) > 1:
            serial, chosen = QtWidgets.QInputDialog.getItem(
                parent, TITLE, "USB-234 serial number",
                sorted({device.unique_id.upper() for device in devices}), editable=False,
            )
            if not chosen:
                return
        selected_serial = (serial.strip() if serial is not None else devices[0].unique_id).upper()
        matches = [device for device in devices if device.unique_id.upper() == selected_serial]
        if len(matches) != 1:
            raise MccError(f"Expected one USB-234 with serial {selected_serial}. Found {len(matches)}.")

        with _bench_dialog_lock(selected_serial):
            with _registered_device(ul, matches[0], ErrorCode.BOARDNUMINUSE) as daq:
                Usb234OutputTestDialog(selected_serial, daq, parent).exec()
    except ul.ULError as exc:
        raise MccError(str(exc)) from exc


class Usb234OutputTestDialog(QtWidgets.QDialog):
    def __init__(self, serial: str, daq: MccDaq, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        icon = load_app_icon(ICON_NAME, ASSETS)
        self.setWindowIcon(icon)
        self.setObjectName("glassDialog")
        self.setMinimumWidth(575)
        self.setStyleSheet(BENCH_STYLE)
        self._daq = daq
        self._planner = DacCommandPlanner([
            DacChannelConfig(channel, f"AOUT{channel}", AOUT_MIN_V, AOUT_MAX_V)
            for channel, _, _ in ANALOG_OUTPUTS
        ])
        self._active: tuple[str, int] | None = None
        self._bench_confirmed = False
        self._reset_required = False
        self._command_buttons: dict[tuple[str, int], tuple[QtWidgets.QPushButton, ...]] = {}
        self._off_buttons: dict[tuple[str, int], QtWidgets.QPushButton] = {}
        self._channel_labels: dict[tuple[str, int], QtWidgets.QLabel] = {}

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(10)
        mark = QtWidgets.QLabel()
        mark.setPixmap(icon.pixmap(42, 42))
        title = QtWidgets.QLabel("USB-234 Output Test")
        title.setObjectName("benchTitle")
        identity = QtWidgets.QLabel(f"Connected · Serial {serial}")
        identity.setObjectName("benchBoard")
        header_text = QtWidgets.QVBoxLayout()
        header_text.setSpacing(0)
        header_text.addWidget(title)
        header_text.addWidget(identity)
        header.addWidget(mark)
        header.addLayout(header_text, 1)
        layout.addLayout(header)

        interlock = QtWidgets.QFrame()
        interlock.setObjectName("benchInterlock")
        interlock_layout = QtWidgets.QHBoxLayout(interlock)
        interlock_layout.setContentsMargins(10, 5, 10, 5)
        self._armed = QtWidgets.QCheckBox("Lab harness disconnected. Only the meter is connected.")
        self._armed.toggled.connect(self._set_armed)
        interlock_layout.addWidget(self._armed)
        layout.addWidget(interlock)

        panel = QtWidgets.QFrame()
        panel.setObjectName("benchOutputs")
        outputs = QtWidgets.QGridLayout(panel)
        outputs.setContentsMargins(10, 7, 10, 8)
        outputs.setHorizontalSpacing(8)
        outputs.setVerticalSpacing(3)
        outputs.setColumnStretch(0, 1)
        self._add_output_heading(outputs, 0, "Digital outputs")
        for row, (bit, pin, role) in enumerate(DIGITAL_OUTPUTS, start=1):
            output = ("digital", bit)
            low = self._button("Low (0)", lambda _, bit=bit: self._apply("digital", bit, False))
            high = self._button("High (1)", lambda _, bit=bit: self._apply("digital", bit, True))
            self._add_output_row(outputs, row, output, pin, role, (low, high))

        analog_heading = len(DIGITAL_OUTPUTS) + 1
        self._add_output_heading(outputs, analog_heading, "Analog outputs")
        min_v, max_v = AOUT_MIN_V, AOUT_MAX_V
        self._aout0_voltage = QtWidgets.QLineEdit("0.500")
        self._aout0_voltage.setObjectName("benchVoltage")
        self._aout0_voltage.setAccessibleName(f"AOUT0 voltage, {min_v:.3f} to {max_v:.3f} volts")
        validator = QtGui.QDoubleValidator(min_v, max_v, 3, self._aout0_voltage)
        validator.setNotation(QtGui.QDoubleValidator.Notation.StandardNotation)
        locale = QtCore.QLocale.c()
        locale.setNumberOptions(QtCore.QLocale.NumberOption.RejectGroupSeparator)
        validator.setLocale(locale)
        self._aout0_voltage.setValidator(validator)
        self._aout0_voltage.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        self._aout0_voltage.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        self._aout0_voltage.setFixedWidth(78)
        self._aout0_apply = self._button("Apply V", self._apply_aout0)
        self._aout0_voltage.textChanged.connect(self._update_controls)
        range_label = QtWidgets.QLabel(f"{min_v:.3f}–{max_v:.3f} V")
        range_label.setObjectName("benchRange")
        channel, pin, role = ANALOG_OUTPUTS[0]
        aout0_controls = self._add_output_row(
            outputs, analog_heading + 1, ("analog", channel), pin, role, (self._aout0_apply,),
        )
        aout0_controls.insertWidget(0, self._aout0_voltage)
        aout0_controls.insertWidget(1, range_label)

        channel, pin, role = ANALOG_OUTPUTS[1]
        presets = tuple(
            self._button(f"{voltage:.2f} V", lambda _, voltage=voltage: self._apply("analog", 1, voltage))
            for voltage in (0.50, 1.00)
        )
        self._add_output_row(outputs, analog_heading + 2, ("analog", channel), pin, role, presets)
        layout.addWidget(panel)

        self._status = QtWidgets.QLabel()
        self._status.setObjectName("benchStatus")
        self._status.setWordWrap(True)
        self._status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self._set_status("Confirm the harness is disconnected to initialize all outputs.")
        layout.addWidget(self._status)

        buttons = QtWidgets.QHBoxLayout()
        self._reset_button = self._button("Reset All", lambda: self._reset_all("All outputs are off."), "benchReset")
        guide_button = self._button("Test Guide", self._show_guide, "benchFooter")
        close_button = self._button("Close", self.reject, "benchFooter")
        buttons.addWidget(self._reset_button)
        buttons.addStretch()
        for button in (guide_button, close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self._update_controls()
        self._armed.setFocus()

    @staticmethod
    def _button(text, action, style="benchCommand") -> QtWidgets.QPushButton:
        button = QtWidgets.QPushButton(text)
        button.setObjectName(style)
        button.setAutoDefault(False)
        button.clicked.connect(action)
        return button

    @staticmethod
    def _add_output_heading(grid: QtWidgets.QGridLayout, row: int, title: str) -> None:
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("benchSection")
        grid.addWidget(heading, row, 0, 1, 3)

    def _add_output_row(self, grid, row: int, output: tuple[str, int], pin: int, role: str, commands) -> QtWidgets.QHBoxLayout:
        name = self._output_name(*output)
        labels = QtWidgets.QHBoxLayout()
        labels.setSpacing(6)
        channel = QtWidgets.QLabel(name)
        channel.setObjectName("benchChannel")
        channel.setFixedWidth(56)
        pin_label = QtWidgets.QLabel(f"Pin {pin}")
        pin_label.setObjectName("benchPin")
        pin_label.setFixedWidth(38)
        labels.addWidget(channel)
        labels.addWidget(pin_label)
        labels.addWidget(QtWidgets.QLabel(role), 1)
        grid.addLayout(labels, row, 0)
        self._channel_labels[output] = channel
        controls = QtWidgets.QHBoxLayout()
        controls.setSpacing(6)
        for button in commands:
            button.setAccessibleName(f"{name} {button.text()}")
            button.setMinimumWidth(64)
            controls.addWidget(button, 1)
        grid.addLayout(controls, row, 1)
        off = self._button("Off", lambda: self._switch_off(*output), "benchOff")
        off.setMinimumWidth(46)
        off.setAccessibleName(f"{name} Off")
        grid.addWidget(off, row, 2)
        self._command_buttons[output] = commands
        self._off_buttons[output] = off
        return controls

    @staticmethod
    def _output_name(kind: str, channel: int) -> str:
        return f"AOUT{channel}" if kind == "analog" else f"DIO{channel}"

    def _show_guide(self) -> None:
        guide = QtWidgets.QDialog(self)
        guide.setObjectName("usb234Guide")
        guide.setWindowTitle("USB-234 Test Guide")
        guide.setWindowIcon(self.windowIcon())
        guide.resize(550, 520)
        instructions = QtWidgets.QTextBrowser(guide)
        instructions.setObjectName("benchGuideText")
        instructions.setAccessibleName("USB-234 test instructions and legacy assignments")
        instructions.setOpenExternalLinks(True)
        instructions.document().setDefaultStyleSheet(
            f"body {{ color: {TOKENS.ink}; }} b, a {{ color: {TOKENS.maroon_dark}; }} "
            "th { background: #f2e4e6; }"
        )
        digital_rows = "".join(
            f"<tr><td>DIO{bit}</td><td>{pin}</td><td>{role}</td></tr>"
            for bit, pin, role in DIGITAL_OUTPUTS
        )
        analog_rows = "".join(
            f"<tr><td>AOUT{channel}</td><td>{pin}</td><td>{role}</td></tr>"
            for channel, pin, role in ANALOG_OUTPUTS
        )
        instructions.setHtml(
            "<b>Bench setup</b><br>"
            "Disconnect the lab harness. Use a meter in DC volts mode with the black lead in COM "
            "and the red lead in the V jack. Confirm the harness is disconnected to initialize "
            "all outputs before testing.<br><br>"
            "<b>Meter check</b><br>"
            "Hold the black probe at GND (pin 32) and the red probe at +VO (pin 31). Expect about 5 V.<br><br>"
            "<b>Digital outputs</b><br>"
            "Keep the black probe on GND and move the red probe to the selected DIO0–DIO7 terminal. "
            "Select Low, then High. Expect near 0 V for Low and about 3.3 V for High with the meter "
            "as the only load. These buttons drive raw logic levels. Off returns the line to input "
            "mode.<br><br>"
            "<b>Analog outputs</b><br>"
            "Move the black probe to AGND (pin 16). Measure AOUT0 (pin 14) and AOUT1 (pin 15). "
            f"Set AOUT0 anywhere from {AOUT_MIN_V:.3f} to {AOUT_MAX_V:.3f} V and click Apply V. "
            "AOUT1 offers 0.50 V and 1.00 V. Compare each meter reading with the requested value. "
            "Off sets an analog channel to 0 V.<br><br>"
            "Put the probes in place before driving an output. One output stays active until you "
            "switch it off, use Reset All, or close the test. At initialization and normal close, "
            "both analog channels are set to 0 V and all digital lines return to input mode.<br><br>"
            "<b>Legacy MCC output assignments</b><br>"
            "The USB-234 uses the same digital bit and analog channel numbers as the old PCI board.<br><br>"
            "<table cellspacing='4' cellpadding='2'>"
            "<tr><th>Output</th><th>USB-234 pin</th><th>VB6 assignment</th></tr>"
            f"{digital_rows}{analog_rows}"
            "</table><br>"
            "<b>How the old ARM circuit was controlled</b><br>"
            "<b>AOUT0 (pin 14, ARMVoltageOut)</b> is the DC bias setpoint for the ARM box. "
            "<b>DIO0 (pin 17, ARMSet)</b> is the relay command. In the VB6 wiring, Low connected "
            "the ARM box to the coil and High disconnected it. ADwin generated the alternating "
            "field waveform used during ARM. The bench test measures AOUT0 with the lab harness "
            "disconnected.<br><br>"
            "<a href='https://files.digilent.com/manuals/USB-234.pdf#page=13'>USB-234 pinout and specifications</a>"
        )
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close, guide)
        buttons.rejected.connect(guide.reject)
        layout = QtWidgets.QVBoxLayout(guide)
        layout.addWidget(instructions)
        layout.addWidget(buttons)
        guide.exec()

    def _set_armed(self, checked: bool) -> None:
        if checked:
            self._bench_confirmed = True
            self._reset_all("All outputs are off. Choose an output to test.")
            return
        self._set_status("Output controls disabled.")
        self._update_controls()

    def _set_status(self, text: str, level: str = "neutral") -> None:
        set_semantic_status(self._status, text, level, accessible_name="Output status", show_prefix=False)

    def _update_controls(self) -> None:
        idle = self._active is None
        ready = self._armed.isChecked() and not self._reset_required
        self._armed.setEnabled(idle and not self._reset_required)
        self._aout0_voltage.setEnabled(not self._reset_required and (idle or self._active == ("analog", 0)))
        for output, buttons in self._command_buttons.items():
            enabled = ready and (idle or self._active == output)
            for button in buttons:
                valid_value = button is not self._aout0_apply or self._aout0_voltage.hasAcceptableInput()
                button.setEnabled(enabled and valid_value)
            self._off_buttons[output].setEnabled(ready and self._active == output)
            label = self._channel_labels[output]
            active = ready and self._active == output
            if label.property("active") != active:
                label.setProperty("active", active)
                label.style().unpolish(label)
                label.style().polish(label)
        self._reset_button.setEnabled(self._armed.isChecked())

    def write_voltage(self, channel: int, voltage: float) -> int:
        return self._daq.analog_output(channel, voltage, BIP10VOLTS)

    def _apply_aout0(self) -> None:
        if self._aout0_voltage.hasAcceptableInput():
            self._apply("analog", 0, float(self._aout0_voltage.text()))

    def _apply(self, kind: str, channel: int, value: float | bool) -> None:
        output = kind, channel
        if not self._armed.isChecked() or self._reset_required or self._active not in (None, output):
            return
        command = self._planner.plan_write(channel, float(value)) if kind == "analog" else None
        if command is not None and not command.allowed:
            self._set_status(command.reason, "error")
            return
        self._active = output
        self._update_controls()
        try:
            if command is not None:
                raw = execute_dac_command(self, command)
                level = f"{float(value):.3f} V (DAC code {raw})"
            else:
                self._daq.digital_output(AUXPORT, channel, bool(value))
                level = "High (1)" if value else "Low (0)"
        except (RuntimeError, OSError, ValueError) as exc:
            self._switch_off(kind, channel, f"Write failed. {exc}")
            return
        self._set_status(f"Active output {self._output_name(kind, channel)} · {level}. Use Off to end the test.", "active")

    def _drive_off(self, kind: str, channel: int) -> None:
        if kind == "analog":
            execute_dac_command(self, self._planner.plan_zero(channel))
        else:
            self._daq.release_digital_output(AUXPORT, channel)

    def _switch_off(self, kind: str, channel: int, preceding_error: str = "") -> None:
        if self._active != (kind, channel):
            return
        name = self._output_name(kind, channel)
        try:
            self._drive_off(kind, channel)
        except (RuntimeError, OSError, ValueError) as exc:
            self._reset_required = True
            message = f"{name} reset failed. {exc} Keep the harness disconnected and use Reset All."
        else:
            self._active = None
            state = "0 V" if kind == "analog" else "input mode"
            message = f"{name} off. Output returned to {state}."
        self._update_controls()
        self._set_status(f"{preceding_error} {message}".strip(),
                         "error" if preceding_error or self._reset_required else "ready")

    def _reset_all(self, success_message: str) -> bool:
        errors = []
        for kind, channels in (("analog", ANALOG_OUTPUTS), ("digital", DIGITAL_OUTPUTS)):
            for channel, _, _ in channels:
                try:
                    self._drive_off(kind, channel)
                except (RuntimeError, OSError, ValueError) as exc:
                    errors.append(f"{self._output_name(kind, channel)}: {exc}")
        self._reset_required = bool(errors)
        if errors:
            self._set_status(f"Reset failed. {'. '.join(errors)}. Keep the harness disconnected.", "error")
        else:
            self._active = None
            self._set_status(success_message, "ready")
        self._update_controls()
        return not errors

    def done(self, result: int) -> None:
        if not self._bench_confirmed or self._reset_all("All outputs are off."):
            super().done(result)


def run_usb234_output_test(serial: str | None = None) -> int:
    app = QtWidgets.QApplication([TITLE])
    set_app_icon(app, ICON_NAME, ASSETS, app_id="UMN.IRM.RAPID.USB234Test")
    apply_liquid_glass_theme(app)
    apply_main_glass_theme(app)
    try:
        show_output_test(serial=serial)
    except MccError as exc:
        QtWidgets.QMessageBox.critical(None, TITLE, str(exc))
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rapid-usb234-test", description="USB-234 bench output test")
    parser.add_argument("serial", nargs="?", help="serial number of the bench USB-234")
    return run_usb234_output_test(parser.parse_args(argv).serial)
