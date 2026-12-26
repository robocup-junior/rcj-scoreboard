// The ballot signature in the browser: a linkable ring signature (LSAG, Liu-Wei-Wong 2004) over
// ristretto255. The server side and the byte layout are in regional/ballot/lsag.py; the two must
// agree. Group arithmetic comes from static/vendor/noble/noble-ristretto.min.js (window.nobleRistretto).
//
// No DOM here: regional_election.js drives the pages. scripts/regional_ballot_vectors.mjs loads
// this file under Node to make the vectors the Python tests check.
(function (root) {
  "use strict";

  const { Point, ORDER, sha512 } = root.nobleRistretto;
  const DOMAIN = "rcj-ballot-v1";
  const encoder = new TextEncoder();

  function toHex(bytes) {
    let out = "";
    for (const byte of bytes) out += byte.toString(16).padStart(2, "0");
    return out;
  }

  function fromHex(text) {
    if (typeof text !== "string" || !/^[0-9a-f]{64}$/.test(text)) {
      throw new Error("expected 64 lowercase hex digits");
    }
    const out = new Uint8Array(32);
    for (let i = 0; i < 32; i++) out[i] = parseInt(text.slice(2 * i, 2 * i + 2), 16);
    return out;
  }

  function concat(parts) {
    const out = new Uint8Array(parts.reduce((sum, part) => sum + part.length, 0));
    let at = 0;
    for (const part of parts) {
      out.set(part, at);
      at += part.length;
    }
    return out;
  }

  function tagged(label, parts) {
    return sha512(concat([encoder.encode(DOMAIN + "/" + label + "\0"), ...parts]));
  }

  function littleEndian(bytes) {
    let value = 0n;
    for (let i = bytes.length - 1; i >= 0; i--) value = (value << 8n) | BigInt(bytes[i]);
    return value;
  }

  function scalarBytes(value) {
    const out = new Uint8Array(32);
    let rest = value;
    for (let i = 0; i < 32; i++) {
      out[i] = Number(rest & 255n);
      rest >>= 8n;
    }
    return out;
  }

  function scalarFromHex(text) {
    const value = littleEndian(fromHex(text));
    if (value >= ORDER) throw new Error("not a canonical scalar");
    return value;
  }

  // A uniformly random scalar in [1, order): 64 random bytes reduced, so the bias is negligible.
  function randomScalar() {
    for (;;) {
      const value = littleEndian(root.crypto.getRandomValues(new Uint8Array(64))) % ORDER;
      if (value !== 0n) return value;
    }
  }

  function electionBase(electionUid) {
    return Point.hashToCurve(tagged("base", [encoder.encode(electionUid)]));
  }

  function ringDigest(ring) {
    return tagged("ring", ring.map(fromHex));
  }

  function ballotMessage(electionUid, optionId, rollSeq) {
    return tagged("vote", [encoder.encode(electionUid + "\0" + optionId + "\0" + rollSeq)]);
  }

  function challengePrefix(ring, tagBytes, message) {
    return concat([encoder.encode(DOMAIN + "/challenge\0"), ringDigest(ring), tagBytes, message]);
  }

  function challenge(prefix, left, right) {
    return littleEndian(sha512(concat([prefix, left.toRawBytes(), right.toRawBytes()]))) % ORDER;
  }

  // Secret scalars go through multiply (constant time in noble); it refuses zero.
  function times(point, scalar) {
    return scalar === 0n ? Point.ZERO : point.multiply(scalar);
  }

  function generateKey() {
    const secret = randomScalar();
    return { secret: toHex(scalarBytes(secret)), publicKey: Point.BASE.multiply(secret).toHex() };
  }

  function publicKeyOf(secretHex) {
    return Point.BASE.multiply(scalarFromHex(secretHex)).toHex();
  }

  // The tag every ballot of this key carries in this election. It is the voter's receipt: the
  // key gives it back at any time, and it says nothing to anyone who does not hold the key.
  function tagOf(secretHex, electionUid) {
    return electionBase(electionUid).multiply(scalarFromHex(secretHex)).toHex();
  }

  function sign(ring, electionUid, optionId, rollSeq, secretHex) {
    const secret = scalarFromHex(secretHex);
    const index = ring.indexOf(Point.BASE.multiply(secret).toHex());
    if (index < 0) throw new Error("this key is not on the roll");
    const n = ring.length;
    const keys = ring.map((key) => Point.fromHex(key));
    const base = electionBase(electionUid);
    const tagPoint = base.multiply(secret);
    const prefix = challengePrefix(ring, tagPoint.toRawBytes(), ballotMessage(electionUid, optionId, rollSeq));
    const alpha = randomScalar();
    const challenges = new Array(n);
    const responses = new Array(n);
    challenges[(index + 1) % n] = challenge(prefix, Point.BASE.multiply(alpha), base.multiply(alpha));
    for (let step = 1; step < n; step++) {
      const i = (index + step) % n;
      responses[i] = randomScalar();
      const left = Point.BASE.multiply(responses[i]).add(times(keys[i], challenges[i]));
      const right = base.multiply(responses[i]).add(times(tagPoint, challenges[i]));
      challenges[(i + 1) % n] = challenge(prefix, left, right);
    }
    responses[index] = (((alpha - challenges[index] * secret) % ORDER) + ORDER) % ORDER;
    return {
      tag: tagPoint.toHex(),
      c0: toHex(scalarBytes(challenges[0])),
      s: responses.map((value) => toHex(scalarBytes(value))),
    };
  }

  function verify(ring, electionUid, optionId, rollSeq, signature) {
    try {
      if (!ring.length || !Array.isArray(signature.s) || signature.s.length !== ring.length) return false;
      const keys = ring.map((key) => Point.fromHex(key));
      const base = electionBase(electionUid);
      const tagPoint = Point.fromHex(signature.tag);
      if (tagPoint.equals(Point.ZERO)) return false;
      const prefix = challengePrefix(ring, fromHex(signature.tag), ballotMessage(electionUid, optionId, rollSeq));
      const c0 = scalarFromHex(signature.c0);
      let c = c0;
      for (let i = 0; i < ring.length; i++) {
        const s = scalarFromHex(signature.s[i]);
        const left = Point.BASE.multiplyUnsafe(s).add(keys[i].multiplyUnsafe(c));
        const right = base.multiplyUnsafe(s).add(tagPoint.multiplyUnsafe(c));
        c = challenge(prefix, left, right);
      }
      return c === c0;
    } catch (error) {
      return false;
    }
  }

  // The ring a ballot at roll position `seq` was signed over: every key entered up to then and
  // not replaced by then, in roll order. `roll` is the full history the server publishes.
  function ringAt(roll, seq) {
    return roll
      .filter((entry) => entry.seq <= seq && (entry.revoked === null || entry.revoked > seq))
      .sort((a, b) => a.seq - b.seq)
      .map((entry) => entry.key);
  }

  // A key locked with a passphrase for the copy the server may keep: PBKDF2-SHA-256 stretches the
  // passphrase, AES-GCM locks the key. The server stores the result and cannot open it.
  const KDF_ROUNDS = 600000;

  function base64(bytes) {
    return btoa(String.fromCharCode(...bytes));
  }

  function unbase64(text) {
    return Uint8Array.from(atob(text), (char) => char.charCodeAt(0));
  }

  async function wrappingKey(passphrase, salt, rounds) {
    const material = await root.crypto.subtle.importKey("raw", encoder.encode(passphrase), "PBKDF2", false, [
      "deriveKey",
    ]);
    return root.crypto.subtle.deriveKey(
      { name: "PBKDF2", hash: "SHA-256", salt, iterations: rounds },
      material,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"],
    );
  }

  async function lockKey(secretHex, passphrase) {
    const salt = root.crypto.getRandomValues(new Uint8Array(16));
    const iv = root.crypto.getRandomValues(new Uint8Array(12));
    const key = await wrappingKey(passphrase, salt, KDF_ROUNDS);
    const sealed = await root.crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, fromHex(secretHex));
    return JSON.stringify({
      v: 1,
      kdf: "PBKDF2-SHA256",
      rounds: KDF_ROUNDS,
      salt: base64(salt),
      iv: base64(iv),
      sealed: base64(new Uint8Array(sealed)),
    });
  }

  // Rejects (throws) when the passphrase is wrong: AES-GCM fails to authenticate.
  async function unlockKey(blob, passphrase) {
    const parts = JSON.parse(blob);
    if (parts.v !== 1 || parts.kdf !== "PBKDF2-SHA256") throw new Error("unknown key copy format");
    const key = await wrappingKey(passphrase, unbase64(parts.salt), parts.rounds);
    const opened = await root.crypto.subtle.decrypt(
      { name: "AES-GCM", iv: unbase64(parts.iv) },
      key,
      unbase64(parts.sealed),
    );
    const secretHex = toHex(new Uint8Array(opened));
    scalarFromHex(secretHex);
    return secretHex;
  }

  root.RcjBallot = {
    generateKey,
    publicKeyOf,
    tagOf,
    sign,
    verify,
    ringAt,
    lockKey,
    unlockKey,
    electionBase: (uid) => electionBase(uid).toHex(),
    ringDigest: (ring) => toHex(ringDigest(ring)),
  };
})(typeof window !== "undefined" ? window : globalThis);
