"""Stage code.zip per SUBMISSION.md: README.md and code/ at the archive root; no dataset, caches, secrets or archives."""
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAGE = ROOT / "submission-stage"
SKIP_DIRS = {"__pycache__", ".venv", ".git", "llm_cache", "backups"}
SKIP_NAMES = {".env", ".DS_Store", "sample_output.csv", "failed_run_output.csv", "judge.jsonl", "llm_calls.jsonl"}


def main():
    if STAGE.exists():
        shutil.rmtree(STAGE)
    (STAGE / "code").mkdir(parents=True)
    shutil.copy(ROOT / "code" / "README.md", STAGE / "README.md")
    for p in (ROOT / "code").rglob("*"):
        rel = p.relative_to(ROOT / "code")
        if any(part in SKIP_DIRS for part in rel.parts) or p.name in SKIP_NAMES or p.suffix == ".zip":
            continue
        dst = STAGE / "code" / rel
        if p.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    # Ship only the call log of the run that produced output.csv.
    report = (ROOT / "code/evaluation/usage_report.md").read_text()
    runs = set(re.findall(r"\(run (\w+)\)", report)) | set(re.findall(r"^\| (\w{8}) \(", report, re.M))
    src = ROOT / "code/runs/llm_calls.jsonl"
    src = src if src.exists() else ROOT / "code/evaluation/final_run_calls.jsonl"  # packaging from an unzipped code.zip
    log = [l for l in open(src) if any(f'"run": "{r}"' in l for r in runs)]
    (STAGE / "code/evaluation/final_run_calls.jsonl").write_text("".join(log))
    shutil.rmtree(STAGE / "code/runs", ignore_errors=True)
    out = ROOT / "code.zip"
    if out.exists():
        out.rename(ROOT / "code.zip.prev")
    subprocess.run(["zip", "-qr", "../code.zip", "."], cwd=STAGE, check=True)
    print(subprocess.run(["unzip", "-l", str(out)], capture_output=True, text=True).stdout)


if __name__ == "__main__":
    main()
