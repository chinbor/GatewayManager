"""在仓库根目录统一运行本地和 CI 检查。"""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    print("+", *args, flush=True)
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--e2e", action="store_true", help="额外执行 Windows 端到端测试")
    args = parser.parse_args()
    python = sys.executable
    run(python, "-m", "compileall", "-q", "app.py", "mcp_server.py", "core", "scripts", "tests")
    for file in sorted((ROOT / "ui").glob("*.js")):
        run("node", "--check", str(file.relative_to(ROOT)))
    run(python, "scripts/generate_inventory.py", "--check")
    run(python, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py", "-v")
    if args.e2e:
        run(python, "-m", "unittest", "discover", "-s", "tests/e2e", "-t", ".", "-p", "e2e_*.py", "-v")


if __name__ == "__main__":
    main()
