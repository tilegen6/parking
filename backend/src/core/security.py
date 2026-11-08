"""Проверка машинных источников: приём ANPR-событий и запросы Kaspi.

Kaspi шлёт запросы с фиксированных IP-подсетей (Протокол взаимодействия, п.1).
Проверяем источник по allowlist, опционально — Basic Auth поверх него. Адресу из
X-Forwarded-For верим, только если запрос пришёл от своего прокси.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import secrets

from fastapi import HTTPException, Request, status

from src.config import settings


def _client_ip(request: Request) -> str | None:
    """Реальный IP клиента.

    nginx ДОПИСЫВАЕТ адрес в конец X-Forwarded-For, а начало присылает сам клиент,
    поэтому идём справа налево и берём первый адрес не из своих прокси.
    """
    peer = request.client.host if request.client else None
    if peer is None or not _is_trusted_proxy(peer):
        return peer
    chain = [
        hop.strip()
        for value in request.headers.getlist("x-forwarded-for")
        for hop in value.split(",")
        if hop.strip()
    ]
    for hop in reversed(chain):
        if not _is_trusted_proxy(hop):
            return hop
    return peer


def _is_trusted_proxy(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(
        address in ipaddress.ip_network(net.strip(), strict=False)
        for net in settings.trusted_proxies.split(",")
        if net.strip()
    )


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic" or not token:
        return None
    try:
        user, _, password = base64.b64decode(token).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return user, password


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())


def has_ingest_token(request: Request) -> bool:
    """Запрос от камеры/CV: X-Ingest-Token либо Basic Auth с этим паролем."""
    expected = settings.ingest_token
    if not expected:
        return False
    header = request.headers.get("x-ingest-token")
    if header is not None:
        return _same(header, expected)
    basic = _basic_credentials(request)
    return basic is not None and _same(basic[1], expected)


def _check_basic_auth(request: Request) -> bool:
    """True, если Basic Auth не настроена или совпала с ожидаемой."""
    if not settings.kaspi_provider_username:
        return True  # Basic Auth не требуется — достаточно IP-allowlist
    basic = _basic_credentials(request)
    return (
        basic is not None
        and _same(basic[0], settings.kaspi_provider_username)
        and _same(basic[1], settings.kaspi_provider_password)
    )


async def verify_kaspi_source(request: Request) -> None:
    """FastAPI-зависимость: пропускает только доверенные запросы Kaspi.

    403, если IP вне allowlist или Basic Auth не прошла. Пустой allowlist
    допустим только вместе с Basic Auth — иначе вход открыт всем.
    """
    allowed = settings.kaspi_allowed_ips_list
    if not allowed and not settings.kaspi_provider_username:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Не задан ни список IP Kaspi, ни Basic Auth",
        )
    if allowed:
        ip = _client_ip(request)
        if ip not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="IP не в списке разрешённых Kaspi",
            )
    if not _check_basic_auth(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Неверная Basic Auth"
        )
