// Makes and checks the vectors that tie the browser's ballot signature to the server's.
//
//   node scripts/regional_ballot_vectors.mjs make  > regional/tests/fixtures/ballot_vectors.json
//   uv run python scripts/regional_ballot_sign.py | node scripts/regional_ballot_vectors.mjs check
//
// "make" signs with static/js/regional_ballot.js; regional/tests/test_lsag.py verifies the result
// with the Python code. "check" goes the other way: it reads the signatures
// scripts/regional_ballot_sign.py made with the Python code and verifies them with the script.
// The keys in the vectors are throwaway test keys.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
for (const file of ["static/vendor/noble/noble-ristretto.min.js", "static/js/regional_ballot.js"]) {
  vm.runInThisContext(readFileSync(join(root, file), "utf8") + "\n;globalThis.nobleRistretto ??= nobleRistretto;", {
    filename: file,
  });
}
const ballot = globalThis.RcjBallot;

function make() {
  const election = "3b0e8a52-6d1f-4c77-9a40-5f2d8c1e7b96";
  const keys = Array.from({ length: 4 }, () => ballot.generateKey());
  const cases = [];
  for (const [size, index, option, rollSeq] of [
    [1, 0, 7, 1],
    [3, 0, 7, 3],
    [3, 2, 8, 3],
    [4, 1, 12345, 9],
  ]) {
    const ring = keys.slice(0, size).map((key) => key.publicKey);
    cases.push({
      ring,
      ring_digest: ballot.ringDigest(ring),
      index,
      option,
      roll_seq: rollSeq,
      signature: ballot.sign(ring, election, option, rollSeq, keys[index].secret),
    });
  }
  return {
    made_with: "static/js/regional_ballot.js, @noble/curves 1.9.7",
    election,
    base: ballot.electionBase(election),
    keys: keys.map((key) => ({ secret: key.secret, public: key.publicKey, tag: ballot.tagOf(key.secret, election) })),
    cases,
  };
}

function check(vectors) {
  let failed = 0;
  for (const item of vectors.cases) {
    const ok = ballot.verify(item.ring, vectors.election, item.option, item.roll_seq, item.signature);
    const tampered = ballot.verify(item.ring, vectors.election, item.option + 1, item.roll_seq, item.signature);
    if (!ok || tampered) failed += 1;
    console.error(`${ok && !tampered ? "ok  " : "FAIL"} ring of ${item.ring.length}, signer ${item.index}`);
  }
  return failed;
}

const mode = process.argv[2];
if (mode === "make") {
  const vectors = make();
  if (check(vectors) !== 0) process.exit(1);
  console.log(JSON.stringify(vectors, null, 2));
} else if (mode === "check") {
  process.exit(check(JSON.parse(readFileSync(0, "utf8"))) === 0 ? 0 : 1);
} else {
  console.error("usage: node scripts/regional_ballot_vectors.mjs make|check");
  process.exit(2);
}
