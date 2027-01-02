"""Secure downloads on Windows: ready() once before the first urlopen. Plain Python only (the repair uses it)."""
import ssl
import sys
import time
import urllib.request

_done = False


def unexpired(ctx, now):
    """(ctx's trusted certificates still valid at now (s since 1970), how many aren't)."""
    both = list(zip(ctx.get_ca_certs(), ctx.get_ca_certs(True)))
    good = [der for d, der in both if ssl.cert_time_to_seconds(d["notAfter"]) > now]
    return good, len(both) - len(good)


def ready():
    """Windows keeps expired certificates; Python takes such a one over the valid one a site sends and refuses the site
    (GitHub, 2027-01-02: no update check). Left out here; every check stays on."""
    global _done
    if _done or sys.platform != "win32":
        return
    _done = True
    try:
        good, old = unexpired(ssl.create_default_context(), time.time())
        if not old or not good:
            return
        ctx = ssl.create_default_context(cadata=b"".join(good))
        ctx.set_alpn_protocols(["http/1.1"])  # as urlopen's own
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))
    except (OSError, ValueError):  # as before
        pass
