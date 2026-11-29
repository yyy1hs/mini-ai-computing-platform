from __future__ import annotations

from pathlib import Path

import yaml


MANIFEST_PATH = Path(__file__).resolve().parent.parent / "k8s" / "job-example.yaml"


def test_k8s_job_example_manifest_static_validation():
    assert MANIFEST_PATH.is_file(), f"Missing manifest: {MANIFEST_PATH}"
    doc = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))

    # GVK check
    assert doc["apiVersion"] == "batch/v1"
    assert doc["kind"] == "Job"

    # Stable name & labels
    metadata = doc["metadata"]
    assert metadata["name"] == "mini-gpu-task-42"
    assert metadata["labels"]["platform.mini-gpu.io/task-id"] == "42"

    # Single Pod, no retry, Never restartPolicy
    job_spec = doc["spec"]
    assert job_spec["parallelism"] == 1
    assert job_spec["completions"] == 1
    assert job_spec["backoffLimit"] == 0

    pod_spec = job_spec["template"]["spec"]
    assert pod_spec["restartPolicy"] == "Never"

    # Container image, command, and 2-GPU requests & limits
    containers = pod_spec["containers"]
    assert len(containers) == 1
    container = containers[0]

    image = container["image"]
    assert image.startswith("nvidia/cuda:")
    assert not image.endswith(":latest")

    assert container["command"] == ["nvidia-smi", "-L"]

    resources = container["resources"]
    assert resources["requests"]["nvidia.com/gpu"] == 2
    assert resources["limits"]["nvidia.com/gpu"] == 2
