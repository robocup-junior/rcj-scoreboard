"""Sign the cases of ``regional/tests/fixtures/ballot_vectors.json`` with the Python code, for
the browser's script to verify. The pytest files check the other direction (signed in the
script, verified in Python); this is the one a test run cannot reach, as it needs node:

    uv run python scripts/regional_ballot_sign.py | node scripts/regional_ballot_vectors.mjs check

The keys in the vectors are throwaway test keys.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from regional.ballot import lsag, ristretto  # noqa: E402

vectors = json.loads((ROOT / "regional/tests/fixtures/ballot_vectors.json").read_text())
election = vectors["election"]
base = lsag.election_base(election)
cases = []
for case in vectors["cases"]:
    ring = [bytes.fromhex(key) for key in case["ring"]]
    secret = ristretto.scalar_from_bytes(bytes.fromhex(vectors["keys"][case["index"]]["secret"]))
    message = lsag.ballot_message(election, case["option"], case["roll_seq"])
    signature = lsag.sign(ring, message, base, secret, case["index"])
    cases.append({**case, "signature": signature.as_hex()})
json.dump({"election": election, "cases": cases}, sys.stdout)
