"""Inspect a synthetic Deployment rollout record without accessing a cluster."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys


MAX_BYTES = 131_072
KNOWN_STATES = {"complete", "progressing", "deadline-exceeded", "replicaset-create-error"}
SMOKE_STATES = {"pass", "fail", "not-recorded"}
NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
IMAGE = re.compile(r"registry\.example\.invalid/[a-z0-9]+(?:[-/][a-z0-9]+)*@sha256:[0-9a-f]{64}")


def fail(label, message):
    raise ValueError(f"{label}: {message}")


def require_fields(value, expected, label):
    if not isinstance(value, dict) or set(value) != set(expected):
        fail(label, f"expected exactly these fields: {', '.join(sorted(expected))}")


def require_integer(value, label, minimum, maximum=999_999):
    if type(value) is not int or not minimum <= value <= maximum:
        fail(label, f"expected an integer from {minimum} to {maximum}")
    return value


def require_enum(value, choices, label):
    if not isinstance(value, str) or value not in choices:
        fail(label, f"expected one of {', '.join(sorted(choices))}")


def require_name(value, label):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        fail(label, "expected a short lowercase name")


def require_image(value, label):
    if not isinstance(value, str) or not IMAGE.fullmatch(value):
        fail(label, "expected a synthetic registry.example.invalid image pinned by SHA-256")


def no_duplicate_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            fail("JSON", f"duplicate key {key!r}")
        result[key] = value
    return result


def load(path):
    try:
        with Path(path).open("rb") as stream:
            body = stream.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            fail("input", f"size exceeds {MAX_BYTES} bytes")
        return json.loads(body.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except (OSError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"cannot read fixture: {exc}") from exc


def inspect_record(record, namespace, deployment):
    require_fields(record, {"namespace", "deployment", "snapshot", "history"}, "record")
    for field, selected in (("namespace", namespace), ("deployment", deployment)):
        require_name(selected, f"selected {field}")
        require_name(record[field], field)
        if record[field] != selected:
            fail(field, "fixture does not match the explicitly selected workload")

    snap = record["snapshot"]
    require_fields(snap, {
        "revision", "image", "desired", "updated", "ready", "available",
        "generation", "observed_generation", "progress", "paused", "smoke",
    }, "snapshot")
    require_integer(snap["revision"], "revision", 1)
    require_image(snap["image"], "image")
    require_integer(snap["generation"], "generation", 1)
    require_integer(snap["observed_generation"], "observed_generation", 0, snap["generation"])
    for field in ("desired", "updated", "ready", "available"):
        require_integer(snap[field], field, 0, 1000)
    if snap["available"] > snap["ready"]:
        fail("available", "cannot exceed the ready replica count")
    require_enum(snap["progress"], KNOWN_STATES, "progress")
    require_enum(snap["smoke"], SMOKE_STATES, "smoke")
    if type(snap["paused"]) is not bool:
        fail("paused", "expected true or false")

    history = record["history"]
    if not isinstance(history, list) or len(history) > 50:
        fail("history", "expected a list with at most 50 prior revisions")
    seen_revisions = set()
    for item in history:
        require_fields(item, {"revision", "image", "known_good", "compatible"}, "history entry")
        revision = require_integer(item["revision"], "historical revision", 1, snap["revision"] - 1)
        if revision in seen_revisions:
            fail("history", f"duplicate revision {revision}")
        seen_revisions.add(revision)
        require_image(item["image"], "historical image")
        for field in ("known_good", "compatible"):
            if type(item[field]) is not bool:
                fail(field, "expected true or false")
    return snap, history


def evidence_blocker(snap):
    if snap["observed_generation"] < snap["generation"]:
        return "the controller has not observed this generation"
    if snap["paused"]:
        return "the rollout is paused"
    if snap["desired"] == 0:
        return "the workload is scaled to zero; replica counts do not show recovery"
    return None


def build_plan(snap, history):
    blocker = evidence_blocker(snap)
    if blocker:
        return {"state": "hold", "reason": blocker, "candidate": None}
    if snap["progress"] not in {"deadline-exceeded", "replicaset-create-error"}:
        return {"state": "no-candidate", "reason": "no recorded rollout failure condition", "candidate": None}

    excluded = []
    candidate = None
    for item in sorted(history, key=lambda item: item["revision"], reverse=True):
        reasons = []
        if not item["known_good"]:
            reasons.append("no known-good evidence")
        if not item["compatible"]:
            reasons.append("compatibility not confirmed")
        if item["image"] == snap["image"]:
            reasons.append("same image as the failing revision in this image-focused lab")
        if reasons:
            excluded.append({"revision": item["revision"], "reasons": reasons})
        elif candidate is None:
            candidate = {"revision": item["revision"], "image": item["image"]}
    if candidate is None:
        return {"state": "hold", "reason": "no eligible retained revision", "candidate": None, "excluded": excluded}
    return {
        "state": "candidate",
        "reason": "failure recorded; candidate is the latest eligible retained revision",
        "candidate": candidate,
        "excluded": excluded,
    }


def verify_recovery(before, after, candidate):
    reasons = []
    if blocker := evidence_blocker(after):
        reasons.append(blocker)
    if after["generation"] <= before["generation"] or after["revision"] <= before["revision"]:
        reasons.append("no newer generation and revision recorded")
    if after["image"] != candidate["image"]:
        reasons.append("the recovered image digest does not match the candidate")
    if after["desired"] != before["desired"]:
        reasons.append("desired replica count changed; compare separately")
    if after["progress"] != "complete":
        reasons.append("the new rollout is not marked complete")
    if any(after[field] != after["desired"] for field in ("updated", "ready", "available")):
        reasons.append("updated, ready and available must all match the desired count")
    if after["smoke"] != "pass":
        reasons.append("no passing synthetic application smoke result")
    return {"state": "unverified" if reasons else "recovery-evidence-passed", "reasons": reasons}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", help="local rollout fixture JSON")
    parser.add_argument("--namespace", required=True, help="expected fixture namespace")
    parser.add_argument("--deployment", required=True, help="expected fixture Deployment name")
    parser.add_argument("--after", help="optional local after-action fixture JSON")
    args = parser.parse_args(argv)
    try:
        snapshot, history = inspect_record(load(args.fixture), args.namespace, args.deployment)
        result = build_plan(snapshot, history)
        response = {"namespace": args.namespace, "deployment": args.deployment, "plan": result}
        if args.after:
            if result["candidate"] is None:
                fail("verification", "no candidate to compare with after-action evidence")
            after, _ = inspect_record(load(args.after), args.namespace, args.deployment)
            response["verification"] = verify_recovery(snapshot, after, result["candidate"])
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(response, indent=2))
    if args.after:
        return int(response["verification"]["state"] == "unverified")
    return int(result["state"] == "hold")


if __name__ == "__main__":
    raise SystemExit(main())
