"""Minimaler Software-Authenticator für Tests (Passkey mit P-256, Attestierung „none“)."""

from __future__ import annotations

import hashlib
import json
import os
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.mfa import b64u, unb64u


class FakeAuthenticator:
    def __init__(self, rp_id: str, origin: str):
        self.rp_id, self.origin = rp_id, origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(16)
        self.count = 0

    def _cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client(self, kind: str, challenge: str, origin: str | None) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin, "crossOrigin": False}).encode()

    def create(self, options: dict, origin: str | None = None, uv: bool = True) -> dict:
        cdj = self._client("webauthn.create", options["challenge"], origin)
        flags = 0x41 | (0x04 if uv else 0)  # UP | AT (| UV)
        att = b"\0" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose()
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", 0) + att
        obj = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        cid = b64u(self.cred_id)
        return {"id": cid, "rawId": cid, "type": "public-key", "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(obj)}}

    def get(self, options: dict, origin: str | None = None, uv: bool = True, key=None) -> dict:
        assert any(unb64u(c["id"]) == self.cred_id for c in options.get("allowCredentials", []))
        self.count += 1
        cdj = self._client("webauthn.get", options["challenge"], origin)
        flags = 0x01 | (0x04 if uv else 0)
        auth = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
        sig = (key or self.key).sign(auth + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        cid = b64u(self.cred_id)
        return {
            "id": cid,
            "rawId": cid,
            "type": "public-key",
            "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(auth), "signature": b64u(sig), "userHandle": None},
        }
