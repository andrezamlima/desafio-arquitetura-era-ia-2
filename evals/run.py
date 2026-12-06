"""Roda a suíte e grava o relatório JSON.

    python -m evals.run                      # relatório em evals/reports/<timestamp>.json
    python -m evals.run --out caminho.json   # relatório num caminho escolhido
    python -m evals.run --only id1,id2       # só alguns itens (depuração)

Sai com código 0 se todos os itens passaram, 1 se algum falhou ou deu erro. Quem decide
aprovação contra a baseline é o gate (python -m evals.gate).
"""

import argparse
import sys
from pathlib import Path

from .suite import run_suite, write_report


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--only")
    args = ap.parse_args()
    report = run_suite(set(args.only.split(",")) if args.only else None)
    path = write_report(report, args.out)
    s = report["summary"]
    print(f"\n{s['total']} itens: {s['PASS']} PASS, {s['FAIL']} FAIL, {s['ERROR']} ERROR")
    print(f"relatório: {path}")
    return 0 if s["PASS"] == s["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
