"""--shard K/N: run one runner's share of the selected tests, so CI can split a job across runners.

The tests are CPU-bound and every vCPU of a runner is already busy with them (pytest-xdist), so a job gets faster only
on more runners. CI runs the tests marked cluster this way, on two (.github/workflows/ci.yml).
"""

import pytest


def pytest_addoption(parser):
    parser.addoption("--shard", metavar="K/N", help="run only the K-th of every N selected tests, in collection order")
    parser.addoption(
        "--router-lab",
        action="store_true",
        help="run the tests marked router_lab, against the lab router in QEMU: on the testing VM only",
    )
    parser.addoption(
        "--talos-iso-sha256",
        metavar="SHA256",
        help="the lab only: the Talos ISO's SHA-256 to accept in place of kubernetes_iso_sha256, when the Image "
        "Factory serves another build of the pinned version and schematic",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """The lab router's tests boot OPNsense in QEMU and update it from the internet, so they run only when asked,
    on the testing VM (router_lab.py); just test and CI never give --router-lab."""
    if item.get_closest_marker("router_lab") and not item.config.getoption("router_lab"):
        pytest.skip("the lab router's tests run only with --router-lab, on the testing VM")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """After -m and -k have selected, keep the K-th of every N tests. Every runner collects the same tests in the same
    order, so the shares never overlap and together hold every test. Taking every N-th in file order splits the
    cluster tests about evenly, their long tests being spread through the file, with no durations file to keep."""
    shard = config.getoption("shard")
    if not shard:
        return
    try:
        k, n = (int(part) for part in shard.split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard {shard}: expected K/N, such as 1/2") from None
    if not 1 <= k <= n:
        raise pytest.UsageError(f"--shard {shard}: K must be from 1 to N")
    keep = [item for i, item in enumerate(items) if i % n == k - 1]
    config.hook.pytest_deselected(items=[item for i, item in enumerate(items) if i % n != k - 1])
    items[:] = keep
