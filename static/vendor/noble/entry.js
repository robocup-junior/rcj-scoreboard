// Entry for the vendored bundle: the ristretto255 group (RFC 9496) and SHA-512, nothing else.
import { RistrettoPoint, ed25519 } from "@noble/curves/ed25519";
import { sha512 } from "@noble/hashes/sha2";

export const Point = RistrettoPoint;
export const ORDER = ed25519.CURVE.n;
export { sha512 };
