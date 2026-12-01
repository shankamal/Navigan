"""Assess rendered placement requirements using the plan-bound target inventory."""

from .scheduling_evidence import evaluate_combined_placement
from .storage_evidence import compare_storage_claims
from .validation_preparation import PreparationError
from .validation_rendering import WORKLOADS, _pod_spec


def placement_observations(document, snapshot):
    observations = {}
    kind = document["kind"]
    if kind in WORKLOADS:
        try:
            pod = _pod_spec(document)
        except PreparationError:
            pod = None
        nodes = snapshot.get("nodeCapacity")
        coverage = snapshot.get("nodeCapacityCoverage") or {}
        complete = (
            isinstance(nodes, list) and bool(nodes)
            and coverage.get("observedNodes") == coverage.get("nodesWithCapacity") == len(nodes)
        )
        if pod is not None:
            pod = {**pod, "initContainers": pod.get("initContainers", []),
                   "nodeSelector": pod.get("nodeSelector", {}), "tolerations": pod.get("tolerations", [])}
        result = evaluate_combined_placement({"pod": pod}, nodes, inventory_complete=complete)
        observations["scheduling"] = (
            "CANDIDATE_NODES_OBSERVED" if result["status"] == "PARTIAL"
            else "NO_CANDIDATE_NODES_OBSERVED" if result.get("unverifiedNodes") == 0
            else "PENDING_EVIDENCE"
        )
    if kind in {"PersistentVolumeClaim", "StatefulSet"}:
        claims = [document] if kind == "PersistentVolumeClaim" else (
            (document.get("spec") or {}).get("volumeClaimTemplates") or []
        )
        if claims:
            namespace = document["metadata"]["namespace"]
            resources = []
            for claim in claims:
                spec = claim.get("spec") or {}
                resources.append({
                    "apiVersion": "v1", "kind": "PersistentVolumeClaim",
                    "namespace": namespace, "name": claim["metadata"]["name"],
                    "storageClassName": spec.get("storageClassName"),
                    "accessModes": spec.get("accessModes"), "volumeMode": spec.get("volumeMode"),
                    "requestedStorage": (spec.get("resources") or {}).get("requests", {}).get("storage"),
                })
            selected = {(r["apiVersion"], r["kind"], r["namespace"], r["name"]) for r in resources}
            results = compare_storage_claims(
                resources, selected, snapshot.get("storageClasses"), fresh=True,
                class_details=snapshot.get("storageClassDetails"), csi_drivers=snapshot.get("csiDrivers"),
            )
            observations["storage"] = (
                "CLASS_AND_DRIVER_OBSERVED" if results and all(row["status"] == "PARTIAL" for row in results)
                else "PENDING_EVIDENCE"
            )
    return observations
