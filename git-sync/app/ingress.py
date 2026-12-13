"""Who may talk to the panel's API.

The API has no login of its own — Home Assistant ingress does the
authentication and forwards the request. That only holds if ingress is the
sole way in: the container sits on the Supervisor's internal network, where
every other add-on can reach port 8099 directly. Without a check on the
caller, any of them could swap the GitHub token, point the configuration at
a repository of its own, or restart Home Assistant — no credentials needed.

So only the Supervisor's ingress proxy is accepted, as the Home Assistant
developer documentation asks of every ingress app. Loopback stays open: it is
this container itself, and it is how the app is reached in local development
(README, "Development").
"""

import ipaddress

# The Supervisor, the only origin of ingress requests.
INGRESS_PEER = ipaddress.ip_address("172.30.32.2")


def trusted(host: str | None) -> bool:
    """May a connection from this address use the API?"""
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    # An IPv4 peer on a dual-stack socket arrives as ::ffff:a.b.c.d.
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address == INGRESS_PEER or address.is_loopback
