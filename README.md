# Kubernetes Rollback Demo

A failed checkout rollout still serves traffic through some replicas. Which
retained revision is worth considering, and what would make you trust an
apparent recovery? This exercise reads two synthetic records and prints its
reasoning. It has no Kubernetes client, commands that access a cluster, network
connections, or writes to the fixture. Use Python 3.10+; no packages needed.

## Run it

From this directory:

```sh
python rollout.py stalled.example.json --namespace sandbox --deployment checkout
python rollout.py stalled.example.json --namespace sandbox --deployment checkout --after recovered.example.json
python -B -m unittest -v
```

The first result says `candidate`, not "rolled back." The controller in the
fixture observed the current generation and reported a progress deadline.
Revision 6 was healthy at the time but has no confirmed compatibility with the
current environment; revision 5 is the latest compatible, separately proven
image. The reviewer still has to justify the synthetic compatibility verdict
from schema, configuration, and dependency evidence. The tool cannot infer it.

The optional comparison expects a *new* revision and generation, the old
image digest, matching updated/ready/available and desired replica counts,
and a passing application smoke observation. In the example, revision 8 uses
revision 5's image. That checks the contents of the after-action fixture, not
what actually occurred in a cluster.

## Exercise

1. Copy `recovered.example.json` to `recovered.local.json`. Keep the three
   replica counts at 3, but set `smoke` to `"not-recorded"`. Point `--after`
   at your copy. The result is `unverified`: the platform counts alone
   cannot tell you whether a checkout request succeeds.
2. Copy `stalled.example.json` to `stalled.local.json`. Lower
   `observed_generation` from 12 to 11 and run without `--after`. The tool
   holds rather than planning from stale controller evidence. Restore 12,
   then remove revision 5 from the copy. It holds again, this time because
   no eligible retained revision remains.

Exit codes: 0 for a candidate, no recorded failure, or matching after-action
evidence; 1 for a hold or failed recovery check; 2 for malformed, mismatched
or unusable inputs. For automation, inspect the JSON state as well as the
exit code: 0 never implies an action was performed.

## What's modeled and what isn't

- These are compact exercise fixtures, **not** raw Kubernetes API exports.
  Status names normalize recorded Kubernetes conditions. Namespace and name
  must both match the command arguments. Only a fictitious registry and its
  pinned digests are accepted.
- `known_good`, `compatible`, and the smoke result are inputs, not proofs.
  This image-focused case excludes same-image revisions. In a real incident,
  another pod template with the same image might change configuration and
  be relevant. Kubernetes Deployment rollback is scoped to the pod template,
  and does not restore database schema, external configuration, or dependent
  services.
- Lack of progress can have many causes; the deadline condition does not
  identify one or automatically roll back a Deployment. See the Kubernetes
  [Deployment documentation](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/)
  for the actual behavior. This project was tested against fixtures only,
  not against a running cluster.
