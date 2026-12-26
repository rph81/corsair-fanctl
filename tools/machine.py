"""A simulated computer: the files that the Linux drivers would offer.

Used by the tests and by the simulator. The names are those of the real
drivers: the Commander Pro calls itself `corsaircpro` and has attributes only
for channels on which it has found a fan.
"""

from __future__ import annotations

import os
import shutil

DRIVE_LINES = """      Device #{number}
         Device is a Hard drive
         State                                           : Online
         Vendor                                          : DEMO
         Model                                           : DEMO-SSD-800
         Serial number                                   : EXAMPLE{slot:04d}
{location}         Disk Name                                       : /dev/sd{letter}
         Current Temperature                             : {temp}
         Threshold Temperature                           : 74 deg C
"""


class Machine:
    def __init__(self, root: str, fans=(1, 2, 3), probes=(1, 2), name: str = "corsaircpro"):
        self.root = os.path.join(root, "hwmon")
        self.device = os.path.join(self.root, "hwmon0")
        self.processor = os.path.join(self.root, "hwmon1")
        self.fans, self.standing = tuple(fans), set()
        self.write(self.device, "name", name)
        for index in fans:
            self.write(self.device, f"fan{index}_label", f"fan{index} 4pin")
            self.write(self.device, f"fan{index}_input", 900)
            self.write(self.device, f"pwm{index}", 128)
        for index in probes:
            self.probe(index, 40)
        for slot, millivolts in enumerate((12096, 5040, 3312)):
            self.write(self.device, f"in{slot}_input", millivolts)

        self.write(self.processor, "name", "coretemp")
        for number, label in ((1, "Package id 0"), (2, "Core 0"), (3, "Core 1")):
            self.write(self.processor, f"temp{number}_label", label)
            self.write(self.processor, f"temp{number}_input", 45000)
            self.write(self.processor, f"temp{number}_max", 80000)
            self.write(self.processor, f"temp{number}_crit", 100000)

    @staticmethod
    def write(folder: str, name: str, value) -> None:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        # In one step, so that a reader never sees half a number. pwm files are
        # written by the program and only created here.
        with open(path + ".new", "w", encoding="utf-8") as handle:
            handle.write(f"{value}\n")
        os.replace(path + ".new", path)

    @staticmethod
    def remove(folder: str, name: str) -> None:
        try:
            os.unlink(os.path.join(folder, name))
        except FileNotFoundError:
            pass

    def probe(self, index: int, celsius: float | None) -> None:
        """None removes the probe."""
        name = f"temp{index}_input"
        if celsius is None:
            self.remove(self.device, name)
        else:
            self.write(self.device, name, round(celsius * 1000))

    def cpu(self, celsius: float | None, number: int = 1) -> None:
        if celsius is None:
            self.remove(self.processor, f"temp{number}_input")
        else:
            self.write(self.processor, f"temp{number}_input", round(celsius * 1000))

    def nvme(self, folder: str, serial: str, celsius: float) -> None:
        path = os.path.join(self.root, folder)
        self.write(path, "name", "nvme")
        self.write(path, "temp1_label", "Composite")
        self.write(path, "temp1_input", round(celsius * 1000))
        self.write(path, "temp1_crit", 85000)
        self.write(os.path.join(path, "device"), "serial", serial)

    def unplug(self, folder: str) -> None:
        shutil.rmtree(os.path.join(self.root, folder))

    def rpm(self, index: int, value: int | None) -> None:
        if value is None:
            self.remove(self.device, f"fan{index}_input")
        else:
            self.write(self.device, f"fan{index}_input", value)

    def duty(self, index: int) -> int:
        """What the program has set, in percent."""
        with open(os.path.join(self.device, f"pwm{index}"), encoding="utf-8") as handle:
            return round(int(handle.read() or 0) / 2.55)

    def set_duty(self, index: int, percent: float) -> None:
        self.write(self.device, f"pwm{index}", round(percent * 2.55))


def drive_report(temps: dict, slots: bool = True) -> str:
    """The answer of `arcconf getconfig 1 PD` for {slot: temperature or text}."""
    text = "Controllers found: 1\n   Channel #0:\n"
    for number, (slot, temp) in enumerate(temps.items()):
        location = ("         Reported Location                               : "
                    f"Direct Attached, Slot {slot}(Connector 0:CN0)\n") if slots else ""
        text += DRIVE_LINES.format(
            number=number, slot=slot, letter=chr(97 + number), location=location,
            temp=f"{temp} deg C" if isinstance(temp, (int, float)) else temp)
    return text


def fake_arcconf(folder: str) -> str:
    """A program that prints `<folder>/drives.txt`, or fails like the real one.

    The file `<folder>/arcconf-mode` changes what it does: `error`, `slow`,
    `empty` or `damaged` (a byte that is not valid text).
    """
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "fake-arcconf")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"""#!/bin/sh
mode=$(cat '{folder}/arcconf-mode' 2>/dev/null)
[ "$mode" = error ] && {{ echo 'Controller not found' >&2; exit 1; }}
[ "$mode" = slow ] && exec sleep 30
[ "$mode" = empty ] && exit 0
if [ "$3" = AD ]; then
  cat '{folder}/controller.txt' 2>/dev/null && exit 0
  echo 'Invalid arguments'; exit 1
fi
[ "$mode" = damaged ] && printf 'Temperature 40 \\260C \\377\\n'
cat '{folder}/drives.txt'
""")
    os.chmod(path, 0o755)
    return path
