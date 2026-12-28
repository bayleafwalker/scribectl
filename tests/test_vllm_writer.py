"""ops/vllm-writer launcher against a stub docker: GPU flags per host kind."""

import os
import subprocess
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1] / "ops" / "vllm-writer"


@pytest.mark.parametrize("info, expected, absent", [
    ("  cdi: nvidia.com/gpu=all", "--device nvidia.com/gpu=all", "--runtime"),
    (" Runtimes: nvidia runc", "--runtime nvidia --gpus all", "--device"),
])
def test_gpu_flags_follow_docker_info(tmp_path, info, expected, absent):
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ $1 == info ]]; then echo "{info}"; '
        'elif [[ $1 == run ]]; then echo "$*"; fi\n')
    docker.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path),
           "WRITER_MODEL": "stub/model"}

    out = subprocess.run(["bash", str(OPS / "vllm-writer-run")], env=env, check=True,
                         capture_output=True, text=True).stdout

    assert expected in out
    assert absent not in out
