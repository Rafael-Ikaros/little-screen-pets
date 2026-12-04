"""Generate the Priestess Keil project beside the shared player project."""
from pathlib import Path

firmware = Path(__file__).resolve().parents[1] / "firmware"
source = (firmware / "LittleScreenPets.uvprojx").read_bytes()
source = source.replace(b"eyja-40fps", b"priestess-40fps")
source = source.replace(b"EYJA_TEST_CLOCK_MHZ=128</Define>",
                        b"EYJA_TEST_CLOCK_MHZ=128,PRIESTESS_PATROL</Define>")
if b",PRIESTESS_PATROL</Define>" not in source:
    raise ValueError("Could not locate the shared player's clock definition")
(firmware / "Priestess.uvprojx").write_bytes(source)
