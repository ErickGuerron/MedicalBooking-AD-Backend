"""Prueba 10: verificación de acceso seguro contra un despliegue (por defecto, Azure).

Solo hace peticiones de lectura o peticiones que el servidor rechaza; no crea datos. El intento de
fuerza bruta usa un correo que no existe, así que no bloquea ninguna cuenta real.

    python scripts/experiments/p10_seguridad.py --base https://medilo-backend.duckdns.org
"""

from __future__ import annotations

import argparse
import base64
import json
import socket
import ssl
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[2]
PROTECTED = [
    "/api/v1/me",
    "/api/v1/appointments",
    "/api/v1/services",
    "/api/v1/lab/orders",
    "/api/v1/users",
    "/api/v1/admin/reportes/resumen?desde=2026-01-01&hasta=2026-12-31",
    "/api/v1/me/resultados-contingencia",
]


def b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def tls_info(host: str) -> dict:
    ctx = ssl.create_default_context()
    with (
        socket.create_connection((host, 443), timeout=15) as sock,
        ctx.wrap_socket(sock, server_hostname=host) as s,
    ):
        cert = s.getpeercert()
        return {
            "version_tls": s.version(),
            "cifrado": s.cipher()[0],
            "emisor": dict(x[0] for x in cert["issuer"]).get("organizationName", "")
            + " / "
            + dict(x[0] for x in cert["issuer"]).get("commonName", ""),
            "sujeto": dict(x[0] for x in cert["subject"]).get("commonName", ""),
            "valido_desde": cert["notBefore"],
            "valido_hasta": cert["notAfter"],
        }


def tls_old_refused(host: str) -> dict:
    out = {}
    for name, ver in (("TLSv1.0", ssl.TLSVersion.TLSv1), ("TLSv1.1", ssl.TLSVersion.TLSv1_1)):
        ctx = ssl.create_default_context()
        try:
            ctx.minimum_version = ver
            ctx.maximum_version = ver
            with (
                socket.create_connection((host, 443), timeout=10) as sock,
                ctx.wrap_socket(sock, server_hostname=host),
            ):
                out[name] = "ACEPTADO"
        except (ssl.SSLError, OSError, ValueError):
            out[name] = "rechazado"
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://medilo-backend.duckdns.org")
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    host = urlparse(args.base).hostname
    checks: list[dict] = []

    def check(nombre: str, esperado: str, obtenido: str, ok: bool) -> None:
        checks.append(
            {"verificacion": nombre, "esperado": esperado, "obtenido": obtenido, "cumple": ok}
        )
        print(("OK   " if ok else "FALLA"), nombre, "->", obtenido)

    c = httpx.Client(timeout=20)
    if args.base.startswith("https"):
        info = tls_info(host)
        check(
            "Certificado TLS válido",
            "Let's Encrypt, TLS 1.2/1.3",
            f"{info['emisor']}, {info['version_tls']}, vence {info['valido_hasta']}",
            info["version_tls"] in ("TLSv1.2", "TLSv1.3"),
        )
        viejos = tls_old_refused(host)
        check(
            "TLS 1.0/1.1 deshabilitados",
            "rechazado",
            json.dumps(viejos),
            all(v == "rechazado" for v in viejos.values()),
        )
        # Plain HTTP on port 80 is the subject of this check: it must answer only the probe.
        r = httpx.get(f"http://{host}/health/live", timeout=15)  # NOSONAR(S5332)
        check(
            "Puerto 80 solo para la sonda",
            "200 en /health/live",
            str(r.status_code),
            r.status_code == 200,
        )

    for path in PROTECTED:
        r = c.get(args.base + path)
        check(f"Sin token {path.split('?')[0]}", "401", str(r.status_code), r.status_code == 401)
    for nombre, token in (
        ("Token basura", "abc.def.ghi"),
        (
            "JWT alg=none con rol ADMINISTRADOR",
            b64({"alg": "none", "typ": "JWT"})
            + "."
            + b64(
                {
                    "sub": str(uuid.uuid4()),
                    "roles": ["ADMINISTRADOR"],
                    "exp": int(time.time()) + 600,
                }
            )
            + ".",
        ),
        (
            "JWT HS256 firmado con otra clave",
            b64({"alg": "HS256", "typ": "JWT"})
            + "."
            + b64({"sub": str(uuid.uuid4()), "exp": int(time.time()) + 600})
            + ".firmaFalsa",
        ),
    ):
        r = c.get(args.base + "/api/v1/me", headers={"Authorization": f"Bearer {token}"})
        check(nombre, "401", str(r.status_code), r.status_code == 401)
    r = c.get(args.base + "/api/v1/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    check("Esquema Basic", "401", str(r.status_code), r.status_code == 401)

    r = c.get(args.base + "/api/v1/me")
    ct = r.headers.get("content-type", "")
    body = r.text
    check(
        "Error en problem+json sin trazas",
        "application/problem+json",
        ct,
        "problem+json" in ct and "Traceback" not in body,
    )
    check(
        "Cabecera de trazabilidad",
        "X-Correlation-Id presente",
        r.headers.get("x-correlation-id", "ausente")[:8] + "…",
        "x-correlation-id" in r.headers,
    )
    check(
        "Banner del servidor oculto",
        "sin versión de Nginx",
        r.headers.get("server", "(sin cabecera)"),
        "/" not in r.headers.get("server", ""),
    )
    r = c.get(args.base + "/api/v1/openapi.json")
    check("OpenAPI deshabilitado en producción", "404", str(r.status_code), r.status_code == 404)

    r = c.get(args.base + "/soap/laboratory?wsdl")
    check(
        "WSDL público",
        "200 text/xml",
        f"{r.status_code} {r.headers.get('content-type', '')}",
        r.status_code == 200 and "xml" in r.headers.get("content-type", ""),
    )
    envelope = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:lab="urn:medicalbooking:laboratory:v1"><soap:Body><lab:GetLaboratoryResultStatus>'
        f"<lab:orderId>{uuid.uuid4()}</lab:orderId></lab:GetLaboratoryResultStatus></soap:Body>"
        "</soap:Envelope>"
    )
    r = c.post(
        args.base + "/soap/laboratory", content=envelope, headers={"Content-Type": "text/xml"}
    )
    check(
        "SOAP sin token",
        "401 SOAP Fault",
        f"{r.status_code} {'Fault' in r.text}",
        r.status_code == 401 and "Fault" in r.text,
    )

    # Fuerza bruta: correo inexistente, 8 intentos seguidos por la misma IP y la misma VM.
    codes = []
    email = f"no-existe-{uuid.uuid4().hex[:8]}@example.invalid"
    wrong_password = uuid.uuid4().hex  # a wrong value is all this attempt needs
    with httpx.Client(timeout=20) as keep:  # keep-alive: todas al mismo Nginx
        for _ in range(8):
            codes.append(
                keep.post(
                    args.base + "/api/v1/auth/login",
                    json={"email": email, "password": wrong_password},
                ).status_code
            )
    check(
        "Límite de inicio de sesión (5/min, ráfaga 5)",
        "429 tras la ráfaga",
        str(codes),
        429 in codes,
    )

    hdrs = c.get(args.base + "/health/live").headers
    faltan = [
        h
        for h in (
            "strict-transport-security",
            "x-content-type-options",
            "x-frame-options",
            "content-security-policy",
        )
        if h not in hdrs
    ]
    check(
        "Cabeceras de seguridad HTTP",
        "HSTS, nosniff, X-Frame-Options, CSP",
        "faltan: " + ", ".join(faltan) if faltan else "todas presentes",
        not faltan,
    )

    out = ROOT / args.out / "p10"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"seguridad_{host}.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(sum(x["cumple"] for x in checks), "de", len(checks), "cumplen")


if __name__ == "__main__":
    main()
