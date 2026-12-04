from pathlib import Path
import subprocess


SCRIPT = Path(__file__).parents[2] / "tools/cloud/qualify.sh"


def test_cloud_qualification_shell_and_usage_contract():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True, capture_output=True, timeout=5)
    result = subprocess.run(["bash", str(SCRIPT), "--help"], check=False, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0
    assert "[--postgres-major 16|17] [--check-authority-host]" in result.stdout


def test_cloud_qualification_rejects_duplicate_or_unknown_options():
    for arguments, returncode, message in (
        (["a", "b", "--check-authority-host", "--check-authority-host"], 1, "Duplicate authority host check."),
        (["a", "b", "--postgres-major", "18"], 1, "Invalid PostgreSQL major."),
        (["a", "b", "--authority-owner", "65534"], 2, "Usage:"),
    ):
        result = subprocess.run(["bash", str(SCRIPT), *arguments], check=False, capture_output=True, text=True, timeout=5)
        assert result.returncode == returncode
        assert message in result.stderr
