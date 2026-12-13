"""The API answers Home Assistant ingress and nobody else on the add-on
network. Needs nothing but the standard library.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "git-sync" / "app"))
import ingress  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


check("the Supervisor's ingress proxy is accepted", ingress.trusted("172.30.32.2"))
check("…also as an IPv4-mapped IPv6 address", ingress.trusted("::ffff:172.30.32.2"))
check("loopback is accepted (local development)", ingress.trusted("127.0.0.1"))
check("IPv6 loopback is accepted", ingress.trusted("::1"))

# Everything else on the Supervisor's network is another container.
for peer in ["172.30.32.1",     # Home Assistant Core / the Docker gateway
             "172.30.32.3",     # another system container
             "172.30.33.4",     # another add-on
             "172.30.32.20",    # shares a prefix with the ingress address
             "192.168.1.10",    # a device on the LAN
             "::ffff:172.30.33.4"]:
    check(f"{peer} is turned away", not ingress.trusted(peer))

for peer in [None, "", "supervisor", "172.30.32.2.evil", "172.30.32.2, 10.0.0.1", "testclient"]:
    check(f"{peer!r} is turned away", not ingress.trusted(peer))

print()
print("FAILED: " + (", ".join(FAILED) if FAILED else "none"))
sys.exit(1 if FAILED else 0)
