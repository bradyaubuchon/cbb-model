"""Passcode encryption for your bankroll files, so a public repo and site don't show them.

Set a GitHub secret BANKROLL_KEY (any passcode) and enter the same passcode in the app once.
Format matches the app's WebCrypto code: PBKDF2-SHA256 (200,000 rounds) -> AES-256-GCM.
Without the secret, files stay plain JSON, as before.
"""
import base64
import json
import os

ITER = 200_000


def key():
    return os.environ.get("BANKROLL_KEY") or None


def _derive(passcode, salt):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(passcode.encode())


def is_enc(obj):
    return isinstance(obj, dict) and obj.get("v") == 2 and "ct" in obj


def encrypt(obj, passcode):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_derive(passcode, salt)).encrypt(iv, json.dumps(obj, default=str).encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 2, "kdf": "pbkdf2-sha256", "iter": ITER, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def decrypt(obj, passcode):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = base64.b64decode
    k = _derive(passcode, d(obj["salt"])) if obj.get("iter", ITER) == ITER else None
    if k is None:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        k = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=d(obj["salt"]), iterations=int(obj["iter"])).derive(passcode.encode())
    return json.loads(AESGCM(k).decrypt(d(obj["iv"]), d(obj["ct"]), None))
