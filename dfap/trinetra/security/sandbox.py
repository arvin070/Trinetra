"""Isolated parsing of untrusted evidence files (program Module 15, M15.08).

With ``TRINETRA_ISOLATE_PARSING=true`` (the default for environment-configured deployments) each source file is
parsed in a separate, freshly spawned Python process that:

* gets only the bytes and the limits (no database handle, no keys, no credentials - the parent decrypts and
  hashes; the child never sees the keyring);
* runs with an address-space limit (``TRINETRA_PARSE_MEMORY_MB``, default 1024), a CPU-time limit
  (``TRINETRA_PARSE_CPU_SECONDS``, default 120), no core dumps and a file-size limit of 0 (it cannot write
  files), set with ``setrlimit`` before parsing (POSIX);
* is killed if it exceeds the wall-clock limit (2 x CPU limit).

A crash, limit breach or timeout becomes ``InvalidSource`` (the source is quarantined), never a crash of the
API. Parsing never extracts archives to disk: XLSX parts are read in memory after path, macro, external-link,
part-count, uncompressed-size and compression-ratio checks (formats.py).
"""
from __future__ import annotations

import multiprocessing as mp

from dfap.trinetra.errors import InvalidSource


def _limits(memory_mb: int, cpu_seconds: int):
    try:
        import resource
    except ImportError:   # pragma: no cover - non-POSIX
        return
    resource.setrlimit(resource.RLIMIT_AS, (memory_mb * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))


def _child(conn, source_name, raw, kwargs, memory_mb, cpu_seconds):
    try:
        _limits(memory_mb, cpu_seconds)
        from dfap.trinetra.evidence import formats
        conn.send(("ok", formats.parse_source(source_name, raw, **kwargs)))
    except InvalidSource as exc:
        conn.send(("invalid", str(exc)))
    except MemoryError:
        conn.send(("invalid", "Source exceeded the parser memory limit"))
    except BaseException as exc:   # noqa: BLE001 - reported, never re-raised into the API
        try:
            conn.send(("invalid", f"Parser failed: {type(exc).__name__}"))
        except Exception:   # noqa: BLE001
            pass
    finally:
        conn.close()


def parse_isolated(source_name: str, raw: bytes, *, memory_mb: int = 1024, cpu_seconds: int = 120, **kwargs):
    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(child, source_name, raw, kwargs, memory_mb, cpu_seconds), daemon=True)
    proc.start()
    child.close()
    try:
        if not parent.poll(cpu_seconds * 2 + 10):
            raise InvalidSource("Source parsing exceeded the time limit")
        try:
            status, value = parent.recv()
        except EOFError:
            raise InvalidSource("Source parser was terminated (resource limit)") from None
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(5)
        parent.close()
    if status != "ok":
        raise InvalidSource(value)
    return value


def parse(settings, source_name: str, raw: bytes, **kwargs):
    """Parse in-process or isolated according to settings."""
    if getattr(settings, "isolate_parsing", False):
        return parse_isolated(source_name, raw, memory_mb=settings.parse_memory_mb,
                              cpu_seconds=settings.parse_cpu_seconds, **kwargs)
    from dfap.trinetra.evidence import formats
    return formats.parse_source(source_name, raw, **kwargs)


__all__ = ["parse", "parse_isolated"]
