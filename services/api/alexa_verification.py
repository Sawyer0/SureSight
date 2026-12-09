"""Verify Alexa request signatures and replay timestamps."""

from __future__ import annotations

import base64
import posixpath
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import Message
from typing import IO
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

_MAX_CLOCK_SKEW = timedelta(seconds=150)
_MAX_CERTIFICATE_BYTES = 65536


class _RejectRedirects(HTTPRedirectHandler):
    """Keep certificate retrieval on the single validated Amazon host."""

    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> Request | None:
        raise AlexaRequestError("Alexa signing certificate redirect is not allowed")


class AlexaRequestError(ValueError):
    """A signature, timestamp, or request envelope is invalid."""


def verify_alexa_timestamp(timestamp: str, now: datetime) -> None:
    """Reject Alexa requests more than 150 seconds from the service clock."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    try:
        request_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as error:
        raise AlexaRequestError("Alexa request timestamp is invalid") from error
    if request_time.tzinfo is None or abs(now - request_time.astimezone(UTC)) > _MAX_CLOCK_SKEW:
        raise AlexaRequestError("Alexa request timestamp is outside the allowed window")


def verify_alexa_signature(
    body: bytes,
    signature: str,
    certificate_url: str,
    *,
    fetch_certificate: Callable[[str], bytes] | None = None,
) -> None:
    """Validate the request signature against a trusted Alexa signing chain."""
    normalized_url = _validated_certificate_url(certificate_url)
    pem_chain = (fetch_certificate or _fetch_certificate)(normalized_url)
    if len(pem_chain) > _MAX_CERTIFICATE_BYTES:
        raise AlexaRequestError("Alexa signing certificate chain is too large")
    try:
        chain = x509.load_pem_x509_certificates(pem_chain)
        decoded_signature = base64.b64decode(signature, validate=True)
    except (ValueError, TypeError) as error:
        raise AlexaRequestError("Alexa request signature or certificate is invalid") from error
    if not chain:
        raise AlexaRequestError("Alexa signing certificate chain is empty")
    _verify_trusted_chain(chain)
    now = datetime.now(UTC)
    if any(not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc for cert in chain):
        raise AlexaRequestError("Alexa signing certificate chain is not currently valid")
    leaf = chain[0]
    _verify_leaf_name_and_time(leaf)
    public_key = leaf.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise AlexaRequestError("Alexa signing certificate has an unsupported public key")
    try:
        public_key.verify(decoded_signature, body, padding.PKCS1v15(), hashes.SHA256())
    except Exception as error:
        raise AlexaRequestError("Alexa request signature does not match the body") from error


def _validated_certificate_url(value: str) -> str:
    """Allow only Alexa's HTTPS certificate host and certificate path."""
    parsed = urlsplit(value)
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() != "s3.amazonaws.com"
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise AlexaRequestError("Alexa certificate URL is not allowed")
    normalized_path = posixpath.normpath("/" + parsed.path.lstrip("/"))
    if not normalized_path.startswith("/echo.api/"):
        raise AlexaRequestError("Alexa certificate path is not allowed")
    return f"https://s3.amazonaws.com{normalized_path}"


def _fetch_certificate(url: str) -> bytes:
    request = Request(url, headers={"Accept": "application/x-pem-file"})
    try:
        opener = build_opener(_RejectRedirects)
        with opener.open(request, timeout=2.0) as response:
            body = response.read(_MAX_CERTIFICATE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, AlexaRequestError) as error:
        raise AlexaRequestError("Alexa signing certificate could not be retrieved") from error
    return body


def _verify_leaf_name_and_time(certificate: x509.Certificate) -> None:
    now = datetime.now(UTC)
    if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
        raise AlexaRequestError("Alexa signing certificate is not currently valid")
    try:
        names = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound as error:
        raise AlexaRequestError("Alexa signing certificate has no DNS subject name") from error
    if "echo-api.amazon.com" not in names:
        raise AlexaRequestError("Alexa signing certificate does not identify echo-api.amazon.com")


def _verify_trusted_chain(chain: list[x509.Certificate]) -> None:
    """Verify each issuer signature and require a system-trusted root certificate."""
    trusted_roots = tuple(
        x509.load_der_x509_certificate(raw)
        for raw in ssl.create_default_context().get_ca_certs(binary_form=True)
    )
    trusted = {root.fingerprint(hashes.SHA256()) for root in trusted_roots}
    for child, issuer in zip(chain, chain[1:], strict=False):
        _verify_issuer(child, issuer)
        _require_ca(issuer)
    last = chain[-1]
    if last.fingerprint(hashes.SHA256()) in trusted:
        _require_ca(last)
        return
    root = next(
        (root for root in trusted_roots if root.subject == last.issuer),
        None,
    )
    if root is None:
        raise AlexaRequestError("Alexa signing certificate chain is not trusted")
    _require_ca(root)
    _verify_issuer(last, root)


def _require_ca(certificate: x509.Certificate) -> None:
    try:
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound as error:
        raise AlexaRequestError("Alexa signing chain contains a non-CA issuer") from error
    if not constraints.ca:
        raise AlexaRequestError("Alexa signing chain contains a non-CA issuer")


def _verify_issuer(child: x509.Certificate, issuer: x509.Certificate) -> None:
    if child.issuer != issuer.subject:
        raise AlexaRequestError("Alexa signing certificate issuer does not match its chain")
    key = issuer.public_key()
    signature_hash = child.signature_hash_algorithm
    try:
        if isinstance(key, rsa.RSAPublicKey) and signature_hash is not None:
            key.verify(
                child.signature,
                child.tbs_certificate_bytes,
                padding.PKCS1v15(),
                signature_hash,
            )
        elif isinstance(key, ec.EllipticCurvePublicKey) and signature_hash is not None:
            key.verify(
                child.signature,
                child.tbs_certificate_bytes,
                ec.ECDSA(signature_hash),
            )
        else:
            raise AlexaRequestError("Alexa signing chain uses an unsupported issuer key")
    except AlexaRequestError:
        raise
    except Exception as error:
        raise AlexaRequestError("Alexa signing certificate chain is invalid") from error
