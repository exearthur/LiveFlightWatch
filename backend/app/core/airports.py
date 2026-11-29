"""The airports the API accepts: IATA codes of airports with scheduled service.

The codes live in app/data/iata_airport_codes.txt, which is derived from the
public-domain OurAirports dataset by scripts/build_airport_codes.py. The file
is read once, when the app is built, and never per request.
"""

import re
from pathlib import Path

AIRPORT_CODES_FILE = Path(__file__).resolve().parent.parent / "data" / "iata_airport_codes.txt"

_IATA_CODE = re.compile(r"^[A-Z]{3}$")


class UnknownAirportError(Exception):
    """The requested IATA code is not in the airport dataset."""

    def __init__(self, code: str) -> None:
        super().__init__(f"Unknown airport code: {code}")
        self.code = code


def load_airport_codes(path: Path = AIRPORT_CODES_FILE) -> frozenset[str]:
    """Reads the known IATA codes, one per line; `#` starts a comment line.

    A file that is missing, empty or holds anything that is not a code is an
    error, so a bad file stops the app starting instead of turning every
    airport into a 404.
    """
    codes = set()
    for line_number, line in enumerate(path.read_text(encoding="ascii").splitlines(), start=1):
        code = line.strip()
        if not code or code.startswith("#"):
            continue
        if not _IATA_CODE.match(code):
            raise ValueError(f"{path.name}:{line_number}: {code!r} is not an IATA airport code")
        codes.add(code)
    if not codes:
        raise ValueError(f"{path.name} holds no airport codes")
    return frozenset(codes)
