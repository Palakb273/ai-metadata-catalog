"""Safety helpers shared by every database connector."""

import ipaddress
import os
import re
import socket
from urllib.parse import urlparse


class ConnectorError(ValueError):
    """A problem the user can fix (bad DSN, blocked host, unknown schema). Message is safe to show."""


def redact(text: str, dsn: str) -> str:
    """Remove the password (and the whole DSN) from error text."""
    parsed = urlparse(dsn)
    for secret in filter(None, [dsn, parsed.password]):
        text = text.replace(secret, "***")
    return re.sub(r"password=\S+", "password=***", text)


def check_host(dsn: str, schemes: tuple[str, ...], default_port: int, example: str) -> None:
    """Refuse DSNs that point at private/internal addresses (SSRF protection)."""
    parsed = urlparse(dsn)
    if parsed.scheme not in schemes:
        raise ConnectorError(f"Use a {example} connection string")
    if not parsed.hostname:
        raise ConnectorError("The connection string has no host")
    if os.getenv("ALLOW_PRIVATE_DB_HOSTS", "").lower() == "true":
        return
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or default_port)
    except socket.gaierror:
        raise ConnectorError(f"Could not resolve host {parsed.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ConnectorError("Connections to private or internal network addresses are not allowed")


def sample_column(table: str, name: str, series, declared_type: str, comment: str | None,
                  type_label: str, multi: bool, engine: str) -> dict:
    """One introspected column in the same shape the CSV and SQL parsers produce."""
    from profiler import profile_series

    samples = [v if isinstance(v, (int, float, bool)) else str(v) for v in series.dropna().head(5).tolist()]
    profile = profile_series(series.astype(object) if series.dtype == object else series)
    profile["declared_type"] = declared_type
    profile["db_engine"] = engine
    if comment:
        profile["comment"] = comment
    return {
        "column_name": f"{table}.{name}" if multi else name,
        "table": table,
        "inferred_type": type_label,
        "sample_values": samples,
        "profile": profile,
    }
