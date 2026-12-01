"""Bounded internal-Service connectivity probe definitions; no live execution."""
import re
from .validation_core import build_probe, evaluate_probe_observation, require
from .validation_preparation import digest, DNS

# Fixed probe code: no user commands, URLs, credentials, HTTP payloads or shells.
PROGRAM = ('import socket,sys; '
           'host=sys.argv[1]; port=int(sys.argv[2]); '
           's=socket.create_connection((host,port),timeout=5); s.close()')


def build_service_probe(namespace, name, run_id, trusted_image, service, *, cluster_domain, observed_services):
    """The service and port must be from independently verified target inventory.

    Caller must install and verify an egress allowlist before creating this Pod.
    Never create network policy automatically or infer target-context reachability.
    ExternalName, host/IP destinations and external ingress are intentionally excluded.
    The approved probe image must provide Python 3 and a nonroot runtime.
    """
    require(isinstance(service, dict) and set(service) == {'namespace','name','port'}, 'NETWORK_INPUT_INVALID')
    ns, svc, port = service['namespace'], service['name'], service['port']
    require(all(isinstance(v,str) and 0 < len(v) <= 63 and DNS.fullmatch(v) and '.' not in v for v in (ns,svc))
            and ns not in {'kube-system','kube-public','kube-node-lease'}
            and type(port) is int and 1 <= port <= 65535, 'NETWORK_DESTINATION_INVALID')
    require(isinstance(cluster_domain,str) and len(cluster_domain)<=253 and DNS.fullmatch(cluster_domain), 'CLUSTER_DOMAIN_INVALID')
    matches = [r for r in observed_services if isinstance(r,dict) and r.get('namespace')==ns and r.get('name')==svc]
    require(len(matches)==1, 'SERVICE_IDENTITY_UNVERIFIED')
    observed=matches[0]
    require(observed.get('type') in {'ClusterIP','NodePort','LoadBalancer'} and observed.get('clusterIP') not in {None,'','None'}
            and any(isinstance(p,dict) and p.get('port')==port and p.get('protocol','TCP')=='TCP' for p in observed.get('ports',[])),
            'SERVICE_PORT_UNVERIFIED')
    probe=build_probe(namespace,name,run_id,trusted_image)
    host=f'{svc}.{ns}.svc.{cluster_domain}'
    require(len(host)<=253,'NETWORK_DESTINATION_INVALID')
    probe['objects'][0]['spec']['containers'][0]['command']=['python3','-I','-c',PROGRAM,host,str(port)]
    probe['inputDigest']=digest(probe['objects'])
    probe['limitations']=['Isolated namespace DNS/TCP only; no application protocol, ingress, target workload policy, external routes or migration readiness verified.']
    return probe


def evaluate_service_probe(probe, pod, *, pod_uid, egress_policy_verified):
    require(egress_policy_verified is True,'NETWORK_EGRESS_POLICY_UNVERIFIED')
    require(len(probe.get('objects',[]))==1 and probe['objects'][0].get('kind')=='Pod','NETWORK_PROBE_INVALID')
    command=probe['objects'][0]['spec']['containers'][0].get('command',[])
    require(len(command)==6 and command[:4]==['python3','-I','-c',PROGRAM],'NETWORK_PROBE_INVALID')
    result=evaluate_probe_observation(probe,pod,pod_uid=pod_uid)
    result.update(check='SERVICE_DNS_TCP',limitations=probe['limitations'])
    return result
