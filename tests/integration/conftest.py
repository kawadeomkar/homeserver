"""--shard K/N: run one runner's share of the selected tests, so CI can split a job across runners.

The tests are CPU-bound and every vCPU of a runner is already busy with them (pytest-xdist), so a job gets faster only
on more runners. CI runs the tests marked cluster this way, on two (.github/workflows/ci.yml).
"""

import pytest


def pytest_addoption(parser):
    parser.addoption("--shard", metavar="K/N", help="run only the K-th of every N selected tests, in collection order")
    parser.addoption(
        "--lab",
        action="store_true",
        help="run the tests marked lab, against real products in QEMU: on the testing VM only (just test lab)",
    )
    parser.addoption(
        "--talos-iso-sha256",
        metavar="SHA256",
        help="the lab only: the Talos ISO's SHA-256 to accept in place of kubernetes_iso_sha256, when the Image "
        "Factory serves another build of the pinned version and schematic",
    )
    parser.addoption(
        "--lab-apps",
        metavar="GROUP[,GROUP]",
        help="the Talos lab only: run these app groups of k8s/apps (media, nextcloud, photoprism, frigate), one after "
        "another, from the commit under test on a new cluster, in place of the lab's other tests but the build's "
        "(T1, T2, T9)",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """A lab boots a real product in QEMU and downloads from the internet, so its tests run only when asked, on the
    testing VM (lab_vm.py); just test without a type and CI never give --lab, which just test lab does."""
    if item.get_closest_marker("lab") and not item.config.getoption("lab"):
        pytest.skip("the labs' tests run only with --lab, on the testing VM (just test lab)")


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
