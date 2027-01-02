"""roles/talos and roles/flux_bootstrap against a real cluster: Talos in two QEMU VMs on the testing VM (talos_lab.py),
built, changed, upgraded and recovered with the commands the owner runs.

They run in file order against one cluster, each from the state the one before left: installed from maintenance mode at
earlier patch releases than the pins, and a second run that changes nothing (T1); the platform and Homepage as Flux
applied them from the commit under test (T2); its NetworkPolicies (T3); drift put back (T4); a second bootstrap, which
must not make a new cluster (T5); the nodes' firewall, and a rule tried first with apply-config --mode try (T6); just
talos-upgrade to the pins (T7); etcd lost, the bootstrap refused, and the cluster recovered from just etcd-snapshot's
snapshot (T8).

With --lab-apps and groups of k8s/apps, it is another run: the same build (T1, T2), then each group from the commit
under test, started, answering and closed to strangers (T9), and removed before the next: the worker has room for one.

Every run is just's own recipe with the repository's own playbooks and group_vars: the lab gives only what local.yml
would (talos_lab.py's local_settings). Run, on the testing VM only: just test lab, or this lab alone,
pytest tests/integration/test_talos_lab.py --lab -x -v -s (and --lab-apps media,nextcloud for app groups)
"""

import ipaddress
import json
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_vm
import talos_lab
from talos_lab import CONTROLPLANE, PINS, PREVIOUS_KUBERNETES, PREVIOUS_TALOS, WORKER, answers, changed

pytestmark = pytest.mark.lab

SCHEMATIC = PINS["talos_schematic_pins"]["base"]
# A cluster at earlier patch releases than the pins, and slower to pull its images than the home's.
WAIT = {"flux_bootstrap_wait_timeout": "30m"}
BEHIND = {
    **WAIT,
    "talos_version": PREVIOUS_TALOS,
    "talos_kubernetes_version": PREVIOUS_KUBERNETES,
    "talos_installer_digests": {
        **PINS["talos_installer_digests"],
        f"{SCHEMATIC}:{PREVIOUS_TALOS}": talos_lab.PREVIOUS_INSTALLER_DIGEST,
    },
}
# What a new installation of an app says before its steps in scripts/runbooks/first-run.md, in place of a page: a fresh
# SABnzbd refuses every host name not on its list, its own Ingress's too. Any other 403 may be Traefik's own refusal.
BEFORE_FIRST_RUN = {"sabnzbd": ("403", "Hostname verification failed")}
# Where the cluster's own images come from, by name, so a pod that reaches it has DNS too.
INTERNET = "ghcr.io"
BUSYBOX = re.search(
    r"image: (\S+/busybox:\S+@sha256:\w+)",
    (lab_vm.REPO / "k8s/infrastructure/storage/local/directories.yaml").read_text(),
)[1]


@dataclass
class Lab:
    network: talos_lab.Network
    station: talos_lab.Workstation
    repository: talos_lab.Repository
    nodes: dict

    def boot_ids(self):
        return {
            name: self.station.talosctl(name, "read", "/proc/sys/kernel/random/boot_id").strip() for name in self.nodes
        }

    def cluster_id(self):
        """What a new cluster would have anew."""
        return self.station.kube_json("get", "namespace", "kube-system")["metadata"]["uid"]

    def versions(self):
        nodes = self.station.kube_json("get", "nodes")["items"]
        return {
            n["metadata"]["name"]: (
                re.search(r"\((v[^)]+)\)", n["status"]["nodeInfo"]["osImage"])[1],
                n["status"]["nodeInfo"]["kubeletVersion"],
            )
            for n in nodes
        }

    def unready(self):
        """The Flux objects that are not ready: Kustomizations and HelmReleases."""
        found = self.station.kube_json("get", "kustomizations,helmreleases", "-A")["items"]
        assert found
        return [
            f"{o['kind']}/{o['metadata']['name']}"
            for o in found
            if not any(c["type"] == "Ready" and c["status"] == "True" for c in o["status"].get("conditions", []))
        ]

    def reaches(self, namespace, address, port):
        """Whether a pod of `namespace` connects, and the seconds it took to know: a policy drops, so it times out."""
        started = time.monotonic()
        code, out = self.station.kubectl(
            *("exec", "-n", namespace, "lab-probe", "--", "nc", "-z", "-w", "5", address, str(port)), check=False
        )
        took = time.monotonic() - started
        assert code in (0, 1), out
        return code == 0, took

    def paths(self, *services):
        """Where a pod may try to go, as {what: (address, port)}: the Proxmox host and a neighbour on the LAN, whose
        stand-ins answer everyone, the nodes' metrics (kube-proxy's, which a run without monitoring has too), at the
        address each node has on the LAN and at its own in the pod network, the Kubernetes API, the internet, and the
        Services given."""
        nodes, port = self.network.nodes, talos_lab.METRICS_PORT
        api = self.station.kube_json("get", "service", "kubernetes", "-n", "default")["spec"]["clusterIP"]
        # Flannel gives a node the first address of its pods' range, for its VXLAN device, and the bridge its pods are
        # on the next; a node without a pod on the bridge has the first alone.
        pods = {
            node["metadata"]["name"]: ipaddress.ip_network(node["spec"]["podCIDR"])
            for node in self.station.kube_json("get", "nodes")["items"]
        }
        return {
            "the Proxmox host's metrics": (self.network.proxmox, port),
            "the LAN": (self.network.gateway, port),
            "the worker's metrics": (nodes[WORKER], 10249),
            "the control plane's metrics": (nodes[CONTROLPLANE], 10249),
            "the worker's metrics, by its pod network": (str(pods[WORKER][1]), 10249),
            "the control plane's metrics, by its pod network": (str(pods[CONTROLPLANE][0]), 10249),
            "the Kubernetes API": (api, 443),
            "the internet": (INTERNET, 443),
            **{
                f"{service['metadata']['namespace']}/{service['metadata']['name']}:{port['port']}": (
                    service["spec"]["clusterIP"],
                    port["port"],
                )
                for service in services
                for port in service["spec"]["ports"]
            },
        }

    def reached_from(self, namespace, paths):
        """What a pod of `namespace` connects to, each path tried once its policies apply: a pod's first seconds are
        judged without them (k8s/CLAUDE.md)."""
        self.probe_pod(namespace)
        time.sleep(30)
        seen = {what: self.reaches(namespace, *path) for what, path in paths.items()}
        self.station.kubectl("delete", "pod", "lab-probe", "-n", namespace)
        for what, (connected, took) in seen.items():
            print(f"  {namespace} to {what}: {'connected' if connected else 'dropped'}, after {took:.1f} s")
            assert connected or took >= 5, f"{what}: refused, not dropped"
        return {what for what, (connected, _) in seen.items() if connected}

    def namespace(self, name):
        """The namespace `name`, made if it is not there; one that is being deleted is waited for first."""

        def there():
            selector = ("--field-selector", f"metadata.name={name}")
            found = self.station.kube_json("get", "namespaces", *selector)["items"]
            if not found:
                self.station.kubectl("create", "namespace", name)
            return found and found[0]["status"]["phase"] == "Active"

        talos_lab.wait_for(f"namespace {name}", there, 120)

    def probe_pod(self, namespace):
        spec = {
            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [
                {
                    "name": "probe",
                    "image": BUSYBOX,
                    "command": ["sleep", "86400"],
                    "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                }
            ],
            "terminationGracePeriodSeconds": 1,
        }
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "lab-probe", "namespace": namespace},
            "spec": spec,
        }
        # A new namespace takes no pod until the controller manager has given it this. A slow host restarts that one
        # again and again, and the kubelet then waits up to five minutes before it starts it once more.
        account = ("get", "serviceaccount", "default", "-n", namespace)
        talos_lab.wait_for(
            f"default service account in {namespace}", lambda: self.station.kubectl(*account, check=False)[0] == 0, 600
        )
        self.station.kubectl("apply", "-f", "-", stdin=json.dumps(pod))
        self.station.kubectl("wait", "--for=condition=Ready", "pod/lab-probe", "-n", namespace, "--timeout=180s")


def app_groups(config):
    """The groups --lab-apps names, none without it."""
    return [group for group in (config.getoption("lab_apps") or "").split(",") if group]


def pytest_generate_tests(metafunc):
    """T9 once for each group; without one, pytest skips it."""
    if "group" in metafunc.fixturenames:
        metafunc.parametrize("group", app_groups(metafunc.config))


@pytest.fixture(autouse=True)
def _which_run(request):
    """A run of app groups is the build and T9 alone."""
    if app_groups(request.config) and request.node.name.split("_")[1] not in ("t1", "t2", "t9"):
        pytest.skip("--lab-apps runs T1, T2 and T9 alone")


@pytest.fixture(scope="module")
def lab(tmp_path_factory, request):
    groups = app_groups(request.config)
    assert set(groups) <= set(talos_lab.APP_GROUPS), f"--lab-apps {groups}: of {talos_lab.APP_GROUPS}"
    for private in ("group_vars/all/local.yml", "group_vars/all/local.vault.yml", ".vault_pass", "inventory"):
        assert not (lab_vm.REPO / private).exists(), f"{private} is here: the lab runs in a clone without real settings"
    if groups:
        talos_lab.SIZES[WORKER]["memory_mib"] = talos_lab.APPS_WORKER_MIB
    work = tmp_path_factory.mktemp("lab")
    lab_vm.prepare_host({**talos_lab.PACKAGES, **({} if talos_lab.OVMF.exists() else {"ovmf": "ovmf"})})
    network = talos_lab.Network(work)
    nodes, servers = {}, []
    try:
        network.up()
        station = talos_lab.Workstation(work, network)
        station.prepare()
        repository = talos_lab.Repository(work, station, groups)
        context = talos_lab.tls_context(repository.certificate, repository.key)
        git = talos_lab.git_handler(repository.root)
        servers.append(talos_lab.serve(network.gateway, talos_lab.GIT_PORT, git, context))
        for address in (network.gateway, network.proxmox):
            servers.append(talos_lab.serve(address, talos_lab.METRICS_PORT, talos_lab.Metrics))
        iso = lab_vm.talos_iso(request.config.getoption("talos_iso_sha256"))
        for name, mac in network.macs.items():
            nodes[name] = talos_lab.Node(work, name, iso, mac)
            nodes[name].start()
        yield Lab(network, station, repository, nodes)
    finally:
        for node in nodes.values():
            node.discard()
        for server in servers:
            server.shutdown()
        network.down()


def test_t1_the_nodes_install_from_maintenance_mode_and_a_second_run_changes_nothing(lab, request):
    for name, address in lab.network.nodes.items():
        talos_lab.wait_for(f"{name} in maintenance mode", lambda a=address: answers(a, 50000) == "open", 300)
    with talos_lab.trusting(lab.repository):
        code, out = lab.station.just("deploy", "kubernetes", extra=BEHIND)
    if code:  # what the cluster says of itself, for a run that never got there
        for what in (("get", "pods", "-A", "-o", "wide"), ("describe", "nodes"), ("get", "events", "-A")):
            print(lab.station.kubectl(*what, check=False)[1][-6000:])
    assert code == 0
    assert lab.versions() == {name: (PREVIOUS_TALOS, f"v{PREVIOUS_KUBERNETES}") for name in lab.nodes}
    for name in lab.nodes:
        disk = lab.station.talos_json(name, "systemdisk")["spec"]["diskID"]
        links = lab.station.talos_json(name, "disk", disk)
        assert any(link.endswith("_drive-scsi0") for link in links["spec"]["symlinks"]), links
    if app_groups(request.config):
        return  # the cluster is all a run of app groups wants of this
    boots, cluster = lab.boot_ids(), lab.cluster_id()
    for recipe in ("deploy", "check"):
        code, out = lab.station.just(recipe, "kubernetes", extra=BEHIND)
        assert code == 0 and changed(out) == 0, recipe
    assert (lab.boot_ids(), lab.cluster_id()) == (boots, cluster)
    print(f"T1: {lab.versions()}, installed on the disk in slot scsi0; a second run and a dry run changed nothing")


def test_t2_flux_applies_the_platform_and_homepage_from_the_commit_under_test(lab):
    assert sorted(lab.repository.changed) == sorted(lab.repository.replaced)
    source = lab.station.kube_json("get", "gitrepository", "flux-system", "-n", "flux-system")
    assert source["spec"]["url"] == lab.station.flux_url
    assert source["status"]["artifact"]["revision"] == f"refs/heads/main@sha1:{lab.repository.commit}"
    assert lab.unready() == []
    print(lab.station.kubectl("get", "kustomizations,helmreleases", "-A"))
    print(lab.station.kubectl("get", "pods", "-A", "-o", "wide"))
    tracked = yaml.safe_load_all((lab.repository.tree / talos_lab.INFRASTRUCTURE).read_text())
    wanted = {o["metadata"]["name"] for o in tracked} | {"apps-homepage", "flux-system"}
    names = {o["metadata"]["name"] for o in lab.station.kube_json("get", "kustomizations", "-A")["items"]}
    assert names == wanted

    # As a device on the LAN sees it: Traefik at its MetalLB address, a certificate the cluster's CA signed.
    ca = lab.station.work / "ca.crt"
    ca.write_text(lab.repository.ca)
    page = lab.station.run(
        *("curl", "-sS", "--fail", "--max-time", "20", "--cacert", ca, "-w", "\n%{http_code} %{ssl_verify_result}"),
        *("--resolve", f"{talos_lab.DOMAIN}:443:{lab.network.lb_traefik}", f"https://{talos_lab.DOMAIN}/"),
    )
    assert page.endswith("200 0") and "homepage" in page.lower(), page[-500:]
    memory = lab.station.talosctl(WORKER, "read", "/proc/meminfo")
    print("T2: Homepage answers over HTTPS under the lab's CA; the worker's", re.search(r"MemAvailable:.*", memory)[0])


def test_t3_networkpolicies_drop_what_no_rule_names(lab):
    homepage = lab.station.kube_json("get", "service", "homepage", "-n", "homepage")["spec"]["clusterIP"]
    lab.station.kubectl("create", "namespace", "lab-stranger")
    for namespace in ("lab-stranger", "homepage"):
        lab.probe_pod(namespace)

    open_, took = lab.reaches("lab-stranger", homepage, 3000)
    print(f"T3: an unnamed namespace to Homepage: connected {open_}, after {took:.1f} s")
    assert not open_ and took >= 5
    rule = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "lab-stranger", "namespace": "homepage"},
        "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "homepage"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "lab-stranger"}}}]}
            ],
        },
    }
    lab.station.kubectl("apply", "-f", "-", stdin=json.dumps(rule))
    talos_lab.wait_for("connection its rule names", lambda: lab.reaches("lab-stranger", homepage, 3000)[0], 60)
    print("T3: the same connection, named by a rule: connected")
    lab.station.kubectl("delete", "networkpolicy", "lab-stranger", "-n", "homepage")
    talos_lab.wait_for("refusal without it", lambda: not lab.reaches("lab-stranger", homepage, 3000)[0], 60)

    # What each fence leaves open, beside a namespace without one, which reaches everything.
    lab.station.kubectl("delete", "pod", "lab-probe", "-n", "homepage")
    lab.station.kubectl("delete", "pod", "lab-probe", "-n", "lab-stranger")
    paths = lab.paths()
    nodes = {what for what in paths if "'s metrics" in what and "Proxmox" not in what} | {"the Kubernetes API"}
    wanted = {
        "lab-stranger": set(paths),
        "homepage": {"the internet"},
        "traefik": {"the Kubernetes API"},
        "monitoring": nodes | {"the internet"},
    }
    assert {namespace: lab.reached_from(namespace, paths) for namespace in wanted} == wanted
    lab.station.kubectl("delete", "namespace", "lab-stranger")


def test_t4_drift_is_put_back_without_a_reboot(lab):
    boots = lab.boot_ids()

    def timeout():
        return lab.station.talos_json(WORKER, "watchdogtimerconfig")["spec"]["timeout"]

    assert timeout() == "2m0s"
    patch = "apiVersion: v1alpha1\nkind: WatchdogTimerConfig\ndevice: /dev/watchdog0\ntimeout: 3m\n"
    lab.station.talosctl(WORKER, "patch", "machineconfig", "--mode", "no-reboot", "-p", patch)
    assert timeout() == "3m0s"
    code, out = lab.station.just("check", "kubernetes", extra=BEHIND)
    assert code == 0 and changed(out) > 0 and WORKER in out
    assert timeout() == "3m0s"
    code, out = lab.station.just("deploy", "kubernetes", extra=BEHIND)
    assert code == 0 and changed(out) > 0
    assert timeout() == "2m0s" and lab.boot_ids() == boots
    code, out = lab.station.just("deploy", "kubernetes", extra=BEHIND)
    assert code == 0 and changed(out) == 0
    print("T4: the worker's watchdog timeout, changed by hand to 3m0s, is 2m0s again, and no node rebooted")


def test_t5_a_second_bootstrap_makes_no_new_cluster(lab):
    """A run that bootstrapped and failed before it wrote its record bootstraps again; Talos must refuse, and the role
    must read the refusal as the cluster being there."""
    cluster, record = lab.cluster_id(), lab.station.config / "bootstrapped"
    code, out = lab.station.talosctl(CONTROLPLANE, "bootstrap", check=False)
    print("T5: talosctl bootstrap again:", out.strip())
    assert code != 0 and "AlreadyExists" in out
    record.unlink()
    code, out = lab.station.just("deploy", "kubernetes", extra=BEHIND)
    assert code == 0 and record.exists()
    assert lab.cluster_id() == cluster


def firewall_rule(name, port, ingress):
    return {
        "apiVersion": "v1alpha1",
        "kind": "NetworkRuleConfig",
        "name": name,
        "portSelector": {"ports": [port], "protocol": "tcp"},
        "ingress": ingress,
    }


def test_t6_the_firewall_drops_what_no_rule_names_and_a_rule_is_tried_first(lab):
    control, worker = lab.network.nodes[CONTROLPLANE], lab.network.nodes[WORKER]
    seen = {
        **{f"control plane {p}": answers(control, p) for p in (50000, 6443, 2379, 2381, 10250, 9100)},
        **{f"worker {p}": answers(worker, p) for p in (50000, 10250, 9100, 10249)},
    }
    print("T6: from the LAN:", seen)
    assert {k for k, v in seen.items() if v == "open"} == {"control plane 50000", "control plane 6443", "worker 50000"}
    assert set(seen.values()) == {"open", "dropped"}

    # The same ports from the pod network, which the rules do name: every target Prometheus scrapes is up.
    def targets():
        prometheus = ("exec", "-n", "monitoring", "prometheus-kube-prometheus-stack-prometheus-0", "-c", "prometheus")
        query = ("promtool", "query", "instant", "-o", "json", "http://localhost:9090", "up")
        code, out = lab.station.kubectl(*prometheus, "--", *query, check=False)
        return {} if code else {(r["metric"]["job"], r["metric"]["instance"]): r["value"][1] for r in json.loads(out)}

    def scraped():
        up = targets()
        ports = {instance.rsplit(":", 1)[1] for (_, instance), value in up.items() if value == "1"}
        return up if {"9100", "10250", "10249", "2381", "10257", "10259"} <= ports else None

    up = talos_lab.wait_for("node metrics in Prometheus", scraped, 300, every=15)
    print("T6: from the pod network:", sorted({job for job, _ in up}), "down:", [k for k, v in up.items() if v != "1"])
    assert all(value == "1" for value in up.values())

    # A rule that would close the Talos API to the workstation, tried as the root CLAUDE.md says to try one: it closes,
    # and the node takes it back by itself.
    code, _ = lab.station.just("check", "kubernetes", extra={**BEHIND, "talos_keep_rendered": True})
    assert code == 0
    rendered = lab.station.config / "rendered" / f"{WORKER}.yaml"
    documents = list(yaml.safe_load_all(rendered.read_text()))
    for document in documents:
        if document.get("name") == "talos-api":
            document["ingress"] = [{"subnet": f"{lab.network.proxmox}/32"}]
    locked = lab.station.work / "locked.yaml"
    locked.write_text(yaml.safe_dump_all(documents))
    locked.chmod(0o600)
    lab.station.run(
        *("talosctl", "-e", worker, "-n", worker, "apply-config", "--mode", "try", "--timeout", "45s", "-f", locked)
    )
    talos_lab.wait_for("closed Talos API", lambda: answers(worker, 50000, 3) == "dropped", 30, every=1)
    closed = time.monotonic()
    talos_lab.wait_for("Talos API again", lambda: answers(worker, 50000, 3) == "open", 90, every=1)
    took = time.monotonic() - closed
    print(f"T6: a rule closing 50000, applied with --mode try: closed, and open again {took:.0f} s later")

    # A rule that is wanted goes through the role, and out again the same way.
    boots = lab.boot_ids()
    rule = yaml.safe_dump(firewall_rule("lab-node-exporter", 9100, [{"subnet": str(lab.network.net)}]))
    code, _ = lab.station.just("deploy", "kubernetes", extra={**BEHIND, "talos_patches_worker": [rule]})
    assert code == 0
    assert answers(worker, 9100) == "open" and answers(worker, 50000) == "open" and answers(control, 9100) == "dropped"
    code, out = lab.station.just("deploy", "kubernetes", extra=BEHIND)
    assert code == 0 and changed(out) > 0
    assert answers(worker, 9100) == "dropped" and answers(worker, 50000) == "open"
    assert lab.boot_ids() == boots
    assert not rendered.exists()


def test_t7_talos_upgrade_snapshots_etcd_then_moves_one_node_at_a_time(lab):
    boots, cluster = lab.boot_ids(), lab.cluster_id()
    code, out = lab.station.just("talos-upgrade", "--check", extra=WAIT)
    assert code == 0
    assert f"{WORKER}: Talos {PREVIOUS_TALOS} -> {PINS['talos_version']}" in out
    assert f"Kubernetes: {PREVIOUS_KUBERNETES} -> {PINS['talos_kubernetes_version']}" in out
    assert lab.boot_ids() == boots
    snapshots = lab.station.config / "etcd"
    before = set(snapshots.glob("*.db")) if snapshots.exists() else set()

    # Which nodes do not answer, read throughout: never both.
    down, stop = [], threading.Event()

    def watch():
        while not stop.is_set():
            gone = tuple(n for n, a in lab.network.nodes.items() if answers(a, 50000, 2) != "open")
            if gone and (not down or down[-1] != gone):
                down.append(gone)
            stop.wait(1)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        code, out = lab.station.just("talos-upgrade", extra=WAIT)
    finally:
        stop.set()
        watcher.join(timeout=30)
    assert code == 0
    print("T7: nodes seen down, in order:", down)
    assert [n for i, n in enumerate(down) if n not in down[:i]] == [(CONTROLPLANE,), (WORKER,)]
    taken = set(snapshots.glob("*.db")) - before
    assert len(taken) == 1 and all(p.stat().st_size > 1 << 20 for p in taken)
    assert out.index("Took an etcd snapshot") < out.index("Upgrade Talos on the node")
    pins = (PINS["talos_version"], f"v{PINS['talos_kubernetes_version']}")
    assert lab.versions() == dict.fromkeys(lab.nodes, pins)
    after = lab.boot_ids()
    assert all(after[name] != boots[name] for name in lab.nodes) and lab.cluster_id() == cluster
    talos_lab.wait_for("Flux objects ready", lambda: not lab.unready(), 900, every=15)
    code, out = lab.station.just("talos-upgrade", extra=WAIT)
    assert code == 0 and "Nothing to upgrade" in out and changed(out) == 0
    # scripts/runbooks/talos.md, "Upgrades", step 5: the nodes' configuration still names the installer they were built
    # from, until the next run gives them the pinned one.
    code, out = lab.station.just("deploy", "kubernetes", extra=WAIT)
    assert code == 0 and f"differs on {CONTROLPLANE}, {WORKER}" in " ".join(out.split())
    assert lab.boot_ids() == after
    code, out = lab.station.just("check", "kubernetes", extra=WAIT)
    assert code == 0 and changed(out) == 0
    print(f"T7: {lab.versions()}; after the run that gives the nodes the new installer, a dry run changes nothing")


def test_t8_a_lost_etcd_is_recovered_from_a_snapshot_never_bootstrapped_anew(lab):
    kubectl, cluster = lab.station.kubectl, lab.cluster_id()
    kubectl("create", "configmap", "lab-before", "-n", "default")
    code, out = lab.station.just("etcd-snapshot")
    assert code == 0 and "Took an etcd snapshot" in out
    snapshot = max((lab.station.config / "etcd").glob("*.db"), key=lambda p: p.stat().st_mtime)
    kubectl("create", "configmap", "lab-after", "-n", "default")

    # scripts/runbooks/dead-worker.md, "If only etcd is lost".
    lab.station.talosctl(
        *(CONTROLPLANE, "reset", "--graceful=false", "--reboot", "--system-labels-to-wipe=EPHEMERAL"), timeout=900
    )

    def etcd():
        code, out = lab.station.talosctl(CONTROLPLANE, "service", "etcd", check=False, timeout=60)
        state = re.search(r"^STATE\s+(\S+)", out, re.M)
        return state[1] if code == 0 and state else ""

    talos_lab.wait_for("etcd waiting for its bootstrap", lambda: etcd() == "Preparing", 600)
    code, out = lab.station.just("deploy", "kubernetes", extra={**WAIT, "talos_probe_retries": 2})
    assert code != 0 and "This cluster was bootstrapped before" in out
    assert etcd() == "Preparing"
    print("T8: etcd wiped: just deploy kubernetes refuses to bootstrap a new cluster over it")

    print(lab.station.talosctl(CONTROLPLANE, "bootstrap", f"--recover-from={snapshot}", timeout=300))
    talos_lab.wait_for("API", lambda: kubectl("get", "--raw", "/readyz", check=False)[0] == 0, 600)
    assert lab.cluster_id() == cluster
    names = {c["metadata"]["name"] for c in lab.station.kube_json("get", "configmaps", "-n", "default")["items"]}
    assert "lab-before" in names and "lab-after" not in names
    print("T8: recovered: the ConfigMap made before the snapshot is there, the one made after it is not")
    kubectl("delete", "configmap", "lab-before", "-n", "default")
    # The runbook's last step: without it the worker's pods never reach the API again, though both nodes read Ready.
    lab.station.talosctl(WORKER, "reboot", timeout=900)
    kubectl("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=300s")
    kubectl("wait", "--for=condition=Available", "deployments", "--all", "-A", "--timeout=600s", timeout=700)
    talos_lab.wait_for("Flux objects ready", lambda: not lab.unready(), 900, every=15)
    code, out = lab.station.just("deploy", "kubernetes", extra=WAIT)
    assert code == 0 and changed(out) == 0
    print("T8: with the worker rebooted, every deployment is available and a run changes nothing")


def group_ready(lab, group):
    found = lab.station.kubectl("get", "kustomization", f"apps-{group}", "-n", "flux-system", "-o", "json", check=False)
    conditions = json.loads(found[1]).get("status", {}).get("conditions", []) if found[0] == 0 else []
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)


def restarts(lab, group):
    return {
        f"{pod['metadata']['name']}/{c['name']}": c["restartCount"]
        for pod in lab.station.kube_json("get", "pods", "-n", group)["items"]
        for c in pod["status"].get("containerStatuses", [])
    }


def what_they_say(lab, group):
    """For a group that did not become ready: what Flux, the worker and each of its containers say of it, one that
    crashed as it ended too."""
    kubectl = lab.station.kubectl
    print(kubectl("get", "kustomizations", "-A", check=False)[1])
    print(kubectl("describe", "node", WORKER, check=False)[1][-3000:])
    print(kubectl("describe", "pods", "-n", group, check=False)[1][-12000:])
    for name in sorted({key.partition("/")[0] for key in restarts(lab, group)}):
        for which in ((), ("--previous",)):
            said = kubectl("logs", name, "-n", group, "--all-containers", "--tail=40", *which, check=False)[1]
            print(f"== {' '.join((name, *which))}\n{said}")


def test_t9_an_app_group_starts_answers_and_is_closed_to_strangers(lab, group):
    kubectl, kube_json = lab.station.kubectl, lab.station.kube_json
    # In place of the group before, or of Homepage, which T2 had: the worker has room for one, and Homepage would roll
    # out again beside it for its tiles. The role waits for every Kustomization, this one's images and first start
    # included, and fails if one is not ready by then.
    started = time.monotonic()
    wanted = {"kubernetes_apps": [group], "flux_bootstrap_wait_timeout": "20m"}
    code, _ = lab.station.just("deploy", "kubernetes", extra={**BEHIND, **wanted})
    if code or not group_ready(lab, group):
        what_they_say(lab, group)
        pytest.fail(f"{group} is not ready: what each app says of itself is above")
    others = [other for other in talos_lab.PINS["kubernetes_app_groups"] if other != group]
    talos_lab.wait_for(
        "other group's pod gone",
        lambda: not any(kube_json("get", "pods", "-n", other)["items"] for other in others),
        180,
    )
    print(f"T9: {group} ready, {time.monotonic() - started:.0f} s from the start of the run that added it")
    print(kubectl("get", "pods", "-n", group, "-o", "wide"))
    # An app may restart until its database answers, which starts beside it; once ready, none may.
    settled = restarts(lab, group)
    print(f"T9: restarts while starting: {sum(settled.values())}", {k: n for k, n in settled.items() if n} or "")
    deployments = kube_json("get", "deployments", "-n", group)["items"]
    assert deployments and all(d["status"].get("availableReplicas") == d["spec"]["replicas"] for d in deployments)

    # Each as a device on the LAN opens it: through Traefik, its certificate the cluster's CA's.
    ca = lab.station.work / "ca.crt"
    ingresses = kube_json("get", "ingresses", "-n", group)["items"]
    hosts = sorted(rule["host"] for ingress in ingresses for rule in ingress["spec"]["rules"])
    assert hosts
    for host in hosts:
        code, answer = lab.station.run(
            *("curl", "-sS", "--max-time", "30", "--cacert", ca, "-w", "\n%{http_code} %{ssl_verify_result}"),
            *("--resolve", f"{host}:443:{lab.network.lb_traefik}", f"https://{host}/"),
            check=False,
        )
        page, _, last = answer.rpartition("\n")
        status, _, verified = last.partition(" ")
        expected, said = BEFORE_FIRST_RUN.get(host.partition(".")[0], ("", ""))
        new = bool(expected) and status == expected and said in page
        print(f"T9: {host}: {last}{f', {said!r}, as a new installation says' if new else ''}")
        # A page, a redirect to one, or a request to log in: the app itself, not Traefik without one (404, 502, 503).
        assert code == 0 and verified == "0" and (new or status[0] in "23" or status == "401"), (host, answer[-500:])

    # Nothing but the group, Traefik and Homepage reaches its Services, and Homepage the web pages alone, never a
    # database; Frigate's second Service is for the whole LAN. Out, a group reaches the internet, and Frigate the LAN
    # too, where its cameras are.
    # Flux took Homepage out with its namespace, so the one a probe connects from is the lab's own, without the policy
    # that says what Homepage may reach (T3): the group's own policy is what judges it here.
    for namespace in ("lab-stranger", "homepage"):
        lab.namespace(namespace)
    services = [s for s in kube_json("get", "services", "-n", group)["items"] if s["spec"]["type"] == "ClusterIP"]
    assert services
    paths = lab.paths(*services)
    own = {what for what in paths if what.startswith(f"{group}/")}
    ports = {(s["metadata"]["name"], p["name"]): p["port"] for s in services for p in s["spec"]["ports"]}
    backends = [
        path["backend"]["service"] for i in ingresses for rule in i["spec"]["rules"] for path in rule["http"]["paths"]
    ]
    web = {f"{group}/{b['name']}:{ports[b['name'], b['port']['name']]}" for b in backends}
    wanted = {
        "lab-stranger": set(paths) - own,
        "homepage": set(paths) - own | web,
        group: {"the internet"} | ({"the LAN"} if group == "frigate" else own),
    }
    assert {namespace: lab.reached_from(namespace, paths) for namespace in wanted} == wanted
    memory = lab.station.talosctl(WORKER, "read", "/proc/meminfo")
    print("T9: the worker's", re.search(r"MemAvailable:.*", memory)[0])
    assert restarts(lab, group) == settled, "a container restarted after its group was ready"
