"""Journal USB-234 bench output holds and confirm delivery of off commands."""

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass

from rapidpy_common.hardware_safety import HardwareSafetyError, sharing_motion
from rapidpy_common.startup_closeout import describe_pending


APP_ID = "usb234_output_test"
OFF_CONFIRMED = "Board accepted all off commands. No physical readback."
# Cooling air and rod vacuum. These two may switch while XYZ Control moves.
VALVES = (("digital", 2), ("digital", 6))
XYZ_MOVING = "XYZ Control is moving. Only the rod vacuum and cooling air can switch until it stops."
VALVES_OFF = ("Rod vacuum and cooling air are off. No physical readback. "
              "The other outputs were not reset because XYZ Control is moving.")


@dataclass(frozen=True)
class OutputResetRecord:
    operation: dict
    station_profile: dict
    acknowledged_off: tuple[str, ...]
    safe_state_confirmed: bool
    simulated: bool = False
    physical_readback: bool = False
    message: str = OFF_CONFIRMED

    def to_dict(self):
        return asdict(self)


class _BenchView:
    """Both journals as one, for this app. A move by XYZ Control is not a conflict."""

    def __init__(self, station):
        self._station = station
        self.path = station.path

    def pending(self):
        state = self._station.valves.pending() or self._station.pending()
        return None if sharing_motion(state) else state


class OutputSession:
    def __init__(self, store, serial, channel_map, open_board, write_off):
        self.store = store
        self.view = _BenchView(store)
        self.serial = serial
        self.channel_map = channel_map
        self.open_board = open_board
        self.write_off = write_off
        self.active = None
        self._hold = None
        self.opened_serials = set()

    def _profile(self, serial):
        return {"board_serial": serial, "channel_map": self.channel_map}

    def xyz_moving(self):
        return self.store.lease_held() and sharing_motion(self.store.pending())

    def check_xyz(self, output=None):
        """Refuse a blocked output before anything else, such as a held valve, is switched."""
        if output not in VALVES and self.xyz_moving():
            raise HardwareSafetyError(XYZ_MOVING)

    @contextmanager
    def _station_lease(self):
        self.check_xyz()
        with self.store.operation_lease():
            yield

    def _check_admission(self):
        pending = describe_pending(APP_ID, self.view)
        if pending.kind != "none":
            raise HardwareSafetyError(pending.message)
        if not self.serial:
            raise HardwareSafetyError("Reopen USB-234 Output Test and select a board.")

    def _begin(self, store, action, output):
        plan = {
            "helper": APP_ID, "owner_app": APP_ID, "action": action,
            "board_serial": self.serial, "channel": list(output) if output else None,
            "recovery_panel": "Recover now", "physical_readback": False,
        }
        profile = self._profile(self.serial)
        token = store.begin("station_diagnostic", plan, profile)
        return store, token, profile, plan

    def _reset(self, daq, outputs=None):
        """Send the off command to the given outputs, or to every output."""
        if outputs is None:
            outputs = [(kind, channel) for kind, channels in self.channel_map.items() for channel, _pin in channels]
        acknowledged, errors = [], []
        for kind, channel in outputs:
            name = f"AOUT{channel}" if kind == "analog" else f"DIO{channel}"
            try:
                self.write_off(daq, kind, channel)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
            else:
                acknowledged.append(name)
        if errors:
            raise HardwareSafetyError(
                f"Off commands failed on {', '.join(errors)}. Reconnect the board and retry. No physical readback."
            )
        return tuple(acknowledged)

    def _finish(self, store, token, profile, plan, acknowledged):
        store.finish(token, profile, OutputResetRecord(plan, profile, acknowledged, True))

    def reset_selected(self):
        self._reset_under(self.store, self._station_lease())

    def reset_valves(self):
        if self.is_holding():
            self.release()
        valves = self.store.valves
        self._reset_under(valves, valves.operation_lease(), VALVES)

    def _reset_under(self, store, lease, outputs=None):
        with lease:
            self._check_admission()
            with self.open_board(self.serial) as daq:
                self.opened_serials.add(self.serial)
                record = self._begin(store, "reset_outputs", None)
                acknowledged = self._reset(daq, outputs)
            self._finish(*record, acknowledged)

    def hold(self, output, write):
        if self._hold is None or self.active != output:
            with ExitStack() as lease, ExitStack() as board:
                shared = output in VALVES
                store = self.store.valves if shared else self.store
                lease.enter_context(store.operation_lease() if shared else self._station_lease())
                self._check_admission()
                daq = board.enter_context(self.open_board(self.serial))
                self.opened_serials.add(self.serial)
                record = self._begin(store, "hold_output", output)
                self._hold = (lease.pop_all(), board.pop_all(), record, daq)
            self.active = output
        else:
            # A new level on the same output is one write, as in VB6. Releasing
            # the line between levels can make a valve or relay chatter.
            daq = self._hold[3]
        try:
            return write(daq)
        except Exception as exc:
            try:
                self.release()
            except Exception as release_error:
                raise HardwareSafetyError(f"Write failed. {exc} {release_error}") from release_error
            raise HardwareSafetyError(f"Write failed. {exc} {OFF_CONFIRMED}") from exc

    def is_holding(self):
        return self._hold is not None

    def release(self):
        lease, board, record, daq = self._hold
        output = self.active
        # On failure, yield the live resources and leave the saved operation
        # pending so a retry can reconnect to the original board.
        self._hold = None
        self.active = None
        with lease:
            with board:
                acknowledged = self._reset(daq, [output])
            self._finish(*record, acknowledged)

    def recover(self, state, *, closing=False):
        valves = self.store.valves
        saved = valves.pending()
        shared = saved is not None and saved["token"] == state["token"]
        store = valves if shared else self.store
        with store.operation_lease() if shared else self._station_lease():
            pending = describe_pending(APP_ID, store)
            current = pending.state
            if pending.kind != "own" or current["token"] != state["token"]:
                raise HardwareSafetyError("The unfinished operation changed. Check its status and retry.")
            plan = current["plan"]
            serial = plan.get("board_serial")
            if (current["family"] != "station_diagnostic" or plan.get("helper") != APP_ID
                    or not isinstance(serial, str) or not serial.isascii() or not serial.isalnum()
                    or current["profile"] != self._profile(serial)):
                raise HardwareSafetyError("The saved USB-234 board or channel map does not match this test.")
            if closing and serial not in self.opened_serials:
                raise HardwareSafetyError("No session connection to this USB-234. Use Recover now.")
            with self.open_board(serial) as daq:
                self.opened_serials.add(serial)
                acknowledged = self._reset(daq, VALVES if shared else None)
            self._finish(store, current["token"], current["profile"], plan, acknowledged)
