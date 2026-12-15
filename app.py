"""Operator-controlled VB6-style output check for an isolated USB-234 board."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from rapidpy_common.dac import DacChannelConfig, DacCommandPlanner
from rapidpy_common.glass_theme import TOKENS, apply_main_glass_theme, set_semantic_status
from rapidpy_common.hardware_safety import HardwareSafetyError, HardwareSafetyStore, default_safety_path
from rapidpy_common.mcc_daq import MccDaq, MccError
from rapidpy_common.safety_ui import CloseoutGuard, LifecycleRunner, SafetyBanner
from rapidpy_common.startup_closeout import SafetyLifecycle, describe_pending
from rapidpy_common.ui import apply_liquid_glass_theme, load_app_icon, set_app_icon
from .safety import APP_ID, OFF_CONFIRMED, VALVES_OFF, XYZ_MOVING, OutputSession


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
# Off levels VB6 drives and holds (frmVacuum.frm, frmIRMARM.frm, TrimOnTrue=False).
# Low on DIO1 fires the IRM and low on DIO0 connects the ARM box, so both rest high.
# VB6 never drives DIO4 or DIO7; Off returns those to input mode.
DIGITAL_OFF_LEVELS = {0: True, 1: True, 2: False, 3: False, 5: False, 6: False}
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


def _find_board(serial: str):
    ul, board_in_use, devices = _mcc_devices()
    matches = [device for device in devices if device.unique_id.upper() == serial]
    if len(matches) != 1:
        raise MccError(f"Reconnect the original USB-234 board, serial {serial}.")
    return ul, matches[0], board_in_use


def _mcc_devices():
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
    except ul.ULError as exc:
        raise MccError(str(exc)) from exc
    return ul, ErrorCode.BOARDNUMINUSE, devices


class _BoardConnection:
    """Keep the selected USB-234 registered from its first use until the test closes.

    VB6 writes to a board that stays registered. Registering it again for each
    command can return its outputs to input mode, which pulses the driven lines
    and can switch whatever is wired to them.
    """

    def __init__(self, serial: str | None):
        self._serial = serial
        self._registration: ExitStack | None = None
        self._board = -1

    @contextmanager
    def open(self):
        try:
            if self._registration is None:
                ul, device, board_in_use = _find_board(self._serial)
                with ExitStack() as registration:
                    self._board = registration.enter_context(_registered_device(ul, device, board_in_use)).board
                    self._registration = registration.pop_all()
            # A new MccDaq sets each bit to output again before its first write,
            # as VB6 does, so a board that was replugged is still driven.
            yield MccDaq(self._board)
        except Exception:
            # Register again on the next command. The board may have been unplugged.
            self.close()
            raise

    def close(self) -> None:
        registration, self._registration = self._registration, None
        if registration is not None:
            # A missing board cannot be released. Keep the error that led here.
            with suppress(Exception):
                registration.close()


def show_output_test(parent: QtWidgets.QWidget | None = None, *, serial: str | None = None) -> None:
    """Open the bench dialog in an existing QApplication."""
    store = HardwareSafetyStore(default_safety_path())
    pending = describe_pending(APP_ID, store)
    selected = serial.strip().upper() if serial else None
    if pending.kind == "own" and selected is None:
        candidate = pending.state["plan"].get("board_serial")
        if isinstance(candidate, str) and candidate.isascii() and candidate.isalnum():
            selected = candidate
    if pending.kind == "none":
        _, _, devices = _mcc_devices()
        serials = sorted({device.unique_id.upper() for device in devices})
        if not serials:
            raise MccError("No USB-234 with a readable serial number is connected.")
        if selected is None and len(serials) > 1:
            selected, chosen = QtWidgets.QInputDialog.getItem(
                parent, TITLE, "USB-234 serial number", serials, editable=False,
            )
            if not chosen:
                return
        selected = selected or serials[0]
    if selected and (not selected.isascii() or not selected.isalnum()):
        raise MccError("Enter a valid USB-234 board serial.")

    connection = _BoardConnection(selected)

    @contextmanager
    def open_board(original):
        if original == selected:
            with connection.open() as daq:
                yield daq
            return
        with _bench_dialog_lock(original):
            ul, device, board_in_use = _find_board(original)
            with _registered_device(ul, device, board_in_use) as daq:
                yield daq

    with (_bench_dialog_lock(selected) if selected else nullcontext()):
        from rapidpy_common.safety_ui import exec_with_closeout
        dialog = Usb234OutputTestDialog(selected, None, parent, store=store, open_board=open_board)
        # The standalone tester needs a top-level event loop for aboutToQuit.
        if parent is None:
            from rapidpy_common.updates import start_module_updates
            from . import __version__

            dialog.show()
            start_module_updates(dialog, APP_ID, "RapidPy USB-234 Output Test", __version__,
                                 layout=dialog.header_row)
        try:
            exec_with_closeout(dialog, modal=parent is not None)
        finally:
            connection.close()


class Usb234OutputTestDialog(QtWidgets.QDialog):
    def __init__(self, serial: str | None, daq: MccDaq | None,
                 parent: QtWidgets.QWidget | None = None, *, store=None, open_board=None) -> None:
        super().__init__(parent)
        serial = serial.strip().upper() if serial else None
        self.setWindowTitle(TITLE)
        icon = load_app_icon(ICON_NAME, ASSETS)
        self.setWindowIcon(icon)
        self.setObjectName("glassDialog")
        self.setMinimumWidth(575)
        self.setStyleSheet(BENCH_STYLE)
        self._planner = DacCommandPlanner([
            DacChannelConfig(channel, f"AOUT{channel}", AOUT_MIN_V, AOUT_MAX_V)
            for channel, _, _ in ANALOG_OUTPUTS
        ])
        store = store if store is not None else HardwareSafetyStore(default_safety_path())
        if open_board is None:
            @contextmanager
            def open_board(original):
                if original != serial or daq is None:
                    raise MccError(f"Reconnect the original USB-234 board, serial {original}.")
                yield daq
        channel_map = {
            "analog": [[channel, pin] for channel, pin, _ in ANALOG_OUTPUTS],
            "digital": [[channel, pin] for channel, pin, _ in DIGITAL_OUTPUTS],
        }
        self._session = OutputSession(store, serial, channel_map, open_board, self._drive_off)
        self._lifecycle = SafetyLifecycle(
            APP_ID, store=self._session.view,
            recover_own=lambda state: self._session.recover(state, closing=self._closing_requested),
            release_held=self._session.release, is_holding=self._session.is_holding,
            stop_workers=lambda: not self._work_active,
        )
        self._work_active = False
        self._startup_scheduled = False
        self._startup_done = False
        self._live_owner = False
        self._closing_requested = False
        self._result_code = QtWidgets.QDialog.DialogCode.Rejected
        self._output_ready = False
        self._operation = ""
        self._runner = LifecycleRunner(self)
        self._runner.finished.connect(self._work_finished)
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
        identity = QtWidgets.QLabel(f"Board serial {serial}" if serial else "No board selected")
        identity.setObjectName("benchBoard")
        header_text = QtWidgets.QVBoxLayout()
        header_text.setSpacing(0)
        header_text.addWidget(title)
        header_text.addWidget(identity)
        header.addWidget(mark)
        header.addLayout(header_text, 1)
        self.header_row = header
        layout.addLayout(header)
        self._banner = SafetyBanner(self)
        self._banner.label.setWordWrap(True)
        self._banner.recover_requested.connect(self._recover)
        layout.addWidget(self._banner)

        interlock = QtWidgets.QFrame()
        interlock.setObjectName("benchInterlock")
        interlock.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred,
            QtWidgets.QSizePolicy.Policy.Maximum,
        )
        interlock_layout = QtWidgets.QHBoxLayout(interlock)
        interlock_layout.setContentsMargins(10, 5, 10, 5)
        self._armed = QtWidgets.QCheckBox("IRM and ARM disconnected. Only a meter or the valves under test are connected.")
        self._armed.toggled.connect(self._set_armed)
        interlock_layout.addWidget(self._armed)
        layout.addWidget(interlock)

        panel = QtWidgets.QFrame()
        panel.setObjectName("benchOutputs")
        panel.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred,
            QtWidgets.QSizePolicy.Policy.Maximum,
        )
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
        self._status.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Preferred,
            QtWidgets.QSizePolicy.Policy.Maximum,
        )
        self._status.setWordWrap(True)
        self._status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self._set_status("Confirm the connections to initialize all outputs.")
        layout.addWidget(self._status)

        buttons = QtWidgets.QHBoxLayout()
        self._reset_button = self._button("Reset All", self._reset_all, "benchReset")
        guide_button = self._button("Test Guide", self._show_guide, "benchFooter")
        close_button = self._button("Close", self.reject, "benchFooter")
        buttons.addWidget(self._reset_button)
        buttons.addStretch()
        for button in (guide_button, close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        # Last, so that showing it never moves a button under the pointer.
        self._motion = QtWidgets.QLabel(
            "XYZ Control is moving. Turning the rod vacuum off can drop a sample.")
        self._motion.setObjectName("benchStatus")
        self._motion.setProperty("status", "active")
        self._motion.setWordWrap(True)
        self._motion.hide()
        layout.addWidget(self._motion)
        self._motion_timer = QtCore.QTimer(self)
        self._motion_timer.setInterval(500)
        self._motion_timer.timeout.connect(self._show_motion)
        layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self._closeout = _BenchCloseoutGuard(self, self._lifecycle, banner=self._banner)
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
            "Disconnect the IRM and ARM lines. Connect only a meter or the valves under test, and keep "
            "the sample rod empty. Use the meter in DC volts mode with the black lead in COM and the "
            "red lead in the V jack. Confirm the connections to initialize all outputs.<br><br>"
            "<b>Meter check</b><br>"
            "Hold the black probe at GND (pin 32) and the red probe at +VO (pin 31). Expect about 5 V.<br><br>"
            "<b>Digital outputs</b><br>"
            "Keep the black probe on GND and move the red probe to the selected DIO0–DIO7 terminal. "
            "Select Low, then High. Expect near 0 V for Low and about 3.3 V for High with the meter "
            "as the only load. These buttons drive raw logic levels. Off drives the line to its VB6 off "
            "level and holds it there: High for DIO0 and DIO1, Low for DIO2, DIO3, DIO5 and DIO6. Off "
            "returns DIO4 and DIO7 to input mode.<br><br>"
            "<b>IRM and ARM lines</b><br>"
            "Low on DIO1 fires the IRM. Low on DIO0 connects the ARM box to the coil. The USB-234 powers "
            "up with every line weakly pulled low. Keep both lines disconnected from the IRM/ARM box.<br><br>"
            "<b>With XYZ Control</b><br>"
            "Cooling air (DIO2) and the rod vacuum valve (DIO6) can stay on and switch while XYZ Control "
            "connects, homes or moves. Turning the rod vacuum off during a move can drop a sample. The "
            "other outputs wait until XYZ Control stops. One output is active at a time, so turning the "
            "cooling air on turns the rod vacuum off.<br><br>"
            "<b>Analog outputs</b><br>"
            "Move the black probe to AGND (pin 16). Measure AOUT0 (pin 14) and AOUT1 (pin 15). "
            f"Set AOUT0 anywhere from {AOUT_MIN_V:.3f} to {AOUT_MAX_V:.3f} V and click Apply V. "
            "AOUT1 offers 0.50 V and 1.00 V. Compare each meter reading with the requested value. "
            "Off sets an analog channel to 0 V.<br><br>"
            "Put the probes in place before driving an output. One output stays active until you "
            "switch it off, choose another output, use Reset All, or close the test. "
            "Changing the level of an output writes only that output. Reset All sets both analog "
            "channels to 0 V and every digital line to its off level. "
            "Use the meter to check the physical output.<br><br>"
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

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if not self._startup_scheduled:
            self._startup_scheduled = True
            self._update_controls()
            self._motion_timer.start()
            QtCore.QTimer.singleShot(0, self._startup)

    def _show_motion(self) -> None:
        try:
            moving = self._session.xyz_moving()
        except HardwareSafetyError:
            return  # Commands report an unreadable safety file.
        self._motion.setVisible(moving)

    def _startup(self) -> None:
        self._start_work("startup", self._lifecycle.startup)

    def _start_work(self, operation, method) -> None:
        if self._closing_requested or self._work_active:
            return
        if operation != "startup" and self._startup_scheduled and not self._startup_done:
            return
        self._operation = operation
        self._work_active = self._runner.start(method)
        self._update_controls()

    def _work_finished(self, result) -> None:
        self._work_active = False
        if self._operation == "startup":
            self._startup_done = True
        if isinstance(result, Exception) and self._session.is_holding():
            # A refused command left the held output as it was.
            self._set_status(str(result), "error")
        elif isinstance(result, Exception):
            pending = describe_pending(APP_ID, self._session.view)
            self._live_owner = pending.kind == "live"
            self._banner.show_status(pending)
            self._output_ready = self._output_ready and pending.kind == "none"
            self._set_status(str(result), "error")
        elif isinstance(result, str):
            if self._session.active:
                self._banner.hide()
            else:
                self._banner.show_status(describe_pending(APP_ID, self._session.view))
            self._set_status(result, "active" if self._session.active else "ready")
            self._output_ready = True
        else:
            self._live_owner = result.kind == "live"
            self._banner.show_status(result)
            message = OFF_CONFIRMED if result.ok and result.message == "Outputs verified off." else result.message
            if self._operation == "startup" and result.ok:
                message += " Confirm the connections before testing."
            self._set_status(message, "ready" if result.ok else "error")
        self._update_controls()

    def _set_armed(self, checked: bool) -> None:
        self._output_ready = False
        if checked:
            self._reset_all()
        else:
            self._set_status("Output controls disabled.")
            self._update_controls()

    def _set_status(self, text: str, level: str = "neutral") -> None:
        set_semantic_status(self._status, text, level, accessible_name="Output status", show_prefix=False)

    def _update_controls(self) -> None:
        idle = (not self._live_owner and not self._work_active and not self._closing_requested
                and (not self._startup_scheduled or self._startup_done))
        active_output = self._session.active if idle else None
        ready = idle and self._armed.isChecked() and self._output_ready
        self._armed.setEnabled(idle and self._session.serial is not None and active_output is None)
        self._banner.recover_button.setEnabled(idle)
        self._aout0_voltage.setEnabled(ready)
        for output, buttons in self._command_buttons.items():
            for button in buttons:
                valid_value = button is not self._aout0_apply or self._aout0_voltage.hasAcceptableInput()
                button.setEnabled(ready and valid_value)
            active = active_output == output
            self._off_buttons[output].setEnabled(ready and active)
            label = self._channel_labels[output]
            if label.property("active") != active:
                label.setProperty("active", active)
                label.style().unpolish(label)
                label.style().polish(label)
        self._reset_button.setEnabled(idle and self._armed.isChecked())

    def _apply_aout0(self) -> None:
        if self._aout0_voltage.hasAcceptableInput():
            self._apply("analog", 0, float(self._aout0_voltage.text()))

    def _apply(self, kind: str, channel: int, value: float | bool) -> None:
        if not self._armed.isChecked() or not self._output_ready:
            return
        command = self._planner.plan_write(channel, float(value)) if kind == "analog" else None
        if command is not None and not command.allowed:
            self._set_status(command.reason, "error")
            return

        def apply():
            self._session.check_xyz((kind, channel))
            if self._session.active != (kind, channel):
                result = self._lifecycle.prepare_output()
                if not result.ok:
                    return result

            def write(daq):
                if command is not None:
                    raw = daq.analog_output(command.channel_number, command.voltage_v, BIP10VOLTS)
                    return f"{float(value):.3f} V (DAC code {raw})"
                daq.digital_output(AUXPORT, channel, bool(value))
                return "High (1)" if value else "Low (0)"

            level = self._session.hold((kind, channel), write)
            return f"Active output {self._output_name(kind, channel)} · {level}. Use Off to end the test."

        self._start_work("apply", apply)

    @staticmethod
    def _drive_off(daq, kind: str, channel: int) -> None:
        if kind == "analog":
            outcome = daq.analog_output(channel, 0.0, BIP10VOLTS)
        elif channel in DIGITAL_OFF_LEVELS:
            outcome = daq.digital_output(AUXPORT, channel, DIGITAL_OFF_LEVELS[channel])
        else:
            outcome = daq.release_digital_output(AUXPORT, channel)
        if outcome is False:
            raise MccError("The board rejected the off command.")

    def _switch_off(self, kind: str, channel: int) -> None:
        if self._session.active == (kind, channel):
            self._recover()

    def _recover(self) -> None:
        def recover():
            before = describe_pending(APP_ID, self._session.view)
            result = self._lifecycle.recover_now()
            if (result.ok and before.kind == "own"
                    and before.state["plan"].get("board_serial") == self._session.serial):
                return OFF_CONFIRMED
            return result

        self._start_work("recover", recover)

    def _reset_all(self) -> None:
        initialized = self._output_ready

        def reset():
            if self._session.xyz_moving():
                if not initialized:
                    raise HardwareSafetyError(f"{XYZ_MOVING} Then select Reset All.")
                self._session.reset_valves()
                return VALVES_OFF
            holding = self._session.is_holding()
            own_selected = describe_pending(APP_ID, self._session.view)
            result = self._lifecycle.prepare_output()
            if not result.ok:
                return result
            # Ending a hold switches off one output; recovery switches off all of them.
            if (holding or own_selected.kind != "own"
                    or own_selected.state["plan"].get("board_serial") != self._session.serial):
                self._session.reset_selected()
            return OFF_CONFIRMED

        self._start_work("reset", reset)

    def done(self, result: int) -> None:
        self._result_code = result
        self.close()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._closing_requested = True
        self._update_controls()
        self._closeout.handle_close(event)
        if event.isAccepted():
            super().done(self._result_code)


class _BenchCloseoutGuard(CloseoutGuard):
    def _closeout_finished(self, result):
        window = self._window
        message = getattr(result, "message", str(result))
        if message == "Outputs verified off.":
            message = OFF_CONFIRMED
        window._set_status(message, "ready" if getattr(result, "can_close", False) else "error")
        super()._closeout_finished(result)
        if not self._closing:  # the operator canceled
            window._closing_requested = False
            window._update_controls()
            if window._startup_scheduled and not window._startup_done:
                window._startup()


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
